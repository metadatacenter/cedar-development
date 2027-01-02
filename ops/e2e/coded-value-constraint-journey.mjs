import assert from "node:assert/strict";
import { call, enc, poll, RESOURCE, TERMINOLOGY } from "./rest/lib.mjs";
import { journeyFolder } from "./journey-fixtures.mjs";
import { editorStatus } from "./metadata-journey-fixtures.mjs";
import { editorSave, enterVersion, listed, listing, menu, save } from "./workspace-journey-fixtures.mjs";
import { assertLocal, shownBinding, shownUnbound, usesOf, VERSION } from "./value-constraint-fixtures.mjs";

// End-to-end coded value-constraint workflow across CEVCD, Workspace, Designer (CED) and Metadata
// Editor (CEE).
//
// An author creates a coded value constraint over ISSVA in CEVCD:
//   - picks the "Capillary malformation" branch and configures its scope to "descendant-of"
//     (excluding the root) and its maximum depth to 1 (excluding deeper descendants),
//   - picks an individual class term ("Arteriovenous fistula") outside that branch,
//   - excludes one depth-1 child ("Nevus simplex") through the exclusion picker,
//   - enables "Include retired / obsolete terms" and records an annotation plus metadata
//     (schema identifier and language),
//   - checks that CEVCD's live Preview tab lists the exact computed expansion, saves, and reopens.
//
// Workspace then publishes the constraint at 1.0.0 (pinning its ISSVA operands). Designer creates
// a standalone Controlled Terms field, binds it to the published constraint through the picker,
// then creates a template that imports that bound field beside a sibling text field. Finally,
// Metadata Editor opens a new record of that template, verifies live autocomplete suggestions in
// both directions (branch scope, branch depth, picked term and exclusion) plus the forwarded
// integrated-search payload, saves an admitted term, checks server-side validation for both the
// saved term and an excluded substitute, and reopens cleanly.
//
// Expected membership is derived from ISSVA's own expansions rather than copied from one release,
// and ISSVA is served by both the standard local store and the fresh Docker stack fixture.
//
// This journey acts as the runner's first test user only and never signs in as another account.

const ISSVA_ACRONYM = "ISSVA";
const ISSVA = "http://purl.bioontology.org/ontology/ISSVA/";
const term = (code, label) => Object.freeze({ iri: ISSVA + code, label });

const TERMS = Object.freeze({
  // Branch root (excluded by operator: "descendant-of").
  capillary: term("ISSVA_036", "Capillary malformation"),
  // Depth-1 children of capillary: admitted unless excluded.
  telangiectasia: term("ISSVA_196", "Telangiectasia"),
  reticulate: term("ISSVA_132", "Reticulate capillary malformation"),
  // Depth-1 child explicitly excluded via CEVCD's exclusion picker.
  nevus: term("ISSVA_103", "Nevus simplex"),
  // Depth-2 descendant under Telangiectasia (excluded by termMaxDepth: 1).
  hht: term("ISSVA_072", "Hereditary hemorrhagic telangiectasia"),
  // Individual class term outside the capillary branch, explicitly picked.
  fistula: term("ISSVA_019", "Arteriovenous fistula"),
  // Unselected fistula sibling outside the constraint, used as a negative check for "fistula".
  sporadicFistula: term("ISSVA_138", "Sporadic arteriovenous fistula"),
});

const ANNOTATION_PROPERTY = "https://example.org/coded-value-constraint-note";
const ANNOTATION_VALUE = "ISSVA coded workflow";
const PICKER = "dialog.vc-bind-picker-dialog";

const sameSet = (a, b) => a.size === b.size && [...a].every(item => b.has(item));
const shortIds = set => JSON.stringify([...set].sort().map(iri => iri.slice(iri.lastIndexOf("/") + 1)));
const escapeRegex = text => String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Expands one ISSVA branch statelessly through the terminology server to compute expected sets. */
async function expandBranch(auth, branchTerm, { operator = "is-a", depth = 0 } = {}) {
  const reply = await call(auth, "POST", "/value-constraints/expand", {
    valueConstraints: {
      values: [{
        type: "branch",
        sourceAcronym: ISSVA_ACRONYM,
        sourceName: ISSVA_ACRONYM,
        termBaseIri: branchTerm.iri,
        termBaseLabel: branchTerm.label,
        termMaxDepth: depth,
        operator,
      }],
    },
    limit: 200,
    offset: 0,
  }, { base: TERMINOLOGY });
  assert.equal(reply.status, 200, `expand ${branchTerm.label} (${operator}, depth ${depth}): ${reply.text?.slice(0, 300)}`);
  assert.ok(reply.body?.status === "complete" && reply.body.total <= 200,
    `local ISSVA branch expansion must complete within one page: ${reply.text?.slice(0, 300)}`);
  return new Set((reply.body.members ?? []).map(member => member.iri));
}

/** Confirms the local store serves ISSVA with the hierarchy facts the rules rely on. */
async function issvaExpectations(auth) {
  const served = await call(auth, "GET", "/versions/current?source_acronym=" + ISSVA_ACRONYM, undefined, { base: TERMINOLOGY });
  assert.ok(served.status === 200 && served.body?.id,
    `coded-value-constraint requires ISSVA in the local terminology store (status ${served.status}): ${served.text?.slice(0, 200)}`);

  const fullBranch = await expandBranch(auth, TERMS.capillary, { operator: "is-a", depth: 0 });
  const depthOne = await expandBranch(auth, TERMS.capillary, { operator: "descendant-of", depth: 1 });

  assert.ok(fullBranch.has(TERMS.capillary.iri) && !depthOne.has(TERMS.capillary.iri),
    "descendant-of must omit the branch root Capillary malformation");
  assert.ok(fullBranch.has(TERMS.hht.iri) && !depthOne.has(TERMS.hht.iri),
    "depth 1 must omit depth-2 descendant Hereditary hemorrhagic telangiectasia");
  for (const child of [TERMS.telangiectasia, TERMS.reticulate, TERMS.nevus]) {
    assert.ok(depthOne.has(child.iri), `ISSVA must place ${child.label} at depth 1 under ${TERMS.capillary.label}`);
  }
  assert.ok(!fullBranch.has(TERMS.fistula.iri),
    `${TERMS.fistula.label} must lie outside the ${TERMS.capillary.label} branch`);

  const expected = new Set([...depthOne, TERMS.fistula.iri]);
  expected.delete(TERMS.nevus.iri);
  return { releaseId: served.body.id, expected };
}

/** Picks a term or branch from a `<cetp-term-picker>` by exact label and ontology acronym. */
async function pickFromTermPicker(page, picker, { tab, query, acronym }) {
  const searchBox = picker.locator("input[type=search]");
  await searchBox.waitFor();
  await searchBox.fill(query);
  await picker.locator(".tab", { hasText: tab }).click();
  // A `has` filter starts from the page, not the picker, so scope the exact title locator cleanly.
  const exactTitle = new RegExp(`^\\s*${escapeRegex(query)}\\s*$`, "i");
  const rowHead = picker.locator(".rowhead").filter({ has: page.locator(".title").filter({ hasText: exactTitle }) }).first();
  await rowHead.waitFor();
  await rowHead.click();
  const source = picker.locator(".child")
    .filter({ has: page.locator(".who").filter({ hasText: new RegExp(`^\\s*${escapeRegex(acronym)}\\s*$`) }) })
    .first();
  await source.waitFor();
  await source.click();
  // A term with others under it offers itself and its branch. A leaf, and a picker of one term, offer only Select.
  const selectButton = picker.locator(".hierarchy-choice")
    .getByRole("button", { name: tab === "Branches" ? "Select branch" : /^Select( term)?$/, exact: true });
  await selectButton.waitFor();
  await selectButton.click();
}

/** Waits until OpenSearch lists a published coded value constraint for Designer's binding picker. */
async function awaitCodedPickerCandidate({ auth, name, constraintId }) {
  const path = "/search?" + new URLSearchParams({
    q: name,
    resource_types: "value-constraint",
    publication_status: "bibo:published",
    datatype: "iri",
    limit: "25",
    offset: "0",
  });
  let status;
  const outcome = await poll(async () => {
    const answer = await call(auth, "GET", path);
    status = answer.status;
    const listedRow = (answer.body?.resources ?? []).find(row => row?.["@id"] === constraintId);
    return {
      done: answer.status === 200
        && listedRow?.resourceType === "value-constraint"
        && listedRow["bibo:status"] === "bibo:published"
        && listedRow["pav:version"] === VERSION,
    };
  }, { tries: 31, delayMs: 1000 });
  assert.ok(outcome.done,
    `The coded value-constraint picker search never listed ${constraintId} in ${outcome.attempts} tries (last status ${status})`);
}

/** Waits until OpenSearch lists the newly authored standalone field for Designer's import dialog. */
async function awaitReusableField({ auth, name, fieldId }) {
  const path = "/search?" + new URLSearchParams({
    q: name,
    resource_types: "field",
    limit: "25",
    offset: "0",
  });
  let status;
  const outcome = await poll(async () => {
    const answer = await call(auth, "GET", path);
    status = answer.status;
    const listedRow = (answer.body?.resources ?? []).find(row => row?.["@id"] === fieldId);
    return { done: answer.status === 200 && Boolean(listedRow) };
  }, { tries: 31, delayMs: 1000 });
  assert.ok(outcome.done,
    `The reusable-field search never listed ${fieldId} in ${outcome.attempts} tries (last status ${status})`);
}

/**
 * Types `text` into a CEE controlled-term input, waits for the matching `/bioportal/integrated-search`
 * answer, and returns the selectable suggestion labels once the autocomplete panel reflects that
 * answer. Waiting for the panel to agree with the response prevents an absence check from reading
 * an older query's list or a loading spinner.
 */
async function suggestionsFor(page, field, text) {
  const responsePromise = page.waitForResponse(response =>
    response.request().method() === "POST"
    && new URL(response.url()).pathname.endsWith("/bioportal/integrated-search")
    && response.request().postDataJSON()?.inputText === text);
  await field.click();
  await field.fill(text);
  const response = await responsePromise;
  assert.equal(response.status(), 200, `integrated-search for "${text}" returned ${response.status()}`);
  const body = await response.json();
  const answered = new Set((body.collection ?? []).map(item => item.prefLabel));
  const selectable = page.locator('[role="option"]:not([aria-disabled="true"])');
  const notice = page.locator('[role="option"][aria-disabled="true"]');
  const deadline = Date.now() + 20_000;
  for (;;) {
    const shown = (await selectable.allInnerTexts()).map(label => label.trim()).filter(Boolean);
    if (answered.size === 0) {
      // CEE renders a disabled "No matching results" option once the empty answer settles.
      const noticeTexts = (await notice.allInnerTexts()).map(label => label.trim()).filter(Boolean);
      const stillSearching = noticeTexts.some(t => /searching/i.test(t));
      if (shown.length === 0 && noticeTexts.length > 0 && !stillSearching) return [];
    } else if (shown.length === answered.size && shown.every(label => answered.has(label))) {
      return shown;
    }
    if (Date.now() > deadline) {
      throw new Error(`Suggestions for ${JSON.stringify(text)} never matched its answer: `
        + `shown=${JSON.stringify(shown)}, answered=${JSON.stringify([...answered])}`);
    }
    await page.waitForTimeout(200);
  }
}

export async function codedValueConstraintJourney({ page, base, designer, user, folderId, name, created, write, pass }) {
  for (const [label, address] of [["Workspace", base], ["Designer", designer], ["resource server", RESOURCE]])
    await assertLocal(label, address);

  const { releaseId, expected } = await issvaExpectations(user.auth);
  folderId = await journeyFolder({ user, folderId, name, created }, "coded value constraint");

  const names = {
    constraint: name + " ISSVA coded rule",
    field: name + " Vascular anomaly",
    template: name + " Vascular intake template",
    instance: name + " Vascular intake record",
  };
  const schemaIdentifier = `coded-vc-${Date.now()}`;
  const description = "ISSVA depth-1 Capillary malformation descendants plus Arteriovenous fistula, excluding Nevus simplex.";

  const expect = (what, response, ...allowed) => {
    assert.ok(allowed.includes(response.status),
      `${what}: expected ${allowed.join(" or ")}, received ${response.status}: ${response.text?.slice(0, 300)}`);
    return response;
  };
  const ok = (condition, what) => assert.ok(condition, what);
  async function read(path) {
    const response = await call(user.auth, "GET", path);
    assert.equal(response.status, 200, `read ${path}: ${response.text?.slice(0, 300)}`);
    return response.body;
  }

  // ── 1. Author coded value constraint in CEVCD ──────────────────────────────
  await listing(page, base, folderId);
  await page.getByRole("button", { name: "New", exact: true }).click();
  await page.locator("#button-create-value-constraint").click();
  await page.waitForURL(url => url.origin === new URL(designer).origin);

  const vcEditor = page.locator("cedar-embeddable-value-constraint-designer");
  await vcEditor.waitFor();
  await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();

  await vcEditor.locator('textarea[name="vcName"]').fill(names.constraint);
  await vcEditor.locator('textarea[name="vcDescription"]').fill(description);

  const codedBtn = vcEditor.getByRole("button", { name: "Controlled term", exact: true });
  if ((await codedBtn.getAttribute("aria-pressed")) !== "true") await codedBtn.click();

  const mainPicker = vcEditor.locator("cetp-term-picker").first();
  const mainTable = mainPicker.locator("cetp-constraint-table");

  // Pick the Capillary malformation branch and configure branch scope = descendant-of, depth = 1.
  await pickFromTermPicker(page, mainPicker, {
    tab: "Branches",
    query: TERMS.capillary.label,
    acronym: ISSVA_ACRONYM,
  });
  const capillaryToggle = mainTable.getByRole("button", { name: new RegExp(escapeRegex(TERMS.capillary.label)) }).first();
  await capillaryToggle.waitFor();
  if ((await capillaryToggle.getAttribute("aria-expanded")) !== "true") await capillaryToggle.click();

  const branchScope = mainTable.getByLabel("Branch scope", { exact: true });
  await branchScope.waitFor();
  await branchScope.selectOption("descendant-of");
  await mainTable.locator(".constraint-scope").filter({ hasText: "Descendants only" }).waitFor();

  const branchDepth = mainTable.getByLabel("Branch depth", { exact: true });
  await branchDepth.fill("1");
  await branchDepth.dispatchEvent("change");

  // Pick an individual class term outside the branch.
  await pickFromTermPicker(page, mainPicker, {
    tab: "Terms",
    query: TERMS.fistula.label,
    acronym: ISSVA_ACRONYM,
  });
  await mainTable.getByRole("button", { name: new RegExp(escapeRegex(TERMS.fistula.label)) }).first().waitFor();

  // Enable inactive/retired term admission.
  const inactiveCheckbox = mainTable.getByRole("checkbox", { name: "Include retired / obsolete terms", exact: true });
  await inactiveCheckbox.check();
  assert.equal(await inactiveCheckbox.isChecked(), true, "Include retired / obsolete terms should be checked");

  // Exclude one depth-1 child (Nevus simplex) through CEVCD's exclusion picker dialog.
  const excludeDetails = vcEditor.locator("details.vc-exclude");
  if ((await excludeDetails.getAttribute("open")) === null) await excludeDetails.locator("summary").click();
  await excludeDetails.getByRole("button", { name: "Choose excluded terms…", exact: true }).click();

  const termDialog = vcEditor.locator("dialog.vc-term-dialog[open]");
  await termDialog.waitFor();
  const dialogPicker = termDialog.locator("cetp-term-picker");
  await pickFromTermPicker(page, dialogPicker, {
    tab: "Terms",
    query: TERMS.nevus.label,
    acronym: ISSVA_ACRONYM,
  });
  await dialogPicker.locator("cetp-constraint-table").getByText(TERMS.nevus.label).first().waitFor();
  await dialogPicker.getByRole("button", { name: "Done", exact: true }).click();
  await termDialog.waitFor({ state: "detached" });
  await excludeDetails.getByText(TERMS.nevus.label).first().waitFor();

  // Add an annotation and set Metadata tab fields.
  await vcEditor.getByRole("tab", { name: "Annotations", exact: true }).click();
  await vcEditor.getByRole("button", { name: "Add annotation", exact: true }).click();
  await vcEditor.getByLabel("Property IRI", { exact: true }).fill(ANNOTATION_PROPERTY);
  await vcEditor.getByLabel("Annotation value", { exact: true }).fill(ANNOTATION_VALUE);

  await vcEditor.getByRole("tab", { name: "Metadata", exact: true }).click();
  await vcEditor.locator("#vc-schemaIdentifier").fill(schemaIdentifier);
  await vcEditor.locator("#vc-language").fill("en");

  // Preview the expansion live in CEVCD before saving and verify exact membership.
  await vcEditor.getByRole("tab", { name: "Preview", exact: true }).click();
  const previewTable = vcEditor.locator(".vc-term-table");
  await previewTable.waitFor();
  await previewTable.locator("tbody td.vc-term-iri").first().waitFor();
  const previewIris = new Set(
    (await previewTable.locator("tbody td.vc-term-iri").allTextContents()).map(text => text.trim()).filter(Boolean),
  );
  assert.ok(sameSet(previewIris, expected),
    `CEVCD Preview must match computed ISSVA expansion: expected ${shortIds(expected)}, got ${shortIds(previewIris)}`);

  // Save draft value constraint and verify stored JSON.
  const createdConstraint = await editorSave(page, write, "PUT", "value-constraints", 201);
  const constraintId = createdConstraint?.["@id"];
  assert.ok(constraintId && constraintId.includes("/value-constraints/"), "creating coded value constraint returned @id");
  if (!created.some(item => item.id === constraintId)) created.push({ collection: "value-constraints", id: constraintId });
  const constraintPath = "/value-constraints/" + enc(constraintId);

  const storedDraft = await read(constraintPath);
  assert.equal(storedDraft["schema:name"], names.constraint);
  assert.equal(storedDraft["schema:description"], description);
  assert.equal(storedDraft["schema:identifier"], schemaIdentifier);
  assert.equal(storedDraft["bibo:status"], "bibo:draft");
  assert.equal(storedDraft["@context"]?._annotations, "@nest");
  assert.equal(storedDraft._annotations?.[ANNOTATION_PROPERTY]?.["@value"], ANNOTATION_VALUE);
  const draftRules = storedDraft._valueConstraints ?? {};
  assert.equal(draftRules.datatype, "iri");
  assert.equal(draftRules.includeInactive, true, "draft persisted includeInactive");
  const draftBranch = (draftRules.values ?? []).find(v => v.type === "branch");
  const draftClass = (draftRules.values ?? []).find(v => v.type === "class");
  assert.equal(draftBranch?.termBaseIri, TERMS.capillary.iri);
  assert.equal(draftBranch?.operator, "descendant-of");
  assert.equal(draftBranch?.termMaxDepth, 1);
  assert.equal(draftClass?.termIri, TERMS.fistula.iri);
  assert.deepEqual((draftRules.exclude ?? []).map(e => e.termIri), [TERMS.nevus.iri]);

  // Reload and verify the draft reopens editable with every rule and config intact.
  await page.reload();
  await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
  assert.equal(await vcEditor.locator('textarea[name="vcName"]').inputValue(), names.constraint);
  assert.equal(await vcEditor.locator('textarea[name="vcName"]').isDisabled(), false);
  await mainTable.locator(".constraint-scope").filter({ hasText: "Descendants only" }).waitFor();
  await mainTable.getByRole("button", { name: new RegExp(escapeRegex(TERMS.capillary.label)) }).first().click();
  assert.equal(await mainTable.getByLabel("Branch scope", { exact: true }).inputValue(), "descendant-of");
  assert.equal(await mainTable.getByLabel("Branch depth", { exact: true }).inputValue(), "1");
  assert.equal(await mainTable.getByRole("checkbox", { name: "Include retired / obsolete terms", exact: true }).isChecked(), true);
  await excludeDetails.getByText(TERMS.nevus.label).first().waitFor();
  await vcEditor.getByRole("tab", { name: "Annotations", exact: true }).click();
  assert.equal(await vcEditor.getByLabel("Property IRI", { exact: true }).inputValue(), ANNOTATION_PROPERTY);
  assert.equal(await vcEditor.getByLabel("Annotation value", { exact: true }).inputValue(), ANNOTATION_VALUE);
  await vcEditor.getByRole("tab", { name: "Metadata", exact: true }).click();
  assert.equal(await vcEditor.locator("#vc-schemaIdentifier").inputValue(), schemaIdentifier);
  assert.equal(await vcEditor.locator("#vc-language").inputValue(), "en");

  pass("author-coded-constraint",
    "Designer authors a coded ISSVA value constraint with branch scope, depth, picked term, exclusion, inactive policy, annotation and metadata, previews its exact expansion, saves and reopens editable");

  // ── 2. Publish in Workspace, create Controlled Terms field & bind in Designer ──
  await listed(page, base, folderId, names.constraint);
  await menu(page, names.constraint, "Publish");
  await enterVersion(page, VERSION);
  await save(page, write, "PATCH", /\/publication$/, [200, 201], false);

  const publishedConstraint = await read(constraintPath);
  assert.equal(publishedConstraint["bibo:status"], "bibo:published");
  assert.equal(publishedConstraint["pav:version"], VERSION);
  const pubRules = publishedConstraint._valueConstraints ?? {};
  const pubBranch = (pubRules.values ?? []).find(v => v.type === "branch");
  const pubClass = (pubRules.values ?? []).find(v => v.type === "class");
  assert.equal(pubBranch?.version?.id, releaseId,
    `publication must pin the unpinned ISSVA branch operand to ${releaseId}: ${JSON.stringify(pubBranch)}`);
  assert.equal(pubClass?.termIri, TERMS.fistula.iri,
    `publication must preserve the explicit class operand: ${JSON.stringify(pubClass)}`);
  assert.equal(pubRules.includeInactive, true);
  assert.deepEqual((pubRules.exclude ?? []).map(e => e.termIri), [TERMS.nevus.iri]);

  await awaitCodedPickerCandidate({ auth: user.auth, name: names.constraint, constraintId });

  await listing(page, base, folderId);
  await page.getByRole("button", { name: "New", exact: true }).click();
  await page.getByRole("link", { name: "Field", exact: true }).click();
  await page.waitForURL(url => url.origin === new URL(designer).origin);
  await page.getByRole("button", { name: "Controlled Terms", exact: true }).click();
  await page.getByRole("textbox", { name: "Enter field name", exact: true }).fill(names.field);

  const openConstraintTab = async (scope = page) => {
    const expand = scope.getByRole("button", { name: "Expand field settings", exact: true });
    if (await expand.isVisible().catch(() => false)) await expand.click();
    await scope.getByRole("tab", { name: "Constraint", exact: true }).click();
  };
  await openConstraintTab();
  await shownUnbound(page);

  await page.getByRole("button", { name: "Use published value constraint…", exact: true }).click();
  const bindDialog = page.locator(PICKER + "[open]");
  await bindDialog.waitFor();
  const [pickerReply] = await Promise.all([
    page.waitForResponse(response => {
      const url = new URL(response.url());
      return response.request().method() === "GET"
        && url.pathname.endsWith("/search")
        && url.searchParams.get("q") === names.constraint
        && url.searchParams.get("resource_types") === "value-constraint";
    }),
    bindDialog.getByRole("searchbox", { name: "Search published value constraints", exact: true }).fill(names.constraint),
  ]);
  assert.equal(pickerReply.status(), 200, `binding picker search returned ${pickerReply.status()}`);
  const candidate = bindDialog.locator(".vc-candidate-row").filter({ hasText: names.constraint });
  await candidate.first().waitFor();
  assert.equal(await candidate.count(), 1, "binding picker must list the published coded definition once");
  const badges = (await candidate.locator(".vc-badge").allTextContents()).map(text => text.trim());
  assert.ok(badges.includes("Version " + VERSION) && badges.includes("Listed terms, Branch"),
    `binding picker should show Version ${VERSION} and both rule kinds, got ${JSON.stringify(badges)}`);
  await candidate.click();
  await bindDialog.getByRole("button", { name: "Done", exact: true }).click();
  await page.locator(PICKER).waitFor({ state: "detached" });

  await shownBinding(page, { name: names.constraint, version: VERSION });
  assert.equal(await page.getByRole("button", { name: /Select controlled-term constraints/ }).count(), 0,
    "a bound Controlled Terms field must lock its inline term picker");

  const createdField = await editorSave(page, write, "PUT", "template-fields", 201);
  const fieldId = createdField?.["@id"];
  assert.ok(fieldId && fieldId.includes("/template-fields/"), "creating bound field returned @id");
  if (!created.some(item => item.id === fieldId)) created.push({ collection: "template-fields", id: fieldId });

  const assertBoundCodedRules = (fieldDoc, label) => {
    assert.deepEqual(fieldDoc?._valueConstraintRef, { id: constraintId, version: VERSION }, `${label}: _valueConstraintRef`);
    const rules = fieldDoc?._valueConstraints ?? {};
    assert.equal(rules.includeInactive, true, `${label}: includeInactive`);
    const branch = (rules.values ?? []).find(v => v.type === "branch");
    const cls = (rules.values ?? []).find(v => v.type === "class");
    assert.equal(branch?.termBaseIri, TERMS.capillary.iri, `${label}: branch root`);
    assert.equal(branch?.operator, "descendant-of", `${label}: branch scope`);
    assert.equal(branch?.termMaxDepth, 1, `${label}: branch depth`);
    assert.equal(branch?.version?.id, releaseId, `${label}: branch release pin`);
    assert.equal(cls?.termIri, TERMS.fistula.iri, `${label}: picked class`);
    assert.deepEqual((rules.exclude ?? []).map(e => e.termIri), [TERMS.nevus.iri], `${label}: exclusions`);
  };

  const storedField = await read("/template-fields/" + enc(fieldId));
  assert.equal(storedField["schema:schemaVersion"], "1.7.0");
  assertBoundCodedRules(storedField, "stored bound field");
  assert.deepEqual(await usesOf({ call, enc, auth: user.auth, constraintId, expect, ok }), [fieldId]);

  await page.reload();
  await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
  await openConstraintTab();
  await shownBinding(page, { name: names.constraint, version: VERSION });
  assert.equal(await page.getByRole("button", { name: /Select controlled-term constraints/ }).count(), 0);

  pass("publish-and-bind-field",
    "Workspace publishes the coded value constraint and Designer binds a newly created Controlled Terms field to it, preserving materialized rules and reverse references on reopen");

  // ── 3. Deploy the bound field into a new Template in Designer ──────────────
  await awaitReusableField({ auth: user.auth, name: names.field, fieldId });

  await listing(page, base, folderId);
  await page.getByRole("button", { name: "New", exact: true }).click();
  await page.getByRole("link", { name: "Template", exact: true }).click();
  await page.waitForURL(url => url.origin === new URL(designer).origin);
  await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();

  await page.getByPlaceholder("Template name", { exact: true }).fill(names.template);
  await page.getByRole("button", { name: "Import fields and elements", exact: true }).first().click();

  const importDialog = page.locator("app-child-picker dialog[open]");
  await importDialog.waitFor();
  await importDialog.getByRole("searchbox").fill(names.field);
  const importSearch = importDialog.getByRole("button", { name: "Search", exact: true });
  const searchResponse = response =>
    response.request().method() === "GET"
    && new URL(response.url()).origin === new URL(RESOURCE).origin
    && new URL(response.url()).pathname === "/search";
  const foundField = await poll(async () => {
    await Promise.all([page.waitForResponse(searchResponse), importSearch.click()]);
    await importDialog.locator('.table-scroll[aria-busy="false"]').waitFor();
    return { done: (await importDialog.getByRole("row", { name: "Select " + names.field, exact: true }).count()) > 0 };
  }, { tries: 15, delayMs: 1000 });
  assert.ok(!foundField.timedOut, `import search never listed ${names.field} in ${foundField.attempts} searches`);
  await importDialog.getByRole("row", { name: "Select " + names.field, exact: true }).click();
  await importDialog.getByRole("button", { name: "Done", exact: true }).click();
  await importDialog.waitFor({ state: "hidden" });

  // Add an unrelated sibling text field so saving a term answer proves sibling preservation.
  await page.getByRole("button", { name: "Add field", exact: true }).click();
  await page.locator("app-field-type-picker").getByRole("button", { name: "Text", exact: true }).click();
  const textCard = page.locator("app-field-card")
    .filter({ has: page.locator(".field-type-label", { hasText: /^Text$/ }) })
    .last();
  await textCard.getByRole("textbox", { name: "Enter field name", exact: true }).fill("Notes");

  const createdTemplate = await editorSave(page, write, "PUT", "templates", 201);
  const templateId = createdTemplate?.["@id"];
  assert.ok(templateId && templateId.includes("/templates/"), "creating template returned @id");
  if (!created.some(item => item.id === templateId)) created.push({ collection: "templates", id: templateId });

  const storedTemplate = await read("/templates/" + enc(templateId));
  assert.equal(storedTemplate["schema:schemaVersion"], "1.7.0");
  const embeddedEntry = Object.entries(storedTemplate.properties ?? {})
    .find(([, prop]) => prop?._ui?.inputType === "textfield" && prop?._valueConstraintRef?.id === constraintId);
  assert.ok(embeddedEntry, "stored template must embed the bound Controlled Terms field");
  const [fieldKey, embeddedField] = embeddedEntry;
  assert.equal(embeddedField["pav:derivedFrom"], fieldId, "embedded field should record derivation from the standalone field");
  assertBoundCodedRules(embeddedField, "template-embedded bound field");

  const reverseUses = await usesOf({ call, enc, auth: user.auth, constraintId, expect, ok });
  assert.deepEqual([...reverseUses].sort(), [fieldId, templateId].sort(),
    "value-constraint reverse references should list both the field and the template");

  await page.reload();
  await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
  const controlledCard = page.locator("app-field-card")
    .filter({ has: page.locator(".field-type-label", { hasText: "Controlled Terms" }) })
    .first();
  await openConstraintTab(controlledCard);
  await shownBinding(controlledCard, { name: names.constraint, version: VERSION });

  pass("deploy-in-template",
    "Designer creates a template importing the bound Controlled Terms field beside a sibling text field, preserving the binding, materialized rules and reverse references on reopen");

  // ── 4. Fill in Metadata Editor and check live suggestions & server validation ──
  await page.goto(base + "/instances/create/" + enc(templateId) + "?folderId=" + enc(folderId));
  await editorStatus(page, /^Unmodified$/).waitFor();
  await page.locator("#instance-name").fill(names.instance);

  const cee = page.locator("cedar-embeddable-editor");
  const notesInput = cee.getByLabel("Notes", { exact: true });
  await notesInput.waitFor();
  await notesInput.fill("Preserved sibling note");

  const termInput = cee.getByLabel(names.field, { exact: false }).first();
  await termInput.waitFor();

  const searchPayloads = [];
  const observeSearch = request => {
    if (request.method() === "POST" && new URL(request.url()).pathname.endsWith("/bioportal/integrated-search")) {
      searchPayloads.push(request.postDataJSON());
    }
  };
  page.on("request", observeSearch);
  try {
    // Depth-1 check: admits Telangiectasia, omits depth-2 Hereditary hemorrhagic telangiectasia.
    const telangiectasiaHits = await suggestionsFor(page, termInput, "telangiectasia");
    assert.ok(telangiectasiaHits.includes(TERMS.telangiectasia.label),
      `expected "${TERMS.telangiectasia.label}" in suggestions: ${JSON.stringify(telangiectasiaHits)}`);
    assert.ok(!telangiectasiaHits.includes(TERMS.hht.label),
      `depth 1 must hide "${TERMS.hht.label}", got: ${JSON.stringify(telangiectasiaHits)}`);

    // Branch-scope check: descendant-of admits children, omits root Capillary malformation.
    const capillaryHits = await suggestionsFor(page, termInput, "capillary");
    assert.ok(capillaryHits.includes(TERMS.reticulate.label),
      `expected "${TERMS.reticulate.label}" in suggestions: ${JSON.stringify(capillaryHits)}`);
    assert.ok(!capillaryHits.includes(TERMS.capillary.label),
      `descendant-of must hide root "${TERMS.capillary.label}", got: ${JSON.stringify(capillaryHits)}`);

    // Exclusion check: Nevus simplex is excluded despite being at depth 1.
    const nevusHits = await suggestionsFor(page, termInput, "nevus");
    assert.deepEqual(nevusHits, [],
      `excluded term "${TERMS.nevus.label}" must not appear in suggestions, got: ${JSON.stringify(nevusHits)}`);

    // Individually picked class check: admits Arteriovenous fistula, omits other fistulas.
    const fistulaHits = await suggestionsFor(page, termInput, "fistula");
    assert.ok(fistulaHits.includes(TERMS.fistula.label),
      `expected picked class "${TERMS.fistula.label}" in suggestions: ${JSON.stringify(fistulaHits)}`);
    assert.ok(!fistulaHits.includes(TERMS.sporadicFistula.label),
      `unpicked "${TERMS.sporadicFistula.label}" must not appear, got: ${JSON.stringify(fistulaHits)}`);
  } finally {
    page.off("request", observeSearch);
  }

  for (const query of ["telangiectasia", "capillary", "nevus", "fistula"]) {
    const payload = searchPayloads.find(entry => entry?.inputText === query);
    assert.ok(payload, `CEE never sent integrated-search for "${query}"`);
    const vc = payload.valueConstraints ?? {};
    assert.equal(vc.includeInactive, true, `integrated-search for "${query}" must forward includeInactive`);
    const branch = (vc.values ?? []).find(v => v.type === "branch");
    assert.equal(branch?.operator, "descendant-of", `integrated-search for "${query}" must forward branch operator`);
    assert.equal(branch?.termMaxDepth, 1, `integrated-search for "${query}" must forward branch depth`);
    assert.deepEqual((vc.exclude ?? []).map(e => e.termIri), [TERMS.nevus.iri],
      `integrated-search for "${query}" must forward exclusions`);
  }

  // Pick the admitted suggestion from the open "fistula" list and save the record.
  await page.locator('[role="option"]:not([aria-disabled="true"])')
    .filter({ hasText: new RegExp(`^\\s*${escapeRegex(TERMS.fistula.label)}\\s*$`) })
    .click();
  const savedInstance = await write(page, "PUT", "/template-instances/",
    () => page.locator("#button-save-metadata").click(), 201);
  const instanceId = savedInstance?.["@id"];
  assert.ok(instanceId && instanceId.includes("/template-instances/"), "creating metadata record returned @id");
  if (!created.some(item => item.id === instanceId)) created.push({ collection: "template-instances", id: instanceId });
  await editorStatus(page, /^Saved$/).waitFor();

  const storedInstance = await read("/template-instances/" + enc(instanceId));
  assert.equal(storedInstance[fieldKey]?.["@id"], TERMS.fistula.iri);
  assert.equal(storedInstance[fieldKey]?.["rdfs:label"], TERMS.fistula.label);
  assert.equal(storedInstance.Notes?.["@value"], "Preserved sibling note");

  // Server validation admits the saved term and refuses the excluded term.
  const validReport = await call(user.auth, "POST", "/artifact-validations/instance", storedInstance);
  assert.equal(validReport.status, 200, validReport.text);
  assert.equal(validReport.body?.isValid, true, validReport.text);
  assert.ok((validReport.body?.findings ?? []).some(finding =>
    finding.path === `/${fieldKey}/@id`
    && finding.code === "controlledTermVerified"
    && finding.verificationStatus === "passed"), validReport.text);

  const excludedCopy = structuredClone(storedInstance);
  excludedCopy[fieldKey] = { "@id": TERMS.nevus.iri, "rdfs:label": TERMS.nevus.label };
  const excludedReport = await call(user.auth, "POST", "/artifact-validations/instance", excludedCopy);
  assert.equal(excludedReport.status, 200, excludedReport.text);
  assert.equal(excludedReport.body?.isValid, false,
    `server validator must reject excluded "${TERMS.nevus.label}": ${excludedReport.text}`);
  assert.ok((excludedReport.body?.findings ?? []).some(finding =>
    finding.path === `/${fieldKey}/@id` && finding.verificationStatus === "failed"), excludedReport.text);

  // Reopen and verify the saved controlled-term answer and sibling note survive reload.
  await page.reload();
  await editorStatus(page, /^Unmodified$/).waitFor();
  assert.equal(await termInput.inputValue(), TERMS.fistula.label);
  assert.equal(await notesInput.inputValue(), "Preserved sibling note");

  pass("editor-coded-suggestions",
    "Metadata Editor honours the bound constraint's branch scope, depth, picked term, exclusion and inactive policy in live suggestions, saves and reopens an admitted term, and server validation admits it while refusing the excluded term");
}

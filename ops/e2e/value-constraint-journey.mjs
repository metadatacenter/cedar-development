import assert from "node:assert/strict";
import { env } from "node:process";
import { actors, artifactBody, call, enc, everybodyGroup, mutate, OPENVIEW, permissions, poll, RESOURCE, TERMINOLOGY }
  from "./rest/lib.mjs";
import { journeyFolder, waitForState } from "./journey-fixtures.mjs";
import { comparable, editorStatus, templateWith } from "./metadata-journey-fixtures.mjs";
import { assertOnlyContentChanges, listing } from "./workspace-journey-fixtures.mjs";
import { assertLocal, awaitPickerCandidate, awaitShownRules, bindInPicker, changeBoundVersion, checkJsonDownload,
  checkYamlDownload, detachBinding, downloaded, publishSuccessor, RULES, shownBinding, shownUnbound,
  SUCCESSOR_RULES, SUCCESSOR_VERSION, usesOf, VERSION, checkWorkspaceDefinition, createDraftInWorkspace, isBound, seedBoundField,
  seedPublishedDefinition } from "./value-constraint-fixtures.mjs";
import { scalar } from "./duration-fixtures.mjs";
import { checkComposedInDesigner, compositionChecks } from "./value-constraint-composition.mjs";

// The record and validation paths use this property key. CEE labels the input with the field name.
const KEY = "Specimen code";
const IRIS = { [KEY]: "https://example.org/value-constraint/specimen-code", Keep: "https://example.org/value-constraint/keep" };

/** Whether the metadata editor reports a problem for the answer at `key`. Runs in the page. */
const reportsProblem = key =>
  (document.querySelector("cedar-embeddable-editor")?.dataQualityReport?.problems ?? [])
    .some(problem => problem.path?.join("/") === key);
/** Whether the metadata editor has a report, and the report holds no problem for the answer at `key`. Runs in the page. */
const reportsNoProblem = key => {
  const report = document.querySelector("cedar-embeddable-editor")?.dataQualityReport;
  return Boolean(report) && !(report.problems ?? []).some(problem => problem.path?.join("/") === key);
};

// A reusable value constraint, as its authors and consumers meet it in the browser. The journey seeds
// a published definition, a text field bound to it, a template embedding that field and an empty record
// through the resource server. Workspace then shows the definition as the standalone smoke checks it,
// and creates a successor draft of a second published definition from its action menu. Designer edits
// the description of the bound field and of the template, and each save keeps the
// reference and the materialized rules. The metadata editor reports an answer that breaks the rules,
// and saves and reopens one that keeps them.
//
// The journey then composes coded definitions over the ISSVA snapshot the local terminology store
// serves. It publishes a base definition and a second one that references the base at its exact
// version, intersects two branches and excludes two terms. Expansion, membership, the semantic
// diff and the search a bound field drives must all honour that composition. The base cannot be
// deleted while the composed definition references it. A private definition referenced from one
// shared with everybody and opened in OpenView is evaluated for the second user and for an
// anonymous OpenView reader, neither of whom can read it directly. Designer's standalone
// value-constraint editor shows the composition and previews its expansion without a page or
// console error. The journey then deletes these fixtures in reverse dependency order.
//
// Value-constraint definition and binding writes are enabled by default, so this journey runs as
// part of the ordinary split browser tier. Cleanup removes the record, the template and the field
// before the definition they bind, which the server refuses to delete while it is bound.
//
// The journey signs in to the browser as the runner's first test user only. The private-reference
// checks read as the second test user by REST token, never in a browser.
export async function valueConstraintJourney({ page, base, designer, user, otherUser, folderId, name, created, write, pass }) {
  for (const [label, address] of [["Workspace", base], ["Designer", designer], ["resource server", RESOURCE]])
    await assertLocal(label, address);
  folderId = await journeyFolder({ user, folderId, name, created }, "value constraints");
  const names = {
    constraint: name + " synthetic identifier", field: name + " bound field",
    template: name + " bound template", instance: name + " bound answers",
    draftSource: name + " draft source",
    authoredConstraint: name + " authored in Designer",
    bindField: name + " bind-detach field",
    baseConstraint: name + " composition base", composedConstraint: name + " composed definition",
    composedField: name + " composed field", privateConstraint: name + " private referenced definition",
    sharedConstraint: name + " shared composed definition",
  };

  async function create(collection, path, body, contentType) {
    const response = await call(user.auth, "POST", path, body, contentType ? { contentType } : {});
    // Recorded before the status is checked, so that cleanup removes whatever the server created.
    if (response.status === 201 && response.body?.["@id"]) created.push({ collection, id: response.body["@id"] });
    assert.equal(response.status, 201, `create ${collection}: ${response.text?.slice(0, 300)}`);
    return response;
  }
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

  // ── fixtures, created in dependency order so that cleanup, newest first, unbinds before it deletes ──
  const { constraintId, fieldId } = await seedBoundField({ call, enc, auth: user.auth, folderId, names, create, expect, ok });
  const constraintPath = "/value-constraints/" + enc(constraintId);
  const fieldPath = "/template-fields/" + enc(fieldId);
  const definition = await read(constraintPath);
  const field = await read(fieldPath);
  const template = templateWith(names.template, { [KEY]: structuredClone(field), Keep: artifactBody("field", "Keep") }, IRIS);
  // A container with a bound child needs the same extended model as the field.
  template["schema:schemaVersion"] = field["schema:schemaVersion"];
  const templateId = (await create("templates", "/templates?folder_id=" + enc(folderId), template)).body["@id"];
  const templatePath = "/templates/" + enc(templateId);
  ok(isBound((await read(templatePath)).properties?.[KEY], constraintId), "The template embeds the bound field");
  const typed = Array.isArray(field.required) && field.required.includes("@type");
  const instance = artifactBody("instance", names.instance, {
    "schema:isBasedOn": templateId,
    [KEY]: { "@value": null, ...(typed ? { "@type": "xsd:string" } : {}) },
    Keep: { "@value": "Preserved" },
  });
  for (const key of [KEY, "Keep"]) instance["@context"][key] = IRIS[key];
  instance["@context"]["pav:derivedFrom"] = { "@type": "@id" };
  const instanceId = (await create("template-instances", "/template-instances?folder_id=" + enc(folderId), instance)).body["@id"];
  const instancePath = "/template-instances/" + enc(instanceId);

  // ── Workspace ──────────────────────────────────────────────────────────────
  await listing(page, base, folderId);
  await checkWorkspaceDefinition(page, { constraintId, fieldId, names, ok });
  pass("workspace-definition", "Workspace lists a seeded value constraint beside its bound field with its Designer link, Create menu entry, full actions, and Details datatype/usage panel");

  // ── Workspace Create Draft ─────────────────────────────────────────────────
  // A definition of its own, so that a successor cannot change what the later steps read of the
  // bound definition. Its successor is recorded for cleanup, which removes it before its source.
  const draftSourceId = await seedPublishedDefinition({ call, enc, auth: user.auth, folderId, name: names.draftSource,
    create, expect, ok });
  await listing(page, base, folderId);
  const successorId = await createDraftInWorkspace(page, { call, enc, auth: user.auth, constraintId: draftSourceId, name: names.draftSource,
    record: fixture => { if (!created.some(item => item.id === fixture.id)) created.push(fixture); }, expect, ok });
  pass("workspace-create-draft", "Workspace creates a successor draft of a published value constraint from its action menu under the identity it sends as draftId, lists it beside its source and records both revisions in the version history");

  // ── Designer value-constraint viewer ───────────────────────────────────────
  await page.goto(designer + "/value-constraints/edit/" + enc(constraintId));
  await page.locator("cedar-embeddable-value-constraint-designer").waitFor();
  await page.locator("#create-version").waitFor();
  await page.locator(".vc-title").filter({ hasText: names.constraint }).waitFor();
  assert.equal(await page.locator('textarea[name="vcName"]').count(), 0, "a published definition has no editable name");
  assert.equal(await page.locator(".vc-rule-grid input:enabled").count(), 0, "published rules are read-only");
  pass("designer-value-constraint", "Designer opens a published value constraint read-only in its standalone editor and offers Create New Version");

  // ── Designer create value constraint ───────────────────────────────────────
  await page.goto(designer + "/value-constraints/create?folderId=" + enc(folderId));
  const vcEditor = page.locator("cedar-embeddable-value-constraint-designer");
  await vcEditor.waitFor();
  await vcEditor.locator('textarea[name="vcName"]').fill(names.authoredConstraint);
  await vcEditor.locator('textarea[name="vcDescription"]').fill("Authored through Designer UI");
  await vcEditor.getByRole("button", { name: "Text", exact: true }).click();
  const minInput = vcEditor.locator('.vc-rule-grid input[type="number"]').nth(0);
  const maxInput = vcEditor.locator('.vc-rule-grid input[type="number"]').nth(1);
  await minInput.fill("3");
  await maxInput.fill("24");
  const createBody = await write(page, "PUT", "/value-constraints/", () => page.locator("#save").click(), 201, false);
  const authoredId = createBody?.["@id"];
  assert.ok(authoredId && authoredId.includes("/value-constraints/"), "creating a value constraint returned its @id");
  if (!created.some(item => item.id === authoredId)) created.push({ collection: "value-constraints", id: authoredId });
  await page.locator("#state").filter({ hasText: /^Saved$/ }).waitFor();
  const authoredStored = await read("/value-constraints/" + enc(authoredId));
  assert.equal(authoredStored["schema:name"], names.authoredConstraint, "authored value constraint persisted its name");
  assert.equal(authoredStored._valueConstraints?.minLength, 3, "authored value constraint persisted minLength");
  assert.equal(authoredStored._valueConstraints?.maxLength, 24, "authored value constraint persisted maxLength");
  await page.reload();
  await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
  assert.equal(await vcEditor.locator('textarea[name="vcName"]').inputValue(), names.authoredConstraint,
    "authored draft value constraint reopened with its name");
  assert.equal(await vcEditor.locator('textarea[name="vcName"]').isDisabled(), false,
    "authored draft value constraint reopened editable");
  assert.deepEqual([await minInput.inputValue(), await maxInput.inputValue()], ["3", "24"]);
  pass("designer-create-value-constraint", "Designer creates a new draft value constraint from /value-constraints/create, saves it, and reopens it editable with its rules");

  // ── Designer ───────────────────────────────────────────────────────────────
  async function description(kind) {
    if (kind !== "field") return page.getByPlaceholder("Add description...", { exact: true }).first();
    // Settings open expanded; expand them only if a later default collapses them again.
    const expand = page.getByRole("button", { name: "Expand field settings", exact: true });
    if (await expand.isVisible().catch(() => false)) await expand.click();
    // A field's own description, which the metadata editor shows as its help, is on the Presentation tab.
    await page.getByRole("tab", { name: "Presentation", exact: true }).click();
    return page.getByPlaceholder("Field description", { exact: true }).first();
  }
  /** Edits a description in Designer, saves, checks that nothing else changed, and reopens. Answers the stored artifact. */
  async function editDescription(kind, collection, id, value) {
    const path = "/" + collection + "/" + enc(id);
    const before = await read(path);
    await page.goto(designer + "/" + kind + "s/edit/" + enc(id));
    await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
    await (await description(kind)).fill(value);
    await write(page, "PUT", "/" + collection + "/", () => page.locator("#save").click(), 200, true);
    await page.locator("#state").filter({ hasText: /^Saved$/ }).waitFor();
    const after = await read(path);
    assertOnlyContentChanges(before, after, { "schema:description": value });
    await page.reload();
    await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
    assert.equal(await (await description(kind)).inputValue(), value, `the ${kind}'s description did not reopen`);
    return after;
  }

  const editedField = await editDescription("field", "template-fields", fieldId, "Bound field description edited in Designer");
  ok(isBound(editedField, constraintId), "The edited field still refers to the definition and carries its rules");
  assert.deepEqual(await read(constraintPath), definition, "editing a consumer must not change the definition");
  pass("designer-bound-field", "Designer saves and reopens a description edit of a bound field, keeping its reference, its materialized rules and the rest of the stored field");

  const editedTemplate = await editDescription("template", "templates", templateId, "Bound template description edited in Designer");
  ok(isBound(editedTemplate.properties?.[KEY], constraintId), "The edited template's embedded field still refers to the definition and carries its rules");
  assert.deepEqual(await read(constraintPath), definition, "editing a consumer must not change the definition");
  pass("designer-bound-template", "Designer saves and reopens a description edit of a template embedding a bound field, keeping the embedded reference, its materialized rules and the rest of the stored template");

  // The Workspace draft still shares its source's name. Only the published revision may be picked.
  const fixture = { call, enc, auth: user.auth, expect, ok };
  const bindFieldId = (await create("template-fields", "/template-fields?folder_id=" + enc(folderId),
    artifactBody("field", names.bindField))).body["@id"];
  const bindFieldPath = "/template-fields/" + enc(bindFieldId);
  const uses = constraintId => usesOf({ ...fixture, constraintId });
  const showConstraints = async () => {
    await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
    const expand = page.getByRole("button", { name: "Expand field settings", exact: true });
    if (await expand.isVisible()) await expand.click();
    await page.getByRole("tab", { name: "Constraint", exact: true }).click();
  };
  const saveAndReopen = async (id, version, rules) => {
    await write(page, "PUT", "/template-fields/", () => page.locator("#save").click(), 200, true);
    await page.locator("#state").filter({ hasText: /^Saved$/ }).waitFor();
    await page.reload();
    await showConstraints();
    const stored = await read(bindFieldPath);
    if (id) {
      ok(isBound(stored, id, version, rules), "the saved binding has the chosen revision and all its rules");
      await shownBinding(page, { name: names.draftSource, version });
    } else {
      assert.equal(stored._valueConstraintRef, undefined);
      await shownUnbound(page);
    }
    await awaitShownRules(page, { rules, editable: !id, poll, ok, what: "reopened field" });
    return stored._valueConstraints;
  };
  assert.equal((await read(bindFieldPath))._valueConstraintRef, undefined);
  await awaitPickerCandidate({ ...fixture, poll, name: names.draftSource, constraintId: draftSourceId });
  await page.goto(designer + "/fields/edit/" + enc(bindFieldId));
  await showConstraints();
  await shownUnbound(page);
  await bindInPicker(page, { name: names.draftSource, ok });
  await saveAndReopen(draftSourceId, VERSION, RULES);
  assert.deepEqual(await uses(draftSourceId), [bindFieldId]);
  pass("designer-bind-field", "Designer binds an unbound field through the picker and reopens the exact published revision, locked rules and reverse use");

  await publishSuccessor({ ...fixture, successorId, sourceId: draftSourceId });
  await page.reload();
  await showConstraints();
  await shownBinding(page, { name: names.draftSource, version: VERSION });
  await changeBoundVersion(page, { name: names.draftSource, ok });
  const switched = await saveAndReopen(successorId, SUCCESSOR_VERSION, SUCCESSOR_RULES);
  assert.deepEqual(await uses(draftSourceId), []);
  assert.deepEqual(await uses(successorId), [bindFieldId]);
  pass("designer-change-bound-version", "Changing version replaces the stored rules and moves the field's reverse use to the successor");

  await detachBinding(page);
  const inline = await saveAndReopen(null, null, SUCCESSOR_RULES);
  assert.deepEqual(inline, switched, "detaching keeps the complete inline rules");
  assert.deepEqual(await uses(successorId), []);
  pass("designer-detach-field", "Detaching keeps the successor's rules editable on reload and removes its last reverse use");

  // ── metadata editor ────────────────────────────────────────────────────────
  const before = await read(instancePath);
  await page.goto(base + "/instances/edit/" + enc(instanceId));
  await editorStatus(page, /^Unmodified$/).waitFor();
  const cee = page.locator("cedar-embeddable-editor");
  const answer = cee.getByLabel(names.field, { exact: true });
  await answer.waitFor();
  assert.equal(await answer.inputValue(), "", "the seeded record has no answer yet");
  // Too short, and lowercase where the pattern asks for uppercase.
  await answer.fill("sp-1");
  await waitForState(page, reportsProblem, KEY, "The metadata editor reported no problem for an answer that breaks the definition's rules");
  const valid = "SP-" + Date.now().toString(36).toUpperCase().slice(-8);
  await answer.fill(valid);
  await waitForState(page, reportsNoProblem, KEY, "The metadata editor still reports a problem for an answer that keeps the definition's rules");
  await editorStatus(page, /^Modified$/).waitFor();
  await write(page, "PUT", "/template-instances/", () => page.locator("#button-save-metadata").click(), 200, true);
  await editorStatus(page, /^Saved$/).waitFor();
  const saved = await read(instancePath);
  assert.equal(saved[KEY]?.["@value"], valid, "the saved record holds the entered answer");
  const others = body => {
    const copy = comparable(body);
    delete copy[KEY];
    return copy;
  };
  assert.deepEqual(others(saved), others(before), "saving one answer must not change the rest of the record");
  await page.reload();
  await editorStatus(page, /^Unmodified$/).waitFor();
  await answer.waitFor();
  assert.equal(await answer.inputValue(), valid, "the answer did not reopen");
  assert.equal(await cee.getByLabel("Keep", { exact: true }).inputValue(), "Preserved");
  await waitForState(page, reportsNoProblem, KEY, "The reopened answer is reported as breaking the definition's rules");
  ok(isBound((await read(templatePath)).properties?.[KEY], constraintId), "The template still embeds the bound field");
  pass("editor-bound-answer", "The metadata editor reports an answer that breaks the bound rules, then saves and reopens a conforming answer without changing the rest of the record or the binding");

  // ── OpenView value-constraint detail page ──────────────────────────────────
  const openViewFrontend = env.CEDAR_OPENVIEW_FRONTEND_BASE
    ?? `https://openview.${env.CEDAR_HOST ?? "metadatacenter.orgx"}`;
  await assertLocal("OpenView frontend", openViewFrontend);
  const detailsRes = await call(user.auth, "GET", constraintPath + "/details");
  const detailsEtag = detailsRes.headers?.get("etag");
  assert.ok(detailsEtag, "reading value-constraint details returned an ETag");
  expect("make value constraint open", await call(user.auth, "PATCH", constraintPath, { isOpen: true },
    { headers: { "If-Match": detailsEtag } }), 200);
  try {
    await page.goto(openViewFrontend + "/value-constraints/" + enc(constraintId));
    await page.locator("app-artifact-heading h1").filter({ hasText: names.constraint }).waitFor();
    ok((await page.locator(".vc-datatype-badge").textContent())?.includes("Text"),
      "OpenView displays the value constraint datatype badge");
    ok((await page.locator(".vc-page").textContent())?.includes("^SP-[A-Z0-9]+$"),
      "OpenView displays the value constraint rules");
    const trigger = page.locator(".vc-download-trigger");
    const viewport = page.viewportSize();
    for (const width of [375, 1500]) {
      await page.setViewportSize({ width, height: width === 375 ? 812 : 1000 });
      await trigger.focus();
      await page.keyboard.press("Enter");
      const menu = page.getByRole("menuitem", { name: "Download JSON", exact: true });
      await menu.waitFor();
      await page.keyboard.press("Escape");
      await menu.waitFor({ state: "hidden" });
      await page.waitForFunction(() => document.activeElement?.matches(".vc-download-trigger:focus-visible"));
      const outline = await trigger.evaluate(focusExtent);
      assert.ok(outline.visible, "Download has a visible keyboard focus indicator");
      assert.deepEqual(outline.clipped, [], "The Download focus ring fits at " + width + "px");
    }
    if (viewport) await page.setViewportSize(viewport);
    for (const format of ["YAML", "JSON"]) {
      await trigger.click();
      const item = page.getByRole("menuitem", { name: "Download " + format, exact: true });
      const file = await downloaded(page, () => item.click());
      if (format === "YAML") checkYamlDownload(file, definition, { scalar, ok });
      else checkJsonDownload(file, definition, { ok });
    }
    pass("openview-value-constraint", "OpenView renders the definition, restores unclipped Download focus at 375 and 1500 px and downloads the exact rules as JSON and YAML");
  } finally {
    const closeDetails = await call(user.auth, "GET", constraintPath + "/details");
    const closeEtag = closeDetails.headers?.get("etag");
    if (closeEtag) {
      await call(user.auth, "PATCH", constraintPath, { isOpen: false }, { headers: { "If-Match": closeEtag } });
    }
  }

  // ── composed coded definitions ─────────────────────────────────────────────
  const composition = compositionChecks({ call, mutate, enc, user, other: otherUser ?? (await actors()).user2,
    folderId, names, create, expect, ok, bases: { terminology: TERMINOLOGY, openview: OPENVIEW } });
  const composed = await composition.publishComposition();
  await composition.checkEvaluation(composed);
  pass("composition-evaluation", "A published definition that references another at its exact version, intersects two branches and excludes two terms expands to exactly the referenced terms and the intersection less the exclusions, and validate-term admits and refuses terms accordingly");

  const { fieldId: composedFieldId } = await composition.checkBoundField(composed);
  pass("composition-bound-field", "A controlled-term field bound to the composed definition carries the resolved reference and exclusions in its snapshot, and the terminology search and verification it drives offer only admitted terms");

  await composition.checkDiff(composed);
  pass("composition-diff", "The semantic diff of the composed definition against its base reports the intersection's terms as added and the excluded referenced term as removed, and the reverse diff swaps them");

  await composition.checkReferencedDelete(composed.baseId, "the base definition");
  pass("composition-referenced-delete", "Deleting a published definition another definition references is refused with 409 and leaves it readable");

  const snapshot = await composition.checkPrivateSnapshot({ everybody: await everybodyGroup(user.auth), permissions });
  await composition.checkReferencedDelete(snapshot.privateId, "the private definition");
  pass("composition-private-reference", "A private definition referenced from one shared with everybody and opened in OpenView is evaluated for the second user and anonymously through OpenView, while neither can read, expand or verify against it directly, and it cannot be deleted while referenced");

  await checkComposedInDesigner(page, { designer, enc, fixture: composed, names, ok });
  pass("designer-composed-value-constraint", "Designer's standalone value-constraint editor shows the composed definition's reference, intersection and exclusions read-only and previews exactly its expansion, without a page or console error");

  await composition.removeInReverse({ ...snapshot, fieldId: composedFieldId, composedId: composed.composedId, baseId: composed.baseId });
  pass("composition-reverse-delete", "The composition's fixtures delete in reverse dependency order, the base staying protected until the definition referencing it is gone");
}

// Runs in the page after Escape. Compare the outside of the outline with each ancestor's
// clipping box, including the viewport. A focused button alone can still lose half its ring.
function focusExtent(button) {
  const style = getComputedStyle(button);
  const size = parseFloat(style.outlineWidth);
  const extent = size + parseFloat(style.outlineOffset);
  const rect = button.getBoundingClientRect();
  const clipped = [];
  const check = (where, x, y, width, height, clipX, clipY) => {
    const gap = Math.max(clipX ? x - rect.left : -Infinity, clipX ? rect.right - x - width : -Infinity,
      clipY ? y - rect.top : -Infinity, clipY ? rect.bottom - y - height : -Infinity);
    if (gap + extent > 0.5) clipped.push({ where, pixels: gap + extent });
  };
  check("viewport", 0, 0, innerWidth, innerHeight, true, true);
  for (let node = button.parentElement; node; node = node.parentElement) {
    const bounds = node.getBoundingClientRect();
    const css = getComputedStyle(node);
    check(node.className || node.tagName, bounds.left + node.clientLeft, bounds.top + node.clientTop,
      node.clientWidth, node.clientHeight, css.overflowX !== "visible", css.overflowY !== "visible");
  }
  return { visible: style.outlineStyle !== "none" && size > 0 && extent > 0, clipped };
}

import assert from "node:assert/strict";
import { env } from "node:process";
import { artifactBody, call, enc, RESOURCE } from "./rest/lib.mjs";
import { journeyFolder, waitForState } from "./journey-fixtures.mjs";
import { comparable, editorStatus, templateWith } from "./metadata-journey-fixtures.mjs";
import { assertOnlyContentChanges, listing } from "./workspace-journey-fixtures.mjs";
import { assertLocal, checkWorkspaceDefinition, isBound, OPT_IN_VARIABLE, optedIn, seedBoundField }
  from "./value-constraint-fixtures.mjs";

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
// through the resource server. Workspace then shows the definition as the standalone smoke checks it.
// Designer edits the description of the bound field and of the template, and each save keeps the
// reference and the materialized rules. The metadata editor reports an answer that breaks the rules,
// and saves and reopens one that keeps them.
//
// It is registered only when CEDAR_VALUE_CONSTRAINT_JOURNEY=1, since it needs a stack that accepts
// definition and binding writes. Cleanup removes the record, the template and the field before the
// definition they bind, which the server refuses to delete while it is bound.
//
// The journey acts as the runner's first test user only and never signs in as another account.
export async function valueConstraintJourney({ page, base, designer, user, folderId, name, created, write, pass }) {
  assert.ok(optedIn(), `the value-constraint journey runs only when ${OPT_IN_VARIABLE}=1`);
  for (const [label, address] of [["Workspace", base], ["Designer", designer], ["resource server", RESOURCE]])
    await assertLocal(label, address);
  folderId = await journeyFolder({ user, folderId, name, created }, "value constraints");
  const names = {
    constraint: name + " synthetic identifier", field: name + " bound field",
    template: name + " bound template", instance: name + " bound answers",
    authoredConstraint: name + " authored in Designer",
    bindField: name + " bind-detach field",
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

  // ── Designer value-constraint viewer ───────────────────────────────────────
  await page.goto(designer + "/value-constraints/edit/" + enc(constraintId));
  await page.locator("cedar-embeddable-value-constraint-designer").waitFor();
  await page.locator("#create-version").waitFor();
  pass("designer-value-constraint", "Designer opens a published value constraint read-only in its standalone editor and offers Create New Version");

  // ── Designer create value constraint ───────────────────────────────────────
  await page.goto(designer + "/value-constraints/create?folderId=" + enc(folderId));
  const vcEditor = page.locator("cedar-embeddable-value-constraint-designer");
  await vcEditor.waitFor();
  await vcEditor.locator('input[name="vcName"]').fill(names.authoredConstraint);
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
  assert.equal(await vcEditor.locator('input[name="vcName"]').inputValue(), names.authoredConstraint,
    "authored draft value constraint reopened with its name");
  assert.equal(await vcEditor.locator('input[name="vcName"]').isDisabled(), false,
    "authored draft value constraint reopened editable");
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

  // ── Designer bind and detach field ─────────────────────────────────────────
  const bindFieldId = (await create("template-fields", "/template-fields?folder_id=" + enc(folderId),
    artifactBody("field", names.bindField))).body["@id"];
  const bindFieldPath = "/template-fields/" + enc(bindFieldId);
  await page.goto(designer + "/fields/edit/" + enc(bindFieldId));
  await page.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
  const expandBind = page.getByRole("button", { name: "Expand field settings", exact: true });
  if (await expandBind.isVisible().catch(() => false)) await expandBind.click();
  await page.getByRole("tab", { name: "Constraints", exact: true }).click();
  await page.getByRole("button", { name: "Use published value constraint…", exact: true }).click();
  const picker = page.locator("dialog.vc-bind-picker-dialog");
  await picker.waitFor();
  await picker.locator('input[type="search"]').fill(names.constraint);
  const candidate = picker.locator(".vc-candidate-row").filter({ hasText: names.constraint }).first();
  await candidate.waitFor();
  await candidate.getByRole("button", { name: "Bind", exact: true }).click();
  await page.locator(".vc-binding-strip").filter({ hasText: names.constraint }).waitFor();
  await write(page, "PUT", "/template-fields/", () => page.locator("#save").click(), 200, true);
  await page.locator("#state").filter({ hasText: /^Saved$/ }).waitFor();
  ok(isBound(await read(bindFieldPath), constraintId), "binding through the Designer picker persisted the reference and rules");
  await page.getByRole("button", { name: "Detach", exact: true }).click();
  await page.getByRole("button", { name: "Detach binding", exact: true }).click();
  await page.getByRole("button", { name: "Use published value constraint…", exact: true }).waitFor();
  await write(page, "PUT", "/template-fields/", () => page.locator("#save").click(), 200, true);
  await page.locator("#state").filter({ hasText: /^Saved$/ }).waitFor();
  const detachedField = await read(bindFieldPath);
  assert.equal(detachedField._valueConstraintRef, undefined, "detaching removed _valueConstraintRef");
  assert.equal(detachedField._valueConstraints?.maxLength, 16, "detaching kept materialized inline rules");
  pass("designer-bind-and-detach-field", "Designer binds an unbound field to a published value constraint through the picker dialog, saves it, then detaches it and keeps the inline rules");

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
    ok((await page.locator(".vc-datatype-badge").textContent())?.includes("xsd:string"),
      "OpenView displays the value constraint datatype badge");
    ok((await page.locator(".vc-page").textContent())?.includes("^SP-[A-Z0-9]+$"),
      "OpenView displays the value constraint rules");
    ok(await page.getByRole("link", { name: "Download JSON", exact: true }).isVisible(),
      "OpenView offers Download JSON");
    ok(await page.getByRole("button", { name: "Download YAML", exact: true }).isVisible(),
      "OpenView offers Download YAML");
    ok(await page.getByRole("link", { name: "Open in CEDAR", exact: true }).isVisible(),
      "OpenView offers Open in CEDAR");
    pass("openview-value-constraint", "OpenView renders an open value constraint with its heading, datatype badge, rules, JSON/YAML download controls, and Open in CEDAR link");
  } finally {
    const closeDetails = await call(user.auth, "GET", constraintPath + "/details");
    const closeEtag = closeDetails.headers?.get("etag");
    if (closeEtag) {
      await call(user.auth, "PATCH", constraintPath, { isOpen: false }, { headers: { "If-Match": closeEtag } });
    }
  }
}

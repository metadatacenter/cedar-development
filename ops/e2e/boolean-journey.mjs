import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { artifactBody, call, enc, poll, RESOURCE } from "./rest/lib.mjs";
import { journeyFolder } from "./journey-fixtures.mjs";
import { editorStatus, templateWith } from "./metadata-journey-fixtures.mjs";
import { editor, editorSave, listed, listing, row } from "./workspace-journey-fixtures.mjs";
import { assertLocal, optedIn, OPT_IN_VARIABLE } from "./value-constraint-fixtures.mjs";
import { pin, resources } from "./duration-fixtures.mjs";
import { checkAnswers, checkField, checkNested, frozen, nestedRecord, readback, required, synthetic } from "./boolean-fixtures.mjs";

export async function booleanJourney(args) {
  const { page, base, designer, user, name, created, write, pass } = args;
  assert.ok(optedIn(), `Boolean requires ${OPT_IN_VARIABLE}=1`);
  for (const [label, address] of [["Workspace", base], ["Designer", designer], ["resource server", RESOURCE]])
    await assertLocal(label, address);
  const folderId = await journeyFolder(args, "boolean");
  const api = resources({ auth: user.auth, folderId, register: (collection, id) => created.push({ collection, id }) });
  const source = await api.create("value-constraints", synthetic("definitions/binary", name + " definition"));
  await source.publish();

  await listing(page, base, folderId);
  await page.getByRole("button", { name: "New", exact: true }).click();
  await page.getByRole("link", { name: "Field", exact: true }).click();
  await page.waitForURL(url => url.origin === new URL(designer).origin);
  await page.getByRole("button", { name: "Boolean", exact: true }).click();
  const fieldName = page.getByRole("textbox", { name: "Enter field name", exact: true });
  const title = name + " frozen";
  await fieldName.fill(title);
  const settings = page.locator("app-field-settings");
  async function defaults() {
    const toggle = settings.locator(".settings-toggle");
    if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
    await settings.getByRole("tab", { name: "Constraint", exact: true }).click();
    const select = settings.getByRole("combobox", { name: "Default value", exact: true });
    await select.waitFor();
    assert.deepEqual(await select.locator("option").allTextContents(), ["No default", "True", "False"]);
    assert.equal(await select.locator("option:checked").textContent(), "No default");
    assert.ok(await select.isEnabled());
    return select;
  }
  await defaults();
  const authored = await editorSave(page, write, "PUT", "template-fields", 201);
  const field = api.resource("template-fields", authored["@id"]);
  const bound = await field.change(body => {
    checkField(body);
    return { ...body, "schema:schemaVersion": "1.7.0", _valueConstraintRef: pin(source.id) };
  });
  checkField(bound, source.id);
  await editor(page, base, folderId, title);
  assert.equal(await fieldName.inputValue(), title);
  const select = await defaults();
  for (const [option, value] of [["False", false], ["True", true], ["No default", undefined]]) {
    await select.selectOption({ label: option });
    await editorSave(page, write, "PUT", "template-fields");
    checkField(await field.json(), source.id, value);
  }
  const include = await api.create("template-fields", synthetic("bound/include-drafts", required, source.id));
  const local = await include.json();
  local._valueConstraints.requiredValue = true;
  const question = await field.json();
  const schema = templateWith(name + " study", { Frozen: question, Include: local, Note: artifactBody("field", "Note") });
  const label = question["skos:prefLabel"] || title;
  Object.assign(schema._ui.propertyLabels, { Frozen: label, Include: required });
  schema["schema:schemaVersion"] = "1.7.0";
  const template = await api.create("templates", schema);
  const published = await template.publish();
  checkField(published.properties.Frozen, source.id);
  checkField(published.properties.Include, source.id, false, true);
  pass("author-boolean", "Designer creates the question and reopens its API binding before API template publication");

  const cee = page.locator("cedar-embeddable-editor");
  const group = label => cee.getByRole("radiogroup", { name: label, exact: true });
  const radio = (key, yes) => group(key).getByRole("radio", { name: yes ? "True" : "False", exact: true });
  const clear = key => group(key).getByRole("button", { name: "Clear", exact: true });
  const note = cee.getByLabel("Note", { exact: true });
  const warning = page.locator("details.validation-summary--warning");
  async function state(key, expected) {
    await group(key).waitFor();
    for (const answer of [true, false]) assert.equal(await radio(key, answer).isChecked(), expected === answer);
    assert.equal(await clear(key).count(), expected === null ? 0 : 1);
  }
  async function reopen(instance, title) {
    await listed(page, base, folderId, title);
    await row(page, title).getByRole("link", { name: title, exact: true }).click();
    await page.waitForURL(url => {
      const path = decodeURIComponent(url.pathname);
      return [instance.id, instance.id.split("/").at(-1)].some(id => path.endsWith("/instances/edit/" + id));
    });
    await editorStatus(page, /^Unmodified$/).waitFor();
  }
  async function save(answers, create = false) {
    await editorStatus(page, /^Modified$/).waitFor();
    const [result, request] = await Promise.all([
      write(page, "PUT", "/template-instances/",
        () => page.locator("#button-save-metadata").click(), create ? 201 : 200, !create),
      page.waitForRequest(r => r.method() === "PUT" && new URL(r.url()).pathname.startsWith("/template-instances/")),
    ]);
    if (answers) checkAnswers(request.postDataJSON(), answers, "json");
    await editorStatus(page, /^Saved$/).waitFor();
    return api.resource("template-instances", result["@id"]);
  }

  const cohort = [];
  for (const value of [true, false, null]) {
    const title = name + " specimen " + (cohort.length + 1);
    await page.goto(base + "/instances/create/" + enc(template.id) + "?folderId=" + enc(folderId));
    await editorStatus(page, /^Unmodified$/).waitFor();
    await state(label, null);
    await state(required, false);
    await page.locator("#instance-name").fill(title);
    if (value !== null) await radio(label, value).check();
    await state(label, value);
    const directory = process.env.CEDAR_UI_SCREENSHOTS;
    if (directory) {
      await mkdir(directory, { recursive: true });
      await group(label).scrollIntoViewIfNeeded();
      await page.screenshot({ path: `${directory}/boolean-${value}.png`, animations: "disabled" });
    }
    const answers = { Frozen: value, Include: false };
    const instance = await save(answers, true);
    await readback(user.auth, instance, answers);
    await reopen(instance, title);
    await state(label, value);
    await state(required, false);
    await note.fill("false");
    await save(answers);
    const stored = await readback(user.auth, instance, answers, "false");
    cohort.push({ instance, title, value: stored.Frozen["@value"] });
  }
  // Check revision membership independently of the indexed answers at /Frozen.
  assert.deepEqual(cohort.map(row => row.value), [true, false, null]);
  const query = "/search?is_based_on=" + enc(template.id) + "&limit=20";
  const indexed = await poll(async () => {
    const search = await call(user.auth, "GET", query);
    assert.equal(search.status, 200);
    return { done: search.body.totalCount === cohort.length, ids: search.body.resources.map(row => row["@id"]) };
  });
  assert.ok(indexed.done, "the three saved specimens reached the search index");
  assert.deepEqual(indexed.ids.sort(), cohort.map(row => row.instance.id).sort());
  // A record can appear in the template listing before the worker projects its typed answers.
  // Require all four selectors to agree in the same pass, including the exact record identities.
  const expected = {
    true: [cohort[0].instance.id], false: [cohort[1].instance.id], unanswered: [cohort[2].instance.id],
    answered: cohort.slice(0, 2).map(row => row.instance.id).sort(),
  };
  const projection = await poll(async attempt => {
    for (const [answer, ids] of Object.entries(expected)) {
      const search = await call(user.auth, "GET", query + "&boolean_path=" + enc("/Frozen") + "&boolean_answer=" + answer);
      assert.equal(search.status, 200);
      const count = search.body.totalCount;
      if (count < ids.length) {
        if (attempt === 1) console.log(`Waiting for /Frozen ${answer} indexing (${count} of ${ids.length})`);
        return { done: false, answer, count };
      }
      assert.equal(count, ids.length, answer);
      assert.deepEqual(search.body.resources.map(row => row["@id"]).sort(), ids, answer);
    }
    return { done: true };
  });
  assert.ok(projection.done, `/Frozen ${projection.answer} returned ${projection.count} after ${projection.attempts} attempts`);
  pass("three-specimens", "Yes, No and unanswered survive a text edit, both YAML downloads and exact Boolean search");

  const specimen = cohort[1];
  await reopen(specimen.instance, specimen.title);
  await clear(required).click();
  await warning.waitFor();
  await save({ Frozen: false, Include: null });
  await readback(user.auth, specimen.instance, { Frozen: false, Include: null }, "false");
  await reopen(specimen.instance, specimen.title);
  await warning.waitFor();
  await state(required, null);
  await radio(required, false).focus();
  await page.keyboard.press("Space");
  await state(required, false);
  await warning.waitFor({ state: "detached" });
  await save({ Frozen: false, Include: false });
  await readback(user.auth, specimen.instance, { Frozen: false, Include: false }, "false");
  pass("required-no", "A cleared required No stays blank on reopen and keyboard selection of No resolves the warning");

  const nested = await nestedRecord(api, name, source.id);
  const occurrence = async (depth, number) => {
    const pager = cee.locator("app-cedar-multi-pager").nth(depth);
    const option = { name: String(number), exact: true };
    await pager.getByRole("option", option).click();
    await pager.getByRole("option", { ...option, selected: true }).waitFor();
  };
  await reopen(nested, name + " repeats");
  await occurrence(1, 2);
  await state(frozen, true);
  await clear(frozen).click();
  await clear(required).click();
  await save();
  checkNested(await nested.json(), [false, null, false], null);
  await reopen(nested, name + " repeats");
  await occurrence(1, 2);
  await state(frozen, null);
  await state(required, null);
  await occurrence(0, 2);
  await state(required, true);
  await occurrence(0, 1);
  await radio(required, false).check();
  await save();
  checkNested(await nested.json(), [false, null, false], false);
  pass("nested-no", "Clearing the middle answer and correcting a required blank preserve the other specimen and both neighbors");
}

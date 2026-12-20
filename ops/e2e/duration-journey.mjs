import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { artifactBody, enc, RESOURCE } from "./rest/lib.mjs";
import { focused, journeyFolder, waitForState } from "./journey-fixtures.mjs";
import { saved } from "./ordinary-editing-journey.mjs";
import { editorStatus } from "./metadata-journey-fixtures.mjs";
import { editor, editorSave, listing } from "./workspace-journey-fixtures.mjs";
import { assertLocal, optedIn, OPT_IN_VARIABLE } from "./value-constraint-fixtures.mjs";
import { checkAnswer, literal, pin, resources, wire } from "./duration-fixtures.mjs";

const units = ["Years", "Months", "Days", "Hours", "Minutes", "Seconds"];
const datatype = "datatype: xsd:duration";

export async function durationJourney(args) {
  const { page, base, designer, user, name, created, write, pass } = args;
  assert.ok(optedIn(), `Duration requires ${OPT_IN_VARIABLE}=1`);
  for (const [label, address] of [["Workspace", base], ["Designer", designer], ["resource server", RESOURCE]])
    await assertLocal(label, address);
  async function capture(state, control) {
    const directory = process.env.CEDAR_UI_SCREENSHOTS;
    if (!directory) return;
    await mkdir(directory, { recursive: true });
    await control.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${directory}/duration-${state}.png`, animations: "disabled" });
  }
  async function checkEndpoints(bound) {
    const settings = page.locator("app-field-settings");
    const toggle = settings.locator(".settings-toggle");
    if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
    await settings.getByRole("tab", { name: "Constraint", exact: true }).click();
    for (const name of ["Coarsest granularity", "Finest granularity"]) {
      const select = settings.getByLabel(name, { exact: true });
      assert.equal(await select.inputValue(), "", name + " defaults to unrestricted");
      assert.equal(await select.isDisabled(), bound, name + " follows rule ownership");
    }
    // Published bounds belong to the definition. A local default stays editable.
    for (const name of ["Minimum duration", "Maximum duration", "Default value"]) {
      const group = settings.getByRole("group", { name, exact: true });
      const locked = bound && name !== "Default value";
      assert.equal(await group.getByRole("checkbox", { name: "Negative" }).isDisabled(), locked, name + " sign");
      for (const unit of units) {
        const amount = group.getByRole("textbox", { name: unit, exact: true });
        assert.equal(await amount.isDisabled(), locked, name + " " + unit);
      }
    }
    await capture(bound ? "designer-bound" : "designer-inline", settings.getByLabel("Finest granularity"));
  }
  const folderId = await journeyFolder(args, "duration");
  const api = resources({ auth: user.auth, folderId, register: (collection, id) => created.push({ collection, id }) });
  const source = await api.create("value-constraints", wire("value-constraint", name + " unrestricted", datatype));
  await source.publish();

  await listing(page, base, folderId);
  await page.getByRole("button", { name: "New", exact: true }).click();
  await page.getByRole("link", { name: "Field", exact: true }).click();
  await page.waitForURL(url => url.origin === new URL(designer).origin);
  await page.getByRole("button", { name: "Duration", exact: true }).click();
  const fieldName = page.getByRole("textbox", { name: "Enter field name", exact: true });
  const title = name + " offset";
  await fieldName.fill(title);
  await checkEndpoints(false);
  const authored = await editorSave(page, write, "PUT", "template-fields", 201);
  const field = api.resource("template-fields", authored["@id"]);
  // Pin the actual Designer output through the same conditional write as other API clients.
  const offset = await field.change(body => {
    assert.equal(body["schema:schemaVersion"], "1.6.0");
    assert.equal(body._ui.inputType, "duration");
    assert.equal(body._valueConstraints.durationType, "xsd:duration");
    return { ...body, "schema:schemaVersion": "1.7.0", _valueConstraintRef: pin(source.id) };
  });
  assert.deepEqual(offset._valueConstraintRef, pin(source.id));
  await editor(page, base, folderId, title);
  assert.equal(await fieldName.inputValue(), title);
  await checkEndpoints(true);

  const fields = { Offset: offset };
  const finest = "finestGranularity: minute";
  for (const [key, rules] of [["Procedure", "minValue: PT0S"], ["Through", finest],
    ["Window", finest + "\ncoarsestGranularity: day"],
    ["Compound", finest + "\ncoarsestGranularity: hour"], ["Count", finest + "\ncoarsestGranularity: minute"]]) {
    const child = await api.create("template-fields", wire("duration-field", name + " " + key, datatype + "\n" + rules));
    fields[key] = await child.json();
  }
  const answers = Object.fromEntries(Object.keys(fields).map(key => [key, literal(null)]));
  fields.Keep = artifactBody("field", "Keep");
  answers.Keep = { "@value": "Initial" };
  const instance = await api.record(name, fields, answers);
  pass("author-duration", "Designer creates a Duration field, reopens its API binding and the published template keeps its rules");

  const cee = page.locator("cedar-embeddable-editor");
  const label = key => fields[key]["skos:prefLabel"] || fields[key]["schema:name"];
  const group = key => cee.getByRole("group", { name: label(key), exact: true });
  const box = (unit, key = "Offset") => group(key).getByRole("textbox", { name: label(key) + " " + unit, exact: true });
  const keep = cee.getByLabel("Keep", { exact: true });
  async function reopen() {
    await page.goto(base + "/instances/edit/" + enc(instance.id));
    await editorStatus(page, /^Unmodified$/).waitFor();
    await box("Days").waitFor();
  }
  async function quality(keys) {
    await waitForState(page, expected => {
      const report = document.querySelector("cedar-embeddable-editor")?.dataQualityReport;
      if (!report?.canSave || !report.structurallyValid || report.isValid !== !expected.length) return false;
      const problems = report.problems ?? [];
      return expected.every(key => problems.some(p => p.path.join("/") === key)) &&
        problems.every(p => expected.includes(p.path.join("/")) && p.category === "constraint" && !p.blocksSave);
    }, keys, "Unexpected duration findings, expected " + JSON.stringify(keys));
  }
  async function verify() {
    const body = await instance.json();
    const yaml = await instance.yaml();
    for (const [key, answer] of Object.entries(answers)) {
      assert.deepEqual(body[key], answer, key);
      if (key !== "Keep" && answer["@value"] !== null) checkAnswer(yaml, key, answer["@value"]);
    }
  }
  async function save() {
    await editorStatus(page, /^Modified$/).waitFor();
    await saved(args);
    await verify();
    await reopen();
    assert.equal(await keep.inputValue(), answers.Keep["@value"]);
  }
  await reopen();
  for (const [key, allowed] of [["Offset", units], ["Through", units.slice(0, 5)],
    ["Window", ["Days", "Hours", "Minutes"]], ["Compound", ["Hours", "Minutes"]], ["Count", ["Minutes"]]]) {
    await box(allowed[0], key).waitFor();
    assert.equal(await group(key).getByRole("textbox").count(), allowed.length);
    for (const unit of units) {
      const control = box(unit, key);
      if (allowed.includes(unit)) {
        await control.waitFor();
        assert.equal(await control.inputValue(), "");
      } else assert.equal(await control.count(), 0, key + " should omit " + unit);
    }
  }
  await box("Hours", "Compound").focus();
  await page.keyboard.press("Tab");
  await focused(box("Minutes", "Compound"), "Tab should move from hours to minutes");
  pass("component-range", "Component ranges limit the labelled inputs and keyboard order follows the units");

  for (const [unit, amount] of [["Days", "1"], ["Hours", "2"], ["Minutes", "30"]])
    await box(unit, "Window").fill(amount);
  answers.Window = literal("P1DT2H30M");
  await save();
  for (const [unit, amount] of [["Days", "1"], ["Hours", "2"], ["Minutes", "30"]])
    assert.equal(await box(unit, "Window").inputValue(), amount);
  pass("three-components", "The day through minute range saves three components as one answer and reopens each box");

  async function enter(values, value) {
    for (const unit of units) if (await box(unit).inputValue()) await box(unit).fill("");
    for (const [unit, count] of Object.entries(values)) {
      await box(unit).fill(count);
      await box(unit).blur();
    }
    answers.Offset = literal(value);
    await save();
    for (const unit of units) assert.equal(await box(unit).inputValue(), values[unit] ?? "", unit);
    await quality([]);
  }
  await enter({ Days: "1", Hours: "2" }, "P1DT2H");
  await capture("compound", group("Offset"));
  await enter({ Months: "2" }, "P2M");
  await enter({ Seconds: "0" }, "PT0S");
  await enter({}, null);
  await capture("cleared", group("Offset"));
  // The six-unit profile enters weeks as whole days.
  await enter({ Days: "42" }, "P42D");
  await capture("days", group("Offset"));
  pass("exact-amount", "Compound, calendar, zero, blank and six-week amounts reopen exactly, with six weeks shown as 42 days");

  await box("Days").fill("");
  const whole = cee.locator('[aria-live="polite"]').getByText(/enter whole numbers only/i).first();
  for (const unit of units.slice(0, -1)) {
    await box(unit).fill("1.5");
    await box(unit).blur();
    await whole.waitFor();
    assert.equal(await box(unit).getAttribute("aria-invalid"), "true");
    for (const other of units) assert.equal(await box(other).inputValue(), other === unit ? "1.5" : "");
    await box(unit).fill("");
    await whole.waitFor({ state: "hidden" });
  }
  await enter({ Hours: "1", Minutes: "30" }, "PT1H30M");
  await enter({ Seconds: "0.25" }, "PT0.25S");
  pass("fractional-entry", "Fractional hours require correction and fractional seconds survive save and reopen");

  async function submit(values) {
    for (const [key, value] of Object.entries(values)) answers[key] = literal(value);
    await instance.change(body => ({ ...body, ...answers }));
    await verify();
    await reopen();
  }
  async function unrelated(value) {
    answers.Keep = { "@value": value };
    await keep.fill(value);
    await save();
  }
  // Both display forms differ from the saved literals. Saving another answer must preserve both.
  await submit({ Count: "PT1H30M", Offset: "PT.25S" });
  assert.equal(await box("Minutes", "Count").inputValue(), "90");
  assert.equal(await box("Seconds").inputValue(), "0.25");
  await quality([]);
  await unrelated("Preserve spelling");
  assert.equal(await box("Minutes", "Count").inputValue(), "90");
  assert.equal(await box("Seconds").inputValue(), "0.25");
  await submit({ Count: "PT30S" });
  await quality(["Count"]);
  await cee.getByText("PT30S", { exact: true }).waitFor();
  const warning = cee.locator('[aria-live="polite"]').getByText(/cannot be expressed exactly/i).first();
  await warning.waitFor();
  await capture("minutes-warning", warning);
  assert.equal(await box("Minutes", "Count").inputValue(), "");
  await unrelated("Preserve warning");
  await warning.waitFor();
  await quality(["Count"]);
  await box("Minutes", "Count").fill("1");
  answers.Count = literal("PT1M");
  await save();
  await quality([]);
  await warning.waitFor({ state: "hidden" });
  pass("minutes-only", "Minutes preserve untouched equivalents and unrepresentable answers until the user corrects them");

  await submit({ Offset: "-P2D", Procedure: "-P2D" });
  await quality(["Procedure"]);
  for (const key of ["Offset", "Procedure"]) {
    assert.equal(await box("Days", key).inputValue(), "2");
    assert.equal(await group(key).getByRole("checkbox", { name: /negative/i }).isChecked(), true);
  }
  await unrelated("Preserve signs");
  await quality(["Procedure"]);
  await instance.change(body => ({ ...body, Offset: literal("PT1.5H") }), [400, 422]);
  await verify();
  pass("signed-amount", "Only the nonnegative field warns and a malformed replacement leaves both signed amounts intact");

  const repeated = await api.record(name + " repeated",
    { Offset: { type: "array", minItems: 2, maxItems: 2, items: offset } },
    { Offset: [literal("P1DT2H"), literal(null)] });
  async function occurrence(number) {
    const option = { name: String(number), exact: true };
    await cee.getByRole("option", option).click();
    await cee.getByRole("option", { ...option, selected: true }).waitFor();
  }
  await page.goto(base + "/instances/edit/" + enc(repeated.id));
  await editorStatus(page, /^Unmodified$/).waitFor();
  await occurrence(2);
  await box("Months").fill("2");
  await saved(args);
  assert.deepEqual((await repeated.json()).Offset, [literal("P1DT2H"), literal("P2M")]);
  await occurrence(1);
  await box("Days").fill("");
  await box("Hours").fill("");
  await saved(args);
  assert.deepEqual((await repeated.json()).Offset, [literal(null), literal("P2M")]);
  await page.reload();
  await editorStatus(page, /^Unmodified$/).waitFor();
  await occurrence(1);
  for (const unit of units) assert.equal(await box(unit).inputValue(), "");
  await occurrence(2);
  assert.equal(await box("Months").inputValue(), "2");
  pass("repeated-duration", "Clearing a compound answer leaves the other occurrence intact after save and reopen");
}

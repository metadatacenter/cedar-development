// Explicit sibling-dependent checks, separate from the standalone REST harness.
import test from "node:test";
import assert from "node:assert/strict";
import { checkAnswers, checkField, checkNested, fixture, frozen, nestedRecord, synthetic, yaml } from "./boolean-fixtures.mjs";
import { pin } from "./duration-fixtures.mjs";

test("the independent Boolean fields keep their own defaults under a fresh pin", () => {
  for (const [stem, initial] of [["frozen", undefined], ["include-drafts", false], ["consent", true]]) {
    for (const style of ["inline", "bound"]) {
      const path = style + "/" + stem;
      const json = fixture(path + ".json");
      if (style === "bound") {
        const source = fixture("definitions/binary.json");
        assert.deepEqual(json._valueConstraintRef, { id: source["@id"], version: "1.2.2" });
        json._valueConstraintRef = pin("https://example.org/value-constraints/1");
      }
      checkField(json, style === "bound" ? "https://example.org/value-constraints/1" : undefined, initial);
      const doc = yaml().parse(synthetic(path, "Synthetic", "https://example.org/value-constraints/1"));
      assert.equal(doc.default, initial);
      assert.deepEqual(doc.constraint, style === "bound" ? pin("https://example.org/value-constraints/1") : undefined);
    }
  }
});

test("full and compact fixture YAML reject quoted false, missing values and reordered repeats", () => {
  checkNested(fixture("instances/bound.json"), [false, null, false], false);
  for (const suffix of [".yaml", ".compact.yaml"]) {
    const children = fixture("instances/bound" + suffix).children.Specimen[0].children;
    const verify = () => checkAnswers(children, { [frozen]: [false, null, false] }, "yaml");
    verify();
    const first = children[frozen][0];
    first.value = yaml().parse('"false"');
    assert.throws(verify);
    delete first.value;
    assert.throws(verify);
    first.value = false;
    children[frozen].push(children[frozen].shift());
    assert.throws(verify);
  }
});

test("nested setup replaces fixture identities and publishes before creating the answered instance", async () => {
  const calls = [];
  const api = { async create(kind, text) {
    calls.push([kind, yaml().parse(text)]);
    return { id: "new-template", publish: async () => calls.push(["publish"]) };
  } };
  await nestedRecord(api, "test", "new-definition");
  assert.deepEqual(calls.map(([kind]) => kind), ["templates", "publish", "template-instances"]);
  const fields = calls[0][1].children[0].children;
  for (const field of fields) assert.deepEqual(field.constraint, pin("new-definition"));
  assert.equal(fields[1].configuration.required, true);
  assert.equal(fields[1].default, false);
  const record = calls[2][1];
  assert.equal(record.isBasedOn, "new-template");
  assert.ok(!JSON.stringify(record).includes("50000000-"));
  checkAnswers(record.children.Specimen[0].children, { [frozen]: [false, true, false] }, "yaml");
});

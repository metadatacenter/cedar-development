import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { checkAnswers, checkField, literal } from "../boolean-fixtures.mjs";
import { SEPARATOR } from "./inventory.mjs";

test("the guarded runner inventories each Boolean check once before Duration", () => {
  const read = name => readFileSync(new URL(name, import.meta.url), "utf8");
  assert.match(read("value-constraint-journey.mjs"), /if \(name === 'artifacts'\) await booleanCases\(context\)/);
  const source = read("boolean.mjs");
  const section = source.match(/suite\("([^"]+)"\)/)[1];
  const checks = [...source.matchAll(/check\(true, "([^"]+)"\)/g)]
    .map(([, name]) => ["artifacts", section, name].join(SEPARATOR));
  const inventory = JSON.parse(read("value-constraint-checks.json")).checks;
  assert.equal(new Set(checks).size, 5);
  assert.deepEqual(inventory.filter(entry => entry.includes(section)), checks);
  assert.match(inventory[inventory.indexOf(checks.at(-1)) + 1], /duration and temporal profiles/);
});

test("false must be present and native, and cannot migrate to another occurrence", () => {
  const verify = value => checkAnswers({ Answer: [literal(true), value, literal(null)] },
    { Answer: [true, false, null] }, "json");
  verify(literal(false));
  for (const value of ["false", 0, "", null, true, undefined]) assert.throws(() => verify(literal(value)));
  assert.throws(() => verify({ "@type": "xsd:boolean" }));
  assert.throws(() => verify({ "@type": "xsd:string", "@value": false }));
  assert.throws(() => checkAnswers({}, { Answer: null }, "json"));
});

test("a false default differs from absence, even for a required question", () => {
  const field = { "schema:schemaVersion": "1.6.0", _ui: { inputType: "boolean" },
    required: ["@value", "@type"], properties: { "@value": { type: ["boolean", "null"] } },
    _valueConstraints: { booleanType: "xsd:boolean", requiredValue: true, defaultValue: false } };
  const verify = () => checkField(field, undefined, false, true);
  verify();
  field._valueConstraints.defaultValue = "false";
  assert.throws(verify);
  delete field._valueConstraints.defaultValue;
  assert.throws(verify);
  checkField(field, undefined, undefined, true);
});

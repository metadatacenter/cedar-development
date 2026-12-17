import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { call } from "./rest/lib.mjs";
import { pin } from "./duration-fixtures.mjs";
import { YAML } from "./value-constraint-fixtures.mjs";

// Resolve only on opt-in. The independent contract checker uses this same YAML 1.2 parser.
const requireModelDependency = createRequire(new URL("../../../cedar-model-typescript-library/package.json", import.meta.url));
export const yaml = () => requireModelDependency("yaml");
export function fixture(file) {
  const text = readFileSync(new URL("../../../cedar-test-artifacts/contracts/boolean/" + file, import.meta.url), "utf8");
  return file.endsWith(".json") ? JSON.parse(text) : yaml().parse(text);
}
export const literal = value => ({ "@type": "xsd:boolean", "@value": value });
export const frozen = "Frozen before extraction";
export const required = "Include draft records";

export function synthetic(stem, name, id) {
  const doc = fixture(stem + ".minimal.yaml");
  doc.name = name;
  function bind(node) {
    if (node.constraint) {
      assert.ok(id);
      node.constraint = pin(id);
    }
    node.children?.forEach(bind);
  }
  bind(doc);
  return yaml().stringify(doc);
}

export function checkField(body, id, initial, mandatory = false) {
  assert.equal(body["schema:schemaVersion"], id ? "1.7.0" : "1.6.0");
  assert.equal(body._ui.inputType, "boolean");
  assert.deepEqual(body._valueConstraintRef, id ? pin(id) : undefined);
  const rules = body._valueConstraints;
  assert.equal(rules.booleanType, "xsd:boolean");
  assert.equal(rules.requiredValue, mandatory);
  assert.equal(Object.hasOwn(rules, "defaultValue"), initial !== undefined);
  assert.equal(rules.defaultValue, initial);
  assert.deepEqual(body.properties["@value"].type, ["boolean", "null"]);
  assert.ok(["@value", "@type"].every(key => body.required.includes(key)));
}

export function checkAnswers(children, answers, format) {
  for (const [key, expected] of Object.entries(answers)) {
    const atom = value => {
      assert.ok(value === null || typeof value === "boolean");
      return format === "json" ? literal(value) : { datatype: "xsd:boolean", value };
    };
    assert.deepEqual(children[key], Array.isArray(expected) ? expected.map(atom) : atom(expected), key);
  }
}

export async function readback(auth, instance, answers, note) {
  const body = await instance.json();
  assert.equal(body["@id"], instance.id);
  checkAnswers(body, answers, "json");
  if (note !== undefined) assert.deepEqual(body.Note, { "@value": note });
  for (const suffix of ["", "?compact=true"]) {
    const result = await call(auth, "GET", instance.path + "/download" + suffix, undefined, { accept: YAML });
    assert.equal(result.status, 200);
    assert.match(result.headers.get("content-type"), /yaml/);
    const doc = yaml().parse(result.text);
    assert.equal(doc.id, instance.id);
    assert.equal(doc.isBasedOn, body["schema:isBasedOn"]);
    assert.equal(Object.hasOwn(doc, "createdOn"), suffix === "");
    checkAnswers(doc.children, answers, "yaml");
    if (note !== undefined) assert.equal(doc.children.Note.value, note);
  }
  return body;
}

// Keep the independent repeated-element fixture's children and mint all live identities locally.
export async function nestedRecord(api, name, id) {
  const template = fixture("trees/bound-template.minimal.yaml");
  const element = template.children[0];
  for (const child of element.children) child.constraint = pin(id);
  template.children = [element];
  template.name = name + " nested";
  const schema = await api.create("templates", yaml().stringify(template));
  await schema.publish();
  const specimens = fixture("instances/bound.compact.yaml").children.Specimen;
  specimens[0].children[frozen][1].value = true;
  return api.create("template-instances", yaml().stringify({
    type: "instance", name: name + " repeats", description: "Synthetic repeated specimens",
    isBasedOn: schema.id, children: { Specimen: specimens },
  }));
}

export function checkNested(body, first, answer) {
  assert.equal(body.Specimen.length, 2);
  checkAnswers(body.Specimen[0], { [frozen]: first, [required]: answer, "Consent recorded": true }, "json");
  checkAnswers(body.Specimen[1], { [frozen]: [true], [required]: true, "Consent recorded": null }, "json");
}

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { binding, checkAnswer, literal, pin, resources, scalar, wire } from "../duration-fixtures.mjs";
import { YAML } from "../value-constraint-fixtures.mjs";
import { SEPARATOR } from "./inventory.mjs";

const read = file => readFileSync(new URL(file, import.meta.url), "utf8");
const id = "https://repo.test/value-constraints/1";

test("the guarded REST runner includes all duration checks once in order", () => {
  const runner = read("value-constraint-journey.mjs");
  assert.match(runner, /if \(name === 'artifacts'\) await durationCases\(context\)/);
  const source = read("duration.mjs");
  const section = source.match(/suite\("([^"]+)"\)/)[1];
  const entries = [...source.matchAll(/check\(true, "([^"]+)"\)/g)]
    .map(([, name]) => ["artifacts", section, name].join(SEPARATOR));
  const inventory = JSON.parse(read("value-constraint-checks.json")).checks;
  assert.equal(new Set(entries).size, 8);
  assert.deepEqual(inventory.filter(entry => entry.includes(section)), entries);
  assert.equal(inventory.indexOf(entries.at(-1)) + 1, inventory.findIndex(entry => entry.startsWith("versioning")));
});

test("bound YAML pins the definition without projecting inline rules", () => {
  const yaml = wire("duration-field", "a: b", binding(id)) + "version: 0.0.1\n";
  assert.equal(scalar(yaml, "name"), "a: b");
  assert.equal(scalar(yaml, "version"), "0.0.1");
  assert.equal(scalar(yaml, "version", 2), "1.0.0");
  assert.equal(scalar(yaml, "id", 2), id);
  assert.equal(scalar(yaml, "datatype"), undefined);
  assert.throws(() => scalar(yaml + "  id: another\n", "id", 2), /duplicate/);
});

test("the YAML check distinguishes exact spellings, sibling values and repeated answers", () => {
  const yaml = 'children:\n  "Count":\n    datatype: xsd:duration\n    value: "PT90M"\n' +
    '  Other:\n    datatype: xsd:duration\n    value: PT1H30M\n';
  checkAnswer(yaml, "Count", "PT90M");
  checkAnswer(yaml, "Other", "PT1H30M");
  assert.throws(() => checkAnswer(yaml, "Count", "PT1H30M"));
  for (const damage of [yaml.replace("xsd:duration", "xsd:time"), yaml.replace("    datatype", "    - datatype"),
    yaml.replace("Other", "Count"), yaml.replace("  Other:", "    unit: minutes\n  Other:")])
    assert.throws(() => checkAnswer(damage, "Count", "PT90M"));
});

test("the publication sequence uses the draft revision, rereads and registers even unexpected creates", async () => {
  const ledger = [];
  const draft = { "@id": id, "bibo:status": "bibo:draft" };
  const published = { ...draft, "bibo:status": "bibo:published", "pav:version": "1.0.0" };
  const path = "/value-constraints/" + encodeURIComponent(id);
  const yaml = wire("value-constraint", "Synthetic", "datatype: xsd:duration");
  const steps = [
    ["POST", "/value-constraints?folder_id=f", yaml, { contentType: YAML }, 201, draft],
    ["GET", path, undefined, { accept: "application/json" }, 200, draft],
    ["PATCH", path + "/publication", { newVersion: "1.0.0" }, { headers: { "If-Match": '"draft"' } }, 200, {}],
    ["GET", path, undefined, { accept: "application/json" }, 200, published],
    ["POST", "/value-constraints?folder_id=f", yaml, { contentType: YAML }, 201, { "@id": id + "2" }],
  ];
  const api = resources({ folderId: "f", register: (...entry) => ledger.push(entry),
    request: async (_, ...args) => {
      const step = steps.shift();
      assert.deepEqual(args, step.slice(0, 4));
      return { status: step[4], body: step[5], headers: new Headers({ etag: '"draft"' }) };
    } });
  const item = await api.create("value-constraints", yaml);
  assert.deepEqual(await item.publish(), published);
  await assert.rejects(api.create("value-constraints", yaml, [400]), /returned 201/);
  assert.deepEqual(ledger, [["value-constraints", id], ["value-constraints", id + "2"]]);
  assert.equal(steps.length, 0);
});

test("a rejected edit must preserve the complete record and its revision", async () => {
  for (const damage of ["none", "revision", "sibling", "accepted"]) {
    let written = false;
    const api = resources({ request: async (_, method, path, body, options) => {
      if (method === "PUT") {
        assert.equal(options.headers["If-Match"], '"a"');
        assert.deepEqual(body.Offset, literal("PT1.5H"));
        written = true;
        return { status: damage === "accepted" ? 200 : 400 };
      }
      assert.equal(method, "GET");
      return { status: 200, body: { Offset: literal("-P2D"), keep: !(written && damage === "sibling") },
        headers: new Headers({ etag: written && damage === "revision" ? '"b"' : '"a"' }) };
    } });
    const item = api.resource("template-instances", "synthetic");
    const attempt = item.change(body => ({ ...body, Offset: literal("PT1.5H") }), [400]);
    if (damage === "none") await attempt;
    else await assert.rejects(attempt, assert.AssertionError);
    assert.ok(written);
  }
});

test("publishing a bound template preserves each child model and exact answer context", async () => {
  const ledger = [];
  const fields = {
    Offset: { "schema:schemaVersion": "1.7.0", _valueConstraintRef: pin(id) },
    Inline: { "schema:schemaVersion": "1.6.0" },
    Repeated: { type: "array", minItems: 2, maxItems: 2,
      items: { "schema:schemaVersion": "1.7.0", _valueConstraintRef: pin(id),
        "pav:createdOn": "2026-01-01T00:00:00Z", "pav:lastUpdatedOn": "2026-01-01T00:00:00Z" } },
  };
  const embedded = structuredClone(fields);
  embedded.Repeated.items["pav:createdOn"] = "2026-02-01T00:00:00Z";
  embedded.Repeated.items["pav:lastUpdatedOn"] = "2026-02-01T00:00:01Z";
  const answers = { Offset: literal("PT0S"), Inline: literal(null), Repeated: [literal(null), literal("P2M")] };
  let template;
  let changeRepeated;
  const api = resources({ folderId: "f", register: collection => ledger.push(collection),
    request: async (_, method, path, body) => {
      if (method === "POST" && path.startsWith("/templates?")) {
        assert.equal(body["schema:schemaVersion"], "1.7.0");
        assert.deepEqual(body.properties.Repeated, fields.Repeated);
        template = { ...structuredClone(body), "@id": "https://repo.test/templates/t" };
        template.properties.Repeated = structuredClone(embedded.Repeated);
        return { status: 201, body: template };
      }
      if (method === "GET") return { status: 200, body: template, headers: new Headers({ etag: '"t"' }) };
      if (method === "PATCH") {
        template = { ...template, "bibo:status": "bibo:published", "pav:version": body.newVersion };
        changeRepeated?.(template.properties.Repeated);
        return { status: 200 };
      }
      assert.equal(body["schema:isBasedOn"], template["@id"]);
      for (const key of Object.keys(fields)) {
        assert.deepEqual(template.properties[key], embedded[key]);
        assert.equal(body["@context"][key], template.properties["@context"].properties[key].enum[0]);
        assert.deepEqual(body[key], answers[key]);
      }
      return { status: 201, body: { "@id": "https://repo.test/template-instances/i" } };
    } });
  await api.record("Synthetic", fields, answers);
  assert.deepEqual(ledger, ["templates", "template-instances"]);
  assert.equal(fields.Repeated.items["pav:createdOn"], "2026-01-01T00:00:00Z");
  for (const [damage, reason] of [
    [field => { field.minItems = 1; }, /Publication changed repeated field/],
    [field => { delete field.items._valueConstraintRef; }, /Publication changed repeated field/],
    [field => { delete field.items["pav:createdOn"]; }, /Repeated pav:createdOn/],
    [field => { field.items["pav:lastUpdatedOn"] = "invalid"; }, /Repeated pav:lastUpdatedOn/],
  ]) {
    changeRepeated = damage;
    ledger.length = 0;
    await assert.rejects(api.record("Synthetic", fields, answers), reason);
    assert.deepEqual(ledger, ["templates"]);
  }
});

test("YAML replay uses a JSON revision and checks the exact saved spelling", async () => {
  const yaml = 'children:\n  Count:\n    datatype: xsd:duration\n    value: "PT90M"\n';
  const methods = [];
  const api = resources({ request: async (_, method, path, payload, options) => {
    methods.push(method);
    if (method === "PUT") {
      assert.equal(options.contentType, YAML);
      assert.equal(payload, yaml);
      assert.equal(options.headers["If-Match"], '"json"');
      return { status: 200 };
    }
    if (options.accept === YAML) return { status: 200, text: yaml };
    assert.equal(options.accept, "application/json");
    return { status: 200, body: { Count: literal("PT90M") }, headers: new Headers({ etag: '"json"' }) };
  } });
  const item = api.resource("template-instances", "synthetic");
  const exportText = await item.yaml();
  const reopened = await item.change(() => exportText);
  checkAnswer(exportText, "Count", reopened.Count["@value"]);
  assert.deepEqual(methods, ["GET", "GET", "PUT", "GET"]);
});

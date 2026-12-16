import assert from "node:assert/strict";
import { isDeepStrictEqual } from "node:util";
import { artifactBody, call, enc } from "./rest/lib.mjs";
import { templateWith } from "./metadata-journey-fixtures.mjs";
import { VERSION, YAML } from "./value-constraint-fixtures.mjs";

export const literal = value => ({ "@type": "xsd:duration", "@value": value });
export const pin = id => ({ id, version: VERSION });
export const binding = id => `constraint:\n  id: ${id}\n  version: ${VERSION}`;
export const wire = (type, name, rules) =>
  `type: ${type}\nname: ${JSON.stringify(name)}\ndescription: Synthetic journey fixture\n${rules}\n`;

// Read the full YAML renderer's block scalars at one depth only. In particular,
// never accept a sibling answer's value or the field's own version as evidence.
export function scalar(text, key, depth = 0) {
  const prefix = " ".repeat(depth) + key + ":";
  const lines = text.split(/\r?\n/).filter(line => line.startsWith(prefix));
  assert.ok(lines.length <= 1, "duplicate " + key);
  return lines[0]?.slice(prefix.length).trim().replace(/^(["'])(.*)\1$/, "$2");
}

export function checkAnswer(text, key, value) {
  const lines = text.split(/\r?\n/);
  const start = lines.findIndex(line => line === "children:");
  assert.ok(start >= 0);
  const blocks = [];
  for (const line of lines.slice(start + 1)) {
    if (!line.trim()) continue;
    if (!line.startsWith("  ")) break;
    if (!line.startsWith("    ")) blocks.push([line]);
    else blocks.at(-1).push(line);
  }
  const matches = blocks.filter(([line]) => [key, JSON.stringify(key), "'" + key + "'"]
    .some(label => line === "  " + label + ":"));
  assert.equal(matches.length, 1, key);
  const block = matches[0].join("\n");
  assert.equal(scalar(block, "datatype", 4), "xsd:duration");
  assert.equal(scalar(block, "value", 4), value);
  assert.equal(matches[0].length, 3, "one typed value without extra components");
}

export function resources({ auth, folderId, register, request = call }) {
  async function create(collection, body, expected = [201]) {
    const response = await request(auth, "POST", "/" + collection + "?folder_id=" + enc(folderId),
      body, typeof body === "string" ? { contentType: YAML } : {});
    const id = response.body?.["@id"];
    if (response.status === 201 && id) register(collection, id);
    assert.ok(expected.includes(response.status), "POST " + collection + " returned " + response.status);
    if (response.status !== 201) return;
    assert.ok(id?.includes("/" + collection + "/"));
    return resource(collection, id);
  }

  function resource(collection, id) {
    const path = "/" + collection + "/" + enc(id);
    async function read(accept = "application/json") {
      const response = await request(auth, "GET", path, undefined, { accept });
      assert.equal(response.status, 200, collection);
      return response;
    }
    async function change(edit, expected = [200]) {
      const before = await read();
      const etag = before.headers.get("etag");
      assert.ok(etag, collection + " revision");
      const payload = edit ? edit(structuredClone(before.body)) : { newVersion: VERSION };
      const options = { headers: { "If-Match": etag } };
      if (typeof payload === "string") options.contentType = YAML;
      const response = await request(auth, edit ? "PUT" : "PATCH", path + (edit ? "" : "/publication"),
        payload, options);
      assert.ok(expected.includes(response.status), collection + " mutation returned " + response.status);
      const after = await read();
      if (response.status >= 400) {
        assert.ok(isDeepStrictEqual(after.body, before.body), "Rejected write changed stored content");
        assert.equal(after.headers.get("etag"), etag);
      }
      return after.body;
    }
    return {
      id, path, change,
      json: async () => (await read()).body,
      yaml: async () => (await read(YAML)).text,
      async publish() {
        const published = await change(null, [200, 201]);
        assert.equal(published["bibo:status"], "bibo:published");
        assert.equal(published["pav:version"], VERSION);
        return published;
      },
    };
  }

  async function record(name, fields, answers) {
    const iris = Object.fromEntries(Object.keys(fields).map(key => [key, "https://example.org/journey/" + enc(key)]));
    const template = templateWith(name + " template", fields, iris);
    template["schema:schemaVersion"] = "1.7.0";
    const schema = await create("templates", template);
    const published = await schema.publish();
    assert.equal(published["schema:schemaVersion"], "1.7.0");
    for (const [key, field] of Object.entries(fields)) {
      const child = published.properties[key];
      assert.equal(child.type, field.type);
      if (field.type === "array") {
        // The server timestamps the newly embedded item independently of the source field.
        // Check those timestamps separately and compare the entire remaining schema.
        const expected = structuredClone(field);
        for (const stamp of ["pav:createdOn", "pav:lastUpdatedOn"]) {
          const time = child.items[stamp];
          assert.ok(typeof time === "string" && Number.isFinite(Date.parse(time)), key + " " + stamp);
          expected.items[stamp] = time;
        }
        assert.deepEqual(child, expected, "Publication changed repeated field " + key);
        continue;
      }
      assert.equal(child["schema:schemaVersion"], field["schema:schemaVersion"]);
      assert.deepEqual(child._valueConstraintRef, field._valueConstraintRef);
      assert.deepEqual(child._valueConstraints, field._valueConstraints);
    }
    const body = artifactBody("instance", name + " answers", { "schema:isBasedOn": schema.id, ...answers });
    Object.assign(body["@context"], iris, { "pav:derivedFrom": { "@type": "@id" } });
    return create("template-instances", body);
  }
  return { create, resource, record };
}

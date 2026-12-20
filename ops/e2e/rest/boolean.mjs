import assert from "node:assert/strict";
import { artifactBody, call, check, cleanup, enc, mutate, permissions, RUN, suite } from "./lib.mjs";
import { resources } from "../duration-fixtures.mjs";
import { checkField, checkNested, fixture, frozen, literal, nestedRecord, readback, synthetic, yaml } from "../boolean-fixtures.mjs";

const kinds = { "template-fields": "field", "value-constraints": "value-constraint",
  templates: "template", "template-instances": "instance" };
const invalid = [400, 422];

export async function booleanCases({ user1, user2, folderId }) {
  suite("artifacts: Boolean answers");
  const auth = user1.auth;
  let sequence = 0;
  const name = () => "Boolean " + ++sequence + " " + RUN;
  const client = (user, folderId) => resources({ auth: user.auth, folderId,
    register: (collection, id) => cleanup(kinds[collection], "/" + collection + "/" + enc(id), "Boolean " + RUN, user.auth) });
  const api = client(user1, folderId);
  const source = await api.create("value-constraints", synthetic("definitions/binary", name()));
  const bound = () => synthetic("bound/frozen", name(), source.id);
  await api.create("template-fields", bound().replace("version: 1.0.0", "version: 0.0.1"), [400, 404, 409, 422]);
  const published = await source.publish();
  assert.equal(published._valueConstraints.datatype, "xsd:boolean");
  assert.equal(published["schema:schemaVersion"], "1.7.0");
  const history = await call(auth, "GET", source.path + "/versions");
  assert.equal(history.status, 200);
  assert.equal(history.body.totalCount, 1);
  assert.equal(history.body.resources[0]["@id"], source.id);
  assert.equal(history.body.resources[0]["pav:version"], published["pav:version"]);
  const fields = {};
  for (const [key, stem, initial] of [["Frozen", "bound/frozen", undefined],
    ["Include", "bound/include-drafts", false], ["Consent", "inline/consent", true]]) {
    const id = stem.startsWith("bound") ? source.id : undefined;
    const field = await api.create("template-fields", synthetic(stem, name(), id));
    fields[key] = await field.json();
    checkField(fields[key], id, initial);
    const doc = yaml().parse(await field.yaml());
    assert.equal(doc.type, "boolean-field");
    assert.equal(doc.default, initial);
    assert.deepEqual(doc.constraint, fields[key]._valueConstraintRef);
    assert.equal(doc.datatype, id ? undefined : "xsd:boolean");
    if (id) await field.change(body => {
      body._valueConstraints.booleanType = "xsd:string";
      return body;
    }, [400, 409, 422]);
  }
  await api.create("template-fields", bound().replace("version: 1.0.0", "version: 9.9.9"), [400, 404, 409, 422]);
  await api.create("template-fields", bound() + 'default: "false"\n', invalid);
  assert.equal((await mutate(auth, "DELETE", source.path)).status, 409);
  check(true, "boolean: publication pins local defaults and rejects invalid references and projections");

  fields.Include._valueConstraints.requiredValue = true;
  fields.Note = artifactBody("field", "Note");
  const instance = await api.record(name(), fields, {
    Frozen: literal(false), Include: literal(false), Consent: literal(null), Note: { "@value": "false" },
  });
  const initial = await readback(auth, instance, { Frozen: false, Include: false, Consent: null }, "false");
  const path = "/templates/" + enc(initial["schema:isBasedOn"]);
  const grant = (users, target = path) => mutate(auth, "PUT", target + "/permissions",
    permissions(user1.profile["@id"], { users }));
  assert.equal((await grant([[user2.profile["@id"], "viewer"]])).status, 200);
  try {
    const view = await call(user2.auth, "GET", path);
    assert.equal(view.status, 200);
    checkField(view.body.properties.Include, source.id, false, true);
    const hidden = await call(user2.auth, "GET", source.path);
    assert.ok([403, 404].includes(hidden.status));
    assert.ok(!hidden.text.includes(published["schema:name"]));
    assert.ok(user2.profile.homeFolderId);
    const collaborator = client(user2, user2.profile.homeFolderId);
    const denied = () => collaborator.create("template-fields", bound(), [400, 403, 404, 422]);
    await denied();
    assert.equal((await grant([[user2.profile["@id"], "viewer"]], source.path)).status, 200);
    try {
      const allowed = await collaborator.create("template-fields", bound());
      checkField(await allowed.json(), source.id);
    } finally {
      assert.equal((await grant([], source.path)).status, 200);
    }
    await denied();
  } finally {
    assert.equal((await grant([])).status, 200);
  }
  assert.ok([403, 404].includes((await call(user2.auth, "GET", path)).status));
  check(true, "boolean: template access exposes effective rules without granting source reads or binding");

  async function validate(body, valid, canSave) {
    const response = await call(auth, "POST", "/artifact-validations/instance", body);
    assert.equal(response.status, 200);
    assert.equal(response.body.isValid, valid);
    assert.equal(response.body.canSave, canSave);
    if (!valid && canSave) assert.ok(response.body.findings.some(f =>
      f.code === "required" && f.path === "/Include/@value" && f.category === "completeness"));
  }
  // Cross every directed transition. A changed YAML answer catches a successful no-op PUT.
  for (const [value, next] of [[true, null], [false, null], [true, false]]) {
    const edit = body => ({ ...body, Frozen: literal(value), Include: literal(value) });
    await validate(edit(await instance.json()), value !== null, true);
    await instance.change(edit);
    await readback(auth, instance, { Frozen: value, Include: value, Consent: null }, "false");
    const doc = yaml().parse(await instance.yaml());
    doc.children.Frozen.value = next;
    doc.children.Include.value = next;
    await instance.change(() => yaml().stringify(doc));
    const stored = await readback(auth, instance, { Frozen: next, Include: next, Consent: null }, "false");
    await validate(stored, next !== null, true);
  }
  check(true, "boolean: typed answers and incomplete blanks survive JSON and YAML replacement and download");

  const rejected = fixture("cases.json").nodes.filter(group => group.serverWrite === "reject");
  assert.ok(rejected.some(group => group.absent));
  for (const group of rejected) {
    for (const malformed of group.absent ? [...group.nodes, undefined] : group.nodes) {
      const bad = await instance.json();
      if (malformed === undefined) delete bad.Include;
      else bad.Include = malformed;
      await validate(bad, false, false);
      await instance.change(() => bad, invalid);
    }
  }
  const full = await instance.yaml();
  for (const token of ['"false"', "0", "no", "off", "yes", "on"]) {
    const bad = full.replace(/^( +value: )false$/m, (_, prefix) => prefix + token);
    assert.notEqual(bad, full);
    await instance.change(() => bad, invalid);
  }
  await readback(auth, instance, { Frozen: false, Include: false, Consent: null }, "false");
  check(true, "boolean: malformed writes preserve false and the prior revision");

  const repeated = await nestedRecord(api, name(), source.id);
  const original = await repeated.json();
  checkNested(original, [false, true, false], false);
  const ids = body => body.Specimen.map(item => item["@id"]);
  assert.ok(ids(original).every(Boolean) && new Set(ids(original)).size === 2);
  for (const clear of [true, false]) {
    const saved = await repeated.change(body => {
      body.Specimen[0][frozen].splice(1, 1, ...(clear ? [literal(null)] : []));
      return body;
    });
    checkNested(saved, clear ? [false, null, false] : [false, false], false);
    assert.deepEqual(ids(saved), ids(original));
  }
  check(true, "boolean: clearing and deleting a nested occurrence preserve both neighbors and element identities");
}

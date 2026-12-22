import assert from "node:assert/strict";
import { actors, artifactBody, call, enc, mutate } from "./rest/lib.mjs";
import { definitionYaml, YAML } from "./value-constraint-fixtures.mjs";

// What the category journeys and the review captures of categories start from.

/**
 * A top-level category that the administrator makes and hands to `user` as its Manager. It is noted for
 * cleanup, which the Manager may carry out, before the artifacts that carry it: a category in use
 * cannot be deleted, and cleanup runs newest first.
 */
export async function givenCategory({ user, created }, name, description = "Temporary category") {
  const { admin } = await actors();
  assert.ok(admin, "CEDAR_ADMIN_USER_API_KEY is unset, and only an administrator adds a top-level category");
  const root = await call(admin.auth, "GET", "/categories/root");
  assert.equal(root.status, 200, root.text);
  const made = await call(admin.auth, "POST", "/categories", {
    "schema:name": name, "schema:description": description, parentCategoryId: root.body["@id"],
  });
  assert.equal(made.status, 201, made.text);
  const id = made.body["@id"];
  created.push({ collection: "categories", id });
  const handed = await mutate(admin.auth, "PUT", `/categories/${enc(id)}/permissions`, {
    userPermissions: [{ user: { "@id": user.profile["@id"] }, role: "manager" }], groupPermissions: [],
  });
  assert.equal(handed.status, 200, handed.text);
  return { id, name };
}

/** Who owns a category, and the role each person and group has on it. */
export async function rolesOn(user, id) {
  const { status, body, text } = await call(user.auth, "GET", `/categories/${enc(id)}/permissions`);
  assert.equal(status, 200, text);
  return {
    owner: body.owner["@id"],
    users: Object.fromEntries(body.userPermissions.map(({ user: person, role }) => [person["@id"], role])),
    groups: Object.fromEntries(body.groupPermissions.map(({ group, role }) => [group["@id"], role])),
  };
}

/** The categories the server reports for an artifact, each by the identity of the category itself. */
export async function taggedWith(user, path) {
  const report = await call(user.auth, "GET", path + "/report");
  assert.equal(report.status, 200, report.text);
  return (report.body.categories ?? []).map(steps => steps.at(-1)["@id"]);
}

/** One artifact of every kind in a folder: a template and metadata based on it, an element, a field and a value constraint. */
export async function artifactKinds({ user, name, created }, folderId) {
  const made = [];
  async function make(kind, collection, body, contentType) {
    const label = `${name} tagged ${kind}`;
    const response = await call(user.auth, "POST", `/${collection}?folder_id=${enc(folderId)}`, body(label),
      contentType ? { contentType } : {});
    assert.equal(response.status, 201, response.text);
    const id = response.body["@id"];
    created.push({ collection, id });
    made.push({ kind, collection, id, name: label, path: `/${collection}/${enc(id)}` });
    return id;
  }
  const template = await make("template", "templates", label => artifactBody("template", label));
  await make("element", "template-elements", label => artifactBody("element", label));
  await make("field", "template-fields", label => artifactBody("field", label));
  await make("value constraint", "value-constraints", label => definitionYaml(label), YAML);
  await make("metadata", "template-instances", label => artifactBody("instance", label, { "schema:isBasedOn": template }));
  return made;
}

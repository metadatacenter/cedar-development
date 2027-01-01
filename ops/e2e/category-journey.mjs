import assert from "node:assert/strict";
import { actors, artifactBody, call, enc, mutate } from "./rest/lib.mjs";
import { artifactKinds, givenCategory, rolesOn, taggedWith } from "./category-fixtures.mjs";
import { withCategoryTree } from "./category-tree.mjs";
import { journeyFolder } from "./journey-fixtures.mjs";
import { listed, showInformation, signInSecondUser } from "./workspace-journey-fixtures.mjs";
import { noteFixture } from "./split-steps.mjs";

// Categories classify artifacts. A person attaches one to an artifact they may edit, and needs a role
// on the category to do it. Workspace manages the categories on the Categories page and lists an
// artifact's own in Details, where nobody changes them. Attaching and detaching go through the resource
// server here, as they do for every client. A category is attached to an artifact and is no part of it,
// so no change to one may alter the stored artifact.
//
// CEDAR's administrator has an API key and no browser sign-in, so the administrator's one step, a
// top-level category handed to its manager, goes through the resource server.

/** Makes a gesture and returns what the resource server answered to the request it sends. */
async function answered(p, method, path, gesture, status = 200) {
  const [response] = await Promise.all([
    p.waitForResponse(r => r.request().method() === method &&
      (path instanceof RegExp ? path.test(new URL(r.url()).pathname) : new URL(r.url()).pathname === path)),
    gesture(),
  ]);
  assert.equal(response.status(), status, `${method} ${path}: ${await response.text().catch(() => "")}`);
  return response;
}
const change = verb => (as, artifactId, categoryId) =>
  call(as.auth, "POST", `/command/${verb}-categories`, { artifactId, categoryIds: [categoryId] });
const attach = change("attach"), detach = change("detach");

/** Opens Details for the named row in a folder's listing, and checks the categories listed there. */
async function detailsList(p, base, folderId, name, names, what) {
  await listed(p, base, folderId, name);
  await showInformation(p, name);
  const info = p.getByRole("complementary", { name: "Resource information" });
  await info.getByRole("heading", { name, exact: true }).waitFor();
  // The artifact's report holds both its location and its categories, so its location shows that the
  // report is drawn, and that a list still missing is missing for good.
  await info.getByRole("button", { name: "Copy location", exact: true }).waitFor();
  assert.equal(await info.getByRole("tab", { name: "Categories", exact: true }).count(), 0);
  const list = info.getByRole("list", { name: "Categories", exact: true });
  assert.equal(await list.count(), names.length ? 1 : 0, what);
  assert.deepEqual((await list.getByRole("listitem").allTextContents()).map(text => text.trim()), names, what);
  assert.equal(await list.locator("a, button, input").count(), 0, "Details offers no change to a category");
}

/** The Categories page with one category open, found by its name. */
async function openCategory(p, base, name) {
  await p.goto(base + "/categories");
  await p.getByRole("textbox", { name: "Find a category", exact: true }).fill(name);
  await p.getByRole("treeitem", { name, exact: true }).click();
  await p.getByRole("heading", { level: 2, name, exact: true }).waitFor();
  await p.getByRole("table", { name: "People and groups with a role on this category" }).waitFor();
}
const answerYes = p => p.locator("dialog.confirmation-dialog").getByRole("button", { name: "Yes", exact: true }).click();

// The manager of a category adds one beneath it, opens that one to everyone, and later closes it. A
// second person attaches it to a template of their own meanwhile.
//
// The journey signs the second test user in to a browser context of their own.
export async function categoryTaggingJourney(args) {
  const { page, base, user, name, created, pass } = args;
  const top = await givenCategory(args, name + " studies");
  const folderId = await journeyFolder(args, "categories");
  const { user2 } = await actors();
  const childName = name + " trials", child = `${top.name} / ${childName}`;

  // The manager adds the subcategory on the Categories page, and owns it.
  await openCategory(page, base, top.name);
  assert.equal(await page.getByRole("treeitem", { name: "All categories", exact: true }).count(), 0,
    "the internal anchor root is hidden in the Categories tree");
  await page.locator(".access-banner").getByText("You can attach this category through the REST API").waitFor();
  await page.getByRole("table").locator(".owner-role").getByText("Category owner", { exact: true }).waitFor();
  assert.equal(await page.getByRole("combobox", { name: "User or group", exact: true }).count(), 1,
    "a manager may give people and groups a role");
  await page.getByRole("textbox", { name: "Add a subcategory", exact: true }).fill(childName);
  const made = await withCategoryTree("add subcategory", async () => {
    const response = await answered(page, "POST", "/categories",
      () => page.locator("form.new-category").getByRole("button", { name: "Add", exact: true }).click(), 201);
    return response.json();
  });
  if (!created.some(item => item.id === made["@id"])) created.push({ collection: "categories", id: made["@id"] });
  assert.equal(made.parentCategoryId, top.id);
  assert.equal((await rolesOn(user, made["@id"])).owner, user.profile["@id"], "whoever adds a category owns it");
  pass("add-subcategory", "A category's manager finds it on the Categories page and adds a category beneath it, which they own");

  const own = await call(user2.auth, "POST", "/templates?folder_id=" + enc(user2.profile.homeFolderId), {
    ...artifactBody("template", "Named below"), "schema:name": name + " second person's template",
  });
  assert.equal(own.status, 201, own.text);
  const ownName = own.body["schema:name"];
  const ownId = own.body["@id"], ownPath = "/templates/" + enc(ownId);
  noteFixture({ collection: "templates", id: ownId });
  const { context, page: reader, errors } = await signInSecondUser(page, base);
  try {
    // A role on the category decides, not the right to edit the template.
    assert.equal((await attach(user2, ownId, made["@id"])).status, 403);
    await detailsList(reader, base, user2.profile.homeFolderId, ownName, [], "a new template has no category");
    pass("closed-category", "A person cannot attach a category nobody opened to them to their own template, and Details says nothing of categories");

    await openCategory(page, base, childName);
    await page.getByRole("combobox", { name: "User or group", exact: true }).fill("Everyone");
    await page.getByRole("option", { name: /^Everyone\b/ }).click();
    const role = page.getByRole("combobox", { name: "Role", exact: true });
    await role.locator('option[value="editor"]').waitFor({ state: "detached" });
    assert.deepEqual((await role.locator("option").allTextContents()).map(text => text.trim()), ["Classifier"],
      "Everyone may tag with a category and never administer it");
    await answered(page, "PUT", /^\/categories\/[^/]+\/permissions$/,
      () => page.locator("cedar-category-access form").getByRole("button", { name: "Add", exact: true }).click());
    await page.getByRole("combobox", { name: "Role for Everyone", exact: true }).waitFor();

    const before = await call(user2.auth, "GET", ownPath);
    assert.equal((await attach(user2, ownId, made["@id"])).status, 200);
    await detailsList(reader, base, user2.profile.homeFolderId, ownName, [child], "Details lists the category the person attached");
    assert.deepEqual(await taggedWith(user2, ownPath), [made["@id"]]);
    pass("open-category", "Giving Everyone the Classifier role lets a second person attach the category to their own template, and Details lists it by its path");

    // The role opens the category, and not other people's artifacts.
    const sharedName = name + " shared template";
    const shared = await call(user.auth, "POST", "/templates?folder_id=" + enc(folderId), artifactBody("template", sharedName));
    assert.equal(shared.status, 201, shared.text);
    created.push({ collection: "templates", id: shared.body["@id"] });
    assert.equal((await attach(user, shared.body["@id"], made["@id"])).status, 200);
    assert.equal((await mutate(user.auth, "PUT", `/folders/${enc(folderId)}/permissions`, {
      owner: { "@id": user.profile["@id"] }, groupPermissions: [],
      userPermissions: [{ user: { "@id": user2.profile["@id"] }, role: "viewer" }],
    })).status, 200);
    await detailsList(reader, base, folderId, sharedName, [child], "a viewer sees the categories of a template shared with them");
    assert.equal((await detach(user2, shared.body["@id"], made["@id"])).status, 403, "and may not detach one");
    pass("viewer-reads", "Someone who may only view an artifact sees its categories in Details and cannot detach them");

    // A change to a category is no edit of the template.
    assert.equal((await detach(user2, ownId, made["@id"])).status, 200);
    await detailsList(reader, base, user2.profile.homeFolderId, ownName, [], "Details drops the category once it is detached");
    assert.deepEqual(await taggedWith(user2, ownPath), []);
    assert.equal((await attach(user2, ownId, made["@id"])).status, 200);
    const after = await call(user2.auth, "GET", ownPath);
    assert.deepEqual(after.body, before.body, "a category is not part of the stored template");
    assert.equal(after.headers.get("etag"), before.headers.get("etag"), "and changes no revision of it");
    pass("change-category", "Details follows a category being detached, and neither attaching nor detaching one changes the stored template or its revision");

    // The manager closes the category while the second person's template carries it.
    await page.getByRole("button", { name: /^Remove .*Everyone$/ }).click();
    await answered(page, "PUT", /^\/categories\/[^/]+\/permissions$/, () => answerYes(page));
    await page.getByRole("combobox", { name: "Role for Everyone", exact: true }).waitFor({ state: "detached" });
    assert.equal((await detach(user2, ownId, made["@id"])).status, 403, "someone without a role can no longer detach it");
    await detailsList(reader, base, user2.profile.homeFolderId, ownName, [child], "a closed category stays on the artifacts that have it");
    assert.deepEqual(await taggedWith(user2, ownPath), [made["@id"]]);
    pass("close-category", "Closing a category keeps it on the artifacts that have it, where Details still lists it, and refuses to detach it for someone without a role");

    // A category in use is refused deletion with the reason, and goes once nothing carries it.
    const deletes = gesture => withCategoryTree("delete category", () =>
      answered(page, "DELETE", /^\/categories\/[^/]+$/, gesture[0], gesture[1]));
    const ask = async () => {
      await page.getByRole("button", { name: "Delete category", exact: true }).click();
      await answerYes(page);
    };
    await deletes([ask, 409]);
    await page.getByRole("alert").filter({ hasText: /is attached to \d+ artifacts/ }).waitFor();
    assert.equal((await detach(user, shared.body["@id"], made["@id"])).status, 200);
    assert.ok([200, 204].includes((await mutate(user2.auth, "DELETE", ownPath)).status));
    await deletes([ask, 204]);
    await page.getByRole("treeitem", { name: childName, exact: true }).waitFor({ state: "detached" });
    assert.equal((await call(user.auth, "GET", "/categories/" + enc(made["@id"]))).status, 404);
    pass("delete-category", "A category that artifacts carry is refused deletion with the reason, and is deleted once none does");
    assert.deepEqual(errors, [], "uncaught errors on the second person's page");
  } finally {
    // The runner's cleanup acts as the first test user, who may not delete this template.
    try {
      const removed = await mutate(user2.auth, "DELETE", ownPath);
      assert.ok([200, 204, 404].includes(removed.status), `second person's template: ${removed.status}`);
    } finally { await context.close(); }
  }
}

// Every kind of artifact takes a category, lists it in Details and gives it up without being edited. A
// folder takes none.
export async function categoryKindsJourney(args) {
  const { page, base, user, name, pass } = args;
  const category = await givenCategory(args, name + " collection");
  const folderId = await journeyFolder(args, "category kinds");
  const kinds = await artifactKinds(args, folderId);
  for (const kind of kinds) {
    const before = await call(user.auth, "GET", kind.path);
    await detailsList(page, base, folderId, kind.name, [], `a new ${kind.kind} has no category`);
    assert.equal((await attach(user, kind.id, category.id)).status, 200, kind.kind);
    await detailsList(page, base, folderId, kind.name, [category.name], `Details lists the ${kind.kind}'s category`);
    assert.deepEqual(await taggedWith(user, kind.path), [category.id], kind.kind);
    assert.equal((await detach(user, kind.id, category.id)).status, 200, kind.kind);
    await detailsList(page, base, folderId, kind.name, [], `the ${kind.kind} gives the category up`);
    assert.deepEqual(await taggedWith(user, kind.path), [], kind.kind);
    assert.deepEqual((await call(user.auth, "GET", kind.path)).body, before.body, `the stored ${kind.kind} is unchanged`);
  }
  const folderName = name + " inner folder";
  const inner = await call(user.auth, "POST", "/folders", {
    folderId, "schema:name": folderName, "schema:description": "A folder takes no category",
  });
  assert.equal(inner.status, 201, inner.text);
  args.created.push({ collection: "folders", id: inner.body["@id"] });
  await detailsList(page, base, folderId, folderName, [], "a folder has no categories");
  pass("workspace-kinds", "Details lists the category attached to a template, element, field, metadata and value constraint and drops it once detached, changing none of them, and a folder lists none");
}

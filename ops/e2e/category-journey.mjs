import assert from "node:assert/strict";
import { actors, artifactBody, call, enc, mutate } from "./rest/lib.mjs";
import { artifactKinds, givenCategory, rolesOn, taggedWith } from "./category-fixtures.mjs";
import { journeyFolder } from "./journey-fixtures.mjs";
import { listed, showInformation, signInSecondUser } from "./workspace-journey-fixtures.mjs";
import { noteFixture } from "./split-steps.mjs";

// Categories classify artifacts. A person adds one to an artifact they may edit, and needs a role on
// the category to do it. These journeys follow that from the Categories page, through the Category
// panel in Workspace, to the Categories tab in Designer, and then find artifacts by category.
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
const ATTACH = "/command/attach-categories", DETACH = "/command/detach-categories";
const information = p => p.getByRole("complementary", { name: "Resource information" });

/** Opens the Category panel of the named row in a folder's listing, and waits for what it shows. */
async function categoryPanel(p, base, folderId, name) {
  await listed(p, base, folderId, name);
  await showInformation(p, name);
  const info = information(p);
  await info.getByRole("heading", { name, exact: true }).waitFor();
  await info.getByRole("tab", { name: "Categories", exact: true }).click();
  const panel = info.getByRole("tabpanel");
  await panel.locator("li, .none").first().waitFor();
  return panel;
}
/** What a panel or tab lists, once it lists what is expected. The two are the same list in both applications. */
async function lists(panel, names, what) {
  const items = panel.getByRole("listitem");
  if (names.length) await items.nth(names.length - 1).waitFor();
  else await panel.getByText("No categories", { exact: true }).waitFor();
  assert.deepEqual((await items.allTextContents()).map(text => text.trim()), names, what);
}
const search = panel => panel.getByRole("combobox", { name: "Add a category", exact: true });
const remove = (panel, name) => panel.getByRole("button", { name: "Remove category " + name, exact: true });
/** Searches a panel for a category and chooses it. */
const choose = async (panel, name) => {
  await search(panel).fill(name);
  await panel.getByRole("option", { name, exact: true }).click();
};

// Where Designer opens each kind of artifact it edits.
const DESIGNER_ROUTES = {
  templates: "templates", "template-elements": "elements", "template-fields": "fields", "value-constraints": "value-constraints",
};

/** Opens an artifact in Designer, at its Categories tab. */
async function designerTab(p, designer, collection, id) {
  await p.goto(`${designer}/${DESIGNER_ROUTES[collection]}/edit/${enc(id)}`);
  await p.locator("#state").filter({ hasText: /^Unmodified$/ }).waitFor();
  const editor = p.locator("#editor");
  const tab = editor.getByRole("tab", { name: "Categories", exact: true });
  // CED opens with its settings closed, CEFD and CEVCD with them open.
  const toggle = editor.locator("app-container-settings, app-field-settings").first().locator(".settings-toggle");
  if (collection !== "value-constraints" && await toggle.getAttribute("aria-expanded") !== "true") await toggle.click();
  await tab.click();
  const panel = editor.locator("app-category-panel, cevcd-category-panel");
  await panel.locator("li, .note").first().waitFor();
  return panel;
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
// second person tags a template of their own with it meanwhile, in Workspace and in Designer.
//
// The journey signs the second test user in to a browser context of their own.
export async function categoryTaggingJourney(args) {
  const { page, base, designer, user, name, created, pass } = args;
  const top = await givenCategory(args, name + " studies");
  const folderId = await journeyFolder(args, "categories");
  const { user2 } = await actors();
  const childName = name + " trials", child = `${top.name} / ${childName}`;

  // The manager adds the subcategory on the Categories page, and owns it.
  await openCategory(page, base, top.name);
  assert.equal(await page.getByRole("treeitem", { name: "All categories", exact: true }).count(), 0,
    "the internal anchor root is hidden in the Categories tree");
  await page.locator(".access-banner").getByText("You can attach this category to artifacts you can edit").waitFor();
  await page.getByRole("table").locator(".owner-role").getByText("Category owner", { exact: true }).waitFor();
  assert.equal(await page.getByRole("combobox", { name: "User or group", exact: true }).count(), 1,
    "a manager may give people and groups a role");
  await page.getByRole("textbox", { name: "Add a subcategory", exact: true }).fill(childName);
  const made = await (await answered(page, "POST", "/categories",
    () => page.locator("form.new-category").getByRole("button", { name: "Add", exact: true }).click(), 201)).json();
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
    let panel = await categoryPanel(reader, base, user2.profile.homeFolderId, ownName);
    await lists(panel, [], "a new template has no category");
    if (await search(panel).count()) {
      await search(panel).fill(childName);
      await panel.getByText("No matches found.", { exact: true }).waitFor();
    }
    pass("closed-category", "A category nobody opened to a person is not offered in the Category panel of their own template");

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

    panel = await categoryPanel(reader, base, user2.profile.homeFolderId, ownName);
    await answered(reader, "POST", ATTACH, () => choose(panel, child));
    await lists(panel, [child], "the panel lists the category the person added");
    assert.deepEqual(await taggedWith(user2, ownPath), [made["@id"]]);
    pass("open-category", "Giving Everyone the Classifier role lets a second person find the category and add it to their own template");

    // The role opens the category, and not other people's artifacts.
    const sharedName = name + " shared template";
    const shared = await call(user.auth, "POST", "/templates?folder_id=" + enc(folderId), artifactBody("template", sharedName));
    assert.equal(shared.status, 201, shared.text);
    created.push({ collection: "templates", id: shared.body["@id"] });
    assert.equal((await call(user.auth, "POST", ATTACH, { artifactId: shared.body["@id"], categoryIds: [made["@id"]] })).status, 200);
    assert.equal((await mutate(user.auth, "PUT", `/folders/${enc(folderId)}/permissions`, {
      owner: { "@id": user.profile["@id"] }, groupPermissions: [],
      userPermissions: [{ user: { "@id": user2.profile["@id"] }, role: "viewer" }],
    })).status, 200);
    panel = await categoryPanel(reader, base, folderId, sharedName);
    await lists(panel, [child], "a viewer sees the categories of a template shared with them");
    assert.equal(await panel.locator("button, input").count(), 0, "a viewer is offered no change");
    pass("viewer-reads", "Someone who may only view an artifact sees its categories and no control to change them");

    // The same category in Designer, where a change is no edit of the template.
    const before = await call(user2.auth, "GET", ownPath);
    const writes = [];
    reader.on("request", request => {
      if (request.method() === "PUT" && new URL(request.url()).pathname.startsWith("/templates/")) writes.push(request.url());
    });
    const tab = await designerTab(reader, designer, "templates", ownId);
    await lists(tab, [child], "Designer lists the category added in Workspace");
    await answered(reader, "POST", DETACH, () => remove(tab, child).click());
    await lists(tab, [], "Designer removes it");
    assert.deepEqual(await taggedWith(user2, ownPath), []);
    await answered(reader, "POST", ATTACH, () => choose(tab, child));
    await lists(tab, [child], "and adds it again");
    assert.equal((await reader.locator("#state").textContent()).trim(), "Unmodified");
    const after = await call(user2.auth, "GET", ownPath);
    assert.deepEqual(after.body, before.body, "a category is not part of the stored template");
    assert.equal(after.headers.get("etag"), before.headers.get("etag"), "and changes no revision of it");
    assert.deepEqual(writes, [], "nor does Designer save the template");
    pass("designer-tab", "Designer's Categories tab removes and adds a category at once, leaving the template unmodified and unsaved");

    // The manager closes the category while the second person still has it open.
    await page.getByRole("button", { name: /^Remove .*Everyone$/ }).click();
    await answered(page, "PUT", /^\/categories\/[^/]+\/permissions$/, () => answerYes(page));
    await page.getByRole("combobox", { name: "Role for Everyone", exact: true }).waitFor({ state: "detached" });
    await answered(reader, "POST", DETACH, () => remove(tab, child).click(), 403);
    await tab.getByRole("alert").getByText("You do not have permission to change this category on this artifact.", { exact: true }).waitFor();
    await tab.getByRole("button", { name: "Retry", exact: true }).click();
    await tab.getByRole("alert").waitFor({ state: "detached" });
    // Retry reads again: the category stays, and someone without a role can no longer remove it.
    await remove(tab, child).waitFor({ state: "detached" });
    await lists(tab, [child], "a closed category stays on the artifacts that have it");
    assert.deepEqual(await taggedWith(user2, ownPath), [made["@id"]]);
    pass("close-category", "Closing a category keeps it on artifacts that have it, refuses a change from an open Designer with the reason, and offers none after Retry");

    // A category in use is refused deletion with the reason, and goes once nothing carries it.
    const deletes = gesture => answered(page, "DELETE", /^\/categories\/[^/]+$/, gesture[0], gesture[1]);
    const ask = async () => {
      await page.getByRole("button", { name: "Delete category", exact: true }).click();
      await answerYes(page);
    };
    await deletes([ask, 409]);
    await page.getByRole("alert").filter({ hasText: /can not be deleted/ }).waitFor();
    assert.equal((await call(user.auth, "POST", DETACH, { artifactId: shared.body["@id"], categoryIds: [made["@id"]] })).status, 200);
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

// Every kind of artifact takes a category, and a folder takes none. A template, element, field and
// value constraint show it in their own designer too, and metadata, which has no designer, does not.
export async function categoryKindsJourney(args) {
  const { page, base, designer, user, name, pass } = args;
  const category = await givenCategory(args, name + " collection");
  const folderId = await journeyFolder(args, "category kinds");
  const kinds = await artifactKinds(args, folderId);
  for (const kind of kinds) {
    const panel = await categoryPanel(page, base, folderId, kind.name);
    await lists(panel, [], `a new ${kind.kind} has no category`);
    await answered(page, "POST", ATTACH, () => choose(panel, category.name));
    await lists(panel, [category.name], `the ${kind.kind} takes the category`);
    assert.deepEqual(await taggedWith(user, kind.path), [category.id], kind.kind);
  }
  const folderName = name + " inner folder";
  const inner = await call(user.auth, "POST", "/folders", {
    folderId, "schema:name": folderName, "schema:description": "A folder takes no category",
  });
  assert.equal(inner.status, 201, inner.text);
  args.created.push({ collection: "folders", id: inner.body["@id"] });
  await listed(page, base, folderId, folderName);
  await showInformation(page, folderName);
  await information(page).getByRole("heading", { name: folderName, exact: true }).waitFor();
  assert.equal(await information(page).getByRole("tab", { name: "Categories", exact: true }).count(), 0);
  pass("workspace-kinds", "Workspace's Category panel tags a template, element, field, metadata and value constraint, and a folder has none");

  for (const kind of kinds.filter(({ kind }) => kind !== "metadata")) {
    const before = await call(user.auth, "GET", kind.path);
    const tab = await designerTab(page, designer, kind.collection, kind.id);
    await lists(tab, [category.name], `Designer lists the ${kind.kind}'s category`);
    await answered(page, "POST", DETACH, () => remove(tab, category.name).click());
    await lists(tab, [], `Designer removes the ${kind.kind}'s category`);
    assert.deepEqual(await taggedWith(user, kind.path), [], kind.kind);
    assert.equal((await page.locator("#state").textContent()).trim(), "Unmodified");
    assert.deepEqual((await call(user.auth, "GET", kind.path)).body, before.body);
  }
  pass("designer-kinds", "The template, element, field and value constraint designers each list and remove a category without editing the artifact");
}

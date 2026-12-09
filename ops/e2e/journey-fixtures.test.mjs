import {test} from "node:test";
import assert from "node:assert/strict";
import {captureCreates, createAttempt, createdFixture, fixtureAt, keepingListingPreferences} from "./journey-fixtures.mjs";

// Every runner cleans up what a journey created from the fixtures these rules record. A rule that
// misses a create leaks it silently, and one that records an update deletes something it did not make.
const uuid = "0b6c8a52-3c5e-4f0e-9a4b-1d2e3f405162";
const full = `https://repo.metadatacenter.orgx/templates/${uuid}`;
const resource = "https://resource.metadatacenter.orgx";

test("preferences are restored on success and failure, without replacing unrelated profile fields", async t => {
  let account = {uiPreferences: {workspace: {viewMode: "grid", resourceTypes: ["folder"]}, other: "kept"}};
  const original = structuredClone(account), writes = [];
  t.mock.method(globalThis, "fetch", async (_url, options) => {
    if (options.method === "PATCH") {
      const body = JSON.parse(options.body);
      writes.push(body);
      account.uiPreferences.workspace = body["uiPreferences.workspace"];
    }
    return new Response(JSON.stringify(account), {status: 200});
  });
  const user = {profile: {"@id": "https://repo.example/users/u1"}};
  for (const failing of [false, true]) {
    const visit = () => keepingListingPreferences(user, async () => {
      account.uiPreferences.workspace = {viewMode: "list"};
      if (failing) throw new Error("journey failure");
      return "result";
    });
    if (failing) await assert.rejects(visit, /journey failure/);
    else assert.equal(await visit(), "result");
    assert.deepEqual(account, original);
  }
  assert.deepEqual(writes, Array(2).fill({"uiPreferences.workspace": original.uiPreferences.workspace}));
});

test("a failed preference restore reports cleanup failure and preserves the journey failure", async t => {
  let workspace = {viewMode: "grid"};
  t.mock.method(globalThis, "fetch", async (_url, options) => options.method === "PATCH"
    ? new Response("restore refused", {status: 503})
    : new Response(JSON.stringify({uiPreferences: {workspace}}), {status: 200}));
  const user = {profile: {"@id": "https://repo.example/users/u1"}};
  await assert.rejects(() => keepingListingPreferences(user, async () => {
    workspace = {viewMode: "list"};
    throw new Error("original failure");
  }), /original failure; Workspace preference cleanup failed \(503\)/);
});

test("a create-by-PUT address names its fixture in every form the hosts send", () => {
  assert.deepEqual(fixtureAt(`${resource}/templates/${encodeURIComponent(full)}?folder_id=x`), {collection: "templates", id: full});
  assert.deepEqual(fixtureAt(`${resource}/templates/${uuid}?folder_id=x`), {collection: "templates", id: full});
  assert.deepEqual(fixtureAt(`${resource}/templates/${encodeURIComponent("templates/" + uuid)}`), {collection: "templates", id: full});
  assert.deepEqual(fixtureAt(`${resource}/folders/${uuid}`),
    {collection: "folders", id: `https://repo.metadatacenter.orgx/folders/${uuid}`});
});

test("an address that is not one artifact's identity names no fixture", () => {
  assert.equal(fixtureAt(`${resource}/templates/${uuid}/permissions`), undefined);
  assert.equal(fixtureAt(`${resource}/command/copy-artifact-to-folder`), undefined);
  assert.equal(fixtureAt(`${resource}/template-fields/${encodeURIComponent(full)}`), undefined);
  assert.equal(fixtureAt(`https://elsewhere.test/templates/${uuid}`), undefined);
});

test("only a create is recorded, whether or not its reply was read", () => {
  assert.equal(createdFixture("PUT", `${resource}/templates/${uuid}`, 200, {"@id": full}), undefined);
  assert.deepEqual(createdFixture("PUT", `${resource}/templates/${uuid}`, 201, undefined), {collection: "templates", id: full});
  assert.deepEqual(createdFixture("PUT", `https://elsewhere.test/templates/${uuid}`, 201, {"@id": full}), {collection: "templates", id: full});
  assert.deepEqual(createdFixture("POST", `${resource}/template-drafts/x`, 201, {"@id": full}),
    {collection: "templates", id: full});
  assert.equal(createdFixture("POST", `${resource}/command/copy-artifact-to-folder`, 409, {"@id": full}), undefined);
  assert.equal(createdFixture("POST", `${resource}/groups`, 201, {"@id": `https://repo.metadatacenter.orgx/groups/${uuid}`}), undefined);
});

test("an unconditional PUT to an identity is a create attempt, and nothing else is", () => {
  const request = (method, url, headers = {}) => ({method: () => method, url: () => url, headers: () => headers});
  assert.equal(createAttempt(request("PUT", `${resource}/templates/${uuid}`)), true);
  assert.equal(createAttempt(request("PUT", `${resource}/templates/${uuid}`, {"if-match": '"3"'})), false);
  assert.equal(createAttempt(request("POST", `${resource}/templates`)), false);
});

test("shared metadata journeys use the injected fixture ledger for every creation", async t => {
  const {diseaseRecord} = await import("./metadata-journey-fixtures.mjs");
  t.mock.method(globalThis, "fetch", async () => {throw new Error("An injected ledger must own all fixture writes");});
  const writes = [], created = [];
  const record = await diseaseRecord({user: {}, name: "Review", folderId: "home", base: "https://workspace.example", created,
    createFixture: async (collection, body, folderId) => {
      writes.push({collection, body, folderId});
      return "https://repo.example/" + collection + "/" + writes.length;
    },
  }, "publication");
  assert.deepEqual(writes.map(w => w.collection), ["folders", "templates", "template-instances"]);
  assert.equal(writes[0].body.folderId, "home");
  assert.equal(writes[1].folderId, record.folderId);
  assert.equal(writes[2].folderId, record.folderId);
  assert.equal(writes[2].body["schema:isBasedOn"], record.templateId);
  assert.deepEqual(created, [], "the runner must not adopt the ledger's fixtures a second time");
});

test("captureCreates suppresses already-handled and closed route races without hiding real errors", async () => {
  let registered;
  const context = {
    async route(_pattern, handler) {
      registered = handler;
    },
  };
  await captureCreates(context, []);

  // A non-mutating request racing with another route or page close must not reject with "Route is already handled!".
  await registered({
    request: () => ({method: () => "GET", url: () => `${resource}/folders/root`}),
    async continue() {
      throw new Error("route.continue: Route is already handled!");
    },
  });

  // Unexpected errors must still surface.
  await assert.rejects(() => registered({
    request: () => ({method: () => "GET", url: () => `${resource}/folders/root`}),
    async continue() {
      throw new Error("unexpected transport error");
    },
  }), /unexpected transport error/);

  // Same race guard when fulfill fires after target close.
  await registered({
    request: () => ({method: () => "POST", url: () => `${resource}/folders`, headers: () => ({})}),
    async fetch() {
      return {status: () => 201, async json() { return {"@id": `${resource}/folders/${uuid}`}; }};
    },
    async fulfill() {
      throw new Error("route.fulfill: Target page, context or browser has been closed");
    },
  });
});

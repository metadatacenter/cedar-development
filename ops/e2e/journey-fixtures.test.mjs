import {test} from "node:test";
import assert from "node:assert/strict";
import {searchUntilListed} from "./workspace-journey-fixtures.mjs";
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

// Workspace's Create Draft of a value constraint is a command whose reply names the successor. The
// capture route records it, and cleanup deletes it before the definition it was drafted from.
test("a value-constraint successor or create is recorded under its full identity", () => {
  const definition = `https://repo.metadatacenter.orgx/value-constraints/${uuid}`;
  assert.deepEqual(createdFixture("POST", `${resource}/command/create-draft-artifact`, 201, {"@id": definition}),
    {collection: "value-constraints", id: definition});
  assert.equal(createdFixture("POST", `${resource}/command/create-draft-artifact`, 409, {"@id": definition}), undefined);
  assert.deepEqual(fixtureAt(`${resource}/value-constraints/${uuid}?folder_id=x`), {collection: "value-constraints", id: definition});
  assert.deepEqual(createdFixture("PUT", `${resource}/value-constraints/${encodeURIComponent(definition)}`, 201, undefined),
    {collection: "value-constraints", id: definition});
  assert.equal(createdFixture("PUT", `${resource}/value-constraints/${uuid}`, 200, {"@id": definition}), undefined);
  assert.equal(fixtureAt(`${resource}/value-constraints/${uuid}/expand`), undefined);
  assert.equal(fixtureAt(`${resource}/value-constraints/${encodeURIComponent(full)}`), undefined);
});

test("a successful command reply naming a value constraint passes the capture route and is recorded once", async () => {
  let registered;
  const created = [];
  await captureCreates({ async route(_pattern, handler) { registered = handler; } }, created);
  const definition = `https://repo.metadatacenter.orgx/value-constraints/${uuid}`;
  let fulfilled = 0;
  const draft = () => ({
    request: () => ({method: () => "POST", url: () => `${resource}/command/create-draft-artifact`, headers: () => ({})}),
    async fetch() { return {status: () => 201, async json() { return {"@id": definition}; }}; },
    async fulfill() { fulfilled++; },
  });
  await registered(draft());
  await registered(draft());
  assert.equal(fulfilled, 2, "the page receives each reply");
  assert.deepEqual(created, [{collection: "value-constraints", id: definition}]);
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

// ── value constraints ────────────────────────────────────────────────────────

test("the value-constraint switch is on only at 1", async () => {
  const {optedIn, OPT_IN_VARIABLE} = await import("./value-constraint-fixtures.mjs");
  assert.equal(OPT_IN_VARIABLE, "CEDAR_VALUE_CONSTRAINT_JOURNEY");
  assert.equal(optedIn({[OPT_IN_VARIABLE]: "1"}), true);
  for (const value of [undefined, "", "0", "true"]) assert.equal(optedIn({[OPT_IN_VARIABLE]: value}), false, String(value));
});

test("the seeded definition and binding state the shared rules and the pinned version", async () => {
  const {bindingYaml, definitionYaml, RULES, VERSION} = await import("./value-constraint-fixtures.mjs");
  const definition = definitionYaml("Synthetic identifier");
  for (const line of ["type: value-constraint", "name: Synthetic identifier", "datatype: xsd:string",
    `minLength: ${RULES.minLength}`, `maxLength: ${RULES.maxLength}`, `regex: ${RULES.regex}`])
    assert.ok(definition.split("\n").includes(line), line);
  const id = "https://repo.metadatacenter.orgx/value-constraints/" + uuid;
  const binding = bindingYaml("Bound field", id).split("\n");
  for (const line of ["type: text-field", "name: Bound field", "constraint:", `  id: ${id}`, `  version: ${VERSION}`])
    assert.ok(binding.includes(line), line);
});

test("a field is bound only while it keeps both the reference and every materialized rule", async () => {
  const {isBound, RULES, VERSION} = await import("./value-constraint-fixtures.mjs");
  const id = "https://repo.metadatacenter.orgx/value-constraints/" + uuid;
  const field = {_valueConstraintRef: {id, version: VERSION}, _valueConstraints: {...RULES, requiredValue: false}};
  assert.equal(isBound(field, id), true);
  assert.equal(isBound(undefined, id), false);
  assert.equal(isBound({...field, _valueConstraintRef: undefined}, id), false, "the reference was dropped");
  assert.equal(isBound({...field, _valueConstraintRef: {id, version: "1.0.1"}}, id), false, "another version");
  assert.equal(isBound(field, id + "0"), false, "another definition");
  for (const rule of Object.keys(RULES)) {
    const rules = {...field._valueConstraints};
    delete rules[rule];
    assert.equal(isBound({...field, _valueConstraints: rules}, id), false, `${rule} was dropped`);
  }
});

test("seeding creates, publishes and binds in dependency order, recording each creation first", async () => {
  const {seedBoundField, VERSION, YAML} = await import("./value-constraint-fixtures.mjs");
  const constraintId = "https://repo.metadatacenter.orgx/value-constraints/" + uuid;
  const fieldId = "https://repo.metadatacenter.orgx/template-fields/" + uuid;
  const steps = [];
  const create = async (collection, path, body, contentType) => {
    steps.push(`create ${collection} ${path} ${contentType}`);
    assert.equal(contentType, YAML);
    return collection === "value-constraints"
      ? {status: 201, body: {"@id": constraintId}, headers: new Headers({etag: '"1"'})}
      : {status: 201, body: {"@id": fieldId, _valueConstraintRef: {id: constraintId, version: VERSION},
        _valueConstraints: {maxLength: 16}}, headers: new Headers()};
  };
  const call = async (auth, method, path, body, options) => {
    steps.push(`${method} ${path}`);
    if (method === "PATCH") {
      assert.deepEqual(body, {newVersion: VERSION});
      assert.equal(options.headers["If-Match"], '"1"', "publication is conditional on the created revision");
      return {status: 200};
    }
    return {status: 200, body: {"bibo:status": "bibo:published", "pav:version": VERSION}};
  };
  const checks = [];
  const result = await seedBoundField({call, enc: encodeURIComponent, auth: "u1", folderId: "f", create,
    names: {constraint: "C", field: "F"},
    expect: (what, response, ...allowed) => { checks.push(what); assert.ok(allowed.includes(response.status), what); return response; },
    ok: (condition, what) => { checks.push(what); assert.ok(condition, what); }});
  assert.deepEqual(result, {constraintId, fieldId, field: {"@id": fieldId,
    _valueConstraintRef: {id: constraintId, version: VERSION}, _valueConstraints: {maxLength: 16}}});
  const encoded = encodeURIComponent(constraintId);
  assert.deepEqual(steps, [
    "create value-constraints /value-constraints?folder_id=f application/yaml",
    `PATCH /value-constraints/${encoded}/publication`,
    `GET /value-constraints/${encoded}`,
    "create template-fields /template-fields?folder_id=f application/yaml",
  ]);
  assert.ok(checks.includes("The field refers to the definition"));
});

// Workspace's Create Draft, driven through a scripted page and server. The row menu's Create Draft opens the dialog, and
// the dialog's own sends the command Workspace sends. `status` and `named` decide the reply, and `stored` alters the successor read back.
function draftRig({status = 201, named = draftId => draftId, stored = {}} = {}) {
  const host = "https://repo.metadatacenter.orgx";
  const source = `${host}/value-constraints/${uuid}`;
  const sentId = `${host}/value-constraints/1f2e3d4c-5b6a-4978-8a9b-0c1d2e3f4a5b`;
  const name = "Draft source";
  const events = [], recorded = [], waiting = [];
  let chosen = 0;
  const submit = () => {
    const request = {method: () => "POST", url: () => "https://resource.metadatacenter.orgx/command/create-draft-artifact",
      postDataJSON: () => ({"@id": `value-constraints/${uuid}`, newVersion: "1.0.1", folderId: "folders/x",
        propagateSharing: true, newFolderName: null, draftId: sentId})};
    const response = {status: () => status, request: () => request,
      json: async () => (named(sentId) ? {"@id": named(sentId)} : {errorKey: "invalidData"})};
    for (const {kind, predicate, resolve} of waiting.splice(0))
      if (predicate(kind === "request" ? request : response)) resolve(kind === "request" ? request : response);
  };
  const locator = selector => ({
    waitFor: async options => { events.push(`wait ${selector}${options?.state ? ` ${options.state}` : ""}`); },
    locator: inner => locator(`${selector} ${inner}`),
    getByRole: (role, {name: label}) => ({click: async () => { events.push(`click ${label}`); if (label === "Create Draft" && chosen++) submit(); }}),
  });
  const wait = kind => predicate => new Promise(resolve => waiting.push({kind, predicate, resolve}));
  const page = {locator, waitForRequest: wait("request"), waitForResponse: wait("response")};
  const rules = {minLength: 6, maxLength: 16, regex: "^SP-[A-Z0-9]+$"};
  const call = async (_auth, method, path) => {
    events.push(`${method} ${path}`);
    if (path === `/value-constraints/${encodeURIComponent(sentId)}`) return {status: 200, body: {"@id": sentId,
      "bibo:status": "bibo:draft", "pav:version": "1.0.1", "pav:previousVersion": source, "schema:name": name,
      _valueConstraints: rules, ...stored}};
    if (path === `/value-constraints/${encodeURIComponent(source)}`)
      return {status: 200, body: {"@id": source, "bibo:status": "bibo:published", "pav:version": "1.0.0"}};
    if (path === `/value-constraints/${encodeURIComponent(sentId)}/versions`)
      return {status: 200, body: {resources: [{"@id": sentId}, {"@id": source}], totalCount: 2}};
    return {status: 404, body: {}};
  };
  const options = {call, enc: encodeURIComponent, auth: "u1", constraintId: source, name,
    record: fixture => recorded.push(fixture),
    expect: (what, response, ...allowed) => { assert.ok(allowed.includes(response.status), what); return response; },
    ok: (condition, what) => assert.ok(condition, what)};
  return {page, options, events, recorded, source, sentId};
}

test("Create Draft runs from the action menu, records the successor and checks what was stored", async () => {
  const {createDraftInWorkspace} = await import("./value-constraint-fixtures.mjs");
  const rig = draftRig();
  assert.equal(await createDraftInWorkspace(rig.page, rig.options), rig.sentId);
  assert.deepEqual(rig.recorded, [{collection: "value-constraints", id: rig.sentId}]);
  const encoded = encodeURIComponent(rig.sentId);
  assert.deepEqual(rig.events, [
    `wait tbody tr[data-resource-id="${rig.source}"]`, "click Actions for Draft source", "wait .resource-menu", "click Create Draft",
    'wait cedar-resource-dialog dialog .folder-scroll[aria-busy="false"]', "click Create Draft", "wait cedar-resource-dialog detached",
    `wait tbody tr[data-resource-id="${rig.sentId}"]`, `GET /value-constraints/${encoded}`,
    `GET /value-constraints/${encodeURIComponent(rig.source)}`, `GET /value-constraints/${encoded}/versions`,
  ]);
});

test("a Create Draft the server refuses or answers under another identity fails, leaving cleanup what was made", async () => {
  const {createDraftInWorkspace} = await import("./value-constraint-fixtures.mjs");
  // The deployment that refused a value-constraint draftId with 400 created nothing.
  const refused = draftRig({status: 400, named: () => undefined});
  await assert.rejects(createDraftInWorkspace(refused.page, refused.options), /Create Draft answers 201 Created, not 400/);
  assert.deepEqual(refused.recorded, []);
  // A successor minted under another identity is still removed.
  const other = `https://repo.metadatacenter.orgx/value-constraints/${"2".repeat(8)}-2222-4222-8222-${"2".repeat(12)}`;
  const minted = draftRig({named: () => other});
  await assert.rejects(createDraftInWorkspace(minted.page, minted.options), /takes the identity Workspace sent/);
  assert.deepEqual(minted.recorded, [{collection: "value-constraints", id: other}]);
  // An unknown outcome is recorded under the identity Workspace sent.
  const lost = draftRig({status: 503, named: () => undefined});
  await assert.rejects(createDraftInWorkspace(lost.page, lost.options), /not 503/);
  assert.deepEqual(lost.recorded, [{collection: "value-constraints", id: lost.sentId}]);
  // A stored successor that is not the draft of its source fails after it was recorded.
  for (const [stored, message] of [[{"pav:previousVersion": null}, /names its source/], [{"bibo:status": "bibo:published"}, /is a draft/],
    [{_valueConstraints: {minLength: 6}}, /carries its source's rules/]]) {
    const wrong = draftRig({stored});
    await assert.rejects(createDraftInWorkspace(wrong.page, wrong.options), message);
    assert.deepEqual(wrong.recorded, [{collection: "value-constraints", id: wrong.sentId}]);
  }
});

test("the value-constraint fixtures refuse a stack that is not local before any lookup", async () => {
  const {assertLocal} = await import("./value-constraint-fixtures.mjs");
  for (const address of ["https://workspace.example.org", "https://10.0.0.5", "https://metadatacenter.org"])
    await assert.rejects(assertLocal("Workspace", address), /not a loopback or local \.orgx address/, address);
});

test("a search retry follows the settled page when another lane removes the last row", async () => {
  for (const secondPage of [true, false]) {
    const clicks = [];
    let offset = 0, found = false, answer;
    const page = {
      url: () => "https://workspace.example/dashboard?search=unique&offset=" + offset,
      waitForResponse: predicate => new Promise(resolve => {
        answer = () => {
          assert.ok(predicate({url: () => "https://resource.example/search?q=unique",
            request: () => ({method: () => "GET"}), status: () => 200}));
          resolve();
        };
      }),
      getByRole: (_role, {name}) => ({
        fill: async query => assert.equal(query, "unique"),
        waitFor: async () => {},
        getAttribute: async () => "true",
        count: async () => 1,
        isDisabled: async () => clicks.length > 1,
        click: async () => {
          clicks.push(name);
          offset = name === "Next" && secondPage ? 50 : 0;
          found = clicks.length === 3;
          answer();
        },
      }),
      locator: () => ({
        waitFor: async () => {},
        filter: () => ({first: () => ({count: async () => Number(found)})}),
      }),
    };
    const result = await searchUntilListed(page, "a unique template", {query: "unique", tries: 2, delayMs: 0});
    assert.deepEqual(clicks, ["Search", "Next", secondPage ? "Search" : "Refresh workspace"]);
    assert.ok(result.done);
  }
});

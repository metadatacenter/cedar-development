// Standalone, opt-in acceptance journey for reusable value constraints in Workspace.
//
// The journey signs in through the real Keycloak, seeds one synthetic value constraint and one bound
// field through the resource server in a temporary folder of its own, and checks what Workspace shows
// for them: the folder row, its type, the absence of a Create action and of an editor link, and the
// information panel. A second test user confirms the definition stays private until granted. Deletion
// of the bound definition is refused. Cleanup removes only what this run created.
//
// It runs only against a loopback or local `.orgx` development stack and only when
// CEDAR_VALUE_CONSTRAINT_JOURNEY=1. The default smoke tiers leave it off.
//
//   CEDAR_VALUE_CONSTRAINT_JOURNEY=1 node value-constraint-journey.mjs
//
// Output reports counts, statuses and timings, never identities, names, tokens or response bodies.
import assert from "node:assert/strict";
import { lookup } from "node:dns/promises";
import { randomUUID } from "node:crypto";
import { env, exit } from "node:process";

const HOST = env.CEDAR_HOST ?? "metadatacenter.orgx";
const BASE = env.CEDAR_WORKSPACE_BASE ?? env.CEDAR_BASE ?? `https://workspace.${HOST}`;
const KEYCLOAK = env.CEDAR_KEYCLOAK_BASE
  ?? `http://${env.CEDAR_KEYCLOAK_HOST ?? "127.0.0.1"}:${env.CEDAR_KEYCLOAK_HTTP_PORT ?? "8080"}`;
const LOCAL_NAMES = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);

if (env.CEDAR_VALUE_CONSTRAINT_JOURNEY !== "1") {
  console.error("value-constraint journey: not enabled; set CEDAR_VALUE_CONSTRAINT_JOURNEY=1 to run it");
  exit(2);
}

/** Refuses every address that is neither loopback nor a local `.orgx` name resolving to loopback. */
async function assertLocal(label, address) {
  const host = new URL(address).hostname.replace(/^\[|\]$/g, "");
  if (!LOCAL_NAMES.has(host) && !host.endsWith(".orgx"))
    throw new Error(`${label} is not a loopback or local .orgx address; refusing to run`);
  const resolved = await lookup(host, { all: true });
  const loopback = a => a.family === 4 ? a.address.startsWith("127.") : a.address === "::1";
  if (!resolved.length || !resolved.every(loopback))
    throw new Error(`${label} does not resolve only to loopback; refusing to run`);
}

// Import the REST harness only after the opt-in check, since it relaxes TLS verification for the
// local CA as it loads.
const { actors, call, mutate, enc, RESOURCE, USER_SERVER } = await import("./rest/lib.mjs");
for (const [label, address] of [["Workspace", BASE], ["resource server", RESOURCE],
  ["user server", USER_SERVER], ["Keycloak", KEYCLOAK]]) await assertLocal(label, address);

const { chromium } = await import("playwright");
const { listing, signIn } = await import("./workspace-journey-fixtures.mjs");

const YAML = "application/yaml";
const VERSION = "1.0.0";
const tag = randomUUID().slice(0, 8);
const names = {
  folder: `Value constraint journey ${tag}`,
  constraint: `Synthetic identifier ${tag}`,
  field: `Synthetic bound field ${tag}`,
};
const created = [];
const statuses = new Map();
const timings = {};
let checks = 0;

const pathOf = (collection, id) => `/${collection}/${enc(id)}`;
const note = (what, response) => {
  const key = `${what}:${response.status}`;
  statuses.set(key, (statuses.get(key) ?? 0) + 1);
  return response;
};
const expect = (what, response, ...allowed) => {
  note(what, response);
  checks++;
  // A failure reports the status only. A body can carry identities or names.
  assert.ok(allowed.includes(response.status), `${what}: expected ${allowed.join(" or ")}, received ${response.status}`);
  return response;
};
const ok = (condition, what) => { checks++; assert.ok(condition, what); };
async function timed(phase, action) {
  const began = Date.now();
  try { return await action(); } finally { timings[phase] = Date.now() - began; }
}

/** Creates through the resource server and records the result for cleanup before anything else can fail. */
async function create(collection, auth, path, body, contentType) {
  const response = await call(auth, "POST", path, body, contentType ? { contentType } : {});
  if (response.status === 201 && response.body?.["@id"]) created.push({ collection, id: response.body["@id"] });
  expect(`create ${collection}`, response, 201);
  return response;
}

const { user1, user2 } = await timed("authenticate", actors);
let browser;
let failure;
let icon = "not-reached";
try {
  // ── seed ───────────────────────────────────────────────────────────────────
  const { folderId, constraintId, fieldId } = await timed("seed", async () => {
    const folder = await create("folders", user1.auth, "/folders", {
      folderId: user1.profile.homeFolderId, "schema:name": names.folder,
      "schema:description": "Isolated temporary value constraint journey fixtures",
    });
    const folderId = folder.body["@id"];
    const definition = [
      "type: value-constraint",
      `name: ${names.constraint}`,
      "description: Synthetic codes begin with SP- and contain uppercase letters or digits.",
      "datatype: xsd:string",
      "minLength: 6",
      "maxLength: 16",
      "regex: ^SP-[A-Z0-9]+$",
      "",
    ].join("\n");
    const draft = await create("value-constraints", user1.auth,
      `/value-constraints?folder_id=${enc(folderId)}`, definition, YAML);
    const constraintId = draft.body["@id"];
    ok(String(constraintId).includes("/value-constraints/"), "The created definition is a value constraint");
    const etag = draft.headers.get("etag");
    ok(Boolean(etag), "Creating a value constraint returns its revision");
    expect("publish value constraint", await call(user1.auth, "PATCH",
      pathOf("value-constraints", constraintId) + "/publication", { newVersion: VERSION },
      { headers: { "If-Match": etag } }), 200);
    const published = expect("read published", await call(user1.auth, "GET", pathOf("value-constraints", constraintId)), 200);
    ok(published.body?.["bibo:status"] === "bibo:published", "The definition is published");
    ok(published.body?.["pav:version"] === VERSION, "The definition carries the published version");

    const binding = [
      "type: text-field",
      `name: ${names.field}`,
      "description: Synthetic consumer of the journey's definition.",
      "constraint:",
      `  id: ${constraintId}`,
      `  version: ${VERSION}`,
      "",
    ].join("\n");
    const field = await create("template-fields", user1.auth,
      `/template-fields?folder_id=${enc(folderId)}`, binding, YAML);
    ok(field.body?._valueConstraintRef?.id === constraintId, "The field refers to the definition");
    ok(field.body?._valueConstraintRef?.version === VERSION, "The field pins the published version");
    ok(field.body?._valueConstraints?.maxLength === 16, "The field carries the published rules");
    return { folderId, constraintId, fieldId: field.body["@id"] };
  });

  // ── Workspace as the owner ─────────────────────────────────────────────────
  browser = await chromium.launch({ headless: !env.HEADED });
  const owner = await timed("sign-in", () => signIn(browser, BASE,
    env.CEDAR_FRONTEND_local_USER1_LOGIN || "test1@test.com",
    env.CEDAR_FRONTEND_local_USER1_PASSWORD || "test1"));
  const page = owner.page;
  // Workspace's livereload socket is not served on a local stack.
  await owner.context.route("**://*:35729/**", route => route.abort());

  icon = await timed("workspace", async () => {
    await listing(page, BASE, folderId);
    const row = page.locator(`tbody tr[data-resource-id="${constraintId}"]`);
    await row.waitFor();
    ok((await row.textContent()).includes(names.constraint), "Workspace lists the definition by name in its folder");
    await page.locator(`tbody tr[data-resource-id="${fieldId}"]`).waitFor();
    ok(await page.locator(`tbody tr[data-resource-id="${fieldId}"]`).getByText(names.field, { exact: true }).isVisible(),
      "Workspace lists the bound field beside it");

    const icon = row.locator('.resource-icon[data-type="value-constraint"] svg');
    const glyph = await icon.getAttribute("data-cedar-icon");
    ok(glyph === "field-multi-list" && await icon.isVisible(), "The row uses the shared list icon");
    ok((await row.locator(".sr-only").allTextContents()).some(text => text.trim() === "Value constraint"),
      "The row identifies its type as a value constraint");

    // A definition opens no editor. Workspace links only the artifacts an editor can open.
    const hrefs = await row.locator("a[href]").evaluateAll(links => links.map(link => link.getAttribute("href")));
    ok(!hrefs.some(href => /\/edit\/|designer|\/(?:templates|elements|fields|instances)\//i.test(href)),
      "The definition's row carries no editor link");

    // Inspecting: selecting the row shows the definition in the information panel.
    await row.locator("td").nth(1).click();
    const information = page.locator(".information");
    await information.filter({ hasText: names.constraint }).waitFor();
    await information.getByRole("tab", { name: "Details", exact: true }).waitFor();
    ok((await information.textContent()).includes("Value constraint"), "Information identifies the definition type");
    ok(await information.locator('h2 svg[data-cedar-icon="field-multi-list"]').isVisible(),
      "The information panel repeats the folder icon");

    // The action menu offers no editing action.
    await row.getByRole("button", { name: "Actions for " + names.constraint, exact: true }).click();
    const actions = page.locator(".resource-menu");
    await actions.waitFor();
    const labels = (await actions.getByRole("button").allTextContents()).map(label => label.trim());
    ok(labels.length > 0, "The definition offers an action menu");
    ok(!labels.some(label => /edit|designer/i.test(label)), "The action menu offers no editor");
    await page.keyboard.press("Escape");

    // New offers no way to create a value constraint.
    await page.getByRole("button", { name: "New", exact: true }).click();
    await page.getByRole("button", { name: "Folder", exact: true }).waitFor();
    const offered = await page.locator("button:visible, [role=menuitem]:visible").allTextContents();
    ok(!offered.some(label => /constraint/i.test(label)), "New offers no Create value constraint action");
    await page.keyboard.press("Escape");

    ok(owner.errors.length === 0, "Workspace raised no uncaught errors");
    return glyph;
  });
  await owner.context.close();

  // ── the second user ───────────────────────────────────────────────────────
  await timed("access", async () => {
    const definition = pathOf("value-constraints", constraintId);
    for (const suffix of ["", "/permissions", "/versions"]) {
      const hidden = expect("other user reads private", await call(user2.auth, "GET", definition + suffix), 403, 404);
      ok(!hidden.text.includes(names.constraint), "A refusal does not disclose the definition");
    }
    expect("other user lists private folder",
      await call(user2.auth, "GET", pathOf("folders", folderId) + "/contents"), 403, 404);

    const acl = definition + "/permissions";
    const grant = {
      owner: { "@id": user1.profile["@id"] },
      userPermissions: [{ user: { "@id": user2.profile["@id"] }, role: "viewer" }],
      groupPermissions: [],
    };
    expect("grant viewer", await mutate(user1.auth, "PUT", acl, grant), 200);
    const granted = expect("other user reads granted", await call(user2.auth, "GET", definition), 200);
    ok(granted.body?.["schema:name"] === names.constraint, "A viewer reads the granted definition");
    const yaml = expect("other user reads granted YAML", await call(user2.auth, "GET", definition, undefined, { accept: YAML }), 200);
    const scalar = key => yaml.text.split(/\r?\n/).find(line => line.startsWith(key + ":"))
      ?.slice(key.length + 1).trim().replace(/^(["'])(.*)\1$/, "$2");
    ok(yaml.headers.get("content-type")?.startsWith(YAML) && scalar("type") === "value-constraint"
      && scalar("status") === "published" && scalar("version") === VERSION && scalar("name") === names.constraint,
      "YAML names the published definition and version");
    expect("viewer changes access",
      await mutate(user2.auth, "PUT", acl, { ...grant, userPermissions: [] }, { etagAuth: user1.auth }), 403);
    expect("revoke viewer", await mutate(user1.auth, "PUT", acl, { ...grant, userPermissions: [] }), 200);
    for (const accept of ["application/json", YAML]) {
      const revoked = expect("other user reads revoked", await call(user2.auth, "GET", definition, undefined, { accept }), 403, 404);
      ok(!revoked.text.includes(names.constraint), "The revoked reader receives no definition");
    }
  });

  // ── deletion while bound ──────────────────────────────────────────────────
  await timed("deletion", async () => {
    const definition = pathOf("value-constraints", constraintId);
    const blocked = expect("delete bound definition", await mutate(user1.auth, "DELETE", definition), 409);
    ok(!blocked.text.includes(names.field) && !blocked.text.includes("/template-fields/"),
      "The refusal does not identify the referring field");
    expect("read after refusal", await call(user1.auth, "GET", definition), 200);
  });
} catch (error) {
  failure = error;
} finally {
  await browser?.close().catch(() => {});
  // Consumers before definitions, then the folder: the reverse of creation.
  const cleanupFailures = [];
  await timed("cleanup", async () => {
    for (const item of created.reverse()) {
      const path = pathOf(item.collection, item.id);
      const removed = note(`cleanup ${item.collection}`, await mutate(user1.auth, "DELETE", path));
      const gone = note(`verify cleanup ${item.collection}`, await call(user1.auth, "GET", path));
      if (![200, 204].includes(removed.status) || ![403, 404].includes(gone.status))
        cleanupFailures.push(`${item.collection} delete ${removed.status}, read ${gone.status}`);
    }
  });

  console.log(`value-constraint journey: ${failure || cleanupFailures.length ? "FAIL" : "PASS"}`);
  console.log(`  checks=${checks} created=${created.length} cleanupFailures=${cleanupFailures.length} icon=${icon}`);
  console.log(`  timingsMs ${Object.entries(timings).map(([k, v]) => `${k}=${v}`).join(" ")}`);
  console.log(`  statuses ${[...statuses].map(([k, v]) => `${k.replace(/\s+/g, "-")}x${v}`).join(" ")}`);
  if (failure) {
    // Playwright errors can contain the full selector, rendered page content or request URLs.
    const detail = failure.code === "ERR_ASSERTION" ? failure.message.split("\n")[0] : failure.name;
    console.error(`  failure in ${Object.keys(timings).filter(key => key !== "cleanup").at(-1)}: ${detail}`);
  }
  for (const message of cleanupFailures) console.error(`  cleanup: ${message}`);
  if (failure || cleanupFailures.length) exit(1);
}

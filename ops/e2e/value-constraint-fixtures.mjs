import { responseContractProblem } from './rest/response-contract.mjs';
// Fixtures and Workspace checks for reusable value constraints, shared by the standalone
// value-constraint-smoke.mjs and the registered value-constraint journey.
//
// The module imports neither the REST harness nor Playwright. The REST harness relaxes TLS
// verification as it loads, and the standalone smoke loads it only after its opt-in check, so each
// caller passes in the requests and assertions it uses.
import { lookup } from "node:dns/promises";
import { readFile } from "node:fs/promises";
import { isDeepStrictEqual } from "node:util";

/** The variable that enables both the standalone smoke and the journey. */
export const OPT_IN_VARIABLE = "CEDAR_VALUE_CONSTRAINT_JOURNEY";
export const optedIn = (environment = process.env) => environment[OPT_IN_VARIABLE] === "1";

export const YAML = "application/yaml";
export const VERSION = "1.0.0";
/** The version Workspace's Create Draft proposes for the successor of VERSION: the next patch. */
export const SUCCESSOR_VERSION = "1.0.1";
/** The datatype every definition these fixtures seed declares. */
export const DATATYPE = "xsd:string";
/** The rules the definition declares, which a bound field carries as its materialized projection. */
export const RULES = Object.freeze({ minLength: 6, maxLength: 16, regex: "^SP-[A-Z0-9]+$" });
/**
 * The rules a successor is published with. Each differs from its counterpart in RULES, so a field
 * that moved to the successor cannot be mistaken for one that kept its earlier snapshot.
 */
export const SUCCESSOR_RULES = Object.freeze({ minLength: 4, maxLength: 24, regex: "^SP-[A-Z0-9-]+$" });
const RULE_NAMES = Object.freeze(Object.keys(RULES));

const LOCAL_NAMES = new Set(["localhost", "127.0.0.1", "::1", "[::1]"]);

/** Refuses every address that is neither loopback nor a local `.orgx` name resolving to loopback. */
export async function assertLocal(label, address) {
  const host = new URL(address).hostname.replace(/^\[|\]$/g, "");
  if (!LOCAL_NAMES.has(host) && !host.endsWith(".orgx"))
    throw new Error(`${label} is not a loopback or local .orgx address; refusing to run`);
  const resolved = await lookup(host, { all: true });
  const loopback = a => a.family === 4 ? a.address.startsWith("127.") : a.address === "::1";
  if (!resolved.length || !resolved.every(loopback))
    throw new Error(`${label} does not resolve only to loopback; refusing to run`);
}

export const definitionYaml = (name, rules = RULES) => [
  "type: value-constraint",
  `name: ${name}`,
  "description: Synthetic codes begin with SP- and contain uppercase letters or digits.",
  `datatype: ${DATATYPE}`,
  `minLength: ${rules.minLength}`,
  `maxLength: ${rules.maxLength}`,
  `regex: ${rules.regex}`,
  "",
].join("\n");

export const bindingYaml = (name, constraintId, version = VERSION) => [
  "type: text-field",
  `name: ${name}`,
  "description: Synthetic consumer of the journey's definition.",
  "constraint:",
  `  id: ${constraintId}`,
  `  version: ${version}`,
  "",
].join("\n");

/** Whether an artifact, a definition or a field, states every one of `rules` with the same value. */
export const carriesRules = (artifact, rules = RULES) =>
  RULE_NAMES.every(rule => artifact?._valueConstraints?.[rule] === rules[rule]);

/** Whether a field, standalone or embedded, still refers to the definition and carries its rules. */
export const isBound = (field, constraintId, version = VERSION, rules = RULES) =>
  field?._valueConstraintRef?.id === constraintId && field?._valueConstraintRef?.version === version
  && carriesRules(field, rules);

/**
 * Seeds a value constraint named `name` in `folderId` and publishes it at VERSION. Answers its identity.
 *
 * `create(collection, path, body, contentType)` makes a resource and records it for cleanup before
 * anything else can fail. `expect(what, response, ...statuses)` asserts a status, `ok(condition, what)`
 * a condition, and `call` is the REST harness's request helper.
 */
export async function seedPublishedDefinition({ call, enc, auth, folderId, name, create, expect, ok }) {
  const definitionPath = id => `/value-constraints/${enc(id)}`;
  const draft = await create("value-constraints", `/value-constraints?folder_id=${enc(folderId)}`,
    definitionYaml(name), YAML);
  const constraintId = draft.body["@id"];
  ok(String(constraintId).includes("/value-constraints/"), "The created definition is a value constraint");
  const etag = draft.headers.get("etag");
  ok(Boolean(etag), "Creating a value constraint returns its revision");
  expect("publish value constraint", await call(auth, "PATCH", definitionPath(constraintId) + "/publication",
    { newVersion: VERSION }, { headers: { "If-Match": etag } }), 200);
  const published = expect("read published", await call(auth, "GET", definitionPath(constraintId)), 200);
  ok(published.body?.["bibo:status"] === "bibo:published", "The definition is published");
  ok(published.body?.["pav:version"] === VERSION, "The definition carries the published version");
  return constraintId;
}

/**
 * Seeds a published value constraint and one text field bound to it in `folderId`, with the
 * callbacks seedPublishedDefinition takes.
 */
export async function seedBoundField({ call, enc, auth, folderId, names, create, expect, ok }) {
  const constraintId = await seedPublishedDefinition({ call, enc, auth, folderId, name: names.constraint, create, expect, ok });

  const field = await create("template-fields", `/template-fields?folder_id=${enc(folderId)}`,
    bindingYaml(names.field, constraintId), YAML);
  ok(field.body?._valueConstraintRef?.id === constraintId, "The field refers to the definition");
  ok(field.body?._valueConstraintRef?.version === VERSION, "The field pins the published version");
  ok(field.body?._valueConstraints?.maxLength === RULES.maxLength, "The field carries the published rules");
  return { constraintId, fieldId: field.body["@id"], field: field.body };
}

/**
 * Checks what Workspace shows for a definition and its bound field in the folder listing already
 * open on `page`: both rows, the definition's icon, type, Designer link, Details datatype and
 * usage panel, full action menu, and New → Value constraint link. Answers the icon's glyph.
 */
export async function checkWorkspaceDefinition(page, { constraintId, fieldId, names, ok }) {
  const row = page.locator(`tbody tr[data-resource-id="${constraintId}"]`);
  await row.waitFor();
  ok((await row.textContent()).includes(names.constraint), "Workspace lists the definition by name in its folder");
  const fieldRow = page.locator(`tbody tr[data-resource-id="${fieldId}"]`);
  await fieldRow.waitFor();
  ok(await fieldRow.getByText(names.field, { exact: true }).isVisible(), "Workspace lists the bound field beside it");

  const icon = row.locator('.resource-icon[data-type="value-constraint"] svg');
  const glyph = await icon.getAttribute("data-cedar-icon");
  ok(glyph === "field-multi-list" && await icon.isVisible(), "The row uses the shared list icon");
  ok((await row.locator(".sr-only").allTextContents()).some(text => text.trim() === "Value constraint"),
    "The row identifies its type as a value constraint");

  // A definition row links directly to the value-constraint Designer editor.
  const hrefs = await row.locator("a[href]").evaluateAll(links => links.map(link => link.getAttribute("href")));
  ok(hrefs.some(href => /\/value-constraints\/edit\//i.test(href)),
    "The definition's row carries a Designer value-constraint editor link");

  // Selecting the row shows the definition, datatype, and reverse references in the information panel.
  await row.locator("td").nth(1).click();
  const information = page.locator(".information");
  await information.filter({ hasText: names.constraint }).waitFor();
  await information.getByRole("tab", { name: "Details", exact: true }).waitFor();
  ok((await information.textContent()).includes("Value constraint"), "Information identifies the definition type");
  ok(await information.locator('h2 svg[data-cedar-icon="field-multi-list"]').isVisible(),
    "The information panel repeats the folder icon");
  await information.locator(".vc-references").waitFor();
  ok((await information.textContent()).includes("Text"), "Information shows the value-constraint datatype");
  ok((await information.locator(".vc-references").textContent()).includes(names.field),
    "Information lists the bound field under Used by");

  // The action menu offers full Field-parity actions including Open and Create draft.
  await row.getByRole("button", { name: "Actions for " + names.constraint, exact: true }).click();
  const actions = page.locator(".resource-menu");
  await actions.waitFor();
  const labels = (await actions.getByRole("button").allTextContents()).map(label => label.trim());
  ok(labels.includes("Open"), "The action menu offers Open");
  ok(labels.includes("Create Draft"), "The action menu offers Create Draft");
  ok(labels.includes("Enable OpenView"), "The action menu offers Enable OpenView");
  await page.keyboard.press("Escape");

  // New offers Value constraint linking to Designer's /value-constraints/create route.
  await page.getByRole("button", { name: "New", exact: true }).click();
  const createLink = page.locator("#button-create-value-constraint");
  await createLink.waitFor();
  ok((await createLink.getAttribute("href"))?.includes("/value-constraints/create"),
    "New offers Create Value constraint linking to Designer");
  await page.keyboard.press("Escape");
  return glyph;
}

/** Whether a request is the Create Draft command Workspace sends. */
export const isDraftCommand = request => request.method() === "POST"
  && /\/command\/create-draft-artifact$/.test(new URL(request.url()).pathname);
const DEFINITION_IDENTITY = /\/value-constraints\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const lastSegment = id => String(id ?? "").split("/").at(-1);

/**
 * Creates a successor draft of the published definition `constraintId`, named `name`, from Workspace's
 * action menu in the folder listing already open on `page`, then checks what the server stored.
 * Workspace mints the successor's identity before it sends the command, as `draftId`, so a lost reply
 * can be settled by reading that identity. The reply must therefore name the identity Workspace sent.
 *
 * `record(fixture)` adds the successor to the caller's cleanup list as soon as an identity for it is
 * known, before any check can fail. Cleanup runs newest first, so it removes the successor before the
 * definition it was drafted from. `call`, `expect` and `ok` are as for seedPublishedDefinition. Answers
 * the successor's identity.
 */
export async function createDraftInWorkspace(page, { call, enc, auth, constraintId, name, record, expect, ok }) {
  const definitionPath = id => `/value-constraints/${enc(id)}`;
  const row = page.locator(`tbody tr[data-resource-id="${constraintId}"]`);
  await row.waitFor();
  await row.getByRole("button", { name: "Actions for " + name, exact: true }).click();
  const menu = page.locator(".resource-menu");
  await menu.waitFor();
  await menu.getByRole("button", { name: "Create Draft", exact: true }).click();
  // The dialog proposes the next patch, in the folder it was opened from, once its folder list has loaded.
  const dialog = page.locator("cedar-resource-dialog dialog");
  await dialog.locator('.folder-scroll[aria-busy="false"]').waitFor();
  const [request, response] = await Promise.all([
    page.waitForRequest(isDraftCommand),
    page.waitForResponse(answer => isDraftCommand(answer.request())),
    dialog.getByRole("button", { name: "Create Draft", exact: true }).click(),
  ]);
  const sent = request.postDataJSON() ?? {};
  const body = await response.json().catch(() => undefined);
  const named = typeof body?.["@id"] === "string" ? body["@id"] : undefined;
  // A server error leaves the outcome unknown, and the identity Workspace sent is the only one it can have.
  const uncertain = response.status() >= 500 && DEFINITION_IDENTITY.test(String(sent.draftId ?? ""));
  if (named || uncertain) record({ collection: "value-constraints", id: named ?? sent.draftId });
  ok(response.status() === 201, `Create Draft answers 201 Created, not ${response.status()}`);
  ok(lastSegment(sent["@id"]) === lastSegment(constraintId), "Create Draft names the published definition");
  ok(sent.newVersion === SUCCESSOR_VERSION, "Create Draft proposes the next patch version");
  ok(DEFINITION_IDENTITY.test(String(sent.draftId ?? "")), "Workspace sends a value-constraint identity of its choosing as draftId");
  ok(named === sent.draftId, "The successor takes the identity Workspace sent");

  // The dialog closes, and the reloaded listing shows the successor beside its source.
  await page.locator("cedar-resource-dialog").waitFor({ state: "detached" });
  await page.locator(`tbody tr[data-resource-id="${named}"]`).waitFor();

  const stored = expect("read the successor", await call(auth, "GET", definitionPath(named)), 200);
  ok(stored.body?.["bibo:status"] === "bibo:draft", "The successor is a draft");
  ok(stored.body?.["pav:version"] === SUCCESSOR_VERSION, "The successor carries the proposed version");
  ok(stored.body?.["pav:previousVersion"] === constraintId, "The successor names its source as its previous version");
  ok(stored.body?.["schema:name"] === name, "The successor keeps its source's name");
  ok(carriesRules(stored.body), "The successor carries its source's rules");
  const source = expect("read the source", await call(auth, "GET", definitionPath(constraintId)), 200);
  ok(source.body?.["bibo:status"] === "bibo:published" && source.body?.["pav:version"] === VERSION,
    "The source stays published at its version");
  const history = expect("read the successor's history", await call(auth, "GET", definitionPath(named) + "/versions"), 200);
  const revisions = (history.body?.resources ?? []).map(entry => entry?.["@id"]);
  ok(revisions.length === 2 && revisions[0] === named && revisions[1] === constraintId,
    "The version history lists the successor, then its source");
  return named;
}

// ── a successor with different rules ─────────────────────────────────────────

const pathOf = (enc, id) => `/value-constraints/${enc(id)}`;
const revision = response => response.headers?.get("etag");

/**
 * Drafts a successor of the published definition `sourceId` in `folderId` and answers its identity.
 * The draft keeps its source's name and rules until publishSuccessor changes and publishes it.
 *
 * A journey drafts the successor before it creates the field that will later move to it. Cleanup
 * runs newest first, so it then removes the field before the successor, which the server refuses
 * to delete while a field is bound to it. `create` and `ok` are as for seedPublishedDefinition.
 */
export async function draftSuccessor({ folderId, sourceId, create, ok }) {
  const drafted = await create("value-constraints", "/command/create-draft-artifact",
    { "@id": sourceId, newVersion: SUCCESSOR_VERSION, folderId, propagateSharing: true, newFolderName: null });
  const successorId = drafted.body?.["@id"];
  ok(DEFINITION_IDENTITY.test(String(successorId ?? "")) && successorId !== sourceId,
    "The successor draft takes a value-constraint identity of its own");
  return successorId;
}

/**
 * Gives the successor draft `successorId` the rules in `rules`, publishes it at SUCCESSOR_VERSION and
 * answers the published definition. The source `sourceId` must keep its version and its rules, and
 * its version history must list both published revisions, the successor first. Designer reads that
 * history to offer a bound field another version.
 */
export async function publishSuccessor({ call, enc, auth, successorId, sourceId, rules = SUCCESSOR_RULES, expect, ok }) {
  const path = pathOf(enc, successorId);
  const draft = expect("read the successor draft", await call(auth, "GET", path), 200);
  ok(draft.body?.["bibo:status"] === "bibo:draft" && draft.body?.["pav:previousVersion"] === sourceId,
    "The successor is still a draft of its source");
  ok(carriesRules(draft.body), "The successor draft starts from its source's rules");
  ok(RULE_NAMES.every(rule => rules[rule] !== RULES[rule]), "Every rule of the successor differs from its source's");
  expect("change the successor's rules", await call(auth, "PUT", path,
    { ...draft.body, _valueConstraints: { ...draft.body._valueConstraints, ...rules } },
    { headers: { "If-Match": revision(draft) } }), 200);
  const changed = expect("read the changed successor", await call(auth, "GET", path), 200);
  expect("publish the successor", await call(auth, "PATCH", path + "/publication",
    { newVersion: SUCCESSOR_VERSION }, { headers: { "If-Match": revision(changed) } }), 200);
  const published = expect("read the published successor", await call(auth, "GET", path), 200);
  ok(published.body?.["bibo:status"] === "bibo:published" && published.body?.["pav:version"] === SUCCESSOR_VERSION,
    "The successor is published at the next patch version");
  ok(carriesRules(published.body, rules), "The published successor carries the changed rules");
  const source = expect("read the source", await call(auth, "GET", pathOf(enc, sourceId)), 200);
  ok(source.body?.["bibo:status"] === "bibo:published" && source.body?.["pav:version"] === VERSION
    && carriesRules(source.body), "The source keeps its version and its rules");
  const history = expect("read the source's history", await call(auth, "GET", pathOf(enc, sourceId) + "/versions"), 200);
  const historyProblem = responseContractProblem("definitionHistory", history);
  ok(!historyProblem, "Version history: " + historyProblem);
  const revisions = (history.body?.resources ?? []).map(entry =>
    [entry?.["@id"], entry?.["pav:version"], entry?.["bibo:status"]]);
  ok(isDeepStrictEqual(revisions, [[successorId, SUCCESSOR_VERSION, "bibo:published"], [sourceId, VERSION, "bibo:published"]]),
    "The source's version history lists the published successor, then the source");
  return published.body;
}

/** The identities of the artifacts that use the definition `constraintId`, as its reverse references list them. */
export async function usesOf({ call, enc, auth, constraintId, expect, ok }) {
  const answer = expect("read the definition's uses", await call(auth, "GET", pathOf(enc, constraintId) + "/references"), 200);
  const problem = responseContractProblem("definitionReferences", answer);
  ok(!problem, "Reverse references: " + problem);
  const uses = (answer.body?.references ?? []).map(use => use?.["@id"]);
  ok(answer.body?.totalCount === uses.length && answer.body?.restrictedCount === 0,
    "The definition's uses are all listed, none withheld");
  return uses;
}

// ── Designer's binding controls ──────────────────────────────────────────────

/**
 * The search Designer's host sends for the picker of a text field, as a resource-server path. The
 * host asks for published value constraints of the datatype a text field can bind, 25 at a time.
 */
export const pickerSearchPath = query => "/search?" + new URLSearchParams({
  q: query, resource_types: "value-constraint", publication_status: "bibo:published", limit: "25", offset: "0",
  datatype: DATATYPE,
});

/** Whether a response answers the picker's search for `query`. */
export const answersPickerSearch = query => response => {
  const url = new URL(response.url());
  return response.request().method() === "GET" && url.pathname.endsWith("/search")
    && url.searchParams.get("q") === query && url.searchParams.get("resource_types") === "value-constraint";
};

/**
 * Waits until the search the picker sends for `name` lists the published definition `constraintId` at
 * `version`. The search index follows a publication after the write has returned, so a picker opened
 * at once can predate it. `poll` is the REST harness's poll(), which repeats the search until it lists
 * the definition. The picker is then opened once, on an index that holds what it must offer.
 */
export async function awaitPickerCandidate({ call, poll, auth, name, constraintId, version = VERSION, ok }) {
  let status;
  const outcome = await poll(async () => {
    const answer = await call(auth, "GET", pickerSearchPath(name));
    status = answer.status;
    const listed = (answer.body?.resources ?? []).find(row => row?.["@id"] === constraintId);
    return { done: answer.status === 200 && listed?.resourceType === "value-constraint"
      && listed["bibo:status"] === "bibo:published" && listed["pav:version"] === version };
  }, { tries: 31, delayMs: 1000 });
  ok(outcome.done, `The picker's search lists the published definition; ${outcome.attempts} searches did not, the last answering ${status}`);
}

const PICKER = "dialog.vc-bind-picker-dialog";
const VERSIONS = "dialog.vc-version-picker-dialog";
const USE_PUBLISHED = "Use published value constraint…";
const exactly = text => new RegExp("^\\s*" + String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\s*$");

/** The card Designer's Constraint tab shows for a bound field, found by the setting it represents. */
export const bindingCard = page => page.locator('[data-setting="valueConstraintBinding"]');

/** Waits until the binding card names the definition `name` at `version`. */
export async function shownBinding(page, { name, version }) {
  const card = bindingCard(page);
  await card.locator(".vc-identity-name").filter({ hasText: exactly(name) }).waitFor();
  await card.locator(".vc-identity-version").filter({ hasText: exactly(version) }).waitFor();
}

/** Waits until the Constraint tab shows no binding and offers to choose a published value constraint. */
export async function shownUnbound(page) {
  await bindingCard(page).waitFor({ state: "detached" });
  await page.getByRole("button", { name: USE_PUBLISHED, exact: true }).waitFor();
}

/** What shownRules answers for a text field carrying `rules`. A rule left out is shown blank. */
export const rulesAsShown = (rules, editable) => Object.fromEntries(RULE_NAMES.map(rule =>
  [rule, { value: rules[rule] === undefined ? "" : String(rules[rule]), editable }]));

/** What Designer's open Constraint tab shows of a text field's rules: each value, and whether it can be edited. */
export async function shownRules(page) {
  const shown = {};
  for (const rule of RULE_NAMES) {
    const input = page.locator(`input[data-setting="${rule}"]`);
    shown[rule] = { value: await input.inputValue(), editable: await input.isEditable() };
  }
  return shown;
}

/**
 * Waits until the open Constraint tab shows `rules`, every one editable or every one locked. Designer
 * writes a changed rule into its inputs after it has drawn the binding, so the inputs are read until
 * they agree. `poll` is the REST harness's poll(), and `what` names the state for a failure.
 */
export async function awaitShownRules(page, { rules, editable, poll, ok, what }) {
  const expected = rulesAsShown(rules, editable);
  let shown;
  const outcome = await poll(async () => {
    shown = await shownRules(page);
    return { done: isDeepStrictEqual(shown, expected) };
  }, { tries: 101, delayMs: 100 });
  ok(outcome.done, `${what}: the Constraint tab shows ${JSON.stringify(shown)}, not ${JSON.stringify(expected)}`);
}

/**
 * Binds the unbound field whose Constraint tab is open on `page` to the published definition `name`
 * at `version`, through the picker dialog. The picker must offer the definition exactly once, at
 * that version: a draft successor of the same name is not a result.
 */
export async function pickerCandidate(page, { name, version = VERSION, ok }) {
  ok(await bindingCard(page).count() === 0, "The field shows no binding before one is chosen");
  await page.getByRole("button", { name: USE_PUBLISHED, exact: true }).click();
  const dialog = page.locator(PICKER + "[open]");
  await dialog.waitFor();
  // The picker searches once typing pauses, and its rows are those of that search's answer.
  const [answer] = await Promise.all([
    page.waitForResponse(answersPickerSearch(name)),
    dialog.getByRole("searchbox", { name: "Search published value constraints", exact: true }).fill(name),
  ]);
  ok(answer.status() === 200, `The picker's search answers 200, not ${answer.status()}`);
  const candidates = dialog.locator(".vc-candidate-row").filter({ hasText: name });
  await candidates.first().waitFor();
  ok(await candidates.count() === 1, "The picker offers the definition once, and no draft of the same name");
  const badges = (await candidates.locator(".vc-badge").allTextContents()).map(text => text.trim());
  ok(badges.includes("Version " + version) && (badges.includes("Text") || badges.includes(DATATYPE)),
    "The picker states the version and the datatype of the definition it offers");
  return candidates;
}

export async function bindInPicker(page, { name, version = VERSION, ok }) {
  const candidates = await pickerCandidate(page, { name, version, ok });
  await candidates.click();
  await page.locator(PICKER).getByRole("button", { name: "Done", exact: true }).click();
  await page.locator(PICKER).waitFor({ state: "detached" });
  await shownBinding(page, { name, version });
}

/**
 * Moves the bound field whose Constraint tab is open on `page` from the revision at `from` to the one
 * at `to`, through the version dialog. The dialog must list exactly those two published revisions,
 * mark the bound one as current and offer the switch for the other only.
 */
export async function changeBoundVersion(page, { name, from = VERSION, to = SUCCESSOR_VERSION, ok }) {
  await bindingCard(page).getByRole("button", { name: "Change version…", exact: true }).click();
  const dialog = page.locator(VERSIONS + "[open]");
  const rows = dialog.locator(".vc-candidate-row");
  const row = version => rows.filter({ hasText: "Version " + version });
  await row(to).waitFor();
  ok(await rows.count() === 2 && await row(from).count() === 1, "The version dialog lists the two published revisions");
  ok((await row(from).textContent()).includes("Current")
    && await row(from).getByRole("button", { name: "Use version", exact: true }).count() === 0,
    "The version dialog marks the bound revision as current and offers no switch to it");
  await row(to).getByRole("button", { name: "Use version", exact: true }).click();
  await page.locator(VERSIONS).waitFor({ state: "detached" });
  await shownBinding(page, { name, version: to });
}

/** Detaches the bound field whose Constraint tab is open on `page`, confirming the detachment Designer asks about. */
export async function detachBinding(page) {
  await bindingCard(page).getByRole("button", { name: "Detach", exact: true }).click();
  await page.getByRole("button", { name: "Detach binding", exact: true }).click();
  await shownUnbound(page);
}

// ── downloads ────────────────────────────────────────────────────────────────

/**
 * Runs a gesture that starts a download on `page`, and answers the file's suggested name and its
 * text once the browser has saved it. A download the browser abandons fails with its reason.
 */
export async function downloaded(page, gesture) {
  const [download] = await Promise.all([page.waitForEvent("download"), gesture()]);
  const failure = await download.failure();
  if (failure) throw new Error(`The download of ${download.suggestedFilename()} failed: ${failure}`);
  return { name: download.suggestedFilename(), text: await readFile(await download.path(), "utf8") };
}

/** Checks that a downloaded JSON file is the definition: its identity, name, version, status and every rule. */
export function checkJsonDownload({ name, text }, definition, { ok }) {
  ok(/\.json$/.test(name), "The JSON download is named as a .json file");
  let document;
  try { document = JSON.parse(text); } catch { /* reported by the check below */ }
  ok(document !== null && typeof document === "object", "The JSON download is a JSON document");
  for (const key of ["@id", "schema:name", "pav:version", "bibo:status"])
    ok(document[key] === definition[key], `The JSON download states the definition's ${key}`);
  ok(isDeepStrictEqual(document._valueConstraints, definition._valueConstraints),
    "The JSON download states exactly the definition's rules");
}

/**
 * Checks that a downloaded YAML file states the definition: its type, name, identity, version, status,
 * datatype and every rule, each once and at the top level. `scalar(text, key)` reads one top-level
 * scalar, unquoted, and fails on a repeated key.
 */
export function checkYamlDownload({ name, text }, definition, { scalar, ok }) {
  ok(/\.yaml$/.test(name), "The YAML download is named as a .yaml file");
  const rules = definition._valueConstraints ?? {};
  const expected = {
    type: "value-constraint", name: definition["schema:name"], id: definition["@id"],
    status: String(definition["bibo:status"]).replace(/^bibo:/, ""), version: definition["pav:version"],
    datatype: rules.datatype, ...Object.fromEntries(RULE_NAMES.map(rule => [rule, String(rules[rule])])),
  };
  for (const [key, value] of Object.entries(expected))
    ok(scalar(text, key) === value, `The YAML download states the definition's ${key}`);
}

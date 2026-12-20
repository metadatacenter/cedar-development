// Fixtures and Workspace checks for reusable value constraints, shared by the standalone
// value-constraint-smoke.mjs and the registered value-constraint journey.
//
// The module imports neither the REST harness nor Playwright. The REST harness relaxes TLS
// verification as it loads, and the standalone smoke loads it only after its opt-in check, so each
// caller passes in the requests and assertions it uses.
import { lookup } from "node:dns/promises";

/** The variable that enables both the standalone smoke and the journey. */
export const OPT_IN_VARIABLE = "CEDAR_VALUE_CONSTRAINT_JOURNEY";
export const optedIn = (environment = process.env) => environment[OPT_IN_VARIABLE] === "1";

export const YAML = "application/yaml";
export const VERSION = "1.0.0";
/** The version Workspace's Create Draft proposes for the successor of VERSION: the next patch. */
export const SUCCESSOR_VERSION = "1.0.1";
/** The rules the definition declares, which a bound field carries as its materialized projection. */
export const RULES = Object.freeze({ minLength: 6, maxLength: 16, regex: "^SP-[A-Z0-9]+$" });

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

export const definitionYaml = name => [
  "type: value-constraint",
  `name: ${name}`,
  "description: Synthetic codes begin with SP- and contain uppercase letters or digits.",
  "datatype: xsd:string",
  `minLength: ${RULES.minLength}`,
  `maxLength: ${RULES.maxLength}`,
  `regex: ${RULES.regex}`,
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

/** Whether a field, standalone or embedded, still refers to the definition and carries its rules. */
export const isBound = (field, constraintId, version = VERSION) =>
  field?._valueConstraintRef?.id === constraintId && field?._valueConstraintRef?.version === version
  && field?._valueConstraints?.minLength === RULES.minLength && field?._valueConstraints?.maxLength === RULES.maxLength
  && field?._valueConstraints?.regex === RULES.regex;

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
  ok(labels.includes("Enable Openview"), "The action menu offers Enable Openview");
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
    dialog.getByRole("button", { name: "Ok", exact: true }).click(),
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
  ok(stored.body?._valueConstraints?.minLength === RULES.minLength && stored.body?._valueConstraints?.maxLength === RULES.maxLength
    && stored.body?._valueConstraints?.regex === RULES.regex, "The successor carries its source's rules");
  const source = expect("read the source", await call(auth, "GET", definitionPath(constraintId)), 200);
  ok(source.body?.["bibo:status"] === "bibo:published" && source.body?.["pav:version"] === VERSION,
    "The source stays published at its version");
  const history = expect("read the successor's history", await call(auth, "GET", definitionPath(named) + "/versions"), 200);
  const revisions = (history.body?.resources ?? []).map(entry => entry?.["@id"]);
  ok(revisions.length === 2 && revisions[0] === named && revisions[1] === constraintId,
    "The version history lists the successor, then its source");
  return named;
}

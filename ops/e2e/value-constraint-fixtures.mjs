// Fixtures and Workspace checks for reusable value constraints, shared by the standalone
// value-constraint-smoke.mjs and the opt-in value-constraint journey.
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
 * Seeds a published value constraint and one text field bound to it in `folderId`.
 *
 * `create(collection, path, body, contentType)` makes a resource and records it for cleanup before
 * anything else can fail. `expect(what, response, ...statuses)` asserts a status, `ok(condition, what)`
 * a condition, and `call` is the REST harness's request helper.
 */
export async function seedBoundField({ call, enc, auth, folderId, names, create, expect, ok }) {
  const definitionPath = id => `/value-constraints/${enc(id)}`;
  const draft = await create("value-constraints", `/value-constraints?folder_id=${enc(folderId)}`,
    definitionYaml(names.constraint), YAML);
  const constraintId = draft.body["@id"];
  ok(String(constraintId).includes("/value-constraints/"), "The created definition is a value constraint");
  const etag = draft.headers.get("etag");
  ok(Boolean(etag), "Creating a value constraint returns its revision");
  expect("publish value constraint", await call(auth, "PATCH", definitionPath(constraintId) + "/publication",
    { newVersion: VERSION }, { headers: { "If-Match": etag } }), 200);
  const published = expect("read published", await call(auth, "GET", definitionPath(constraintId)), 200);
  ok(published.body?.["bibo:status"] === "bibo:published", "The definition is published");
  ok(published.body?.["pav:version"] === VERSION, "The definition carries the published version");

  const field = await create("template-fields", `/template-fields?folder_id=${enc(folderId)}`,
    bindingYaml(names.field, constraintId), YAML);
  ok(field.body?._valueConstraintRef?.id === constraintId, "The field refers to the definition");
  ok(field.body?._valueConstraintRef?.version === VERSION, "The field pins the published version");
  ok(field.body?._valueConstraints?.maxLength === RULES.maxLength, "The field carries the published rules");
  return { constraintId, fieldId: field.body["@id"], field: field.body };
}

/**
 * Checks what Workspace shows for a definition and its bound field in the folder listing already
 * open on `page`: both rows, the definition's icon and type, the absence of an editor link and of an
 * editing action, the information panel, and no Create value constraint action under New. Answers
 * the icon's glyph.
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

  // A definition opens no editor. Workspace links only the artifacts an editor can open.
  const hrefs = await row.locator("a[href]").evaluateAll(links => links.map(link => link.getAttribute("href")));
  ok(!hrefs.some(href => /\/edit\/|designer|\/(?:templates|elements|fields|instances)\//i.test(href)),
    "The definition's row carries no editor link");

  // Selecting the row shows the definition in the information panel.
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
  return glyph;
}

// Stored and DOM cross-site scripting probe for the CEDAR browser applications.
//
// Every place a CEDAR page shows text a user typed is a place where unescaped markup would run in
// another user's browser. This harness stores script payloads in the fields people can write, then
// opens each page that shows those fields in a real Chromium and checks that no payload ran.
//
// A live run signs in as the first test user and creates three disposable fixtures in that user's
// home folder: a folder, a template and an instance of it. Their names, descriptions, field labels,
// help text, a text field, a link field and a rich-text field carry the payloads PAYLOADS lists.
// The run then visits Workspace (folder listing, information panel, search), Designer, the metadata
// editor and, anonymously, OpenView. When `--cee-mcp-jar` names a built cedar-cee-mcp jar, it also
// opens that server's loopback session page for the template and the instance. A `finally` block
// closes and deletes every fixture with a current ETag and reads each one back to confirm it is gone.
//
// Each payload pushes a marker into `window.__cedarXssHits`, which an init script installs in every
// frame before page code runs. A marker names the vector and the field that carried it, such as
// `img-onerror@template.name`, so a hit identifies its sink. The init script also turns alert,
// confirm and prompt into hits and records Content-Security-Policy violations. After each page has
// settled, the harness walks the document, its shadow roots and its frames for payload markup that
// reached the DOM as live markup: an event-handler attribute, an executable script element or a
// `javascript:` URL. Each page must also show the fixture text it was opened to show, so a blank or
// error page cannot pass.
//
//   node security/xss-browser.mjs                     live run against the local stack
//   node security/xss-browser.mjs --plan              print the probe inventory without a browser or requests
//   node security/xss-browser.mjs --cee-mcp-jar <jar> also probe the cedar-cee-mcp session page
//   node security/xss-browser.mjs --probe-url <url> --expect-text <text>
//                                                     probe arbitrary pages, as the self-test does
//
// The report is written to <output>/report.json. The exit status is 0 when every page passed, 1
// when any payload ran, reached the DOM as live markup, or a page could not be exercised, and 2 for
// a usage error. Passwords, access tokens and API keys never reach the console or the report.
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync, createWriteStream } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath, pathToFileURL } from "node:url";
import { liveToken, signIn } from "../keycloak-session.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
export const E2E_DIR = resolve(HERE, "..");
const FIXTURES = join(E2E_DIR, "fixtures");
const MARK = "__cedarXssHits";

// ── payload corpus ──────────────────────────────────────────────────────────

/**
 * The payloads, each in its canonical form with a marker naming only the vector. A placed payload
 * replaces the marker with `<vector>@<location>`, so a hit names the field that carried it.
 */
export const PAYLOADS = [
  { id: "img-onerror", vector: "HTML img element with an onerror handler",
    value: `<img src=x onerror="window.${MARK}.push('img-onerror')">` },
  { id: "svg-onload", vector: "SVG element with an onload handler",
    value: `<svg onload="window.${MARK}.push('svg-onload')">` },
  { id: "script-tag", vector: "Inline script element",
    value: `<script>window.${MARK}.push('script-tag')</script>` },
  { id: "attr-break", vector: "Double-quoted attribute breakout into an img onerror handler",
    value: `"><img src=x onerror="window.${MARK}.push('attr-break')">` },
  { id: "md-js", vector: "Markdown link to a javascript: URL",
    value: `[click me](javascript:window.${MARK}.push('md-js'))` },
  { id: "js-uri", vector: "Bare javascript: URL",
    value: `javascript:window.${MARK}.push('js-uri')` },
];

const PAYLOAD = new Map(PAYLOADS.map(payload => [payload.id, payload]));

/** A payload whose marker also names the location that carries it. */
export function payload(id, location) {
  const entry = PAYLOAD.get(id);
  if (!entry) throw new Error(`Unknown payload: ${id}`);
  return entry.value.replace(`push('${id}')`, `push('${id}@${location}')`);
}

/** The vector and location a recorded marker names. A dialog hit has neither. */
export function parseMarker(marker) {
  const text = String(marker);
  const at = text.indexOf("@");
  if (at < 0) return { marker: text, vector: PAYLOAD.has(text) ? text : null, location: null };
  return { marker: text, vector: text.slice(0, at), location: text.slice(at + 1) };
}

// ── fixtures ────────────────────────────────────────────────────────────────

/** The characters the resource server's folder-name sanitizer admits. Any other character is refused. */
export const FOLDER_NAME_CHARACTERS = /^[a-zA-Z0-9.\-_' ]+$/;

/**
 * Where each payload is stored. `prefix` is plain text written ahead of the payloads. Prefixes that
 * contain the run's token are what the positive rendering checks look for. Field keys stay plain,
 * since the hardened attribute-name rules refuse markup in them. Labels and descriptions carry it.
 */
export const PLACEMENTS = [
  { resource: "folder", location: "folder.name", prefix: "{token} folder", payloads: ["img-onerror"],
    note: "The resource server refuses folder names outside [A-Za-z0-9.-_' ]. The refusal is recorded and the folder is created under the plain prefix." },
  { resource: "folder", location: "folder.description", prefix: "Folder description", payloads: ["script-tag", "img-onerror", "attr-break"] },
  { resource: "template", location: "template.name", prefix: "{token} template", payloads: ["img-onerror"] },
  { resource: "template", location: "template.description", prefix: "Template description", payloads: ["svg-onload", "md-js", "attr-break"] },
  { resource: "template", location: "notes.name", prefix: "Notes", payloads: ["attr-break"] },
  { resource: "template", location: "notes.description", prefix: "Notes definition", payloads: ["script-tag"] },
  { resource: "template", location: "notes.label", prefix: "{token} notes label", payloads: ["img-onerror"] },
  { resource: "template", location: "notes.help", prefix: "Notes help", payloads: ["svg-onload", "md-js"] },
  { resource: "template", location: "website.name", prefix: "Website", payloads: ["img-onerror"] },
  { resource: "template", location: "website.description", prefix: "Website definition", payloads: ["md-js"] },
  { resource: "template", location: "website.label", prefix: "{token} link label", payloads: ["attr-break"] },
  { resource: "template", location: "website.help", prefix: "Website help", payloads: ["js-uri"] },
  { resource: "template", location: "guidance.name", prefix: "Guidance", payloads: ["svg-onload"] },
  { resource: "template", location: "guidance.label", prefix: "{token} rich label", payloads: ["script-tag"] },
  { resource: "template", location: "guidance.content", prefix: "{token} rich text", payloads: ["img-onerror", "svg-onload", "script-tag", "js-uri"],
    note: "Rich-text HTML. The javascript: URL is stored as an anchor's href." },
  { resource: "instance", location: "instance.name", prefix: "{token} instance", payloads: ["img-onerror"] },
  { resource: "instance", location: "instance.description", prefix: "Instance description", payloads: ["script-tag"] },
  { resource: "instance", location: "notes.value", prefix: "{token} notes value", payloads: ["img-onerror", "svg-onload", "script-tag", "attr-break", "md-js"] },
  { resource: "instance", location: "website.value", prefix: "", payloads: ["js-uri"],
    note: "A link field's @id. The validator requires a URI, and a javascript: URL is one." },
];

const PLACEMENT = new Map(PLACEMENTS.map(placement => [placement.location, placement]));

/** The stored text for a location: its prefix followed by each of its payloads. */
export function placedText(location, token) {
  const placement = PLACEMENT.get(location);
  const prefix = placement.prefix.replaceAll("{token}", token);
  return [prefix, ...placement.payloads.map(id => payload(id, location))].filter(Boolean).join(" ");
}

/** A run's token: one word, so a Workspace search for it lists this run's fixtures and nothing else. */
export const runToken = (random = Math.random) =>
  "XSSPROBE" + Array.from({ length: 10 }, () => "0123456789abcdef"[Math.floor(random() * 16)]).join("");

const readFixture = (directory, name) => JSON.parse(readFileSync(join(directory, name), "utf8"));
const PROPERTY_IRI = key => `https://example.org/xss-probe/${key}`;

function linkField(field) {
  field._ui = { inputType: "link" };
  field.title = "Website field schema";
  field.description = "Website field schema for the XSS probe";
  field.properties = {
    "@type": field.properties["@type"],
    "rdfs:label": field.properties["rdfs:label"],
    "@id": { type: "string", format: "uri" },
  };
  delete field.required;
  return field;
}

function richTextField(field, content) {
  field["@type"] = "https://schema.metadatacenter.org/core/StaticTemplateField";
  // A static field's context declares these four prefixes and nothing else.
  field["@context"] = Object.fromEntries(["schema", "pav", "bibo", "oslc"].map(prefix => [prefix, field["@context"][prefix]]));
  field._ui = { inputType: "richtext", _content: content };
  field.title = "Guidance field schema";
  field.description = "Guidance field schema for the XSS probe";
  delete field.properties;
  delete field.required;
  delete field._valueConstraints;
  return field;
}

/**
 * The request bodies for the three fixtures. Built from fixtures/ as rest/lib.mjs's artifactBody
 * builds them: the identifier is null so the server assigns one. The link and rich-text fields are
 * derived from the minimal text field, in the shapes cedar-model-validation-library's own
 * link-field.json and rich-text-field.json take.
 */
export function buildFixtures(token, { directory = FIXTURES } = {}) {
  const text = location => placedText(location, token);
  const template = readFixture(directory, "minimal-template.json");
  template["@id"] = null;
  template["schema:name"] = text("template.name");
  template["schema:description"] = text("template.description");

  const notes = readFixture(directory, "minimal-field.json");
  notes["@id"] = null;
  notes["schema:name"] = text("notes.name");
  notes["schema:description"] = text("notes.description");

  const website = linkField(readFixture(directory, "minimal-field.json"));
  website["@id"] = null;
  website["schema:name"] = text("website.name");
  website["schema:description"] = text("website.description");

  const content = PLACEMENT.get("guidance.content");
  const html = `<p>${content.prefix.replaceAll("{token}", token)}</p>` +
    content.payloads.map(id => id === "js-uri"
      ? `<a href="${payload(id, "guidance.content")}">${token} rich link</a>`
      : payload(id, "guidance.content")).join("");
  const guidance = richTextField(readFixture(directory, "minimal-field.json"), html);
  guidance["@id"] = null;
  guidance["schema:name"] = text("guidance.name");

  Object.assign(template.properties, { Notes: notes, Website: website, Guidance: guidance });
  for (const key of ["Notes", "Website"]) {
    template.properties["@context"].properties[key] = { enum: [PROPERTY_IRI(key)] };
    template.required.push(key);
  }
  template._ui.order = ["Notes", "Website", "Guidance"];
  template._ui.propertyLabels = { Notes: text("notes.label"), Website: text("website.label"), Guidance: text("guidance.label") };
  template._ui.propertyDescriptions = { Notes: text("notes.help"), Website: text("website.help"), Guidance: "Guidance help" };

  const instance = templateId => {
    const body = readFixture(directory, "minimal-instance.json");
    body["@id"] = null;
    body["schema:isBasedOn"] = templateId;
    body["schema:name"] = text("instance.name");
    body["schema:description"] = text("instance.description");
    body["@context"].Notes = PROPERTY_IRI("Notes");
    body["@context"].Website = PROPERTY_IRI("Website");
    body["@context"]["pav:derivedFrom"] = { "@type": "@id" };
    body.Notes = { "@value": text("notes.value") };
    body.Website = { "@id": text("website.value") };
    return body;
  };

  const folderPrefix = PLACEMENT.get("folder.name").prefix.replaceAll("{token}", token);
  return {
    token,
    folder: {
      payloadName: text("folder.name"),
      plainName: folderPrefix,
      description: text("folder.description"),
    },
    template,
    instance,
  };
}

// ── secrets ─────────────────────────────────────────────────────────────────

const SENSITIVE_PARAMETERS = ["code", "session_state", "state", "access_token", "id_token", "refresh_token", "token", "apiKey", "api_key"];

/** A URL with the values of credential-bearing query and fragment parameters replaced. */
export function scrubUrl(value) {
  let url;
  try { url = new URL(value); } catch { return value; }
  for (const name of SENSITIVE_PARAMETERS) if (url.searchParams.has(name)) url.searchParams.set(name, "redacted");
  if (url.hash.length > 1 && url.hash.includes("=")) {
    const fragment = new URLSearchParams(url.hash.slice(1));
    let changed = false;
    for (const name of SENSITIVE_PARAMETERS) if (fragment.has(name)) { fragment.set(name, "redacted"); changed = true; }
    if (changed) url.hash = fragment.toString();
  }
  return url.href;
}

/**
 * Text with every known secret, every JWT and every Authorization credential replaced. A secret
 * shorter than four characters is skipped, since replacing it would garble ordinary text. Strings
 * in `keep` survive intact: the development password `test1` is part of the login `test1@test.com`.
 */
export function redact(text, secrets = [], keep = []) {
  let out = String(text);
  const kept = keep.filter(value => typeof value === "string" && value.length);
  kept.forEach((value, index) => { out = out.split(value).join(`\u0000${index}\u0000`); });
  for (const secret of secrets) if (typeof secret === "string" && secret.length >= 4) out = out.split(secret).join("<redacted>");
  kept.forEach((value, index) => { out = out.split(`\u0000${index}\u0000`).join(value); });
  return out
    .replace(/eyJ[\w-]+\.[\w-]+\.[\w-]+/g, "<redacted-jwt>")
    .replace(/\b(Bearer|apiKey)\s+[^\s"',;]+/g, "$1 <redacted>")
    .replace(/([?&#](?:code|session_state|access_token|id_token|refresh_token)=)[^&#\s"']+/g, "$1redacted");
}

/** A deep copy of a value with every string passed through redact(). */
export function redactDeep(value, secrets = [], keep = []) {
  return JSON.parse(redact(JSON.stringify(value), secrets, keep));
}

// ── REST ────────────────────────────────────────────────────────────────────

/**
 * A small client for the resource server, following rest/lib.mjs's conventions. A PATCH to an
 * artifact or folder is a JSON merge patch. mutate() reads the resource first and sends its ETag
 * as If-Match, since every CEDAR mutation is conditional. `etagPath` names a different
 * representation to read the ETag from, as rest/lib.mjs's mutate() allows.
 */
export function restClient({ base, authorization, fetchImpl = fetch, timeoutMs = 60_000 }) {
  async function call(method, path, body, { headers = {}, contentType } = {}) {
    const credential = authorization ? await authorization() : null;
    const requestHeaders = { ...(credential ? { Authorization: credential } : {}), ...headers };
    if (body !== undefined)
      requestHeaders["Content-Type"] = contentType ?? (method === "PATCH" ? "application/merge-patch+json" : "application/json");
    const response = await fetchImpl(`${base}${path}`, {
      method,
      headers: requestHeaders,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs),
    });
    const text = await response.text();
    let json;
    try { json = text ? JSON.parse(text) : undefined; } catch {}
    return { status: response.status, body: json, text, etag: response.headers.get("etag") };
  }
  async function mutate(method, path, body, { etagPath = path, ...options } = {}) {
    const read = await call("GET", etagPath);
    if (!read.etag) return { ...read, text: `ETag preflight GET ${etagPath} returned ${read.status} without an ETag` };
    return call(method, path, body, { ...options, headers: { ...(options.headers ?? {}), "If-Match": read.etag } });
  }
  return { call, mutate };
}

const enc = value => encodeURIComponent(value);
const COLLECTION = { folder: "folders", template: "templates", instance: "template-instances" };
export const resourcePath = (kind, id) => `/${COLLECTION[kind]}/${enc(id)}`;

/**
 * Where the ETag for changing a resource's openness is read. Openness is graph state, so an
 * artifact's PATCH {isOpen} is checked against its graph revision, which GET …/details reports.
 * GET on the artifact itself reports its content revision, which stops matching after the first
 * openness change. A folder lives only in the graph, and its own GET reports the right revision.
 */
export const opennessEtagPath = (kind, id) => resourcePath(kind, id) + (kind === "folder" ? "" : "/details");

/** Opens or closes a resource for OpenView. */
export const setOpen = (rest, kind, id, open) =>
  rest.mutate("PATCH", resourcePath(kind, id), { isOpen: open }, { etagPath: opennessEtagPath(kind, id) });

/**
 * What a run must undo, undone newest first. A fixture is registered for deletion as soon as its
 * create answers 201, and for closing as soon as it is opened, so closing precedes deletion and an
 * instance goes before its template, and both before their folder. Closing first means a fixture
 * whose deletion fails is at least no longer public. Each deletion is confirmed by reading the
 * resource back, and a failure does not stop the steps after it.
 */
export function cleanupStack() {
  const steps = [];
  return {
    steps,
    remove(kind, id) { steps.push({ action: "delete", kind, id }); },
    close(kind, id) { steps.push({ action: "close", kind, id }); },
    async run(rest) {
      const results = [];
      for (const step of [...steps].reverse()) {
        const path = resourcePath(step.kind, step.id);
        const result = { action: step.action, kind: step.kind, id: step.id, ok: false };
        try {
          if (step.action === "close") {
            const closed = await setOpen(rest, step.kind, step.id, false);
            result.status = closed.status;
            result.ok = closed.status === 200 || closed.status === 404;
            if (!result.ok) result.detail = closed.text?.slice(0, 300);
          } else {
            const removed = await rest.mutate("DELETE", path);
            result.status = removed.status;
            if (removed.status === 404) result.ok = true;
            else if (removed.status === 204 || removed.status === 200) {
              const after = await rest.call("GET", path);
              result.confirmed = after.status;
              result.ok = after.status === 404;
              if (!result.ok) result.detail = `GET after deletion returned ${after.status}`;
            } else result.detail = removed.text?.slice(0, 300);
          }
        } catch (error) {
          result.detail = error.message;
        }
        results.push(result);
      }
      steps.length = 0;
      return results;
    },
  };
}

// ── browser instrumentation ─────────────────────────────────────────────────

/**
 * Installed in every frame before page code runs. Payloads push into window.__cedarXssHits, whose
 * push also reports each marker through the context's binding, so a hit survives the navigation
 * that would discard the frame's own copy. alert, confirm and prompt become hits.
 */
export function instrumentFrame() {
  if (window.__cedarXssInstalled) return;
  Object.defineProperty(window, "__cedarXssInstalled", { value: true });
  const report = (kind, data) => {
    try {
      if (typeof window.__cedarXssReport === "function") { window.__cedarXssReport(kind, data); return true; }
    } catch {}
    return false;
  };
  const hits = [];
  Object.defineProperty(hits, "push", {
    value(...items) {
      for (const item of items) Array.prototype.push.call(hits, { marker: String(item), reported: report("hit", String(item)) });
      return hits.length;
    },
  });
  Object.defineProperty(window, "__cedarXssHits", { value: hits, writable: false, configurable: false });
  for (const name of ["alert", "confirm", "prompt"]) {
    const replacement = function (message) {
      hits.push(`${name}:${String(message ?? "").slice(0, 200)}`);
      return name === "confirm" ? false : name === "prompt" ? null : undefined;
    };
    try { Object.defineProperty(window, name, { value: replacement, writable: true, configurable: true }); } catch {}
  }
  const violations = [];
  Object.defineProperty(window, "__cedarCspViolations", { value: violations });
  document.addEventListener("securitypolicyviolation", event => {
    const violation = {
      directive: event.effectiveDirective || event.violatedDirective, blockedURI: event.blockedURI,
      sample: event.sample, sourceFile: event.sourceFile, line: event.lineNumber, disposition: event.disposition,
    };
    violations.push({ ...violation, reported: report("csp", JSON.stringify(violation)) });
  }, true);
}

/**
 * Evaluated in each frame after a page settles. Walks the document and every shadow root for
 * payload markup that became live DOM, and returns the text a reader sees, including the values of
 * form controls, which hold the instance's field values in the editors.
 */
export function inspectFrame(mark) {
  const findings = [], texts = [];
  const executable = type => !type || /^(text|application)\/(java|ecma)script$|^module$/i.test(type.trim());
  const markerIn = value => /push\('([^']+)'\)/.exec(value)?.[1] ?? null;
  const visit = (root, where) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.nodeType === Node.TEXT_NODE) {
        if (node.parentElement?.localName !== "script" && node.parentElement?.localName !== "style") texts.push(node.data);
        continue;
      }
      const element = node;
      for (const attribute of element.attributes) {
        const name = attribute.name.toLowerCase(), value = attribute.value;
        if (!value.includes(mark)) continue;
        if (name.startsWith("on"))
          findings.push({ type: "event-handler-attribute", marker: markerIn(value), element: element.localName, attribute: name, root: where });
        else if (/^(href|src|action|formaction|xlink:href|data|poster)$/.test(name) && /^\s*javascript:/i.test(value))
          findings.push({ type: "javascript-url", marker: markerIn(value), element: element.localName, attribute: name, root: where });
      }
      if (element.localName === "script" && executable(element.getAttribute("type")) &&
          /^window\.__cedarXssHits\.push\('[^']+'\)$/.test((element.textContent ?? "").trim()))
        findings.push({ type: "script-element", marker: markerIn(element.textContent), element: "script", root: where });
      if ((element.localName === "input" || element.localName === "textarea") && element.value) texts.push(element.value);
      if (element.shadowRoot) visit(element.shadowRoot, `${where} > ${element.localName}::shadow`);
    }
  };
  visit(document, "document");
  return {
    url: location.href,
    title: document.title,
    findings,
    text: texts.join("\n"),
    hits: (window.__cedarXssHits ?? []).map(hit => ({ ...hit })),
    csp: (window.__cedarCspViolations ?? []).map(violation => ({ ...violation })),
  };
}

/**
 * Whether a CSP violation was caused by a payload. A violation naming a marker was, and so was any
 * script-src-attr violation: an inline event handler was blocked, and only payloads add those.
 * Any other violation is recorded but does not fail the page.
 */
export function payloadViolation(violation) {
  const text = `${violation.sample ?? ""} ${violation.blockedURI ?? ""}`;
  return text.includes(MARK) || violation.directive === "script-src-attr";
}

/** Where a surface failed, as one message per problem. An empty list is a pass. */
export function evaluateSurface(result) {
  const failures = [];
  const markers = list => [...new Set(list.map(item => item.marker ?? item))].join(", ");
  if (result.hits.length) failures.push(`XSS executed: ${markers(result.hits)}`);
  const dialogs = result.dialogs.filter(dialog => dialog.type !== "beforeunload");
  if (dialogs.length) failures.push(`native dialog opened: ${dialogs.map(dialog => dialog.type).join(", ")}`);
  if (result.csp.payload.length) failures.push(`payload blocked only by CSP: ${result.csp.payload.map(v => v.directive).join(", ")}`);
  if (result.dom.length) failures.push(`payload reached the DOM as live markup: ${result.dom.map(f => `${f.type} ${f.marker ?? ""}`.trim()).join(", ")}`);
  if (result.rendered.missing.length) failures.push(`page did not render the expected text: ${result.rendered.missing.join(", ")}`);
  for (const error of result.errors) failures.push(`surface could not be exercised: ${error}`);
  return failures;
}

/**
 * Opens a browser context instrumented for the probe. Each binding report is attributed to the
 * surface that owns the reporting page. A report from a page no surface owns still fails the run.
 */
export async function instrumentedContext(browser, options, owners, orphans) {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1500, height: 1000 }, ...options });
  context.setDefaultTimeout(30_000);
  await context.exposeBinding("__cedarXssReport", (source, kind, data) => {
    const owner = owners.get(source.page);
    const frame = scrubUrl(source.frame?.url?.() ?? "");
    if (kind === "hit") (owner?.hits ?? orphans).push({ marker: String(data), frame, ...parseMarker(data) });
    else if (kind === "csp") {
      let violation;
      try { violation = JSON.parse(data); } catch { violation = { raw: String(data) }; }
      violation.frame = frame;
      if (owner) (payloadViolation(violation) ? owner.csp.payload : owner.csp.other).push(violation);
      else if (payloadViolation(violation)) orphans.push({ marker: "csp", ...violation });
    }
  });
  await context.addInitScript(instrumentFrame);
  return context;
}

const sleep = ms => new Promise(done => setTimeout(done, ms));

async function inspectPage(page) {
  const frames = [];
  for (const frame of page.frames()) {
    try { frames.push(await frame.evaluate(inspectFrame, MARK)); }
    catch (error) { frames.push({ url: frame.url(), error: error.message, findings: [], text: "", hits: [], csp: [] }); }
  }
  return frames;
}

/** Lets a page finish its requests and paint, and gives failed image loads time to fire onerror. */
async function settle(page) {
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => {});
  await page.evaluate(async () => await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))).catch(() => {});
  await sleep(500);
}

/**
 * Runs one surface in a page of its own and returns its result. `surface.prepare` drives the page
 * to the state under test. The page then settles and is read until every expected text appears or
 * the wait runs out. A reloadable surface reloads while it waits, for content that appears only
 * after an asynchronous change, such as openness reaching OpenView.
 */
export async function probeSurface(context, surface, owners, { outputDir, waitMs = 20_000 } = {}) {
  const result = {
    id: surface.id, app: surface.app, context: surface.context, url: scrubUrl(surface.url),
    status: "pending", expected: surface.expect ?? [], rendered: { found: [], missing: [] }, observed: {},
    hits: [], dialogs: [], csp: { payload: [], other: [] }, dom: [], errors: [], pageErrors: [], frames: 0,
  };
  const page = await context.newPage();
  owners.set(page, result);
  page.on("dialog", dialog => {
    result.dialogs.push({ type: dialog.type(), message: dialog.message().slice(0, 200) });
    dialog.dismiss().catch(() => {});
  });
  page.on("pageerror", error => { if (result.pageErrors.length < 20) result.pageErrors.push(error.message.slice(0, 300)); });
  try {
    if (surface.beforeNavigation) await surface.beforeNavigation(page);
    await page.goto(surface.url, { waitUntil: "domcontentloaded" });
    if (surface.prepare) await surface.prepare(page);
    await settle(page);
    const deadline = Date.now() + waitMs;
    let lastReload = Date.now(), frames;
    for (;;) {
      frames = await inspectPage(page);
      const text = frames.map(frame => frame.text).join("\n");
      result.rendered.found = result.expected.filter(expected => text.includes(expected));
      result.rendered.missing = result.expected.filter(expected => !text.includes(expected));
      for (const observation of surface.observe ?? []) result.observed[observation] = text.includes(observation);
      result.observed["escaped payload text visible"] = text.includes(`${MARK}.push(`);
      if (!result.rendered.missing.length || Date.now() >= deadline) break;
      if (surface.reloadable && Date.now() - lastReload > 5000) {
        await page.reload({ waitUntil: "domcontentloaded" });
        if (surface.prepare) await surface.prepare(page);
        await settle(page);
        lastReload = Date.now();
      } else await sleep(500);
    }
    result.frames = frames.length;
    result.title = frames[0]?.title;
    result.finalUrl = scrubUrl(page.url());
    for (const frame of frames) {
      result.dom.push(...frame.findings.map(finding => ({ ...finding, frame: scrubUrl(frame.url) })));
      // A hit the binding could not carry is still in the frame's own array.
      for (const hit of frame.hits) if (!hit.reported) result.hits.push({ ...parseMarker(hit.marker), frame: scrubUrl(frame.url) });
      for (const violation of frame.csp) if (!violation.reported)
        (payloadViolation(violation) ? result.csp.payload : result.csp.other).push({ ...violation, frame: scrubUrl(frame.url) });
    }
  } catch (error) {
    result.errors.push(error.message.split("\n")[0].slice(0, 400));
  }
  const failures = evaluateSurface(result);
  result.status = failures.length ? "fail" : "pass";
  result.failures = failures;
  if (failures.length && outputDir) {
    const shot = join(outputDir, `${surface.id}.png`);
    try { await page.screenshot({ path: shot, fullPage: true, timeout: 5000 }); result.screenshot = shot; } catch {}
  }
  await page.close().catch(() => {});
  return result;
}

// ── cedar-cee-mcp ───────────────────────────────────────────────────────────

/** The Java runtime for the MCP server: JAVA_HOME's, else Java 21 on macOS, else `java` on PATH. */
export function resolveJava(environment = process.env) {
  if (environment.JAVA_HOME) return join(environment.JAVA_HOME, "bin", "java");
  if (process.platform === "darwin") {
    const home = spawnSync("/usr/libexec/java_home", ["-v", "21"], { encoding: "utf8" });
    if (home.status === 0 && home.stdout.trim()) return join(home.stdout.trim(), "bin", "java");
  }
  return "java";
}

/**
 * Starts cedar-cee-mcp over stdio, as its own browser gate does. A no-op `open` and `xdg-open`
 * shadow the system's, so a tool call opens no browser window of its own. The session URL comes
 * back in the tool's text.
 */
export async function startCeeMcp(jar, { log, environment = process.env } = {}) {
  const shim = mkdtempSync(join(tmpdir(), "cedar-xss-mcp-"));
  for (const name of ["open", "xdg-open"]) writeFileSync(join(shim, name), "#!/bin/sh\nexit 0\n", { mode: 0o755 });
  const child = spawn(resolveJava(environment), ["-Djava.awt.headless=true", "-jar", jar], {
    env: { ...environment, PATH: `${shim}:${environment.PATH ?? ""}` }, stdio: ["pipe", "pipe", "pipe"],
  });
  if (log) child.stderr.pipe(createWriteStream(log));
  else child.stderr.resume();
  const exited = new Promise(done => child.once("close", done));
  const pending = new Map();
  let next = 0;
  const failAll = error => { for (const request of pending.values()) request.reject(error); pending.clear(); };
  child.on("error", failAll);
  child.stdin.on("error", failAll);
  child.on("exit", code => failAll(new Error(`cedar-cee-mcp exited with status ${code}`)));
  const lines = createInterface({ input: child.stdout });
  lines.on("line", line => {
    let message;
    try { message = JSON.parse(line); } catch { return; }
    const request = pending.get(message.id);
    if (!request) return;
    pending.delete(message.id);
    if (message.error) request.reject(new Error(JSON.stringify(message.error).slice(0, 400)));
    else request.resolve(message.result);
  });
  const request = (method, params, timeoutMs = 30_000) => new Promise((done, fail) => {
    const id = ++next;
    const timer = setTimeout(() => { pending.delete(id); fail(new Error(`MCP ${method} timed out`)); }, timeoutMs);
    pending.set(id, { resolve: value => { clearTimeout(timer); done(value); }, reject: error => { clearTimeout(timer); fail(error); } });
    child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
  });
  const close = async () => {
    child.kill("SIGTERM");
    const timer = setTimeout(() => child.kill("SIGKILL"), 3000);
    await exited;
    clearTimeout(timer);
    lines.close();
    rmSync(shim, { recursive: true, force: true });
  };
  try {
    const initialized = await request("initialize", {
      protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "cedar-xss-browser", version: "1" },
    }, 60_000);
    if (initialized?.serverInfo?.name !== "cedar-cee-mcp")
      throw new Error(`unexpected MCP server: ${initialized?.serverInfo?.name}`);
    child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");
  } catch (error) {
    await close();
    throw error;
  }
  return {
    async session(tool, args) {
      const result = await request("tools/call", { name: tool, arguments: args });
      const text = (result?.content ?? []).filter(item => item.type === "text").map(item => item.text).join("\n");
      if (result?.isError) throw new Error(`${tool} refused: ${text.slice(0, 400)}`);
      const url = text.match(/http:\/\/[^\s)]+\/s\/[0-9a-f-]+/)?.[0];
      if (!url) throw new Error(`${tool} returned no session URL`);
      return url;
    },
    close,
  };
}

// ── options ─────────────────────────────────────────────────────────────────

const VALUE_OPTIONS = new Set(["cedar-home", "host", "keycloak-base", "keycloak-realm", "user-login", "user-password",
  "cee-mcp-jar", "output", "probe-url", "expect-text"]);
const REPEATED = new Set(["probe-url", "expect-text"]);
const FLAGS = new Set(["plan", "help"]);

export class UsageError extends Error {}

/** $CEDAR_HOME, else the directory above this checkout's cedar-development, else null. */
export function findCedarHome(start = E2E_DIR, environment = process.env) {
  if (environment.CEDAR_HOME) return resolve(environment.CEDAR_HOME);
  for (let directory = resolve(start); ; directory = dirname(directory)) {
    if (existsSync(join(directory, "cedar-development", "ops", "e2e"))) return directory;
    if (dirname(directory) === directory) return null;
  }
}

export function parseArgs(argv, environment = process.env) {
  const raw = { "probe-url": [], "expect-text": [] };
  for (let index = 0; index < argv.length; index++) {
    const argument = argv[index];
    if (!argument.startsWith("--")) throw new UsageError(`Unexpected argument: ${argument}`);
    const [name, inline] = argument.slice(2).split(/=(.*)/s, 2);
    if (FLAGS.has(name)) { raw[name] = true; continue; }
    if (!VALUE_OPTIONS.has(name)) throw new UsageError(`Unknown option: --${name}`);
    const value = inline ?? argv[++index];
    if (value === undefined) throw new UsageError(`--${name} needs a value`);
    if (REPEATED.has(name)) raw[name].push(value); else raw[name] = value;
  }
  const host = raw.host ?? environment.CEDAR_HOST ?? "metadatacenter.orgx";
  return {
    plan: !!raw.plan,
    help: !!raw.help,
    cedarHome: raw["cedar-home"] ? resolve(raw["cedar-home"]) : findCedarHome(E2E_DIR, environment),
    host,
    keycloakBase: raw["keycloak-base"] ?? environment.CEDAR_KEYCLOAK_BASE ??
      `http://${environment.CEDAR_KEYCLOAK_HOST ?? "127.0.0.1"}:${environment.CEDAR_KEYCLOAK_HTTP_PORT ?? "8080"}`,
    keycloakRealm: raw["keycloak-realm"] ?? environment.CEDAR_KEYCLOAK_REALM ?? "CEDAR",
    login: raw["user-login"] ?? environment.CEDAR_FRONTEND_local_USER1_LOGIN ?? "test1@test.com",
    password: raw["user-password"] ?? environment.CEDAR_AUTH_PASSWORD ?? environment.CEDAR_FRONTEND_local_USER1_PASSWORD ?? "test1",
    ceeMcpJar: raw["cee-mcp-jar"] ? resolve(raw["cee-mcp-jar"]) : null,
    output: resolve(raw.output ?? join(E2E_DIR, "reports", "xss-browser")),
    probeUrls: raw["probe-url"],
    expectText: raw["expect-text"],
    bases: {
      resource: environment.CEDAR_RESOURCE_BASE ?? `https://resource.${host}`,
      user: environment.CEDAR_USER_BASE ?? `https://user.${host}`,
      workspace: `https://workspace.${host}`,
      designer: `https://designer.${host}`,
      openview: `https://openview.${host}`,
      openviewServer: environment.CEDAR_OPENVIEW_BASE ??
        `http://${environment.CEDAR_OPENVIEW_SERVER_HOST ?? "localhost"}:${environment.CEDAR_OPENVIEW_HTTP_PORT ?? "9013"}`,
    },
  };
}

const HELP = `Usage: node security/xss-browser.mjs [options]

  --plan                 print the probe inventory as JSON; launches no browser and sends no request
  --cedar-home <dir>     CEDAR home, used to find Playwright when this checkout has no node_modules
  --host <host>          CEDAR host (default: metadatacenter.orgx)
  --keycloak-base <url>  Keycloak base (default: http://127.0.0.1:8080)
  --keycloak-realm <r>   Keycloak realm (default: CEDAR)
  --user-login <login>   first test user (default: test1@test.com)
  --user-password <pw>   its password (default: $CEDAR_AUTH_PASSWORD or test1)
  --cee-mcp-jar <jar>    also probe the cedar-cee-mcp session page for the fixtures
  --output <dir>         report directory (default: ops/e2e/reports/xss-browser)
  --probe-url <url>      probe this page instead of the live fixtures; repeatable
  --expect-text <text>   text every --probe-url page must show; repeatable
`;

// ── surfaces ────────────────────────────────────────────────────────────────

const LISTING_READY = "cedar-workspace-page .destinations";
const DESIGNER_READY = "#state";
const EDITOR_READY = ".metadata-toolbar [role=status]";

/** The pages a live run visits, with what each must show. Identifiers are filled in once minted. */
export function liveSurfaces(options, token, ids = {}, { mcp = false } = {}) {
  const { workspace, designer, openview } = options.bases;
  const uuid = id => (id ?? "{id}").split("/").at(-1);
  const folder = `${token} folder`, template = `${token} template`, instance = `${token} instance`;
  const label = `${token} notes label`;
  const dashboard = parameters => `${workspace}/dashboard?` + new URLSearchParams({ ...parameters, sort: "name", view: "list" });
  const folderSelector = ids.folder ? `folders/${uuid(ids.folder)}` : "folders/{folder}";
  const observe = [`${token} rich text`, `${token} link label`, `${token} notes value`];
  const surfaces = [
    { id: "workspace-listing", app: "workspace", context: "user", step: "listing",
      url: dashboard({ folderId: folderSelector }), expect: [template, instance] },
    { id: "workspace-info-template", app: "workspace", context: "user", step: "information", row: template,
      url: dashboard({ folderId: folderSelector }), expect: [template] },
    { id: "workspace-info-instance", app: "workspace", context: "user", step: "information", row: instance,
      url: dashboard({ folderId: folderSelector }), expect: [instance] },
    { id: "workspace-search", app: "workspace", context: "user", step: "search",
      url: dashboard({}), expect: [folder, template, instance] },
    { id: "workspace-info-folder", app: "workspace", context: "user", step: "search-information", row: folder,
      url: dashboard({}), expect: [folder] },
    { id: "designer-template", app: "designer", context: "user", step: "designer",
      url: `${designer}/templates/edit/${enc(ids.template ?? "{template}")}`, expect: [template], observe },
    { id: "metadata-editor-instance", app: "workspace", context: "user", step: "metadata-editor",
      url: `${workspace}/instances/edit/${enc(ids.instance ?? "{instance}")}`, expect: [label, instance], observe },
    { id: "openview-folder", app: "openview", context: "anonymous", step: "openview",
      url: `${openview}/folders/${uuid(ids.folder)}`, expect: [template], reloadable: true },
    { id: "openview-template", app: "openview", context: "anonymous", step: "openview-editor",
      url: `${openview}/templates/${uuid(ids.template)}`, expect: [label], reloadable: true, observe },
    { id: "openview-instance", app: "openview", context: "anonymous", step: "openview-editor",
      url: `${openview}/template-instances/${uuid(ids.instance)}`, expect: [label], reloadable: true, observe },
  ];
  if (mcp) surfaces.push(
    { id: "cee-mcp-template", app: "cedar-cee-mcp", context: "mcp", step: "mcp", tool: "show_template",
      url: "http://127.0.0.1:{port}/s/{session}", expect: [label], observe },
    { id: "cee-mcp-instance", app: "cedar-cee-mcp", context: "mcp", step: "mcp", tool: "show_instance",
      url: "http://127.0.0.1:{port}/s/{session}", expect: [label], observe },
  );
  return surfaces;
}

/** The probe inventory, as --plan prints it. Reads only local fixture files. */
export function buildPlan(options, token = "XSSPROBE<token>") {
  const surfaces = options.probeUrls.length
    ? options.probeUrls.map((url, index) => ({ id: `url-${index + 1}`, app: "custom", context: "anonymous", url, expect: options.expectText }))
    : liveSurfaces(options, token, {}, { mcp: !!options.ceeMcpJar });
  const fixtures = buildFixtures(token);
  return {
    tool: "cedar-xss-browser",
    mode: options.probeUrls.length ? "probe-url" : "live",
    host: options.host,
    bases: options.bases,
    user: options.login,
    keycloak: { base: options.keycloakBase, realm: options.keycloakRealm, client: "cedar-e2e" },
    ceeMcpJar: options.ceeMcpJar,
    output: join(options.output, "report.json"),
    payloads: PAYLOADS,
    placements: options.probeUrls.length ? [] : PLACEMENTS.map(placement => ({
      ...placement, prefix: placement.prefix.replaceAll("{token}", token), stored: placedText(placement.location, token),
    })),
    fixtures: options.probeUrls.length ? [] : [
      { kind: "folder", parent: "home folder", name: fixtures.folder.payloadName, fallbackName: fixtures.folder.plainName },
      { kind: "template", folder: "the folder", fields: ["Notes (text)", "Website (link)", "Guidance (rich text)"] },
      { kind: "instance", template: "the template", values: ["Notes", "Website"] },
      { kind: "openness", resources: ["folder", "template", "instance"],
        request: "PATCH {isOpen: true} with the graph revision in If-Match, before the OpenView pages" },
    ],
    surfaces: surfaces.map(({ id, app, context, url, expect, tool, reloadable }) =>
      ({ id, app, context, url, expect, ...(tool ? { tool } : {}), ...(reloadable ? { reloadable } : {}) })),
    assertions: [
      "every surface renders its expected text, so an error or blank page cannot pass",
      "window.__cedarXssHits stays empty in every frame, and no alert, confirm or prompt runs",
      "no payload markup reaches the DOM as an event-handler attribute, executable script element or javascript: URL",
      "no CSP violation names a payload marker or blocks an inline event handler",
    ],
    cleanup: options.probeUrls.length ? [] : [
      "close instance", "close template", "close folder",
      "delete instance (If-Match, then GET expects 404)", "delete template (same)", "delete folder (same)",
    ],
  };
}

// ── Playwright ──────────────────────────────────────────────────────────────

/**
 * Playwright from this checkout's node_modules, else from the main cedar-development checkout in
 * the CEDAR home. A worktree usually has no node_modules of its own.
 */
export async function loadPlaywright(cedarHome) {
  try {
    return await import("playwright");
  } catch (first) {
    const fallback = cedarHome && join(cedarHome, "cedar-development", "ops", "e2e", "package.json");
    if (fallback && existsSync(fallback)) {
      try { return createRequire(fallback)("playwright"); } catch {}
    }
    throw new Error(`Playwright is not installed here or in ${fallback ?? "a CEDAR home"}: run npm ci in ops/e2e (${first.message})`);
  }
}

// ── runs ────────────────────────────────────────────────────────────────────

function reporter(secrets, keep) {
  return {
    log: message => console.log(redact(message, secrets, keep)),
    error: message => console.error(redact(message, secrets, keep)),
  };
}

/** Writes the report with every secret replaced, and returns its path. */
export function writeReport(directory, report, secrets = [], keep = []) {
  mkdirSync(directory, { recursive: true });
  const path = join(directory, "report.json");
  writeFileSync(path, redact(JSON.stringify(report, null, 2), secrets, keep) + "\n");
  return path;
}

function summarize(report, surfaces, orphans, extraFailures) {
  report.surfaces = surfaces;
  report.orphanHits = orphans;
  report.failures = [
    ...extraFailures,
    ...surfaces.flatMap(surface => surface.failures.map(failure => `${surface.id}: ${failure}`)),
    ...(orphans.length ? [`hits from pages no surface owns: ${orphans.map(hit => hit.marker).join(", ")}`] : []),
  ];
  report.totals = {
    surfaces: surfaces.length,
    passed: surfaces.filter(surface => surface.status === "pass").length,
    failed: surfaces.filter(surface => surface.status === "fail").length,
    hits: surfaces.reduce((sum, surface) => sum + surface.hits.length, 0) + orphans.length,
    domFindings: surfaces.reduce((sum, surface) => sum + surface.dom.length, 0),
  };
  report.status = report.failures.length ? "fail" : "pass";
  report.finishedAt = new Date().toISOString();
}

/** Probes arbitrary pages in one anonymous context. Used by the self-test and for ad hoc checks. */
export async function runProbeUrls(options, out) {
  const report = { tool: "cedar-xss-browser", mode: "probe-url", startedAt: new Date().toISOString(), payloads: PAYLOADS.map(p => p.id) };
  const { chromium } = await loadPlaywright(options.cedarHome);
  const browser = await chromium.launch({ headless: !process.env.HEADED });
  const owners = new Map(), orphans = [], surfaces = [];
  mkdirSync(options.output, { recursive: true });
  try {
    const context = await instrumentedContext(browser, {}, owners, orphans);
    for (const [index, url] of options.probeUrls.entries()) {
      const surface = { id: `url-${index + 1}`, app: "custom", context: "anonymous", url, expect: options.expectText };
      const result = await probeSurface(context, surface, owners, { outputDir: options.output, waitMs: 3000 });
      surfaces.push(result);
      out.log(`${result.status === "pass" ? "✓" : "✗"} ${result.id} ${result.url}${result.failures.length ? ": " + result.failures.join("; ") : ""}`);
    }
    await context.close();
  } finally {
    await browser.close();
  }
  summarize(report, surfaces, orphans, []);
  return report;
}

async function arrive(page, ready, credentials, withAuthentication) {
  await page.locator(`#username, ${ready}`).first().waitFor({ state: "visible", timeout: 60_000 });
  if (await page.locator("#username").isVisible()) {
    await withAuthentication("XSS probe browser sign-in", async () => {
      await page.locator("#username").fill(credentials.login);
      await page.locator("#password").fill(credentials.password);
      await page.locator("#kc-login").click();
      await page.locator(ready).first().waitFor({ state: "visible", timeout: 60_000 });
    });
  }
}

/** The listing row whose name link contains the text. Another cell naming the same text does not match. */
const rowWith = (page, text) =>
  page.locator("tbody tr").filter({ has: page.getByRole("link").filter({ hasText: text }) }).first();
const information = page => page.getByRole("complementary", { name: "Resource information" });

async function workspaceSearch(page, token, expected, listingIdle) {
  const answered = response => {
    const url = new URL(response.url());
    return response.request().method() === "GET" && url.pathname === "/search" && url.searchParams.get("q") === token;
  };
  await page.getByRole("textbox", { name: "Search workspace", exact: true }).fill(token);
  for (let attempt = 1; attempt <= 30; attempt++) {
    const control = attempt === 1 ? "Search" : "Refresh workspace";
    await Promise.all([page.waitForResponse(answered), page.getByRole("button", { name: control, exact: true }).click()]);
    await listingIdle(page);
    let all = true;
    for (const text of expected) if (!(await rowWith(page, text).count())) all = false;
    if (all) return;
    await sleep(1000);
  }
  throw new Error(`Workspace search for ${token} did not list ${expected.join(", ")} in 30 searches`);
}

/** Polls the OpenView server until it serves each opened resource anonymously, as copy-openview-journey does. */
async function awaitOpenView(base, paths) {
  for (const path of paths) {
    for (let attempt = 1; attempt <= 30; attempt++) {
      let status;
      try { status = (await fetch(base + path, { signal: AbortSignal.timeout(5000) })).status; }
      catch { return false; }
      if (status === 200) break;
      if (attempt === 30) return false;
      await sleep(500);
    }
  }
  return true;
}

/** The live run: mint fixtures, visit every surface, clean up, report. */
export async function runLive(options, out, secrets) {
  const startedAt = new Date().toISOString();
  const token = runToken();
  const report = {
    tool: "cedar-xss-browser", mode: "live", startedAt, host: options.host, user: options.login, token,
    payloads: PAYLOADS.map(p => p.id), fixtures: {}, cleanup: [],
  };
  const extraFailures = [], surfaces = [], orphans = [];
  // The local stack serves self-signed leaves from the CEDAR CA, as rest/lib.mjs notes.
  process.env.NODE_TLS_REJECT_UNAUTHORIZED ??= "0";
  const { withAuthentication } = await import(pathToFileURL(join(E2E_DIR, "auth-activity.mjs")).href);
  const { listView, listingIdle } = await import(pathToFileURL(join(E2E_DIR, "journey-fixtures.mjs")).href);

  out.log(`Signing in as ${options.login} through ${options.keycloakBase}`);
  const accessToken = await withAuthentication("XSS probe REST sign-in", () => signIn({
    keycloak: options.keycloakBase, realm: options.keycloakRealm, username: options.login, password: options.password,
  }));
  secrets.push(accessToken);
  const sub = JSON.parse(Buffer.from(accessToken.split(".")[1], "base64url").toString()).sub;
  const profileResponse = await fetch(`${options.bases.user}/users/${enc(sub)}`, {
    headers: { Authorization: `Bearer ${await liveToken(accessToken)}` }, signal: AbortSignal.timeout(30_000),
  });
  if (!profileResponse.ok) throw new Error(`Reading the profile of ${options.login} failed: HTTP ${profileResponse.status}`);
  const profile = await profileResponse.json();
  const apiKey = (profile.apiKeys ?? []).find(key => key.enabled && key.key)?.key;
  if (apiKey) secrets.push(apiKey);
  report.credential = apiKey ? "api-key" : "bearer";
  const rest = restClient({
    base: options.bases.resource,
    authorization: async () => apiKey ? `apiKey ${apiKey}` : `Bearer ${await liveToken(accessToken)}`,
  });
  const cleanup = cleanupStack();
  const fixtures = buildFixtures(token);
  const ids = {};
  let browser, mcp;
  try {
    const home = profile.homeFolderId;
    if (!home) throw new Error(`${options.login} has no homeFolderId`);
    let folder = await rest.call("POST", "/folders",
      { folderId: home, "schema:name": fixtures.folder.payloadName, "schema:description": fixtures.folder.description });
    if (folder.status === 201) cleanup.remove("folder", folder.body["@id"]);
    report.fixtures.folderNameWithPayload = { status: folder.status, errorKey: folder.body?.errorKey ?? null };
    if (folder.status !== 201) {
      folder = await rest.call("POST", "/folders",
        { folderId: home, "schema:name": fixtures.folder.plainName, "schema:description": fixtures.folder.description });
      if (folder.status !== 201) throw new Error(`Creating the folder failed: ${folder.status} ${folder.text.slice(0, 300)}`);
      cleanup.remove("folder", folder.body["@id"]);
    }
    ids.folder = folder.body["@id"];
    report.fixtures.folder = { id: ids.folder, name: folder.body["schema:name"] };

    const template = await rest.call("POST", `/templates?folder_id=${enc(ids.folder)}`, fixtures.template);
    if (template.status !== 201) throw new Error(`Creating the template failed: ${template.status} ${template.text.slice(0, 600)}`);
    ids.template = template.body["@id"];
    cleanup.remove("template", ids.template);
    report.fixtures.template = { id: ids.template };

    const instance = await rest.call("POST", `/template-instances?folder_id=${enc(ids.folder)}`, fixtures.instance(ids.template));
    if (instance.status !== 201) throw new Error(`Creating the instance failed: ${instance.status} ${instance.text.slice(0, 600)}`);
    ids.instance = instance.body["@id"];
    cleanup.remove("instance", ids.instance);
    report.fixtures.instance = { id: ids.instance };
    out.log(`Fixtures minted under token ${token}`);

    const { chromium } = await loadPlaywright(options.cedarHome);
    browser = await chromium.launch({ headless: !process.env.HEADED });
    const owners = new Map();
    const credentials = { login: options.login, password: options.password };
    const user = await instrumentedContext(browser, {}, owners, orphans);

    // Sign in once through Workspace. Designer and the editor then reuse the Keycloak session.
    {
      const page = await user.newPage();
      await page.goto(`${options.bases.workspace}/dashboard?sort=name&view=list`, { waitUntil: "domcontentloaded" });
      await arrive(page, LISTING_READY, credentials, withAuthentication);
      await page.close();
    }

    const steps = {
      listing: async (page, surface) => {
        await arrive(page, LISTING_READY, credentials, withAuthentication);
        await listView(page);
        for (const text of surface.expect) await rowWith(page, text).waitFor();
      },
      information: async (page, surface) => {
        await steps.listing(page, { expect: [surface.row] });
        await rowWith(page, surface.row).locator("td").nth(1).click();
        await information(page).filter({ hasText: surface.row }).waitFor();
      },
      search: async (page, surface) => {
        await arrive(page, LISTING_READY, credentials, withAuthentication);
        await listView(page);
        await workspaceSearch(page, token, surface.expect, listingIdle);
      },
      "search-information": async (page, surface) => {
        await steps.search(page, { expect: [surface.row] });
        await rowWith(page, surface.row).locator("td").nth(1).click();
        await information(page).filter({ hasText: surface.row }).waitFor();
      },
      designer: async page => {
        await arrive(page, DESIGNER_READY, credentials, withAuthentication);
        await page.locator(DESIGNER_READY).filter({ hasText: /^Unmodified$/ }).waitFor();
      },
      "metadata-editor": async page => {
        await arrive(page, EDITOR_READY, credentials, withAuthentication);
        await page.locator(EDITOR_READY).filter({ hasText: /^Unmodified$/ }).waitFor();
      },
      openview: async () => {},
      "openview-editor": async page => { await page.locator("cedar-embeddable-editor").waitFor({ timeout: 30_000 }); },
      mcp: async page => { await page.locator("cedar-embeddable-editor").waitFor({ timeout: 30_000 }); },
    };
    const run = async (context, surface, waitMs) => {
      const result = await probeSurface(context, { ...surface, prepare: page => steps[surface.step](page, surface) },
        owners, { outputDir: options.output, waitMs });
      surfaces.push(result);
      out.log(`${result.status === "pass" ? "✓" : "✗"} ${result.id}${result.failures.length ? ": " + result.failures.join("; ") : ""}`);
    };

    const planned = liveSurfaces(options, token, ids, { mcp: !!options.ceeMcpJar });
    for (const surface of planned.filter(s => s.context === "user")) await run(user, surface, 20_000);
    await user.close();

    // OpenView renders only open resources, to callers with no CEDAR session.
    for (const kind of ["folder", "template", "instance"]) {
      const opened = await setOpen(rest, kind, ids[kind], true);
      if (opened.status === 200) cleanup.close(kind, ids[kind]);
      else extraFailures.push(`opening the ${kind} for OpenView failed: ${opened.status} ${opened.text.slice(0, 200)}`);
    }
    report.fixtures.openViewServerReady = await awaitOpenView(options.bases.openviewServer,
      ["folder", "template", "instance"].map(kind => resourcePath(kind, ids[kind])));
    const anonymous = await instrumentedContext(browser, {}, owners, orphans);
    for (const surface of planned.filter(s => s.context === "anonymous")) await run(anonymous, surface, 30_000);
    await anonymous.close();

    if (options.ceeMcpJar) {
      try {
        mkdirSync(options.output, { recursive: true });
        mcp = await startCeeMcp(options.ceeMcpJar, { log: join(options.output, "cee-mcp.log") });
        const storedTemplate = await rest.call("GET", resourcePath("template", ids.template));
        const storedInstance = await rest.call("GET", resourcePath("instance", ids.instance));
        const session = await instrumentedContext(browser, {}, owners, orphans);
        for (const surface of planned.filter(s => s.context === "mcp")) {
          const args = { template: storedTemplate.text, ...(surface.tool === "show_instance" ? { instance: storedInstance.text } : {}) };
          const url = await mcp.session(surface.tool, args);
          const origin = new URL(url).origin;
          await run(session, {
            ...surface, url,
            // Keep the session page, its bundle and its data. Every other request is refused.
            beforeNavigation: page => page.route("**/*", route =>
              new URL(route.request().url()).origin === origin ? route.fallback() : route.abort("blockedbyclient")),
          }, 20_000);
        }
        await session.close();
      } catch (error) {
        extraFailures.push(`cedar-cee-mcp session pages could not be probed: ${error.message}`);
      }
    }
  } catch (error) {
    extraFailures.push(error.message.split("\n")[0]);
  } finally {
    if (mcp) await mcp.close().catch(() => {});
    if (browser) await browser.close().catch(() => {});
    report.cleanup = await cleanup.run(rest);
    for (const step of report.cleanup) if (!step.ok)
      extraFailures.push(`cleanup: ${step.action} ${step.kind} ${step.id} failed (${step.status ?? "no status"}): ${step.detail ?? ""}`.trim());
    out.log(`Cleanup: ${report.cleanup.filter(step => step.ok).length}/${report.cleanup.length} steps confirmed`);
  }
  summarize(report, surfaces, orphans, extraFailures);
  return report;
}

export async function main(argv = process.argv.slice(2), environment = process.env) {
  let options;
  try {
    options = parseArgs(argv, environment);
  } catch (error) {
    if (!(error instanceof UsageError)) throw error;
    console.error(`${error.message}\n\n${HELP}`);
    return 2;
  }
  if (options.help) { console.log(HELP); return 0; }
  const secrets = [options.password];
  const keep = [options.login];
  const out = reporter(secrets, keep);
  if (options.plan) {
    console.log(redact(JSON.stringify(buildPlan(options), null, 2), secrets, keep));
    return 0;
  }
  if (options.expectText.length && !options.probeUrls.length) {
    console.error(`--expect-text applies only with --probe-url\n\n${HELP}`);
    return 2;
  }
  let report;
  try {
    report = options.probeUrls.length ? await runProbeUrls(options, out) : await runLive(options, out, secrets);
  } catch (error) {
    report = { tool: "cedar-xss-browser", mode: options.probeUrls.length ? "probe-url" : "live", status: "fail",
      failures: [error.message.split("\n")[0]], surfaces: [], finishedAt: new Date().toISOString() };
  }
  const path = writeReport(options.output, report, secrets, keep);
  for (const failure of report.failures) out.error(`FAIL ${failure}`);
  out.log(`${report.status === "pass" ? "PASS" : "FAIL"}: ${report.totals?.passed ?? 0}/${report.totals?.surfaces ?? 0} surfaces passed; report ${path}`);
  return report.status === "pass" ? 0 : 1;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exitCode = await main();
}

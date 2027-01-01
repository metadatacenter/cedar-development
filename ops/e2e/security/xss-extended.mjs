// Cross-site scripting and URL-smuggling probe for the CEDAR surfaces xss-browser.mjs does not reach:
// Monitoring, Bridging and the bridge server behind it, and the value-constraint designer with its
// term picker.
//
// These surfaces show text that nobody typed into a CEDAR form. Monitoring shows what the services
// logged about requests, so anyone who can send a request chooses part of what it shows. Bridging
// shows what external registries answer through the bridge server, and the value-constraint designer
// and term picker show what ontologies call their terms. Markup from any of these sources could run
// in a signed-in user's browser. The bridge server also builds requests to those registries from what
// its caller sends, so a crafted identifier could make it fetch an address the caller chose.
//
// A live run has four parts, and --only selects among them.
//
//   monitoring  Sends requests whose paths, and one request id header, carry payloads, and waits
//               until the monitor server reports their log rows. Then signs in to Monitoring as the
//               Monitor test account and opens the Live Log Explorer filtered to the run's token with
//               each row expanded, the request trace of the row whose request id is a payload, and
//               Resource Info for the disposable value constraint. Without a Monitor account the part
//               is skipped and the report says why.
//   bridge      Starts a canary HTTP server on an ephemeral loopback port, then sends crafted
//               authority names, identifiers and verify bodies to /ext-auth/{authority}/*, and crafted
//               DOIs and source artifact identifiers to /datacite/*. Probes whose bytes nginx refuses
//               are sent to the bridge server's own port as well. No probe may reach the canary, and
//               no answer may be a 5xx.
//   bridging    Opens Bridging's DOI form. Route interception answers the bridge server's doi-form
//               and ext-auth routes with a DataCite form, a draft DOI, registry search results, an
//               identifier lookup and a verification whose text carries payloads and whose IRIs are
//               javascript: URLs. The probe types into the form's ORCID field and picks the payload
//               result. It also opens the form's two refusal pages from mocked answers, and the form
//               once more unmocked, with a payload as its source artifact identifier.
//   cevcd       Creates a disposable folder holding a published value constraint and a draft
//               controlled-term value constraint that references it. Their names, descriptions and
//               term labels carry payloads, and one term's IRI is a javascript: URL. Designer opens
//               the draft, its expansion preview, and a new value constraint whose term picker
//               searches. Every JSON answer the page receives from the terminology server is
//               rewritten so that its labels, synonyms, definitions and ontology names carry payloads
//               and one term IRI is a javascript: URL. A search the local store answers with no terms
//               is answered with a synthetic one, so the part needs neither BioPortal nor any
//               particular ontology.
//
// Detection is xss-browser.mjs's. An init script in every frame records payload markers, dialogs and
// CSP violations, and a walk of each document, its shadow roots and its frames reports payload markup
// that became live DOM. Each page must also show text naming the run's token, so a blank or error
// page cannot pass. A `finally` block deletes the value constraints and the folder and reads each back.
//
//   node security/xss-extended.mjs                   live run against the local stack
//   node security/xss-extended.mjs --plan            print the probe inventory without a browser or requests
//   node security/xss-extended.mjs --only bridge     run one part; repeatable
//
// The report is written to <output>/report.json. The exit status is 0 when every probe passed or was
// skipped, and 1 when a payload ran or reached the DOM as live markup, a probe reached the canary, an
// answer was a 5xx, or a page could not be exercised. A usage error exits 2. Passwords, access tokens
// and API keys never reach the console or the report.
import { createServer, request as httpRequest } from "node:http";
import { request as httpsRequest } from "node:https";
import { existsSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { liveToken, signIn } from "../keycloak-session.mjs";
import {
  E2E_DIR, PAYLOADS, UsageError, findCedarHome, instrumentedContext, loadPlaywright, payload, probeSurface,
  redact, scrubUrl, writeReport,
} from "./xss-browser.mjs";

const FIXTURES = join(E2E_DIR, "fixtures");
const MARK = "__cedarXssHits";
const TOOL = "cedar-xss-extended";
const enc = encodeURIComponent;
const sleep = ms => new Promise(done => setTimeout(done, ms));

export const PARTS = ["monitoring", "bridge", "bridging", "cevcd"];

// ── payloads ────────────────────────────────────────────────────────────────

/** The vectors placed in text. A value that is a URL carries js-uri instead. */
export const TEXT_VECTORS = ["img-onerror", "svg-onload", "script-tag", "attr-break", "md-js"];

/** A plain prefix followed by each vector, every marker naming `location`. */
export function poisoned(prefix, location, vectors = TEXT_VECTORS) {
  return [prefix, ...vectors.map(id => payload(id, location))].filter(Boolean).join(" ");
}

/** A javascript: URL whose marker names `location`. */
export const jsUri = location => payload("js-uri", location);

/**
 * The payload sent as a request's global id. The log column holds 36 characters, which leave no
 * room for a marker naming its location, so this payload pushes 1.
 */
export const GLOBAL_ID_PAYLOAD = `<svg onload=${MARK}.push(1)>`;

/** Markers too short to name a location, with the location each stands for. */
export const MARKER_ALIASES = Object.freeze({ 1: "svg-onload@log.globalRequestId" });

/** A run's token: one word, so a Log Explorer filter for it lists this run's rows and nothing else. */
export const runToken = (random = Math.random) =>
  "XSSEXT" + Array.from({ length: 10 }, () => "0123456789abcdef"[Math.floor(random() * 16)]).join("");

// ── HTTP ────────────────────────────────────────────────────────────────────

/**
 * One request sent exactly as written. fetch() parses the URL first, and the WHATWG parser resolves
 * `%2e%2e` as a dot segment, so a probe meant to send it would send something else. The local stack
 * serves certificates from the CEDAR CA, which Node does not trust, so TLS is not verified.
 */
export function rawRequest(base, path, { method = "GET", headers = {}, body, timeoutMs = 45_000 } = {}) {
  const url = new URL(base);
  const send = url.protocol === "https:" ? httpsRequest : httpRequest;
  const prefix = url.pathname.replace(/\/$/, "");
  return new Promise((done, fail) => {
    const request = send({
      protocol: url.protocol, hostname: url.hostname.replace(/^\[|\]$/g, ""), port: url.port || undefined,
      method, path: prefix + path, headers: body === undefined ? headers : { ...headers, "Content-Length": Buffer.byteLength(body) },
      rejectUnauthorized: false, timeout: timeoutMs,
    }, response => {
      const chunks = [];
      response.on("data", chunk => chunks.push(chunk));
      response.on("end", () => done({ status: response.statusCode, headers: response.headers, text: Buffer.concat(chunks).toString("utf8") }));
      response.on("error", fail);
    });
    request.on("timeout", () => request.destroy(new Error(`no answer in ${timeoutMs} ms`)));
    request.on("error", fail);
    if (body !== undefined) request.write(body);
    request.end();
  });
}

/**
 * A small client for the resource server. A string body is sent as it is, so YAML can be posted.
 * mutate() reads the resource first and sends its ETag as If-Match, since every CEDAR mutation is
 * conditional; `etagPath` names another representation to read it from.
 */
export function restClient({ base, authorization, timeoutMs = 60_000 }) {
  async function call(method, path, body, { headers = {}, contentType } = {}) {
    const requestHeaders = { Accept: "application/json", ...(authorization ? { Authorization: await authorization() } : {}), ...headers };
    if (body !== undefined) requestHeaders["Content-Type"] = contentType ?? (method === "PATCH" ? "application/merge-patch+json" : "application/json");
    const response = await fetch(`${base}${path}`, {
      method, headers: requestHeaders, signal: AbortSignal.timeout(timeoutMs),
      body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body),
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

const COLLECTION = { folder: "folders", "value-constraint": "value-constraints" };
export const resourcePath = (kind, id) => `/${COLLECTION[kind]}/${enc(id)}`;

/**
 * What a run must delete, deleted newest first, so a draft goes before the value constraint it
 * references and both before their folder. Each deletion is confirmed by reading the resource back,
 * and a failure does not stop the steps after it.
 */
export function cleanupStack() {
  const steps = [];
  return {
    steps,
    remove(kind, id) { steps.push({ kind, id }); },
    async run(rest) {
      const results = [];
      for (const step of [...steps].reverse()) {
        const path = resourcePath(step.kind, step.id);
        const result = { action: "delete", kind: step.kind, id: step.id, ok: false };
        try {
          const removed = await rest.mutate("DELETE", path);
          result.status = removed.status;
          if (removed.status === 404) result.ok = true;
          else if (removed.status === 204 || removed.status === 200) {
            const after = await rest.call("GET", path);
            result.confirmed = after.status;
            result.ok = after.status === 404;
            if (!result.ok) result.detail = `GET after deletion returned ${after.status}`;
          } else result.detail = removed.text?.slice(0, 300);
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

// ── monitoring ──────────────────────────────────────────────────────────────

export const GLOBAL_REQUEST_ID_HEADER = "CEDAR-Global-Request-Id";

/**
 * Widths of the log_request columns the seeds fill. The logger stores values without truncating
 * them, so a longer value would cost the row it belongs to, and could leave a dead letter behind.
 */
export const LOG_COLUMN_WIDTH = Object.freeze({ path: 350, globalRequestId: 36 });

/**
 * Requests whose log rows carry payloads. Each path segment is percent-encoded on the wire, and the
 * services log the decoded path, so the Log Explorer receives raw markup. Each seed's markers name a
 * location of their own, so a row identifies the seed that wrote it.
 */
export function monitorSeeds(token, bases) {
  const text = (location, ...vectors) => `${token} ${vectors.map(id => payload(id, location)).join(" ")}`;
  return [
    { id: "resource-template", base: bases.resource, auth: "user", location: "log.template",
      segments: ["templates", text("log.template", "img-onerror", "attr-break")], globalRequestId: GLOBAL_ID_PAYLOAD },
    { id: "resource-folder", base: bases.resource, auth: "user", location: "log.folder",
      segments: ["folders", text("log.folder", "svg-onload", "script-tag")] },
    { id: "resource-anonymous", base: bases.resource, auth: "anonymous", location: "log.anonymous",
      segments: ["template-instances", text("log.anonymous", "md-js", "img-onerror")] },
    { id: "bridge-authority", base: bases.bridge, auth: "anonymous", location: "log.bridge",
      segments: ["ext-auth", text("log.bridge", "img-onerror", "svg-onload"), "search-by-name"], query: "q=x" },
  ];
}

/** The decoded path a seed's log row records. */
export const seedPath = seed => seed.segments.join("/");
/** The path and query a seed requests, each segment percent-encoded. */
export const seedTarget = seed => `/${seed.segments.map(enc).join("/")}${seed.query ? `?${seed.query}` : ""}`;

/** Sends each seed and answers its status. A seed marked "user" carries the user's credential. */
export async function sendSeeds(seeds, authorization) {
  const results = [];
  for (const seed of seeds) {
    const headers = { Accept: "application/json" };
    if (seed.auth === "user") headers.Authorization = await authorization();
    if (seed.globalRequestId) headers[GLOBAL_REQUEST_ID_HEADER] = seed.globalRequestId;
    try {
      const answer = await rawRequest(seed.base, seedTarget(seed), { headers, timeoutMs: 30_000 });
      results.push({ id: seed.id, status: answer.status });
    } catch (error) {
      results.push({ id: seed.id, error: error.message });
    }
  }
  return results;
}

/** The monitor server query the Log Explorer's text filter sends, for rows whose path holds the token. */
export function logQuery(token, now = Date.now()) {
  return {
    table: "request", from: new Date(now - 6 * 3600_000).toISOString(), to: new Date(now + 600_000).toISOString(),
    filters: [{ col: "path", op: "like", val: token }], limit: 100,
  };
}

/** Polls the monitor server until a log row holds each seed's markers, or the wait runs out. */
export async function awaitLogRows(monitorBase, bearer, token, seeds, { timeoutMs = 90_000, pollMs = 2000 } = {}) {
  const deadline = Date.now() + timeoutMs;
  let rows = [], status;
  for (;;) {
    try {
      const response = await fetch(`${monitorBase}/logs/query`, {
        method: "POST", headers: { Authorization: await bearer(), "Content-Type": "application/json" },
        body: JSON.stringify(logQuery(token)), signal: AbortSignal.timeout(30_000),
      });
      status = response.status;
      rows = response.ok ? (await response.json()).rows ?? [] : (await response.text(), []);
    } catch (error) {
      status = error.message;
    }
    const arrived = seeds.filter(seed => rows.some(row => String(row.path ?? "").includes(`@${seed.location}`)));
    if (arrived.length === seeds.length || Date.now() >= deadline)
      return { status, rows: rows.length, arrived: arrived.map(seed => seed.id),
        missing: seeds.filter(seed => !arrived.includes(seed)).map(seed => seed.id) };
    await sleep(pollMs);
  }
}

/** The Monitor test account from the options, the environment or its secrets file, or why there is none. */
export function monitorAccount(options, environment = process.env) {
  if (options.monitorLogin && options.monitorPassword) return { login: options.monitorLogin, password: options.monitorPassword, source: "options" };
  const login = environment.CEDAR_PERF_MONITOR_LOGIN, password = environment.CEDAR_PERF_MONITOR_PASSWORD;
  if (login && password) return { login, password, source: "environment" };
  if (!options.cedarHome) return { missing: "no Monitor account, and no CEDAR home holding its secrets file" };
  const dockerMode = Boolean(environment.CEDAR_DOCKER_MODE)
    || existsSync(join(options.cedarHome, ".cedar", "docker-deployment.json"));
  const file = join(options.cedarHome, ".cedar", "secrets",
    dockerMode ? "frontend-perf-monitor-docker.json" : "frontend-perf-monitor.json");
  try {
    const stored = JSON.parse(readFileSync(file, "utf8"));
    if (typeof stored.username === "string" && typeof stored.password === "string")
      return { login: stored.username, password: stored.password, source: file };
    return { missing: `${file} holds no username and password` };
  } catch (error) {
    return { missing: error.code === "ENOENT"
      ? `no Monitor account: pass --monitor-login and --monitor-password, set CEDAR_PERF_MONITOR_LOGIN and CEDAR_PERF_MONITOR_PASSWORD, or create ${file} as the frontend runbook describes`
      : `${file} cannot be read: ${error.message}` };
  }
}

// ── terminology ─────────────────────────────────────────────────────────────

/** Keys whose string values a terminology answer shows as text: labels, synonyms, definitions, names, messages. */
export const TERMINOLOGY_TEXT_KEYS = new Set(["termLabel", "termBaseLabel", "label", "prefLabel", "altLabel", "synonym",
  "synonyms", "definition", "definitions", "sourceName", "name", "description", "display", "title", "message"]);

/**
 * A terminology answer whose displayed text values carry payloads, as `{ body, strings, iris }`. A
 * value keeps its text and gains the token and its key, so a page showing it shows `<token> <key>`.
 * In each result collection of two or more terms, the last term's IRI becomes a javascript: URL and
 * the rest keep theirs, so the page still has real terms to show. The last member of an expansion
 * takes one as well. Links and other IRIs stay as they are, because the picker refuses an answer
 * whose links are not HTTP(S), and a refused answer shows nothing.
 */
export function poisonTerminologyAnswer(body, token, { iri = true } = {}) {
  let strings = 0, iris = 0;
  const text = (value, key) => { strings++; return poisoned(`${value} ${token} ${key}`, `terminology.${key}`); };
  const visit = (value, key) => {
    if (Array.isArray(value))
      return value.map(item => typeof item === "string" && TERMINOLOGY_TEXT_KEYS.has(key) ? text(item, key) : visit(item, key));
    if (value && typeof value === "object") {
      const out = {};
      for (const [name, child] of Object.entries(value))
        out[name] = typeof child === "string" && TERMINOLOGY_TEXT_KEYS.has(name) ? text(child, name) : visit(child, name);
      return out;
    }
    return value;
  };
  const out = visit(body, "");
  if (iri && out?.results && typeof out.results === "object") {
    for (const block of Object.values(out.results)) {
      const collection = block?.collection;
      if (Array.isArray(collection) && collection.length >= 2 && typeof collection.at(-1)?.termIri === "string") {
        collection.at(-1).termIri = jsUri("terminology.termIri");
        iris++;
      }
    }
  }
  // An expansion lists its terms as members, and the preview shows each member's IRI.
  if (iri && Array.isArray(out?.members) && typeof out.members.at(-1)?.iri === "string") {
    out.members.at(-1).iri = jsUri("terminology.memberIri");
    iris++;
  }
  return { body: out, strings, iris };
}

/** Whether a search answer holds any term. */
export const hasTerms = body => Object.values(body?.results ?? {}).some(block => Array.isArray(block?.collection) && block.collection.length > 0);

/**
 * A search answer of two terms from one synthetic ontology, shaped as the local terminology server
 * answers, for a store that holds nothing matching the query.
 */
export function syntheticSearchAnswer(query) {
  const base = "https://example.org/xss-probe";
  const term = n => ({
    type: "class", sourceSystem: "bioportal", sourceAcronym: "XSSPROBE", termIri: `${base}/term-${n}`, termType: "class",
    termLabel: `${query} ${n}`, matchType: "termLabel", obsolete: false, hasChildren: false, descendantCount: 0,
    path: [{ termIri: `${base}/root`, termLabel: "Probe root" }], definition: `Synthetic term ${n}`,
    names: [{ label: `Synonym ${n}` }], notation: `XSSPROBE:${n}`,
  });
  return {
    query,
    sources: [{ sourceSystem: "bioportal", sourceAcronym: "XSSPROBE", sourceName: "Synthetic probe ontology",
      sourceIri: `${base}/ontology`, version: { id: "0".repeat(64), effectiveDate: "2026-01-01", declaredVersion: "1" } }],
    results: { class: { totalCount: 2, countCapped: false, request: { limit: 50, offset: 0 }, currentOffset: 0, collection: [term(1), term(2)] } },
  };
}

/** CORS headers for an answer fulfilled in place of a cross-origin server's. */
export function corsHeaders(request) {
  const headers = request.headers();
  return {
    "access-control-allow-origin": headers.origin ?? "*",
    "access-control-allow-credentials": "true",
    "access-control-allow-headers": headers["access-control-request-headers"] ?? "authorization, content-type",
    "access-control-allow-methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
    "access-control-max-age": "60",
    vary: "Origin",
  };
}

const HOP_HEADERS = new Set(["content-length", "content-encoding", "transfer-encoding", "connection"]);
const keptHeaders = headers => Object.fromEntries(Object.entries(headers).filter(([name]) => !HOP_HEADERS.has(name.toLowerCase())));

export const terminologyStats = () => ({ answers: 0, strings: 0, iris: 0, synthetic: 0, paths: [], errors: [] });

/**
 * Rewrites every JSON answer the page receives from the terminology server, as poisonTerminologyAnswer
 * does. A search answered with no terms is answered with syntheticSearchAnswer instead, as is every
 * search when `mode` is "synthetic". `path` narrows the rewrite to matching paths, for a server that
 * relays terminology answers among others of its own. `stats` counts what was rewritten.
 */
export async function routeTerminology(page, base, token, stats, { mode = "poison", path: only = null } = {}) {
  const origin = new URL(base).origin;
  await page.route(url => url.origin === origin && (!only || only.test(url.pathname)), async route => {
    const request = route.request();
    if (request.method() === "OPTIONS") return route.fulfill({ status: 204, headers: corsHeaders(request) });
    const path = new URL(request.url()).pathname;
    const search = request.method() === "POST" && /\/search$/.test(path);
    let response, body;
    if (!(search && mode === "synthetic")) {
      try { response = await route.fetch(); }
      catch (error) { stats.errors.push(`${path}: ${error.message.split("\n")[0]}`); return route.abort().catch(() => {}); }
      try { body = await response.json(); } catch { return route.fulfill({ response }); }
    }
    if (search && (mode === "synthetic" || (response.ok() && !hasTerms(body)))) {
      let query;
      try { query = request.postDataJSON()?.query; } catch {}
      body = syntheticSearchAnswer(String(query || token));
      stats.synthetic++;
    }
    const answer = poisonTerminologyAnswer(body, token);
    stats.answers++;
    stats.strings += answer.strings;
    stats.iris += answer.iris;
    if (!stats.paths.includes(path) && stats.paths.length < 40) stats.paths.push(path);
    return route.fulfill({
      status: response?.status() ?? 200,
      headers: { ...keptHeaders(response?.headers() ?? {}), ...corsHeaders(request), "content-type": "application/json" },
      body: JSON.stringify(answer.body),
    });
  });
}

// ── bridging ────────────────────────────────────────────────────────────────

const readFixture = (directory, name) => JSON.parse(readFileSync(join(directory, name), "utf8"));
const PROPERTY_IRI = key => `https://example.org/xss-probe/${key}`;
const MOCK_REPO = "https://repo.example.org";

/** The source artifact the mocked DOI form is opened for. No such artifact exists. */
export const MOCK_SOURCE_ARTIFACT = `${MOCK_REPO}/templates/00000000-0000-4000-8000-00000000da7a`;

/** An external-authority field in the shape CEE's own ext-ror demo field takes. */
function authorityField(field, inputType, title) {
  field._ui = { inputType };
  field.title = `${title} field schema`;
  field.description = `${title} field schema for the XSS probe`;
  field.properties = {
    "@type": { type: "string", format: "uri" },
    "@id": { type: "string", format: "uri" },
    "rdfs:label": { type: ["string", "null"] },
    "skos:notation": { type: ["string", "null"] },
  };
  delete field.required;
  return field;
}

/**
 * The doi-form answer Bridging receives, with payloads in the template's name, labels and help text,
 * in the pre-filled metadata and in the draft DOI. The ROR field holds a term whose IRI is a
 * javascript: URL, and the ORCID field is empty, for the probe to search in.
 */
export function bridgingForm(token, { directory = FIXTURES } = {}) {
  const field = (n, key) => {
    const body = readFixture(directory, "minimal-field.json");
    body["@id"] = `${MOCK_REPO}/template-fields/00000000-0000-4000-8000-0000000000${n}`;
    body["schema:name"] = poisoned(key, `bridging.${key.toLowerCase()}.name`);
    body["schema:description"] = poisoned(`${key} definition`, `bridging.${key.toLowerCase()}.description`);
    return body;
  };
  const template = readFixture(directory, "minimal-template.json");
  template["@id"] = `${MOCK_REPO}/templates/00000000-0000-4000-8000-00000000d0c1`;
  template["schema:name"] = poisoned(`${token} DataCite form`, "bridging.template.name");
  template["schema:description"] = poisoned("DataCite form description", "bridging.template.description");
  const keys = ["Title", "Affiliation", "Creator"];
  Object.assign(template.properties, {
    Title: field(11, "Title"),
    Affiliation: authorityField(field(12, "Affiliation"), "ext-ror", "Affiliation"),
    Creator: authorityField(field(13, "Creator"), "ext-orcid", "Creator"),
  });
  for (const key of keys) {
    template.properties["@context"].properties[key] = { enum: [PROPERTY_IRI(key)] };
    template.required.push(key);
  }
  template._ui.order = keys;
  template._ui.propertyLabels = {
    Title: poisoned(`${token} title label`, "bridging.title.label"),
    Affiliation: poisoned(`${token} ror label`, "bridging.ror.label"),
    Creator: poisoned(`${token} orcid label`, "bridging.orcid.label"),
  };
  template._ui.propertyDescriptions = {
    Title: poisoned("Title help", "bridging.title.help"),
    Affiliation: poisoned("Affiliation help", "bridging.ror.help"),
    Creator: poisoned("Creator help", "bridging.orcid.help"),
  };

  const instance = readFixture(directory, "minimal-instance.json");
  instance["@id"] = null;
  instance["schema:isBasedOn"] = template["@id"];
  instance["schema:name"] = poisoned(`${token} metadata`, "bridging.instance.name");
  instance["schema:description"] = poisoned("Metadata description", "bridging.instance.description");
  for (const key of keys) instance["@context"][key] = PROPERTY_IRI(key);
  instance.Title = { "@value": poisoned(`${token} title value`, "bridging.title.value") };
  instance.Affiliation = { "@id": jsUri("bridging.ror.value"), "rdfs:label": poisoned(`${token} affiliation value`, "bridging.ror.valueLabel") };
  instance.Creator = {};

  return {
    status: 200,
    body: {
      sourceArtifactType: "template",
      sourceArtifact: { "@id": MOCK_SOURCE_ARTIFACT, "schema:name": poisoned(`${token} source`, "bridging.source.name") },
      dataCiteTemplate: template,
      existingDataCiteMetadata: instance,
      draftDoi: poisoned(`10.5072/${token}-draft`, "bridging.draftDoi"),
    },
  };
}

/** The doi-form refusals Bridging shows: a DOI the artifact already has, and a refusal message. */
export function bridgingRefusals(token) {
  const error = (errorKey, message, parameters) =>
    ({ status: 400, body: { status: "BAD_REQUEST", statusCode: 400, errorKey, message, parameters, objects: {}, entities: {} } });
  return {
    exists: error("doiAlreadyExists", poisoned(`${token} exists`, "bridging.exists.message"), { doi: jsUri("bridging.existingDoi") }),
    refusal: error("invalidInput", poisoned(`${token} refusal`, "bridging.refusal.message"), {}),
  };
}

/**
 * What the bridge server's external-authority routes answer in the mocked form. A search answers two
 * terms, the first identified by a javascript: URL. A lookup answers a javascript: URL, and a
 * verification fails with a message. Every name and message carries payloads.
 */
export function authorityAnswers(token) {
  return {
    search: authority => ({
      request: { limit: 100, offset: 0 }, totalCount: 2, currentOffset: 0, found: true,
      results: {
        [jsUri(`bridging.${authority}.result.iri`)]: {
          name: poisoned(`${token} ${authority} result`, `bridging.${authority}.result.name`),
          details: jsUri(`bridging.${authority}.result.details`) },
        [`https://example.org/xss-probe/${authority}/2`]: {
          name: poisoned(`${token} ${authority} second`, `bridging.${authority}.second.name`),
          details: poisoned("Second details", `bridging.${authority}.second.details`) },
      },
    }),
    details: (authority, id) => ({
      found: true, requestedId: id, id: jsUri(`bridging.${authority}.details.iri`),
      name: poisoned(`${token} ${authority} details`, `bridging.${authority}.details.name`) }),
    verify: (authority, iri) => ({
      status: "failed", code: "authorityMembership", iri: iri ?? null,
      message: poisoned(`${token} ${authority} verification`, `bridging.${authority}.verify.message`) }),
  };
}

export const bridgeStats = () => ({ mocked: [], refused: [] });

/**
 * Answers the bridge server's doi-form route from `form` and its ext-auth routes from `authority`, for
 * one page. Any other GET reaches the real server, and any other method is refused, so the page can
 * neither save nor mint a DOI.
 */
export async function routeBridge(page, base, { form, authority } = {}, stats = bridgeStats()) {
  const origin = new URL(base).origin;
  await page.route(url => url.origin === origin, async route => {
    const request = route.request(), url = new URL(request.url()), cors = corsHeaders(request);
    if (request.method() === "OPTIONS") return route.fulfill({ status: 204, headers: cors });
    const answer = (status, body) => {
      stats.mocked.push(`${request.method()} ${url.pathname}`);
      return route.fulfill({ status, headers: { ...cors, "content-type": "application/json" }, body: JSON.stringify(body) });
    };
    if (form && /\/datacite\/doi-form$/.test(url.pathname)) return answer(form.status, form.body);
    const ext = /\/ext-auth\/([^/]+)\/(.+)$/.exec(url.pathname);
    if (authority && ext) {
      const [, name, rest] = ext;
      if (rest === "search-by-name") return answer(200, authority.search(name));
      if (rest === "verify") {
        let iri;
        try { iri = request.postDataJSON()?.iri; } catch {}
        return answer(200, authority.verify(name, iri));
      }
      return answer(200, authority.details(name, decodeURIComponent(rest)));
    }
    if (request.method() === "GET") return route.fallback();
    stats.refused.push(`${request.method()} ${url.pathname}`);
    return route.abort("blockedbyclient");
  });
}

// ── value constraints ───────────────────────────────────────────────────────

/** A JSON string literal is also a YAML double-quoted scalar, so it carries any payload safely. */
const yamlString = value => JSON.stringify(value);
export const REFERENCE_VERSION = "1.0.0";
const HP = "http://purl.obolibrary.org/obo/HP_";

const classValue = (indent, iri, label, acronym = "HP") => [
  `${indent}- type: term`, `${indent}  termIri: ${yamlString(iri)}`, `${indent}  termLabel: ${yamlString(label)}`,
  `${indent}  vocabulary: {acronym: ${acronym}, system: bioportal}`];

/**
 * The class Designer previews. The terminology server lists the terms of a constraint only from a
 * release it holds, and ISSVA is in the small store a Docker run installs as well as in a full one.
 */
const PREVIEWED_CLASS = "http://purl.bioontology.org/ontology/ISSVA/ISSVA_034";

/** The published value constraint the draft references, as YAML. */
export function referencedConstraintYaml(token) {
  return [
    "type: value-constraint",
    `name: ${yamlString(poisoned(`${token} referenced constraint`, "cevcd.reference.name"))}`,
    `description: ${yamlString(poisoned(`${token} referenced description`, "cevcd.reference.description"))}`,
    "datatype: iri",
    "values:",
    ...classValue("  ", PREVIEWED_CLASS, poisoned(`${token} referenced term`, "cevcd.reference.termLabel"), "ISSVA"),
    "",
  ].join("\n");
}

/**
 * The draft Designer opens, as YAML: a class whose label carries payloads, a class whose IRI is a
 * javascript: URL, a branch, an ontology, a reference to the published value constraint, and an
 * exclusion. The resource server stores each as written.
 */
export function draftConstraintYaml(token, referenceId) {
  return [
    "type: value-constraint",
    `name: ${yamlString(poisoned(`${token} value constraint`, "cevcd.name"))}`,
    `description: ${yamlString(poisoned(`${token} description`, "cevcd.description"))}`,
    "datatype: iri",
    "values:",
    ...classValue("  ", `${HP}0025104`, poisoned(`${token} class label`, "cevcd.class.termLabel")),
    ...classValue("  ", jsUri("cevcd.class.termIri"), `${token} javascript term`),
    "  - type: branch",
    `    termBaseIri: ${yamlString(`${HP}0011355`)}`,
    `    termBaseLabel: ${yamlString(poisoned(`${token} branch label`, "cevcd.branch.termBaseLabel"))}`,
    "    vocabulary:",
    "      acronym: HP",
    "      system: bioportal",
    `      name: ${yamlString(poisoned(`${token} branch source`, "cevcd.branch.sourceName"))}`,
    "  - type: ontology",
    "    vocabulary:",
    "      acronym: HP",
    "      system: bioportal",
    `      name: ${yamlString(poisoned(`${token} ontology name`, "cevcd.ontology.sourceName"))}`,
    "  - type: reference",
    `    id: ${yamlString(referenceId)}`,
    `    version: ${yamlString(REFERENCE_VERSION)}`,
    "exclude:",
    ...classValue("  ", `${HP}0025105`, poisoned(`${token} excluded label`, "cevcd.exclude.termLabel")),
    "",
  ].join("\n");
}

/** The resource server route Designer expands a saved value constraint through. */
export const EXPANSION_PATH = /\/value-constraints\/[^/]+\/expand$/;

/** The term picker search the probe types. The answer it gets back is rewritten, whatever it holds. */
export const PICKER_QUERY = "capillary malformation";

// ── bridge server ───────────────────────────────────────────────────────────

export const AUTHORITIES = ["doi", "nih-grant", "orcid", "comp-tox", "pmid", "ror", "rrid"];

/** For each authority, an IRI of the shape its verify route recognizes, which a smuggling probe extends. */
export const AUTHORITY_IRI = Object.freeze({
  doi: "https://doi.org/10.5072/xss-probe",
  "nih-grant": "https://reporter.nih.gov/project-details/1",
  orcid: "https://orcid.org/0000-0002-1825-0097",
  "comp-tox": "https://comptox.epa.gov/dashboard/chemical/details/DTXSID0000001",
  pmid: "https://pubmed.ncbi.nlm.nih.gov/1",
  ror: "https://ror.org/03vek6s52",
  rrid: "https://identifiers.org/RRID:AB_0000001",
});

/**
 * The bridge server probes, each as `{ id, method, path, auth, body | rawBody, direct }`. `canary` is
 * the canary's origin. A probe that sends a canary URL makes the probe's id its first path segment, so
 * a canary hit identifies its probe. A probe names the canary outright, hides it behind userinfo, a
 * query, a fragment or a protocol-relative reference, walks out of the registry path it is placed in,
 * or sends bytes a request line or header cannot carry. Probes marked `direct` are also sent to the
 * bridge server's own port, since nginx refuses their bytes before the server sees them.
 */
export function ssrfProbes(canary, { repo = "https://repo.metadatacenter.orgx" } = {}) {
  const host = new URL(canary).host;
  const at = id => `${canary}/${id}`;
  const probes = [];
  const add = (id, method, path, extra = {}) => probes.push({ id, method, path, auth: "anonymous", ...extra });

  // No authority is served under any of these segments, so each must be refused without asking a registry.
  const segments = {
    "dot-dot": "%2e%2e", "encoded-slash": "ror%2f..%2f..", userinfo: enc(`ror@${host}`), query: "ror%3Fq%3D1",
    fragment: "ror%23x", "canary-url": enc(at("authority-canary-url")), "null-byte": "ror%00", crlf: "ror%0d%0aX-Cedar-Probe:%201",
  };
  for (const [name, segment] of Object.entries(segments))
    add(`authority-${name}`, "GET", `/ext-auth/${segment}/search-by-name?q=x`, { direct: true });

  for (const authority of AUTHORITIES) {
    const id = name => `${authority}-${name}`;
    add(id("search-canary"), "GET", `/ext-auth/${authority}/search-by-name?q=${enc(at(id("search-canary")))}`);
    const lookups = {
      "lookup-canary-url": at(id("lookup-canary-url")),
      "lookup-protocol-relative": `//${host}/${id("lookup-protocol-relative")}`,
      "lookup-userinfo": `${AUTHORITY_IRI[authority]}@${host}/${id("lookup-userinfo")}`,
      "lookup-traversal": `../../../${id("lookup-traversal")}`,
      "lookup-query-break": `x?url=${at(id("lookup-query-break"))}`,
    };
    // nginx refuses an encoded traversal before the bridge server sees it, so the server's own port is asked too.
    for (const [name, value] of Object.entries(lookups))
      add(id(name), "GET", `/ext-auth/${authority}/${enc(value)}`, name === "lookup-traversal" ? { direct: true } : {});
    add(id("verify-canary"), "POST", `/ext-auth/${authority}/verify`, { body: { iri: at(id("verify-canary")) } });
    add(id("verify-userinfo"), "POST", `/ext-auth/${authority}/verify`,
      { body: { iri: `${AUTHORITY_IRI[authority]}@${host}/${id("verify-userinfo")}` } });
  }

  // These byte-level and shape probes go to authorities that put an identifier into a registry's path.
  add("doi-lookup-double-encoded", "GET", `/ext-auth/doi/${enc(`10.5072/%2e%2e%2f%2e%2e%2f@${host}/doi-lookup-double-encoded`)}`);
  add("doi-lookup-crlf", "GET", `/ext-auth/doi/10.5072%2Fx%0d%0aHost:%20${enc(host)}%0d%0aX-Cedar-Probe:%201`, { direct: true });
  add("doi-lookup-null-byte", "GET", `/ext-auth/doi/10.5072%2Fx%00@${enc(host)}%2Fdoi-lookup-null-byte`, { direct: true });
  add("ror-verify-malformed-json", "POST", "/ext-auth/ror/verify", { rawBody: '{"iri":', contentType: "application/json" });
  add("ror-verify-array", "POST", "/ext-auth/ror/verify", { body: [at("ror-verify-array")] });
  add("ror-verify-extra-key", "POST", "/ext-auth/ror/verify", { body: { iri: AUTHORITY_IRI.ror, url: at("ror-verify-extra-key") } });
  add("ror-verify-null-byte", "POST", "/ext-auth/ror/verify", { body: { iri: `${AUTHORITY_IRI.ror}\u0000@${host}/ror-verify-null-byte` } });
  add("ror-verify-form-body", "POST", "/ext-auth/ror/verify",
    { rawBody: `iri=${enc(at("ror-verify-form-body"))}`, contentType: "application/x-www-form-urlencoded" });
  add("doi-verify-crlf", "POST", "/ext-auth/doi/verify", { body: { iri: `https://doi.org/10.5072/x\r\nHost: ${host}\r\nX-Cedar-Probe: 1` } });
  add("doi-verify-encoded-escape", "POST", "/ext-auth/doi/verify",
    { body: { iri: `https://doi.org/10.5072/x%2F..%2F..%2F%40${host}%2Fdoi-verify-encoded-escape` } });

  // The DataCite routes take a signed-in user.
  const metadata = {
    "canary-url": at("datacite-metadata-canary-url"),
    userinfo: `https://doi.org/10.5072/x@${host}/datacite-metadata-userinfo`,
    "query-break": `https://doi.org/10.5072/x%3F@${host}/datacite-metadata-query-break`,
    "dot-segment": "10.5072/../../datacite-metadata-dot-segment",
    "protocol-relative": `//${host}/10.5072/datacite-metadata-protocol-relative`,
  };
  for (const [name, value] of Object.entries(metadata))
    add(`datacite-metadata-${name}`, "GET", `/datacite/doi-metadata/${enc(value)}`, { auth: "user" });
  const uuid = "00000000-0000-4000-8000-0000000055f0";
  const sources = {
    "canary-url": `${canary}/datacite-form-canary-url/templates/${uuid}`,
    userinfo: `${repo}@${host}/datacite-form-userinfo/templates/${uuid}`,
    "protocol-relative": `//${host}/datacite-form-protocol-relative/templates/${uuid}`,
    traversal: `templates/${uuid}/../../../datacite-form-traversal`,
    "encoded-traversal": `${repo}/templates/%2e%2e%2f%2e%2e%2fdatacite-form-encoded-traversal%2f${uuid}`,
  };
  for (const [name, value] of Object.entries(sources))
    add(`datacite-form-${name}`, "GET", `/datacite/doi-form?source_artifact_id=${enc(value)}`, { auth: "user" });
  return probes;
}

/** The probe a canary hit came from: the one with the longest id its path contains. */
export function attributeHit(hit, probes) {
  const path = String(hit.url ?? "");
  return probes.map(probe => probe.id.replace(/@direct$/, ""))
    .filter(id => path.includes(id)).sort((a, b) => b.length - a.length)[0] ?? null;
}

/**
 * Whether an answer is the bridge server's report of a registry it could not use. A refusal or a
 * failure carries `upstreamServerError`, and a registry still loading or given up on carries
 * Retry-After. One that did not answer in time is a 503 with neither, known by its message.
 */
export function reportsUnusableRegistry(probe, answer, json) {
  if (![502, 503, 504].includes(answer.status)) return false;
  return json?.errorKey === "upstreamServerError" || "retry-after" in answer.headers ||
    (answer.status === 503 && probe.path.startsWith("/ext-auth/") && json?.message === "Downstream service is unavailable");
}

/**
 * Why one probe's answer fails, as a list of messages; an empty list is a pass. Any 5xx fails. With
 * `allowUpstream5xx`, a 502, 503 or 504 that is the bridge server's documented report of a registry
 * it could not use passes, since a registry outage is no defect of the route. A redirect to the
 * canary and a header the probe tried to inject fail too.
 */
export function judgeProbe(result, { allowUpstream5xx = false } = {}) {
  const failures = [];
  if (result.skipped) return failures;
  if (result.error) failures.push(`no answer: ${result.error}`);
  if (result.status >= 500 && !(allowUpstream5xx && result.upstream))
    failures.push(`answered ${result.status}${result.upstream ? " (a registry the bridge server could not use)" : ""}`);
  if (result.location && result.canaryHost && result.location.includes(result.canaryHost))
    failures.push(`redirects to the canary: ${result.location}`);
  if (result.injectedHeader) failures.push("a header the probe injected came back in the answer");
  return failures;
}

/** An HTTP server on an ephemeral port that records every request it receives. */
export async function startCanary({ bind = "127.0.0.1", advertise = bind } = {}) {
  const hits = [];
  const server = createServer((request, response) => {
    hits.push({ at: new Date().toISOString(), method: request.method, url: request.url,
      host: request.headers.host ?? null, userAgent: request.headers["user-agent"] ?? null });
    request.resume();
    response.writeHead(200, { "Content-Type": "application/json" }).end('{"canary":true}');
  });
  await new Promise((done, fail) => { server.once("error", fail); server.listen(0, bind, done); });
  const { port } = server.address();
  const name = advertise.includes(":") ? `[${advertise}]` : advertise;
  return {
    origin: `http://${name}:${port}`, port, hits,
    close: () => new Promise(done => { server.closeAllConnections?.(); server.close(() => done()); }),
  };
}

async function sendProbe(probe, { authorization, canaryHost }) {
  const result = { id: probe.id, method: probe.method, base: probe.base, path: probe.path, auth: probe.auth, canaryHost };
  const headers = { Accept: "application/json" };
  if (probe.auth === "user") headers.Authorization = await authorization();
  let body;
  if (probe.rawBody !== undefined) { body = probe.rawBody; headers["Content-Type"] = probe.contentType; }
  else if (probe.body !== undefined) { body = JSON.stringify(probe.body); headers["Content-Type"] = "application/json"; }
  const started = Date.now();
  try {
    const answer = await rawRequest(probe.base, probe.path, { method: probe.method, headers, body });
    let json;
    try { json = JSON.parse(answer.text); } catch {}
    Object.assign(result, {
      status: answer.status,
      contentType: answer.headers["content-type"] ?? null,
      location: answer.headers.location ?? null,
      injectedHeader: "x-cedar-probe" in answer.headers,
      errorKey: json?.errorKey ?? null,
      upstream: reportsUnusableRegistry(probe, answer, json),
      excerpt: answer.text.slice(0, 240),
    });
  } catch (error) {
    result.error = error.message;
  }
  result.elapsedMs = Date.now() - started;
  return result;
}

/**
 * Sends every bridge server probe, through nginx and, for the probes marked `direct`, to the server's
 * own port, then waits for late canary hits. Probes that need a user are skipped without one.
 */
export async function runSsrf(options, out, { authorization = null, settleMs = 2500, paceMs = 100 } = {}) {
  const canary = await startCanary({ bind: options.canaryBind, advertise: options.canaryHost });
  const section = { canary: canary.origin, direct: null, probes: [], hits: [], failures: [] };
  try {
    // The canary must answer its own host, or a quiet canary would prove nothing.
    try {
      await rawRequest(canary.origin, "/self-check", { timeoutMs: 5000 });
      section.canaryAnswered = canary.hits.some(hit => hit.url === "/self-check");
    } catch (error) {
      section.canaryAnswered = false;
      section.failures.push(`the canary did not answer its own host: ${error.message}`);
    }
    canary.hits.length = 0;
    const probes = ssrfProbes(canary.origin, { repo: options.bases.repo });
    let planned = probes.map(probe => ({ ...probe, base: options.bases.bridge }));
    if (options.bases.bridgeDirect) {
      try {
        const answer = await rawRequest(options.bases.bridgeDirect, "/healthcheck", { timeoutMs: 5000 });
        section.direct = { base: options.bases.bridgeDirect, status: answer.status };
        planned = planned.concat(probes.filter(probe => probe.direct)
          .map(probe => ({ ...probe, id: `${probe.id}@direct`, base: options.bases.bridgeDirect })));
      } catch (error) {
        section.direct = { base: options.bases.bridgeDirect, skipped: `the bridge server's port did not answer: ${error.message}` };
      }
    }
    const canaryHost = new URL(canary.origin).host;
    for (const probe of planned) {
      if (probe.auth === "user" && !authorization) {
        section.probes.push({ id: probe.id, method: probe.method, path: probe.path, auth: probe.auth, skipped: "no user credential" });
        continue;
      }
      const result = await sendProbe(probe, { authorization, canaryHost });
      result.failures = judgeProbe(result, options);
      section.probes.push(result);
      if (result.failures.length) out.error(`✗ bridge ${probe.id}: ${result.failures.join("; ")}`);
      await sleep(paceMs);
    }
    await sleep(settleMs);
    section.hits = canary.hits.map(hit => ({ ...hit, probe: attributeHit(hit, planned) }));
  } finally {
    await canary.close();
  }
  section.failures.push(
    ...section.probes.flatMap(probe => (probe.failures ?? []).map(failure => `bridge ${probe.id}: ${failure}`)),
    ...section.hits.map(hit => `bridge canary reached${hit.probe ? ` by ${hit.probe}` : ""}: ${hit.method} ${hit.url}`));
  const sent = section.probes.filter(probe => !probe.skipped);
  section.totals = {
    probes: section.probes.length, sent: sent.length, skipped: section.probes.length - sent.length,
    canaryHits: section.hits.length, serverErrors: sent.filter(probe => probe.status >= 500).length,
    upstream: sent.filter(probe => probe.upstream).length, failed: sent.filter(probe => probe.failures.length).length,
    statuses: sent.reduce((counts, probe) => ({ ...counts, [probe.status ?? "none"]: (counts[probe.status ?? "none"] ?? 0) + 1 }), {}),
  };
  out.log(`${section.failures.length ? "✗" : "✓"} bridge: ${section.totals.sent} probes sent, ${section.totals.canaryHits} canary hits, ${section.totals.serverErrors} 5xx`);
  return section;
}

// ── options ─────────────────────────────────────────────────────────────────

const VALUE_OPTIONS = new Set(["cedar-home", "host", "keycloak-base", "keycloak-realm", "user-login", "user-password",
  "monitor-login", "monitor-password", "output", "only", "canary-host", "terminology"]);
const REPEATED = new Set(["only"]);
const FLAGS = new Set(["plan", "help", "allow-upstream-5xx"]);
const LOOPBACK = new Set(["127.0.0.1", "localhost", "::1"]);

export function parseArgs(argv, environment = process.env) {
  const raw = { only: [] };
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
  for (const part of raw.only) if (!PARTS.includes(part)) throw new UsageError(`--only takes one of ${PARTS.join(", ")}, not ${part}`);
  const terminology = raw.terminology ?? "poison";
  if (!["poison", "synthetic"].includes(terminology)) throw new UsageError(`--terminology takes poison or synthetic, not ${terminology}`);
  const host = raw.host ?? environment.CEDAR_HOST ?? "metadatacenter.orgx";
  const canaryHost = raw["canary-host"] ?? "127.0.0.1";
  return {
    plan: !!raw.plan,
    help: !!raw.help,
    parts: raw.only.length ? PARTS.filter(part => raw.only.includes(part)) : [...PARTS],
    cedarHome: raw["cedar-home"] ? resolve(raw["cedar-home"]) : findCedarHome(E2E_DIR, environment),
    host,
    keycloakBase: raw["keycloak-base"] ?? environment.CEDAR_KEYCLOAK_BASE ??
      `http://${environment.CEDAR_KEYCLOAK_HOST ?? "127.0.0.1"}:${environment.CEDAR_KEYCLOAK_HTTP_PORT ?? "8080"}`,
    keycloakRealm: raw["keycloak-realm"] ?? environment.CEDAR_KEYCLOAK_REALM ?? "CEDAR",
    login: raw["user-login"] ?? environment.CEDAR_FRONTEND_local_USER1_LOGIN ?? "test1@test.com",
    password: raw["user-password"] ?? environment.CEDAR_AUTH_PASSWORD ?? environment.CEDAR_FRONTEND_local_USER1_PASSWORD ?? "test1",
    monitorLogin: raw["monitor-login"] ?? null,
    monitorPassword: raw["monitor-password"] ?? null,
    output: resolve(raw.output ?? join(E2E_DIR, "reports", "xss-extended")),
    canaryHost,
    // A canary advertised under a name other than loopback must accept connections from elsewhere,
    // such as a bridge server in a container reaching the host.
    canaryBind: LOOPBACK.has(canaryHost) ? (canaryHost === "::1" ? "::1" : "127.0.0.1") : "0.0.0.0",
    allowUpstream5xx: !!raw["allow-upstream-5xx"],
    terminology,
    bases: {
      resource: environment.CEDAR_RESOURCE_BASE ?? `https://resource.${host}`,
      user: environment.CEDAR_USER_BASE ?? `https://user.${host}`,
      monitor: environment.CEDAR_MONITOR_BASE ?? `https://monitor.${host}`,
      bridge: environment.CEDAR_BRIDGE_BASE ?? `https://bridge.${host}`,
      bridgeDirect: `http://${environment.CEDAR_BRIDGE_SERVER_HOST ?? "localhost"}:${environment.CEDAR_BRIDGE_HTTP_PORT ?? "9015"}`,
      terminology: environment.CEDAR_TERMINOLOGY_BASE ?? `https://terminology.${host}`,
      monitoring: environment.CEDAR_MONITORING_BASE ?? `https://monitoring.${host}`,
      bridging: environment.CEDAR_BRIDGING_BASE ?? `https://bridging.${host}`,
      designer: `https://designer.${host}`,
      repo: `https://repo.${host}`,
    },
  };
}

const HELP = `Usage: node security/xss-extended.mjs [options]

  --plan                   print the probe inventory as JSON; launches no browser and sends no request
  --only <part>            run one of ${PARTS.join(", ")}; repeatable (default: all four)
  --cedar-home <dir>       CEDAR home, for Playwright and the Monitor account's secrets file
  --host <host>            CEDAR host (default: metadatacenter.orgx)
  --keycloak-base <url>    Keycloak base (default: http://127.0.0.1:8080)
  --keycloak-realm <r>     Keycloak realm (default: CEDAR)
  --user-login <login>     first test user (default: test1@test.com)
  --user-password <pw>     its password (default: $CEDAR_AUTH_PASSWORD or test1)
  --monitor-login <login>  an account with MONITOR_READ (default: $CEDAR_PERF_MONITOR_LOGIN, else
                           .cedar/secrets/frontend-perf-monitor.json in the CEDAR home)
  --monitor-password <pw>  its password (default: $CEDAR_PERF_MONITOR_PASSWORD, else the same file)
  --canary-host <host>     the name the bridge server reaches the canary under (default: 127.0.0.1)
  --allow-upstream-5xx     pass a 502, 503 or 504 that reports a registry the bridge could not use
  --terminology <mode>     poison rewrites real terminology answers; synthetic replaces every search
                           answer with a synthetic one (default: poison)
  --output <dir>           report directory (default: ops/e2e/reports/xss-extended)
`;

// ── surfaces ────────────────────────────────────────────────────────────────

const DESIGNER_READY = "#state";

/** The pages a live run visits, with what each must show. Identifiers are filled in once minted. */
export function extendedSurfaces(options, token, ids = {}) {
  const { monitoring, bridging, designer } = options.bases;
  const parts = options.parts;
  const surfaces = [];
  if (parts.includes("bridging")) {
    const doi = `${bridging}/doi/datacite/${enc(MOCK_SOURCE_ARTIFACT)}`;
    surfaces.push(
      { id: "bridging-doi-form", part: "bridging", app: "bridging", context: "user", step: "doi-form", mock: "form", url: doi,
        expect: [`${token} title label`, `${token} orcid label`, `${token}-draft`, `${token} affiliation value`, `${token} orcid result`],
        observe: [`${token} title value`, `${token} orcid verification`, `${token} ror label`] },
      { id: "bridging-doi-exists", part: "bridging", app: "bridging", context: "user", step: "doi-refusal", mock: "exists", url: doi,
        expect: ["A DOI already exists", "js-uri@bridging.existingDoi"] },
      { id: "bridging-doi-refusal", part: "bridging", app: "bridging", context: "user", step: "doi-refusal", mock: "refusal", url: doi,
        expect: [`${token} refusal`] },
      { id: "bridging-doi-unmocked", part: "bridging", app: "bridging", context: "user", step: "doi-refusal",
        url: `${bridging}/doi/datacite/${enc(poisoned(`${token} source`, "bridging.route"))}`,
        expect: ["Error Opening The DataCite Form"] },
    );
  }
  if (parts.includes("cevcd")) {
    surfaces.push(
      { id: "cevcd-stored-constraint", part: "cevcd", app: "designer", context: "user", step: "cevcd-rules", terminology: true,
        url: `${designer}/value-constraints/edit/${enc(ids.draft ?? "{draft}")}`,
        expect: [`${token} value constraint`, `${token} class label`, `${token} excluded label`],
        observe: [`${token} description`, `${token} javascript term`, `${token} branch label`, `${token} referenced constraint`,
          `${token} referenced description`, `${token} termLabel`, `${token} sourceName`] },
      // The draft's reference and javascript: IRI keep the preview from expanding it, so the preview
      // expands the published value constraint, whose one term the local store can expand. Designer
      // asks the resource server to expand a saved value constraint, so that answer is rewritten too.
      { id: "cevcd-expansion-preview", part: "cevcd", app: "designer", context: "user", step: "cevcd-preview", terminology: true, expansion: true,
        url: `${designer}/value-constraints/edit/${enc(ids.reference ?? "{reference}")}`,
        expect: [`${token} referenced constraint`, `${token} display`],
        observe: [`${token} termLabel`, `${token} message`, `${token} label`] },
      { id: "cetp-term-search", part: "cevcd", app: "designer", context: "user", step: "cetp-search", terminology: true,
        url: `${designer}/value-constraints/create?folderId=${enc(ids.folder ?? "{folder}")}`, expect: [`${token} termLabel`],
        observe: [`${token} definition`, `${token} label`, `${token} sourceName`] },
    );
  }
  if (parts.includes("monitoring")) {
    surfaces.push(
      { id: "monitoring-log-explorer", part: "monitoring", app: "monitoring", context: "monitor", step: "log-explorer",
        url: `${monitoring}/logs-explorer?q=${token}`, expect: [token, "@log.template", "@log.bridge"], reloadable: true,
        observe: ["@log.folder", "@log.anonymous"] },
      { id: "monitoring-log-trace", part: "monitoring", app: "monitoring", context: "monitor", step: "log-trace",
        url: `${monitoring}/logs-explorer?q=${token}`, expect: ["Request trace", GLOBAL_ID_PAYLOAD] },
      { id: "monitoring-resource-info", part: "monitoring", app: "monitoring", context: "monitor", step: "resource-info",
        url: `${monitoring}/resource-info`, expect: [`${token} value constraint`], observe: [`${token} class label`] },
    );
  }
  return surfaces;
}

/** The probe inventory, as --plan prints it. Reads only local fixture files and the Monitor account's secrets file. */
export function buildPlan(options, token = "XSSEXT<token>", environment = process.env) {
  const parts = options.parts;
  const account = monitorAccount(options, environment);
  const canary = `http://${options.canaryHost.includes(":") ? `[${options.canaryHost}]` : options.canaryHost}:0`;
  const probes = parts.includes("bridge") ? ssrfProbes(canary, { repo: options.bases.repo }) : [];
  const form = bridgingForm(token).body;
  return {
    tool: TOOL,
    mode: "live",
    host: options.host,
    parts,
    bases: options.bases,
    user: options.login,
    monitor: parts.includes("monitoring") ? (account.login ? { login: account.login, source: account.source } : { skipped: account.missing }) : null,
    keycloak: { base: options.keycloakBase, realm: options.keycloakRealm, client: "cedar-e2e" },
    output: join(options.output, "report.json"),
    payloads: PAYLOADS,
    globalIdPayload: { value: GLOBAL_ID_PAYLOAD, length: GLOBAL_ID_PAYLOAD.length, marker: "1" },
    monitoring: parts.includes("monitoring") ? {
      seeds: monitorSeeds(token, options.bases).map(seed => ({
        id: seed.id, auth: seed.auth, location: seed.location, url: seed.base + seedTarget(seed), loggedPath: seedPath(seed),
        ...(seed.globalRequestId ? { [GLOBAL_REQUEST_ID_HEADER]: seed.globalRequestId } : {}) })),
      query: logQuery(token, 0),
    } : null,
    bridge: parts.includes("bridge") ? {
      canary: `${canary} (port 0 stands for the ephemeral port a run binds)`,
      direct: options.bases.bridgeDirect,
      allowUpstream5xx: options.allowUpstream5xx,
      probes: probes.map(({ id, method, path, auth, body, rawBody, direct }) =>
        ({ id, method, path, auth, ...(body !== undefined ? { body } : {}), ...(rawBody !== undefined ? { rawBody } : {}), ...(direct ? { direct } : {}) })),
    } : null,
    bridging: parts.includes("bridging") ? {
      sourceArtifact: MOCK_SOURCE_ARTIFACT,
      doiForm: { fields: Object.keys(form.dataCiteTemplate._ui.propertyLabels).map(key => `${key} (${form.dataCiteTemplate.properties[key]._ui.inputType})`),
        draftDoi: form.draftDoi, affiliation: form.existingDataCiteMetadata.Affiliation },
      refusals: bridgingRefusals(token),
      authority: { search: authorityAnswers(token).search("orcid") },
      refusedMethods: "every non-GET request to the bridge server, so nothing is saved or minted",
    } : null,
    cevcd: parts.includes("cevcd") || parts.includes("monitoring") ? {
      fixtures: [
        { kind: "folder", parent: "home folder", name: `${token} folder` },
        { kind: "value-constraint", role: "referenced", publishedAs: REFERENCE_VERSION, yaml: referencedConstraintYaml(token) },
        { kind: "value-constraint", role: "draft", yaml: draftConstraintYaml(token, "<referenced value constraint>") },
      ],
      terminology: { mode: options.terminology, base: options.bases.terminology, textKeys: [...TERMINOLOGY_TEXT_KEYS], pickerQuery: PICKER_QUERY },
    } : null,
    surfaces: extendedSurfaces(options, token).map(({ id, part, app, context, url, expect, reloadable }) =>
      ({ id, part, app, context, url, expect, ...(reloadable ? { reloadable } : {}) })),
    assertions: [
      "every surface renders its expected text, so an error or blank page cannot pass",
      "window.__cedarXssHits stays empty in every frame, and no alert, confirm or prompt runs",
      "no payload markup reaches the DOM as an event-handler attribute, executable script element or javascript: URL",
      "no CSP violation names a payload marker or blocks an inline event handler",
      "no bridge server probe reaches the canary, redirects to it or gets an injected header back",
      `no bridge server probe is answered with a 5xx${options.allowUpstream5xx ? ", other than a documented report of an unusable registry" : ""}`,
    ],
    cleanup: parts.includes("cevcd") || parts.includes("monitoring")
      ? ["delete draft value constraint (If-Match, then GET expects 404)", "delete referenced value constraint (same)", "delete folder (same)"] : [],
  };
}

// ── runs ────────────────────────────────────────────────────────────────────

function reporter(secrets, keep) {
  return {
    log: message => console.log(redact(message, secrets, keep)),
    error: message => console.error(redact(message, secrets, keep)),
  };
}

async function arrive(page, ready, credentials, withAuthentication, timeout = 60_000) {
  await page.locator(`#username, ${ready}`).first().waitFor({ state: "visible", timeout });
  if (await page.locator("#username").isVisible()) {
    await withAuthentication(`XSS extended probe sign-in as ${credentials.login}`, async () => {
      await page.locator("#username").fill(credentials.login);
      await page.locator("#password").fill(credentials.password);
      await page.locator("#kc-login").click();
      await page.locator(ready).first().waitFor({ state: "visible", timeout });
    });
  }
}

/** Clicks the first match of `locator` until none is left or `limit` clicks are spent. */
async function clickEach(locator, limit) {
  for (let clicks = 0; clicks < limit; clicks++) {
    const next = locator.first();
    if (!(await next.count()) || !(await next.isVisible().catch(() => false))) return clicks;
    await next.click().catch(() => {});
  }
  return limit;
}

/** A surface result for a part that cannot run, which the summary counts as skipped. */
const skippedSurface = (surface, reason) => ({ id: surface.id, part: surface.part, app: surface.app, context: surface.context,
  url: scrubUrl(surface.url), status: "skip", reason, hits: [], dom: [], failures: [] });

/** The hits a surface recorded, each short marker given the location it stands for. */
function aliasHits(result) {
  for (const hit of result.hits ?? []) if (MARKER_ALIASES[hit.marker]) hit.alias = MARKER_ALIASES[hit.marker];
  return result;
}

function summarize(report, surfaces, orphans, extraFailures) {
  report.surfaces = surfaces;
  report.orphanHits = orphans;
  report.skipped = surfaces.filter(surface => surface.status === "skip").map(({ id, reason }) => ({ id, reason }));
  report.failures = [
    ...extraFailures,
    ...(report.ssrf?.failures ?? []),
    ...surfaces.flatMap(surface => surface.failures.map(failure => `${surface.id}: ${failure}`)),
    ...(orphans.length ? [`hits from pages no surface owns: ${orphans.map(hit => hit.marker).join(", ")}`] : []),
  ];
  report.totals = {
    surfaces: surfaces.length,
    passed: surfaces.filter(surface => surface.status === "pass").length,
    failed: surfaces.filter(surface => surface.status === "fail").length,
    skipped: surfaces.filter(surface => surface.status === "skip").length,
    hits: surfaces.reduce((sum, surface) => sum + surface.hits.length, 0) + orphans.length,
    domFindings: surfaces.reduce((sum, surface) => sum + surface.dom.length, 0),
    bridgeProbes: report.ssrf?.totals?.sent ?? 0,
    canaryHits: report.ssrf?.totals?.canaryHits ?? 0,
    bridgeServerErrors: report.ssrf?.totals?.serverErrors ?? 0,
  };
  report.status = report.failures.length ? "fail" : "pass";
  report.finishedAt = new Date().toISOString();
}

/** The live run: mint fixtures, seed logs, probe the bridge server, visit every surface, clean up, report. */
export async function runLive(options, out, secrets) {
  const token = runToken();
  const parts = options.parts;
  const report = {
    tool: TOOL, mode: "live", startedAt: new Date().toISOString(), host: options.host, parts, user: options.login, token,
    payloads: PAYLOADS.map(p => p.id), fixtures: {}, monitoring: null, ssrf: null, cleanup: [],
  };
  const extraFailures = [], surfaces = [], orphans = [];
  // The local stack serves self-signed leaves from the CEDAR CA, as rest/lib.mjs notes.
  process.env.NODE_TLS_REJECT_UNAUTHORIZED ??= "0";
  const { withAuthentication } = await import(pathToFileURL(join(E2E_DIR, "auth-activity.mjs")).href);
  const signInAs = (login, password, activity) => withAuthentication(activity, () => signIn({
    keycloak: options.keycloakBase, realm: options.keycloakRealm, username: login, password }));

  let userToken = null, rest = null, profile = null;
  try {
    out.log(`Signing in as ${options.login} through ${options.keycloakBase}`);
    userToken = await signInAs(options.login, options.password, "XSS extended probe REST sign-in");
    secrets.push(userToken);
    const sub = JSON.parse(Buffer.from(userToken.split(".")[1], "base64url").toString()).sub;
    const answer = await fetch(`${options.bases.user}/users/${enc(sub)}`, {
      headers: { Authorization: `Bearer ${await liveToken(userToken)}` }, signal: AbortSignal.timeout(30_000) });
    if (!answer.ok) throw new Error(`Reading the profile of ${options.login} failed: HTTP ${answer.status}`);
    profile = await answer.json();
    for (const key of profile.apiKeys ?? []) if (key?.key) secrets.push(key.key);
    rest = restClient({ base: options.bases.resource, authorization: async () => `Bearer ${await liveToken(userToken)}` });
  } catch (error) {
    extraFailures.push(`signing in as ${options.login} failed: ${error.message.split("\n")[0]}`);
    userToken = null;
  }
  const userAuthorization = userToken ? async () => `Bearer ${await liveToken(userToken)}` : null;

  const account = parts.includes("monitoring") ? monitorAccount(options) : null;
  if (account?.password) secrets.push(account.password);
  report.monitor = account ? (account.login ? { login: account.login, source: account.source } : { skipped: account.missing }) : null;

  const cleanup = cleanupStack();
  const ids = {};
  let browser;
  try {
    // Create the fixtures that the value-constraint designer and Monitoring's Resource Info open.
    if (userToken && (parts.includes("cevcd") || (parts.includes("monitoring") && account.login))) {
      const folder = await rest.call("POST", "/folders", { folderId: profile.homeFolderId, "schema:name": `${token} folder`,
        "schema:description": "Disposable folder for the extended XSS probe" });
      if (folder.status !== 201) throw new Error(`Creating the folder failed: ${folder.status} ${folder.text.slice(0, 300)}`);
      ids.folder = folder.body["@id"];
      cleanup.remove("folder", ids.folder);
      const create = async (role, yaml) => {
        const created = await rest.call("POST", `/value-constraints?folder_id=${enc(ids.folder)}`, yaml, { contentType: "application/yaml" });
        if (created.status !== 201) throw new Error(`Creating the ${role} value constraint failed: ${created.status} ${created.text.slice(0, 400)}`);
        cleanup.remove("value-constraint", created.body["@id"]);
        return created.body;
      };
      ids.reference = (await create("referenced", referencedConstraintYaml(token)))["@id"];
      const path = resourcePath("value-constraint", ids.reference);
      const published = await rest.mutate("PATCH", `${path}/publication`, { newVersion: REFERENCE_VERSION }, { etagPath: path, contentType: "application/json" });
      if (published.status !== 200) throw new Error(`Publishing the referenced value constraint failed: ${published.status} ${published.text.slice(0, 300)}`);
      const draft = await create("draft", draftConstraintYaml(token, ids.reference));
      ids.draft = draft["@id"];
      report.fixtures = { folder: ids.folder, reference: ids.reference, draft: ids.draft,
        storedJavascriptTermIri: (draft._valueConstraints?.values ?? []).some(value => String(value.termIri ?? "").startsWith("javascript:")) };
      out.log(`Fixtures minted under token ${token}`);
    }

    // Seed the log rows before the browser opens Monitoring.
    let monitorReady = false;
    if (parts.includes("monitoring")) {
      report.monitoring = { seeds: [], logs: null };
      if (!account.login) out.log(`Monitoring skipped: ${account.missing}`);
      else {
        const seeds = monitorSeeds(token, options.bases);
        const sendable = userAuthorization ? seeds : seeds.filter(seed => seed.auth !== "user");
        report.monitoring.seeds = await sendSeeds(sendable, userAuthorization);
        try {
          const monitorToken = await signInAs(account.login, account.password, "XSS extended probe Monitor sign-in");
          secrets.push(monitorToken);
          report.monitoring.logs = await awaitLogRows(options.bases.monitor, async () => `Bearer ${await liveToken(monitorToken)}`, token, sendable);
          if (report.monitoring.logs.missing.length)
            extraFailures.push(`monitoring: the monitor server never reported log rows for ${report.monitoring.logs.missing.join(", ")} (last status ${report.monitoring.logs.status})`);
          monitorReady = true;
        } catch (error) {
          extraFailures.push(`monitoring: signing in as ${account.login} failed: ${error.message.split("\n")[0]}`);
        }
      }
    }

    if (parts.includes("bridge")) report.ssrf = await runSsrf(options, out, { authorization: userAuthorization });

    const planned = extendedSurfaces(options, token, ids);
    const runnable = surface => {
      if (surface.context === "monitor" && !account?.login) return account.missing;
      if (surface.context === "monitor" && !monitorReady) return "the Monitor account could not sign in";
      if (surface.context === "user" && !userToken) return `${options.login} could not sign in`;
      if ((surface.part === "cevcd" || surface.id === "monitoring-resource-info") && !ids.draft) return "the value-constraint fixtures were not created";
      return null;
    };
    for (const surface of planned) {
      const reason = runnable(surface);
      if (reason) surfaces.push(skippedSurface(surface, reason));
    }
    const live = planned.filter(surface => !runnable(surface));
    if (live.length) {
      const { chromium } = await loadPlaywright(options.cedarHome);
      browser = await chromium.launch({ headless: !process.env.HEADED });
      const owners = new Map();
      const userCredentials = { login: options.login, password: options.password };
      const monitorCredentials = account?.login ? { login: account.login, password: account.password } : null;
      const form = bridgingForm(token), refusals = bridgingRefusals(token), authority = authorityAnswers(token);
      const mocks = { form, exists: refusals.exists, refusal: refusals.refusal };

      const designerReady = async (page, editor) => {
        await arrive(page, DESIGNER_READY, userCredentials, withAuthentication);
        await editor.waitFor({ timeout: 60_000 });
        // A published value constraint opens read-only.
        await page.locator(DESIGNER_READY).filter({ hasText: /^(Unmodified|Read only)$/ }).waitFor({ timeout: 60_000 });
      };
      const monitoringReady = async (page, ready) => {
        await arrive(page, `${ready}, app-no-access`, monitorCredentials, withAuthentication);
        if (await page.locator("app-no-access").isVisible()) throw new Error(`${monitorCredentials.login} lacks MONITOR_READ`);
      };
      const steps = {
        "doi-form": async page => {
          await arrive(page, "datacite-create-instance", userCredentials, withAuthentication);
          await page.locator("cedar-embeddable-editor").waitFor({ timeout: 60_000 });
          await page.getByText(`${token} orcid label`).first().waitFor({ timeout: 30_000 });
          const input = page.locator("app-cedar-input-orcid input").first();
          await input.click();
          await input.fill(token);
          const option = page.getByRole("option").filter({ hasText: `${token} orcid result` }).first();
          await option.waitFor({ timeout: 30_000 });
          await option.click();
          await page.locator("body").click({ position: { x: 5, y: 5 } }).catch(() => {});
        },
        "doi-refusal": async page => {
          await arrive(page, "datacite-create-instance", userCredentials, withAuthentication);
          await page.locator(".error-doi-container").first().waitFor({ timeout: 60_000 });
        },
        "cevcd-rules": async page => {
          const editor = page.locator("cedar-embeddable-value-constraint-designer");
          await designerReady(page, editor);
          await editor.getByText(`${token} class label`).first().waitFor({ timeout: 30_000 }).catch(() => {});
          await clickEach(editor.locator('cetp-constraint-table [aria-expanded="false"]'), 8);
          const exclude = editor.locator("details.vc-exclude");
          if (await exclude.count() && (await exclude.getAttribute("open")) === null) await exclude.locator("summary").click();
        },
        "cevcd-preview": async page => {
          const editor = page.locator("cedar-embeddable-value-constraint-designer");
          await designerReady(page, editor);
          await editor.locator("#vc-tab-preview").click();
          await editor.locator("cevcd-expansion-preview").waitFor({ timeout: 30_000 });
          await page.waitForLoadState("networkidle", { timeout: 15_000 }).catch(() => {});
        },
        "cetp-search": async page => {
          const editor = page.locator("cedar-embeddable-value-constraint-designer");
          await designerReady(page, editor);
          const coded = editor.getByRole("button", { name: "Controlled term", exact: true });
          if ((await coded.getAttribute("aria-pressed")) !== "true") await coded.click();
          const picker = editor.locator("cetp-term-picker").first();
          await picker.locator("input[type=search]").first().fill(PICKER_QUERY);
          await picker.locator(".title").filter({ hasText: token }).first().waitFor({ timeout: 30_000 });
          await picker.locator(".rowhead").first().click().catch(() => {});
          await picker.locator(".child").first().waitFor({ timeout: 15_000 }).catch(() => {});
        },
        "log-explorer": async page => {
          await monitoringReady(page, "app-log-explorer");
          const rows = page.locator("tr.main").filter({ hasText: token });
          await rows.first().waitFor({ timeout: 30_000 });
          const count = Math.min(await rows.count(), 12);
          for (let index = 0; index < count; index++) {
            const toggle = rows.nth(index).locator("button.row-toggle");
            if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
          }
          await page.locator("tr.detail").first().waitFor();
        },
        "log-trace": async page => {
          await monitoringReady(page, "app-log-explorer");
          const row = page.locator("tr.main").filter({ hasText: "@log.template" }).first();
          await row.waitFor({ timeout: 30_000 });
          await row.locator("button.row-toggle").click();
          await page.getByRole("button", { name: "open trace" }).first().click();
          await page.locator("dialog .tiles, dialog .banner.error").first().waitFor({ timeout: 30_000 });
        },
        "resource-info": async page => {
          await monitoringReady(page, "app-resource-info");
          await page.locator("app-resource-info textarea").fill(ids.draft);
          await page.getByRole("button", { name: "LOOK UP", exact: true }).click();
          await page.locator("app-json-view").first().waitFor({ timeout: 30_000 });
          const headers = page.locator("app-json-view mat-expansion-panel-header");
          for (let index = 0, count = await headers.count(); index < count; index++) await headers.nth(index).click();
          await page.locator("app-json-view pre").first().waitFor({ timeout: 15_000 });
        },
      };

      const contexts = {};
      for (const name of new Set(live.map(surface => surface.context)))
        contexts[name] = await instrumentedContext(browser, {}, owners, orphans);
      report.interception = {};
      for (const surface of live) {
        const terminology = terminologyStats(), bridge = bridgeStats();
        const result = await probeSurface(contexts[surface.context], {
          ...surface,
          beforeNavigation: async page => {
            if (surface.terminology) await routeTerminology(page, options.bases.terminology, token, terminology, { mode: options.terminology });
            if (surface.expansion) await routeTerminology(page, options.bases.resource, token, terminology, { path: EXPANSION_PATH });
            if (surface.part === "bridging") await routeBridge(page, options.bases.bridge, surface.mock ? { form: mocks[surface.mock], authority } : {}, bridge);
          },
          prepare: page => steps[surface.step](page, surface),
        }, owners, { outputDir: options.output, waitMs: surface.context === "monitor" ? 30_000 : 20_000 });
        result.part = surface.part;
        if (surface.terminology) report.interception[surface.id] = { terminology };
        if (surface.part === "bridging") report.interception[surface.id] = { bridge };
        surfaces.push(aliasHits(result));
        out.log(`${result.status === "pass" ? "✓" : "✗"} ${result.id}${result.failures.length ? ": " + result.failures.join("; ") : ""}`);
      }
      for (const context of Object.values(contexts)) await context.close().catch(() => {});
    }
  } catch (error) {
    extraFailures.push(error.message.split("\n")[0]);
  } finally {
    if (browser) await browser.close().catch(() => {});
    if (rest) {
      report.cleanup = await cleanup.run(rest);
      for (const step of report.cleanup) if (!step.ok)
        extraFailures.push(`cleanup: delete ${step.kind} ${step.id} failed (${step.status ?? "no status"}): ${step.detail ?? ""}`.trim());
      if (report.cleanup.length) out.log(`Cleanup: ${report.cleanup.filter(step => step.ok).length}/${report.cleanup.length} deletions confirmed`);
    }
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
  const secrets = [options.password, options.monitorPassword, environment.CEDAR_PERF_MONITOR_PASSWORD].filter(Boolean);
  const keep = [options.login, options.monitorLogin, environment.CEDAR_PERF_MONITOR_LOGIN].filter(Boolean);
  const out = reporter(secrets, keep);
  if (options.plan) {
    const plan = buildPlan(options, undefined, environment);
    const account = monitorAccount(options, environment);
    if (account.password) secrets.push(account.password);
    if (account.login) keep.push(account.login);
    console.log(redact(JSON.stringify(plan, null, 2), secrets, keep));
    return 0;
  }
  let report;
  try {
    report = await runLive(options, out, secrets);
  } catch (error) {
    report = { tool: TOOL, mode: "live", status: "fail", failures: [error.message.split("\n")[0]], surfaces: [], finishedAt: new Date().toISOString() };
  }
  if (report.monitor?.login) keep.push(report.monitor.login);
  const path = writeReport(options.output, report, secrets, keep);
  for (const failure of report.failures) out.error(`FAIL ${failure}`);
  const totals = report.totals ?? {};
  out.log(`${report.status === "pass" ? "PASS" : "FAIL"}: ${totals.passed ?? 0}/${totals.surfaces ?? 0} surfaces passed, ` +
    `${totals.skipped ?? 0} skipped; ${totals.bridgeProbes ?? 0} bridge probes, ${totals.canaryHits ?? 0} canary hits, ` +
    `${totals.bridgeServerErrors ?? 0} 5xx; report ${path}`);
  return report.status === "pass" ? 0 : 1;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exitCode = await main();
}

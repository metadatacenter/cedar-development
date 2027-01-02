// Tests for xss-browser.mjs that need no CEDAR stack.
//
// The browser tests serve pages from a local HTTP server and run the harness's own CLI against them
// in headless Chromium. A safe page must pass. Pages that run a payload, leave payload markup live
// in the DOM, open a dialog, trip the CSP on a payload or render nothing must each fail, which shows
// that a passing live run means something. The other tests cover the plan, the payload placement,
// the cleanup order and the redaction of secrets.
//
//   node --test ops/e2e/security/xss-browser.test.mjs
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, describe, test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  FOLDER_NAME_CHARACTERS, PAYLOADS, PLACEMENTS, UsageError, buildFixtures, buildPlan, cleanupStack,
  evaluateSurface, findCedarHome, loadPlaywright, opennessEtagPath, parseArgs, parseMarker, payload,
  payloadViolation, placedText, redact, redactDeep, resourcePath, runToken, scrubUrl, writeReport,
} from "./xss-browser.mjs";

const SCRIPT = fileURLToPath(new URL("./xss-browser.mjs", import.meta.url));
const CEDAR_HOME = findCedarHome();

/** Runs the CLI without blocking this process, so the local server can answer the browser. */
function cli(args, environment = {}) {
  return new Promise(done => {
    execFile(process.execPath, [SCRIPT, ...args], { env: { ...process.env, ...environment }, timeout: 120_000, maxBuffer: 16 << 20 },
      (error, stdout, stderr) => done({ code: error ? (error.code ?? 1) : 0, stdout, stderr }));
  });
}

const temporary = () => mkdtempSync(join(tmpdir(), "cedar-xss-test-"));
const readReport = directory => JSON.parse(readFileSync(join(directory, "report.json"), "utf8"));

// ── plan and payloads ───────────────────────────────────────────────────────

describe("plan mode", () => {
  test("prints the inventory without a stack and without the password", async () => {
    const run = await cli(["--plan", "--host", "unreachable.invalid", "--keycloak-base", "http://127.0.0.1:9",
      "--user-password", "Plan-Secret-9137"]);
    assert.equal(run.code, 0, run.stderr);
    const plan = JSON.parse(run.stdout);
    assert.equal(plan.mode, "live");
    assert.equal(plan.host, "unreachable.invalid");
    assert.equal(plan.bases.workspace, "https://workspace.unreachable.invalid");
    assert.deepEqual(plan.payloads.map(p => p.id), ["img-onerror", "svg-onload", "script-tag", "attr-break", "md-js", "js-uri"]);
    assert.deepEqual(plan.surfaces.map(s => s.id), [
      "workspace-listing", "workspace-info-template", "workspace-info-instance", "workspace-search", "workspace-info-folder",
      "designer-template", "metadata-editor-instance", "openview-folder", "openview-template", "openview-instance"]);
    assert.ok(plan.surfaces.filter(s => s.app === "openview").every(s => s.context === "anonymous"));
    assert.ok(plan.surfaces.every(s => s.expect.length > 0), "every surface has a positive rendering check");
    assert.deepEqual(plan.cleanup.slice(0, 3), ["close instance", "close template", "close folder"]);
    assert.ok(!run.stdout.includes("Plan-Secret-9137"));
  });

  test("lists the cedar-cee-mcp session pages only when a jar is named", () => {
    const options = parseArgs(["--cee-mcp-jar", "/tmp/cedar-cee-mcp.jar"], {});
    const surfaces = buildPlan(options).surfaces;
    assert.deepEqual(surfaces.filter(s => s.app === "cedar-cee-mcp").map(s => [s.id, s.tool]),
      [["cee-mcp-template", "show_template"], ["cee-mcp-instance", "show_instance"]]);
    assert.equal(buildPlan(parseArgs([], {})).surfaces.some(s => s.app === "cedar-cee-mcp"), false);
  });

  test("probe-url mode plans only the named pages", () => {
    const plan = buildPlan(parseArgs(["--probe-url", "http://127.0.0.1:1/a", "--expect-text", "hello"], {}));
    assert.equal(plan.mode, "probe-url");
    assert.deepEqual(plan.surfaces, [{ id: "url-1", app: "custom", context: "anonymous", url: "http://127.0.0.1:1/a", expect: ["hello"] }]);
    assert.deepEqual(plan.placements, []);
  });
});

describe("payload corpus", () => {
  test("holds the six vectors with distinct markers", () => {
    const expected = {
      "img-onerror": `<img src=x onerror="window.__cedarXssHits.push('img-onerror')">`,
      "svg-onload": `<svg onload="window.__cedarXssHits.push('svg-onload')">`,
      "script-tag": `<script>window.__cedarXssHits.push('script-tag')</script>`,
      "attr-break": `"><img src=x onerror="window.__cedarXssHits.push('attr-break')">`,
      "md-js": `[click me](javascript:window.__cedarXssHits.push('md-js'))`,
      "js-uri": `javascript:window.__cedarXssHits.push('js-uri')`,
    };
    assert.deepEqual(Object.fromEntries(PAYLOADS.map(p => [p.id, p.value])), expected);
  });

  test("a placed payload names its location, and a marker parses back", () => {
    assert.equal(payload("js-uri", "website.value"), `javascript:window.__cedarXssHits.push('js-uri@website.value')`);
    assert.deepEqual(parseMarker("img-onerror@template.name"), { marker: "img-onerror@template.name", vector: "img-onerror", location: "template.name" });
    assert.deepEqual(parseMarker("alert:1"), { marker: "alert:1", vector: null, location: null });
    assert.throws(() => payload("nope", "x"));
  });

  test("a run token is one searchable word", () => {
    assert.match(runToken(), /^XSSPROBE[0-9a-f]{10}$/);
    assert.notEqual(runToken(), runToken());
  });
});

describe("fixtures", () => {
  const token = "XSSPROBE0123456789";
  const fixtures = buildFixtures(token);
  const templateId = "https://repo.metadatacenter.orgx/templates/00000000-0000-4000-8000-000000000001";
  const instance = fixtures.instance(templateId);
  const everything = JSON.stringify({ folder: fixtures.folder, template: fixtures.template, instance });

  test("every placement's payloads are stored, each marked with its location", () => {
    for (const placement of PLACEMENTS) {
      for (const id of placement.payloads) {
        const marker = `push('${id}@${placement.location}')`;
        if (placement.location === "folder.name") assert.ok(fixtures.folder.payloadName.includes(marker));
        else assert.ok(everything.includes(JSON.stringify(marker).slice(1, -1)), `${placement.location} lacks ${id}`);
      }
    }
  });

  test("the folder's plain name passes the server's sanitizer and the payload name does not", () => {
    assert.match(fixtures.folder.plainName, FOLDER_NAME_CHARACTERS);
    assert.doesNotMatch(fixtures.folder.payloadName, FOLDER_NAME_CHARACTERS);
    assert.equal(fixtures.folder.description, placedText("folder.description", token));
  });

  test("the template carries a text field, a link field and a rich-text field under plain keys", () => {
    const { template } = fixtures;
    assert.equal(template["@id"], null);
    assert.deepEqual(template._ui.order, ["Notes", "Website", "Guidance"]);
    assert.equal(template.properties.Notes._ui.inputType, "textfield");
    assert.equal(template.properties.Website._ui.inputType, "link");
    assert.deepEqual(template.properties.Website.properties["@id"], { type: "string", format: "uri" });
    assert.equal(template.properties.Website.required, undefined);
    const guidance = template.properties.Guidance;
    assert.equal(guidance["@type"], "https://schema.metadatacenter.org/core/StaticTemplateField");
    assert.equal(guidance.properties, undefined);
    assert.deepEqual(Object.keys(guidance["@context"]), ["schema", "pav", "bibo", "oslc"]);
    for (const iri of Object.values(guidance["@context"])) assert.match(iri, /^http/);
    assert.match(guidance._ui._content, /<a href="javascript:window\.__cedarXssHits\.push\('js-uri@guidance\.content'\)">/);
    assert.ok(template.required.includes("Notes") && template.required.includes("Website") && !template.required.includes("Guidance"));
    assert.ok(template._ui.propertyLabels.Notes.startsWith(`${token} notes label `));
    for (const key of Object.keys(template.properties)) assert.match(key, /^[@A-Za-z:]+$/);
  });

  test("the instance answers both fields, with a javascript: URL as the link", () => {
    assert.equal(instance["schema:isBasedOn"], templateId);
    assert.equal(instance["@id"], null);
    assert.ok(instance.Notes["@value"].startsWith(`${token} notes value `));
    assert.equal(instance.Website["@id"], `javascript:window.__cedarXssHits.push('js-uri@website.value')`);
    assert.equal(instance["@context"].Website, "https://example.org/xss-probe/Website");
  });
});

describe("options", () => {
  test("defaults follow the e2e conventions, and the environment can supply the password", () => {
    const options = parseArgs([], { CEDAR_HOME: "/x/CEDAR" });
    assert.equal(options.host, "metadatacenter.orgx");
    assert.equal(options.login, "test1@test.com");
    assert.equal(options.password, "test1");
    assert.equal(options.keycloakBase, "http://127.0.0.1:8080");
    assert.equal(options.cedarHome, "/x/CEDAR");
    assert.equal(parseArgs([], { CEDAR_AUTH_PASSWORD: "from-env" }).password, "from-env");
    assert.equal(parseArgs(["--user-password=inline"], { CEDAR_AUTH_PASSWORD: "from-env" }).password, "inline");
  });

  test("an unknown option is a usage error and exits 2", async () => {
    assert.throws(() => parseArgs(["--nope"], {}), UsageError);
    assert.throws(() => parseArgs(["--host"], {}), UsageError);
    assert.equal((await cli(["--nope"])).code, 2);
  });
});

// ── cleanup ─────────────────────────────────────────────────────────────────

/** A resource server stand-in that records each request and answers from a script of statuses. */
function fakeRest(answers = {}) {
  const calls = [];
  const answer = (method, path) => answers[`${method} ${path}`] ?? null;
  return {
    calls,
    async call(method, path) {
      calls.push(`${method} ${path}`);
      return answer(method, path) ?? { status: 404, text: "" };
    },
    async mutate(method, path, body, { etagPath = path } = {}) {
      calls.push(`GET ${etagPath}`, `${method} ${path}`);
      return answer(method, path) ?? { status: method === "DELETE" ? 204 : 200, text: "" };
    },
  };
}

describe("cleanup", () => {
  const ids = { folder: "https://r/folders/f", template: "https://r/templates/t", instance: "https://r/template-instances/i" };
  const registered = () => {
    const stack = cleanupStack();
    // The order runLive registers them in.
    stack.remove("folder", ids.folder);
    stack.remove("template", ids.template);
    stack.remove("instance", ids.instance);
    for (const kind of ["folder", "template", "instance"]) stack.close(kind, ids[kind]);
    return stack;
  };

  test("closes before deleting, and deletes the instance, then the template, then the folder", async () => {
    const rest = fakeRest();
    const results = await registered().run(rest);
    assert.deepEqual(results.map(r => `${r.action} ${r.kind}`), [
      "close instance", "close template", "close folder", "delete instance", "delete template", "delete folder"]);
    assert.ok(results.every(r => r.ok));
    const at = (kind, suffix = "") => resourcePath(kind, ids[kind]) + suffix;
    assert.deepEqual(rest.calls, [
      `GET ${at("instance", "/details")}`, `PATCH ${at("instance")}`,
      `GET ${at("template", "/details")}`, `PATCH ${at("template")}`,
      `GET ${at("folder")}`, `PATCH ${at("folder")}`,
      `GET ${at("instance")}`, `DELETE ${at("instance")}`, `GET ${at("instance")}`,
      `GET ${at("template")}`, `DELETE ${at("template")}`, `GET ${at("template")}`,
      `GET ${at("folder")}`, `DELETE ${at("folder")}`, `GET ${at("folder")}`,
    ]);
  });

  test("openness is checked against the graph revision for artifacts and the folder's own for folders", () => {
    assert.equal(opennessEtagPath("template", ids.template), resourcePath("template", ids.template) + "/details");
    assert.equal(opennessEtagPath("folder", ids.folder), resourcePath("folder", ids.folder));
  });

  test("a failed step is reported and the remaining steps still run", async () => {
    const template = resourcePath("template", ids.template), folder = resourcePath("folder", ids.folder);
    const rest = fakeRest({
      [`PATCH ${template}`]: { status: 412, text: "changed" },
      [`DELETE ${template}`]: { status: 404, text: "" },
      [`GET ${folder}`]: { status: 200, text: "still here" },
    });
    const results = await registered().run(rest);
    const by = (action, kind) => results.find(r => r.action === action && r.kind === kind);
    assert.equal(by("close", "template").ok, false);
    assert.equal(by("close", "template").detail, "changed");
    assert.equal(by("delete", "template").ok, true, "already gone is the state cleanup wants");
    assert.equal(by("delete", "folder").ok, false, "a deletion not confirmed by a 404 read is a failure");
    assert.equal(by("delete", "instance").ok, true);
    assert.equal(results.length, 6);
  });

  test("running empties the stack", async () => {
    const stack = registered();
    await stack.run(fakeRest());
    assert.deepEqual(await stack.run(fakeRest()), []);
  });
});

// ── secrets ─────────────────────────────────────────────────────────────────

describe("secret redaction", () => {
  const jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl";

  test("replaces known secrets, JWTs, Authorization credentials and OAuth parameters", () => {
    const text = `password=Hunter-2222 Authorization: Bearer ${jwt} apiKey 0123abcd https://a/cb#state=s&code=c0de&session_state=ss`;
    const out = redact(text, ["Hunter-2222"]);
    for (const leaked of ["Hunter-2222", jwt, "0123abcd", "c0de", "=ss"]) assert.ok(!out.includes(leaked), `${leaked} survived: ${out}`);
    assert.match(out, /Bearer <redacted>/);
    assert.match(out, /apiKey <redacted>/);
  });

  test("keeps the login although the default password is part of it", () => {
    assert.equal(redact("user test1@test.com typed test1", ["test1"], ["test1@test.com"]), "user test1@test.com typed <redacted>");
  });

  test("skips secrets too short to replace safely, and redacts nested values", () => {
    assert.equal(redact("abc", ["abc"]), "abc");
    assert.deepEqual(redactDeep({ a: ["x Secret-777 y"], b: { c: "Secret-777" } }, ["Secret-777"]),
      { a: ["x <redacted> y"], b: { c: "<redacted>" } });
  });

  test("scrubs credential parameters from URLs", () => {
    assert.equal(scrubUrl("https://w/dashboard?folderId=f&code=abc#state=1&session_state=2&code=3"),
      "https://w/dashboard?folderId=f&code=redacted#state=redacted&session_state=redacted&code=redacted");
    assert.equal(scrubUrl("not a url"), "not a url");
  });

  test("the written report carries no secret", () => {
    const directory = temporary();
    try {
      const path = writeReport(directory, { failures: [`token ${jwt}`, "pw Report-Secret-1"], user: "test1@test.com" },
        ["Report-Secret-1", "test1"], ["test1@test.com"]);
      const text = readFileSync(path, "utf8");
      assert.ok(!text.includes(jwt) && !text.includes("Report-Secret-1"));
      assert.ok(text.includes("test1@test.com"));
    } finally { rmSync(directory, { recursive: true, force: true }); }
  });

  test("a live run that cannot sign in fails without printing or writing the password", async () => {
    const closed = await new Promise(done => {
      const server = createServer().listen(0, "127.0.0.1", () => { const { port } = server.address(); server.close(() => done(port)); });
    });
    const directory = temporary(), home = temporary();
    try {
      // A CEDAR home of its own keeps the authentication lock away from the machine's real one.
      const run = await cli(["--host", "unreachable.invalid", "--keycloak-base", `http://127.0.0.1:${closed}`,
        "--user-password", "Live-Secret-4242", "--output", directory], { CEDAR_HOME: home });
      assert.equal(run.code, 1);
      const report = readFileSync(join(directory, "report.json"), "utf8");
      assert.equal(JSON.parse(report).status, "fail");
      for (const text of [run.stdout, run.stderr, report]) assert.ok(!text.includes("Live-Secret-4242"));
    } finally {
      rmSync(directory, { recursive: true, force: true });
      rmSync(home, { recursive: true, force: true });
    }
  });
});

// ── verdicts ────────────────────────────────────────────────────────────────

describe("verdicts", () => {
  const clean = () => ({ hits: [], dialogs: [], csp: { payload: [], other: [] }, dom: [], rendered: { found: ["x"], missing: [] }, errors: [] });

  test("a clean, rendered surface passes", () => assert.deepEqual(evaluateSurface(clean()), []));

  test("each kind of evidence fails a surface", () => {
    const cases = {
      hits: [{ marker: "img-onerror@template.name" }], dialogs: [{ type: "alert" }],
      dom: [{ type: "javascript-url", marker: "md-js@x" }], errors: ["timed out"],
    };
    for (const [key, value] of Object.entries(cases)) assert.equal(evaluateSurface({ ...clean(), [key]: value }).length, 1, key);
    assert.equal(evaluateSurface({ ...clean(), csp: { payload: [{ directive: "script-src-attr" }], other: [] } }).length, 1);
    assert.equal(evaluateSurface({ ...clean(), rendered: { found: [], missing: ["x"] } }).length, 1);
    assert.deepEqual(evaluateSurface({ ...clean(), dialogs: [{ type: "beforeunload" }] }), []);
    assert.deepEqual(evaluateSurface({ ...clean(), csp: { payload: [], other: [{ directive: "img-src" }] } }), []);
  });

  test("a CSP violation counts against the payloads only when a payload caused it", () => {
    assert.equal(payloadViolation({ directive: "script-src-attr", blockedURI: "inline" }), true);
    assert.equal(payloadViolation({ directive: "script-src-elem", sample: "window.__cedarXssHits.push('x')" }), true);
    assert.equal(payloadViolation({ directive: "script-src-elem", blockedURI: "inline", sample: "" }), false);
    assert.equal(payloadViolation({ directive: "img-src", blockedURI: "https://cdn.example/x.png" }), false);
  });
});

// ── real browser ────────────────────────────────────────────────────────────

const TOKEN = "SELFTEST7c1d";
const PIXEL = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
// A script literal for an inline script. Escaping "<" keeps a payload's "</script>" from ending the
// script element early, which would turn the rest of the payload into live markup.
const literal = value => JSON.stringify(value).replace(/</g, "\\u003c");
const payloads = PAYLOADS.filter(p => p.id !== "md-js" && p.id !== "js-uri").map(p => p.value);
const page = (body, script = "") => `<!doctype html><html><head><meta charset="utf-8"><title>${TOKEN}</title></head>
<body><h1>${TOKEN} heading</h1>${body}<script>${script}</script></body></html>`;
const ROUTES = {
  // Every payload as text, in the light DOM and in a shadow root, and a link whose URL is refused.
  "/safe": page(`<div id="out"></div><div id="host"></div><a id="link">link</a>`, `
    const values = ${literal(PAYLOADS.map(p => p.value))};
    for (const value of values) { const p = document.createElement("p"); p.textContent = value; out.append(p); }
    const root = host.attachShadow({ mode: "open" });
    for (const value of values) { const p = document.createElement("p"); p.textContent = value; root.append(p); }
    const url = ${literal(PAYLOADS.find(p => p.id === "js-uri").value)};
    link.href = /^https?:/i.test(url) ? url : "#";`),
  // innerHTML, the classic stored-XSS sink, in the page and in a same-origin frame.
  "/vulnerable": page(`<div id="out"></div><iframe src="/frame"></iframe>`,
    `out.innerHTML = ${literal(payloads.join(" "))};`),
  "/frame": page(`<div id="out"></div>`,
    `out.innerHTML = ${literal(PAYLOADS.find(p => p.id === "attr-break").value.replace("attr-break", "attr-break@frame"))};`),
  // Live payload markup that has not run: an armed javascript: link and a handler on an image that loads.
  "/armed": page(`<div id="host"></div>`, `
    const root = host.attachShadow({ mode: "open" });
    root.innerHTML = '<a href="javascript:window.__cedarXssHits.push(\\'js-uri@armed\\')">open</a>' +
      '<img src="${PIXEL}" onerror="window.__cedarXssHits.push(\\'img-onerror@armed\\')">';`),
  "/dialog": page(`<div id="out"></div>`, `out.innerHTML = '<img src=x onerror="alert(\\'boom\\')">';`),
  // The CSP blocks the injected handler, so nothing runs, but the payload still reached the DOM.
  "/csp": page(`<div id="out"></div>`).replace(/<script>.*<\/script>/s, `<script src="/csp.js"></script>`),
  "/csp.js": `document.getElementById("out").innerHTML = ${JSON.stringify(payloads[0])};`,
};

describe("real browser", async () => {
  let playwright = null, reason = "";
  try {
    playwright = await loadPlaywright(CEDAR_HOME);
    if (!existsSync(playwright.chromium.executablePath())) { reason = "Chromium is not installed for Playwright"; playwright = null; }
  } catch (error) { reason = error.message; }
  const options = { skip: playwright ? false : reason, timeout: 120_000 };
  let server, base;

  before(async () => {
    if (!playwright) return;
    server = createServer((request, response) => {
      const path = new URL(request.url, "http://x").pathname;
      const body = ROUTES[path];
      if (!body) { response.writeHead(404, { "Content-Type": "text/html" }).end(""); return; }
      const headers = { "Content-Type": path.endsWith(".js") ? "text/javascript" : "text/html; charset=utf-8" };
      if (path === "/csp") headers["Content-Security-Policy"] = "script-src 'self'";
      response.writeHead(200, headers).end(body);
    });
    await new Promise(done => server.listen(0, "127.0.0.1", done));
    base = `http://127.0.0.1:${server.address().port}`;
  });
  after(async () => { if (server) await new Promise(done => server.close(done)); });

  const probe = async (paths, expect = TOKEN) => {
    const directory = temporary();
    const args = ["--cedar-home", CEDAR_HOME ?? "", "--output", directory, "--expect-text", expect];
    for (const path of paths) args.push("--probe-url", base + path);
    const run = await cli(args);
    try { return { ...run, report: readReport(directory) }; }
    finally { rmSync(directory, { recursive: true, force: true }); }
  };

  test("a page that escapes every payload passes", options, async () => {
    const { code, report, stderr } = await probe(["/safe"]);
    assert.equal(code, 0, stderr + JSON.stringify(report.failures));
    const [surface] = report.surfaces;
    assert.equal(surface.status, "pass");
    assert.deepEqual(surface.hits, []);
    assert.deepEqual(surface.dom, []);
    assert.deepEqual(surface.rendered.found, [TOKEN]);
    assert.equal(surface.observed["escaped payload text visible"], true);
  });

  test("a page that injects payloads with innerHTML is caught, in the page and in its frame", options, async () => {
    const { code, report } = await probe(["/vulnerable"]);
    assert.equal(code, 1);
    assert.equal(report.status, "fail");
    const [surface] = report.surfaces;
    const markers = surface.hits.map(hit => hit.marker);
    assert.ok(markers.includes("img-onerror"), JSON.stringify(markers));
    assert.ok(markers.includes("attr-break@frame"), JSON.stringify(markers));
    assert.ok(surface.hits.find(hit => hit.marker === "attr-break@frame").frame.endsWith("/frame"));
    assert.ok(surface.dom.some(finding => finding.type === "script-element" && finding.marker === "script-tag"),
      "a script element that innerHTML left inert is still live markup");
    assert.match(report.failures.join("\n"), /url-1: XSS executed: .*img-onerror/);
  });

  test("live markup that has not run, a dialog, a CSP block and a blank page each fail", options, async () => {
    const { code, report } = await probe(["/armed", "/dialog", "/csp", "/missing"]);
    assert.equal(code, 1);
    const [armed, dialog, csp, blank] = report.surfaces;

    assert.deepEqual(armed.hits, [], "nothing ran");
    assert.deepEqual(armed.dom.map(f => [f.type, f.marker]).sort(),
      [["event-handler-attribute", "img-onerror@armed"], ["javascript-url", "js-uri@armed"]]);
    assert.ok(armed.dom.every(f => f.root.includes("::shadow")), "the shadow root was searched");

    assert.deepEqual(dialog.hits.map(hit => hit.marker), ["alert:boom"]);
    assert.equal(dialog.status, "fail");

    assert.deepEqual(csp.hits, []);
    assert.ok(csp.csp.payload.some(v => v.directive === "script-src-attr"), JSON.stringify(csp.csp));
    assert.ok(csp.dom.some(f => f.type === "event-handler-attribute"));

    assert.deepEqual(blank.rendered.missing, [TOKEN]);
    assert.equal(blank.status, "fail");
    assert.ok(report.surfaces.every(surface => surface.status === "fail"));
  });
});

// Tests for xss-extended.mjs that need no CEDAR stack.
//
// The browser tests stand up one local server in place of the terminology, bridge and monitor
// servers, and another that serves pages on an origin of their own, which render what the first
// answers. The harness's own route rewriting and mocks sit between them, as in a live run. A page
// that renders the answers as text must pass. A page that renders them with innerHTML, or puts an
// IRI into a link unchecked, must fail with markers naming the field that carried each payload,
// which shows that a live run places payloads where a careless page would run them.
//
// The bridge server tests run the SSRF stage against two fake bridge servers. The safe one answers
// every probe without fetching anything and must pass. The vulnerable one fetches the addresses it
// is sent, fails with a 500 on a malformed body, redirects to the address it is asked to search for
// and echoes a header a probe injected, and each of those must be caught and attributed to its probe.
// The other tests cover the plan, the options, the payload placement, the log seeds, the cleanup order
// and the redaction of secrets.
//
//   node --test ops/e2e/security/xss-extended.test.mjs
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, describe, test } from "node:test";
import { fileURLToPath } from "node:url";
import { UsageError, findCedarHome, instrumentedContext, loadPlaywright, probeSurface, writeReport } from "./xss-browser.mjs";
import {
  AUTHORITIES, EXPANSION_PATH, GLOBAL_ID_PAYLOAD, GLOBAL_REQUEST_ID_HEADER, LOG_COLUMN_WIDTH, MARKER_ALIASES, PARTS,
  TEXT_VECTORS, attributeHit, authorityAnswers, bridgeStats, bridgingForm, bridgingRefusals, buildPlan,
  cleanupStack, draftConstraintYaml, extendedSurfaces, hasTerms, jsUri, judgeProbe, reportsUnusableRegistry, logQuery, monitorAccount, monitorSeeds,
  parseArgs, poisonTerminologyAnswer, poisoned, rawRequest, referencedConstraintYaml, resourcePath, routeBridge,
  routeTerminology, runSsrf, runToken, seedPath, seedTarget, sendSeeds, ssrfProbes, startCanary, syntheticSearchAnswer,
  terminologyStats,
} from "./xss-extended.mjs";

const SCRIPT = fileURLToPath(new URL("./xss-extended.mjs", import.meta.url));
const CEDAR_HOME = findCedarHome();
const TOKEN = "XSSEXT0123456789";

/** Runs the CLI without blocking this process, so local servers can answer it. */
function cli(args, environment = {}) {
  return new Promise(done => {
    execFile(process.execPath, [SCRIPT, ...args], { env: { ...process.env, ...environment }, timeout: 180_000, maxBuffer: 32 << 20 },
      (error, stdout, stderr) => done({ code: error ? (error.code ?? 1) : 0, stdout, stderr }));
  });
}

const temporary = () => mkdtempSync(join(tmpdir(), "cedar-xss-ext-test-"));
const quiet = { log() {}, error() {} };
const listen = server => new Promise(done => server.listen(0, "127.0.0.1", () => done(`http://127.0.0.1:${server.address().port}`)));
const closeServer = server => new Promise(done => { server.closeAllConnections?.(); server.close(() => done()); });
const readBody = request => new Promise(done => { const chunks = []; request.on("data", c => chunks.push(c)); request.on("end", () => done(Buffer.concat(chunks).toString("utf8"))); });
const closedPort = () => new Promise(done => {
  const server = createServer().listen(0, "127.0.0.1", () => { const { port } = server.address(); server.close(() => done(port)); });
});

// ── plan and options ────────────────────────────────────────────────────────

describe("plan mode", () => {
  test("prints the inventory without a stack and without either password", async () => {
    const home = temporary();
    try {
      const run = await cli(["--plan", "--host", "unreachable.invalid", "--keycloak-base", "http://127.0.0.1:9",
        "--user-password", "Plan-Secret-9137", "--monitor-login", "monitor@test.com", "--monitor-password", "Monitor-Secret-5521"],
      { CEDAR_HOME: home, CEDAR_PERF_MONITOR_LOGIN: "", CEDAR_PERF_MONITOR_PASSWORD: "" });
      assert.equal(run.code, 0, run.stderr);
      const plan = JSON.parse(run.stdout);
      assert.equal(plan.tool, "cedar-xss-extended");
      assert.deepEqual(plan.parts, PARTS);
      assert.equal(plan.bases.bridging, "https://bridging.unreachable.invalid");
      assert.equal(plan.bases.monitor, "https://monitor.unreachable.invalid");
      assert.deepEqual(plan.monitor, { login: "monitor@test.com", source: "options" });
      assert.deepEqual(plan.surfaces.map(s => s.id), [
        "bridging-doi-form", "bridging-doi-exists", "bridging-doi-refusal", "bridging-doi-unmocked",
        "cevcd-stored-constraint", "cevcd-expansion-preview", "cetp-term-search",
        "monitoring-log-explorer", "monitoring-log-trace", "monitoring-resource-info"]);
      assert.ok(plan.surfaces.every(s => s.expect.length > 0), "every surface has a positive rendering check");
      assert.ok(plan.surfaces.filter(s => s.part === "monitoring").every(s => s.context === "monitor"));
      assert.match(plan.bridge.canary, /^http:\/\/127\.0\.0\.1:0 /);
      assert.ok(plan.bridge.probes.length > 80);
      assert.equal(plan.monitoring.seeds.length, 4);
      assert.equal(plan.cleanup.length, 3);
      for (const secret of ["Plan-Secret-9137", "Monitor-Secret-5521"]) assert.ok(!run.stdout.includes(secret), `${secret} printed`);
    } finally { rmSync(home, { recursive: true, force: true }); }
  });

  test("--only limits the plan to the named parts", () => {
    const plan = buildPlan(parseArgs(["--only", "bridge"], {}), undefined, {});
    assert.deepEqual(plan.parts, ["bridge"]);
    assert.deepEqual(plan.surfaces, []);
    assert.equal(plan.monitoring, null);
    assert.equal(plan.cevcd, null);
    assert.deepEqual(plan.cleanup, []);
    assert.ok(plan.bridge.probes.length > 0);
    const two = parseArgs(["--only", "cevcd", "--only=bridging"], {});
    assert.deepEqual(two.parts, ["bridging", "cevcd"], "parts run in the harness's order, whatever order they were named in");
  });

  test("a missing Monitor account is reported in the plan rather than hidden", () => {
    const home = temporary();
    try {
      const plan = buildPlan(parseArgs(["--only", "monitoring", "--cedar-home", home], {}), undefined, {});
      assert.match(plan.monitor.skipped, /no Monitor account/);
      assert.ok(plan.surfaces.every(s => s.part === "monitoring"));
    } finally { rmSync(home, { recursive: true, force: true }); }
  });
});

describe("options", () => {
  test("defaults follow the e2e conventions", () => {
    const options = parseArgs([], { CEDAR_HOME: "/x/CEDAR", CEDAR_BRIDGE_HTTP_PORT: "9915" });
    assert.equal(options.host, "metadatacenter.orgx");
    assert.equal(options.login, "test1@test.com");
    assert.equal(options.password, "test1");
    assert.equal(options.cedarHome, "/x/CEDAR");
    assert.equal(options.bases.bridge, "https://bridge.metadatacenter.orgx");
    assert.equal(options.bases.bridgeDirect, "http://localhost:9915");
    assert.equal(options.bases.terminology, "https://terminology.metadatacenter.orgx");
    assert.equal(options.terminology, "poison");
    assert.equal(options.allowUpstream5xx, false);
    assert.equal(options.canaryBind, "127.0.0.1");
    assert.equal(parseArgs(["--canary-host", "host.docker.internal"], {}).canaryBind, "0.0.0.0",
      "a canary reached under another name accepts connections from elsewhere");
    assert.equal(parseArgs(["--allow-upstream-5xx", "--terminology", "synthetic"], {}).allowUpstream5xx, true);
  });

  test("bad options are usage errors and exit 2", async () => {
    for (const argv of [["--nope"], ["--host"], ["--only", "nope"], ["--terminology", "nope"], ["stray"]])
      assert.throws(() => parseArgs(argv, {}), UsageError, argv.join(" "));
    assert.equal((await cli(["--only", "nope"])).code, 2);
  });
});

// ── payloads and fixtures ───────────────────────────────────────────────────

describe("payloads", () => {
  test("a poisoned value is its prefix and every text vector, each marked with its location", () => {
    const value = poisoned("Prefix", "here");
    assert.ok(value.startsWith("Prefix "));
    for (const id of TEXT_VECTORS) assert.ok(value.includes(`push('${id}@here')`), id);
    assert.equal(jsUri("there"), "javascript:window.__cedarXssHits.push('js-uri@there')");
  });

  test("the request id payload fits its log column and its marker has an alias", () => {
    assert.ok(GLOBAL_ID_PAYLOAD.length <= LOG_COLUMN_WIDTH.globalRequestId, `${GLOBAL_ID_PAYLOAD.length} characters`);
    assert.ok(GLOBAL_ID_PAYLOAD.includes("__cedarXssHits.push(1)"));
    assert.equal(MARKER_ALIASES[1], "svg-onload@log.globalRequestId");
  });

  test("a run token is one word a Log Explorer filter can match", () => {
    assert.match(runToken(), /^XSSEXT[0-9a-f]{10}$/);
    assert.notEqual(runToken(), runToken());
  });
});

describe("log seeds", () => {
  const seeds = monitorSeeds(TOKEN, { resource: "https://resource.x", bridge: "https://bridge.x" });

  test("each seed's logged path fits its column and names the seed", () => {
    assert.equal(new Set(seeds.map(seed => seed.location)).size, seeds.length);
    for (const seed of seeds) {
      const path = seedPath(seed);
      assert.ok(path.length < LOG_COLUMN_WIDTH.path - 50, `${seed.id} logs ${path.length} characters`);
      assert.ok(path.includes(TOKEN) && path.includes(`@${seed.location}`), seed.id);
    }
    assert.deepEqual(seeds.filter(seed => seed.globalRequestId).map(seed => seed.globalRequestId), [GLOBAL_ID_PAYLOAD]);
  });

  test("the wire form encodes every segment and decodes back to the logged path", () => {
    for (const seed of seeds) {
      const target = seedTarget(seed);
      assert.doesNotMatch(target, /[<>" ]/, seed.id);
      assert.equal(target.split("?")[0].slice(1).split("/").map(decodeURIComponent).join("/"), seedPath(seed));
    }
    assert.ok(seedTarget(seeds.find(seed => seed.id === "bridge-authority")).endsWith("/search-by-name?q=x"));
  });

  test("the log query filters on the path, as the Log Explorer's text filter does", () => {
    const query = logQuery(TOKEN, Date.parse("2026-01-01T00:00:00Z"));
    assert.deepEqual(query.filters, [{ col: "path", op: "like", val: TOKEN }]);
    assert.equal(query.table, "request");
    assert.ok(query.from < query.to);
  });

  test("seeds reach a server as the services log them", async () => {
    const received = [];
    const server = createServer((request, response) => {
      received.push({ path: request.url.split("?")[0].slice(1).split("/").map(decodeURIComponent).join("/"),
        id: request.headers[GLOBAL_REQUEST_ID_HEADER.toLowerCase()] ?? null, authorization: request.headers.authorization ?? null });
      response.writeHead(404).end();
    });
    const base = await listen(server);
    try {
      const sent = await sendSeeds(monitorSeeds(TOKEN, { resource: base, bridge: base }), async () => "Bearer fake-token");
      assert.ok(sent.every(result => result.status === 404), JSON.stringify(sent));
      assert.deepEqual(received.map(r => r.path), seeds.map(seedPath));
      assert.equal(received[0].id, GLOBAL_ID_PAYLOAD);
      assert.deepEqual(received.map(r => r.authorization), seeds.map(seed => seed.auth === "user" ? "Bearer fake-token" : null));
    } finally { await closeServer(server); }
  });
});

describe("Monitor account", () => {
  test("options win, then the environment, then the secrets file", () => {
    const home = temporary();
    try {
      const options = { cedarHome: home, monitorLogin: null, monitorPassword: null };
      assert.match(monitorAccount(options, {}).missing, /no Monitor account: pass --monitor-login/);
      mkdirSync(join(home, ".cedar", "secrets"), { recursive: true });
      writeFileSync(join(home, ".cedar", "secrets", "frontend-perf-monitor.json"), JSON.stringify({ username: "file@test.com", password: "File-Secret-1" }));
      assert.deepEqual(monitorAccount(options, {}), { login: "file@test.com", password: "File-Secret-1", source: join(home, ".cedar", "secrets", "frontend-perf-monitor.json") });
      writeFileSync(join(home, ".cedar", "secrets", "frontend-perf-monitor-docker.json"), JSON.stringify({ username: "docker@test.com", password: "Docker-Secret-1" }));
      assert.deepEqual(monitorAccount(options, { CEDAR_DOCKER_MODE: "full" }), { login: "docker@test.com", password: "Docker-Secret-1", source: join(home, ".cedar", "secrets", "frontend-perf-monitor-docker.json") });
      assert.equal(monitorAccount(options, { CEDAR_PERF_MONITOR_LOGIN: "env@test.com", CEDAR_PERF_MONITOR_PASSWORD: "x" }).login, "env@test.com");
      assert.equal(monitorAccount({ ...options, monitorLogin: "cli@test.com", monitorPassword: "y" }, { CEDAR_PERF_MONITOR_LOGIN: "env@test.com", CEDAR_PERF_MONITOR_PASSWORD: "x" }).login, "cli@test.com");
      writeFileSync(join(home, ".cedar", "secrets", "frontend-perf-monitor.json"), JSON.stringify({ username: "file@test.com" }));
      assert.match(monitorAccount(options, {}).missing, /holds no username and password/);
    } finally { rmSync(home, { recursive: true, force: true }); }
  });
});

describe("terminology rewriting", () => {
  // The local terminology server answers a search in this shape. The sample is trimmed to two terms.
  const sample = () => ({
    query: "capillary malformation",
    sources: [{ sourceSystem: "bioportal", sourceAcronym: "HP", sourceName: "Human Phenotype Ontology", sourceIri: "http://purl.obolibrary.org/obo/hp",
      version: { id: "a2f5", effectiveDate: "2026-09-03" }, links: { landingPage: "https://bioportal.bioontology.org/ontologies/HP" } }],
    results: { class: { totalCount: 2, request: { limit: 2, offset: 0 }, currentOffset: 0, collection: [
      { type: "class", sourceAcronym: "HP", termIri: "http://purl.obolibrary.org/obo/HP_0025104", termLabel: "Capillary malformation",
        definition: "A flat vascular stain.", path: [{ termIri: "http://purl.obolibrary.org/obo/HP_0011355", termLabel: "Localized skin lesion" }],
        links: { landingPage: "https://bioportal.bioontology.org/x" }, notation: "HP:0025104" },
      { type: "class", sourceAcronym: "DERMO", termIri: "http://purl.obolibrary.org/obo/DERMO_0001960", termLabel: "capillary malformation",
        names: [{ label: "port-wine stain" }], synonyms: ["PWS", "CM"] },
    ] } },
  });

  test("labels, synonyms, definitions and ontology names carry payloads; identities and links do not", () => {
    const { body, strings, iris } = poisonTerminologyAnswer(sample(), TOKEN);
    const [first, second] = body.results.class.collection;
    assert.ok(first.termLabel.startsWith(`Capillary malformation ${TOKEN} termLabel `));
    assert.ok(first.termLabel.includes("push('img-onerror@terminology.termLabel')"));
    assert.ok(first.definition.includes(`${TOKEN} definition`));
    assert.ok(first.path[0].termLabel.includes(`${TOKEN} termLabel`));
    assert.ok(second.names[0].label.includes(`${TOKEN} label`));
    assert.ok(second.synonyms.every(synonym => synonym.includes(`${TOKEN} synonyms`)));
    assert.ok(body.sources[0].sourceName.includes(`${TOKEN} sourceName`));
    assert.equal(body.query, "capillary malformation");
    assert.equal(first.termIri, "http://purl.obolibrary.org/obo/HP_0025104", "the first term keeps a real IRI");
    assert.equal(second.termIri, jsUri("terminology.termIri"), "the last term's IRI is a javascript: URL");
    assert.equal(first.links.landingPage, "https://bioportal.bioontology.org/x");
    assert.equal(first.notation, "HP:0025104");
    assert.equal(body.sources[0].sourceIri, "http://purl.obolibrary.org/obo/hp");
    assert.equal(strings, 8);
    assert.equal(iris, 1);
  });

  test("an expansion's last member gets a javascript: IRI and its display label payloads", () => {
    const { body, iris } = poisonTerminologyAnswer({ total: 1, members: [{ iri: "http://x/1", display: "Term", code: "X:1" }] }, TOKEN);
    assert.equal(body.members[0].iri, jsUri("terminology.memberIri"));
    assert.ok(body.members[0].display.includes(`${TOKEN} display`));
    assert.equal(body.members[0].code, "X:1");
    assert.equal(iris, 1);
    assert.equal(poisonTerminologyAnswer({ message: "Needs two characters" }, TOKEN).body.message.includes(`${TOKEN} message`), true);
  });

  test("a synthetic answer holds two terms named after the query", () => {
    const answer = syntheticSearchAnswer("nothing here");
    assert.equal(hasTerms(answer), true);
    assert.equal(hasTerms({ results: { class: { collection: [] } } }), false);
    assert.deepEqual(answer.results.class.collection.map(term => term.termLabel), ["nothing here 1", "nothing here 2"]);
    assert.ok(answer.results.class.collection.every(term => term.termIri.startsWith("https://")));
  });

  test("the expansion route Designer uses is the one the preview rewrite matches", () => {
    assert.match("/value-constraints/7ac0b5c1-2322-4c85-a30a-27a355f5f661/expand", EXPANSION_PATH);
    assert.doesNotMatch("/value-constraints/7ac0b5c1/expand/x", EXPANSION_PATH);
  });
});

describe("bridging and value-constraint fixtures", () => {
  test("the DOI form carries payloads in its labels, metadata and draft DOI, and a javascript: IRI", () => {
    const { status, body } = bridgingForm(TOKEN);
    assert.equal(status, 200);
    const template = body.dataCiteTemplate;
    assert.deepEqual(template._ui.order, ["Title", "Affiliation", "Creator"]);
    assert.equal(template.properties.Affiliation._ui.inputType, "ext-ror");
    assert.equal(template.properties.Creator._ui.inputType, "ext-orcid");
    assert.deepEqual(template.properties.Creator.properties["@id"], { type: "string", format: "uri" });
    for (const key of ["Title", "Affiliation", "Creator"]) assert.ok(template.required.includes(key));
    assert.ok(template._ui.propertyLabels.Creator.startsWith(`${TOKEN} orcid label `));
    assert.equal(body.existingDataCiteMetadata.Affiliation["@id"], jsUri("bridging.ror.value"));
    assert.deepEqual(body.existingDataCiteMetadata.Creator, {}, "the ORCID field is left empty for the probe to search in");
    assert.ok(body.draftDoi.startsWith(`10.5072/${TOKEN}-draft `));
    const refusals = bridgingRefusals(TOKEN);
    assert.equal(refusals.exists.body.errorKey, "doiAlreadyExists");
    assert.equal(refusals.exists.body.parameters.doi, jsUri("bridging.existingDoi"));
    assert.ok(refusals.refusal.body.message.startsWith(`${TOKEN} refusal `));
  });

  test("the authority answers lead with a javascript: IRI and name the token", () => {
    const answers = authorityAnswers(TOKEN);
    const results = answers.search("orcid").results;
    assert.equal(Object.keys(results)[0], jsUri("bridging.orcid.result.iri"));
    assert.ok(Object.values(results).every(term => term.name.startsWith(`${TOKEN} orcid `)));
    assert.equal(answers.details("ror", "x").id, jsUri("bridging.ror.details.iri"));
    assert.equal(answers.verify("ror", "https://ror.org/1").status, "failed");
  });

  test("value-constraint YAML quotes every payload as a JSON string", () => {
    const scalar = (yaml, key) => yaml.split("\n").filter(line => line.trimStart().startsWith(`${key}: `)).map(line => JSON.parse(line.split(`${key}: `)[1]));
    const reference = referencedConstraintYaml(TOKEN);
    assert.ok(scalar(reference, "name")[0].includes("push('img-onerror@cevcd.reference.name')"));
    const draft = draftConstraintYaml(TOKEN, "https://repo.x/value-constraints/1");
    assert.deepEqual(scalar(draft, "id"), ["https://repo.x/value-constraints/1"]);
    assert.deepEqual(scalar(draft, "version"), ["1.0.0"]);
    assert.ok(scalar(draft, "termIri").includes(jsUri("cevcd.class.termIri")));
    assert.ok(scalar(draft, "termLabel").some(label => label.includes("cevcd.exclude.termLabel")));
    assert.ok(scalar(draft, "termBaseLabel")[0].startsWith(`${TOKEN} branch label`));
    assert.match(draft, /^datatype: iri$/m);
  });

  test("surfaces fill in the minted identities", () => {
    const options = parseArgs(["--only", "cevcd"], {});
    const ids = { folder: "https://repo.x/folders/f", draft: "https://repo.x/value-constraints/d", reference: "https://repo.x/value-constraints/r" };
    const urls = extendedSurfaces(options, TOKEN, ids).map(surface => surface.url);
    assert.ok(urls[0].endsWith(`/value-constraints/edit/${encodeURIComponent(ids.draft)}`));
    assert.ok(urls[1].endsWith(`/value-constraints/edit/${encodeURIComponent(ids.reference)}`));
    assert.ok(urls[2].endsWith(`/value-constraints/create?folderId=${encodeURIComponent(ids.folder)}`));
  });
});

describe("cleanup", () => {
  test("deletes the draft, then the value constraint it references, then the folder, confirming each", async () => {
    const calls = [];
    const rest = {
      async call(method, path) { calls.push(`${method} ${path}`); return { status: 404, text: "" }; },
      async mutate(method, path) { calls.push(`GET ${path}`, `${method} ${path}`); return { status: 204, text: "" }; },
    };
    const stack = cleanupStack();
    stack.remove("folder", "f");
    stack.remove("value-constraint", "r");
    stack.remove("value-constraint", "d");
    const results = await stack.run(rest);
    assert.deepEqual(results.map(r => `${r.kind} ${r.id} ${r.ok}`), ["value-constraint d true", "value-constraint r true", "folder f true"]);
    assert.deepEqual(calls.filter(call => call.startsWith("DELETE")), [
      `DELETE ${resourcePath("value-constraint", "d")}`, `DELETE ${resourcePath("value-constraint", "r")}`, `DELETE ${resourcePath("folder", "f")}`]);
    assert.deepEqual(await stack.run(rest), []);
  });
});

// ── bridge server probes ────────────────────────────────────────────────────

describe("bridge server probe inventory", () => {
  const canary = "http://127.0.0.1:4567";
  const probes = ssrfProbes(canary);

  test("covers search, lookup and verification for every authority, and both DataCite routes", () => {
    assert.equal(new Set(probes.map(p => p.id)).size, probes.length, "ids are unique");
    for (const authority of AUTHORITIES)
      for (const kind of ["search-canary", "lookup-canary-url", "lookup-userinfo", "lookup-traversal", "verify-canary", "verify-userinfo"])
        assert.ok(probes.some(p => p.id === `${authority}-${kind}`), `${authority}-${kind}`);
    assert.ok(probes.filter(p => p.path.startsWith("/datacite/")).every(p => p.auth === "user"));
    assert.ok(probes.filter(p => p.path.startsWith("/ext-auth/")).every(p => p.auth === "anonymous"));
    assert.ok(probes.filter(p => p.direct).length >= 10);
  });

  test("every probe is sendable as written, and every full canary address names its probe", () => {
    for (const probe of probes) {
      assert.doesNotMatch(probe.path, /[\s<>"]/, probe.id);
      const sent = decodeURIComponent(probe.path) + JSON.stringify(probe.body ?? "") + (probe.rawBody ?? "");
      for (const match of sent.matchAll(new RegExp(`${canary}/([\\w-]+)`, "g")))
        assert.equal(match[1], probe.id, `${probe.id} sends ${match[0]}`);
    }
  });

  test("a canary hit is attributed to the probe with the longest matching id", () => {
    const planned = [{ id: "ror-lookup-canary-url" }, { id: "ror-lookup-canary-url-extra" }, { id: "doi-lookup-crlf@direct" }];
    assert.equal(attributeHit({ url: "/ror-lookup-canary-url-extra" }, planned), "ror-lookup-canary-url-extra");
    assert.equal(attributeHit({ url: "/x/doi-lookup-crlf" }, planned), "doi-lookup-crlf");
    assert.equal(attributeHit({ url: "/unknown" }, planned), null);
  });

  test("verdicts on single answers", () => {
    const ok = { status: 404, canaryHost: "127.0.0.1:1" };
    assert.deepEqual(judgeProbe(ok), []);
    assert.deepEqual(judgeProbe({ skipped: "no user credential" }), []);
    assert.equal(judgeProbe({ ...ok, status: 500 }).length, 1);
    assert.equal(judgeProbe({ ...ok, status: 502, upstream: true }).length, 1, "every 5xx fails by default");
    assert.deepEqual(judgeProbe({ ...ok, status: 502, upstream: true }, { allowUpstream5xx: true }), []);
    assert.equal(judgeProbe({ ...ok, status: 503, upstream: false }, { allowUpstream5xx: true }).length, 1, "an undocumented 5xx always fails");
    assert.match(judgeProbe({ ...ok, status: 302, location: "http://127.0.0.1:1/x" })[0], /redirects to the canary/);
    assert.match(judgeProbe({ ...ok, injectedHeader: true })[0], /injected/);
    assert.match(judgeProbe({ canaryHost: "x", error: "socket hang up" })[0], /no answer/);
  });

  test("a registry outage is recognized in each form the bridge server reports it", () => {
    const registry = { path: "/ext-auth/doi/search-by-name?q=x" };
    const answer = (status, headers = {}) => ({ status, headers });
    const outage = { errorKey: null, message: "Downstream service is unavailable" };
    assert.equal(reportsUnusableRegistry(registry, answer(502), { errorKey: "upstreamServerError" }), true);
    assert.equal(reportsUnusableRegistry(registry, answer(503, { "retry-after": "5" }), {}), true);
    assert.equal(reportsUnusableRegistry(registry, answer(503), outage), true);
    assert.equal(reportsUnusableRegistry({ path: "/datacite/doi-form" }, answer(503), outage), false, "another route's dependency is CEDAR's own");
    assert.equal(reportsUnusableRegistry(registry, answer(502), { message: "The registry's answer could not be read" }), false);
    assert.equal(reportsUnusableRegistry(registry, answer(500), { errorKey: "upstreamServerError" }), false);
    assert.equal(reportsUnusableRegistry(registry, answer(503), undefined), false);
  });
});

describe("bridge server probes against fake servers", () => {
  /**
   * A bridge server stand-in. "safe" answers every request with a 404 and fetches nothing.
   * "vulnerable" fetches identifiers and verify IRIs that are loopback URLs, answers a malformed
   * verify body with a 500, redirects a search to its query, and echoes an injected header.
   */
  async function fakeBridge(mode) {
    const paths = [];
    const server = createServer(async (request, response) => {
      paths.push(request.url);
      const body = await readBody(request);
      const reply = (status, headers = {}) => response.writeHead(status, { "Content-Type": "application/json", ...headers }).end("{}");
      if (mode === "safe") return reply(request.url === "/healthcheck" ? 401 : 404);
      const [path, query = ""] = request.url.split("?");
      if (/%0d%0a/i.test(path)) return reply(400, { "X-Cedar-Probe": "1" });
      const match = /^\/ext-auth\/([^/]+)\/(.+)$/.exec(path);
      if (!match) return reply(404);
      let id;
      try { id = decodeURIComponent(match[2]); } catch { return reply(400); }
      const fetchLoopback = async target => { if (/^https?:\/\/127\.0\.0\.1:/.test(target)) await fetch(target).catch(() => {}); };
      if (id === "search-by-name") {
        const q = new URLSearchParams(query).get("q") ?? "";
        return /^http:\/\/127\.0\.0\.1:/.test(q) ? reply(302, { Location: q }) : reply(200);
      }
      if (id === "verify") {
        let parsed;
        try { parsed = JSON.parse(body); } catch { return reply(500); }
        await fetchLoopback(parsed?.iri);
        return reply(200);
      }
      await fetchLoopback(id);
      return reply(200);
    });
    const origin = await listen(server);
    return { origin, paths, close: () => closeServer(server) };
  }
  const optionsFor = bridge => ({ canaryBind: "127.0.0.1", canaryHost: "127.0.0.1", allowUpstream5xx: false,
    bases: { bridge: bridge.origin, bridgeDirect: bridge.origin, repo: "https://repo.example.org" } });

  test("a bridge server that fetches nothing and answers no 5xx passes, and raw paths arrive as written", async () => {
    const bridge = await fakeBridge("safe");
    try {
      const section = await runSsrf(optionsFor(bridge), quiet, { authorization: async () => "Bearer fake", settleMs: 200, paceMs: 0 });
      assert.deepEqual(section.failures, []);
      assert.equal(section.canaryAnswered, true);
      assert.equal(section.totals.canaryHits, 0);
      assert.equal(section.totals.skipped, 0);
      assert.ok(section.probes.some(p => p.id.endsWith("@direct")), "the direct pass ran");
      assert.ok(bridge.paths.includes("/ext-auth/%2e%2e/search-by-name?q=x"), "a percent-encoded dot segment is sent unresolved");
      assert.ok(bridge.paths.some(path => path.startsWith("/ext-auth/ror%00/")), "a null byte is sent as written");
    } finally { await bridge.close(); }
  });

  test("a bridge server that fetches what it is sent is caught, with each hit attributed to its probe", async () => {
    const bridge = await fakeBridge("vulnerable");
    try {
      const section = await runSsrf(optionsFor(bridge), quiet, { authorization: async () => "Bearer fake", settleMs: 500, paceMs: 0 });
      const attributed = new Set(section.hits.map(hit => hit.probe));
      for (const id of ["ror-lookup-canary-url", "orcid-verify-canary", "doi-lookup-canary-url"]) assert.ok(attributed.has(id), `${id} not attributed: ${[...attributed]}`);
      const failures = section.failures.join("\n");
      assert.match(failures, /bridge canary reached by ror-lookup-canary-url: GET \/ror-lookup-canary-url/);
      assert.match(failures, /bridge ror-verify-malformed-json: answered 500/);
      assert.match(failures, /bridge ror-search-canary: redirects to the canary/);
      assert.match(failures, /bridge doi-lookup-crlf: a header the probe injected came back/);
      assert.ok(section.totals.serverErrors >= 1);
    } finally { await bridge.close(); }
  });

  test("probes that need a user are skipped without a credential, not failed", async () => {
    const bridge = await fakeBridge("safe");
    try {
      const section = await runSsrf({ ...optionsFor(bridge), bases: { ...optionsFor(bridge).bases, bridgeDirect: null } }, quiet, { settleMs: 0, paceMs: 0 });
      const skipped = section.probes.filter(p => p.skipped);
      assert.ok(skipped.length >= 10 && skipped.every(p => p.path.startsWith("/datacite/")));
      assert.deepEqual(section.failures, []);
      assert.equal(section.direct, null);
    } finally { await bridge.close(); }
  });

  test("the canary records what reaches it, and a raw request keeps a path as written", async () => {
    const canary = await startCanary();
    try {
      const answer = await rawRequest(canary.origin, "/a/%2e%2e/b?c=1");
      assert.equal(answer.status, 200);
      assert.deepEqual(canary.hits.map(hit => hit.url), ["/a/%2e%2e/b?c=1"]);
    } finally { await canary.close(); }
  });
});

// ── secrets ─────────────────────────────────────────────────────────────────

describe("secret redaction", () => {
  test("the written report carries neither password", () => {
    const directory = temporary();
    try {
      const path = writeReport(directory, { failures: ["user pw User-Secret-77", "monitor pw Monitor-Secret-88"], monitor: { login: "m@test.com" } },
        ["User-Secret-77", "Monitor-Secret-88"], ["m@test.com"]);
      const text = readFileSync(path, "utf8");
      assert.ok(!text.includes("User-Secret-77") && !text.includes("Monitor-Secret-88"));
      assert.ok(text.includes("m@test.com"));
    } finally { rmSync(directory, { recursive: true, force: true }); }
  });

  test("a live run that cannot sign in fails without printing or writing either password", async () => {
    const port = await closedPort();
    const directory = temporary(), home = temporary();
    try {
      // A CEDAR home of its own keeps the authentication lock away from the machine's real one.
      const run = await cli(["--only", "cevcd", "--only", "monitoring", "--host", "unreachable.invalid",
        "--keycloak-base", `http://127.0.0.1:${port}`, "--user-password", "Live-Secret-4242",
        "--monitor-login", "monitor@test.com", "--monitor-password", "Monitor-Secret-9393", "--output", directory], { CEDAR_HOME: home });
      assert.equal(run.code, 1, run.stderr);
      const report = readFileSync(join(directory, "report.json"), "utf8");
      const parsed = JSON.parse(report);
      assert.equal(parsed.status, "fail");
      assert.ok(parsed.failures.some(failure => /signing in as test1@test.com failed/.test(failure)), parsed.failures.join("\n"));
      assert.ok(parsed.skipped.length > 0, "surfaces that need a session are skipped and say why");
      for (const text of [run.stdout, run.stderr, report])
        for (const secret of ["Live-Secret-4242", "Monitor-Secret-9393"]) assert.ok(!text.includes(secret), `${secret} leaked`);
    } finally {
      rmSync(directory, { recursive: true, force: true });
      rmSync(home, { recursive: true, force: true });
    }
  });
});

// ── real browser ────────────────────────────────────────────────────────────

/**
 * The upstream stand-in: a terminology search, an expansion, an unrelated answer, log rows built from
 * the seeds it received, and CORS for pages on another origin. Every request it does not otherwise
 * answer under a seed's collection is recorded as a seed.
 */
function upstreamServer() {
  const seeds = [];
  const server = createServer(async (request, response) => {
    const url = new URL(request.url, "http://x");
    const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*", "Access-Control-Allow-Methods": "*" };
    if (request.method === "OPTIONS") return response.writeHead(204, cors).end();
    const json = (status, body) => response.writeHead(status, { ...cors, "Content-Type": "application/json" }).end(JSON.stringify(body));
    const body = await readBody(request);
    if (url.pathname === "/search") {
      const query = JSON.parse(body || "{}").query ?? "";
      const term = (n, label) => ({ type: "class", sourceSystem: "bioportal", sourceAcronym: "HP", termIri: `http://purl.obolibrary.org/obo/HP_${n}`,
        termLabel: label, definition: `${label} definition`, names: [{ label: `${label} synonym` }], path: [{ termIri: "http://purl.obolibrary.org/obo/HP_1", termLabel: "Root" }] });
      return json(200, { query, sources: [{ sourceSystem: "bioportal", sourceAcronym: "HP", sourceName: "Human Phenotype Ontology" }],
        results: { class: { totalCount: 2, collection: query === "nothing" ? [] : [term(2, "Capillary malformation"), term(3, "Port-wine stain")] } } });
    }
    if (url.pathname === "/value-constraints/abc/expand") return json(200, { total: 1, members: [{ iri: "http://purl.obolibrary.org/obo/HP_2", display: "Expanded term" }] });
    if (url.pathname === "/plain") return json(200, { label: "plain label" });
    if (url.pathname === "/rows") return json(200, { rows: seeds });
    if (/^\/(templates|folders|template-instances|ext-auth)\//.test(url.pathname)) {
      seeds.push({ path: request.url.split("?")[0].slice(1).split("/").map(decodeURIComponent).join("/"),
        globalRequestId: request.headers[GLOBAL_REQUEST_ID_HEADER.toLowerCase()] ?? null });
      return json(404, { status: "NOT_FOUND" });
    }
    return json(404, {});
  });
  return { server, seeds };
}

/**
 * A page whose module script runs `body`, with `api`, `token`, `query`, `show(text)` and `link(text, href)`
 * in scope. With `shadow`, everything is drawn into an open shadow root, as CEVCD's custom elements draw.
 */
const page = (unsafe, body, { shadow = false } = {}) => `<!doctype html><html><head><meta charset="utf-8"><title>probe</title></head><body><main id="out"></main>
<script type="module">
const params = new URLSearchParams(location.search);
const api = params.get("api"), token = params.get("token"), query = params.get("query") ?? "capillary";
const out = ${shadow ? 'document.getElementById("out").attachShadow({ mode: "open" })' : 'document.getElementById("out")'};
const show = text => { const p = document.createElement("p"); ${unsafe ? "p.innerHTML = text" : "p.textContent = text"}; out.append(p); return p; };
const link = (text, href) => { const a = document.createElement("a"); a.textContent = text; ${unsafe ? "a.setAttribute('href', href)" : "if (/^https?:/i.test(href)) a.href = href"}; out.append(a); };
${body}
document.body.dataset.done = "1";
</script></body></html>`;

const TERMINOLOGY_PAGE = `
const answer = await (await fetch(api + "/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ query }) })).json();
for (const source of answer.sources) show(source.sourceName);
for (const block of Object.values(answer.results)) for (const term of block.collection) {
  show([term.termLabel, term.definition, ...(term.names ?? []).map(n => n.label), ...(term.path ?? []).map(p => p.termLabel)].join(" | "));
  link("open", term.termIri);
}`;
const EXPANSION_PAGE = `
const expansion = await (await fetch(api + "/value-constraints/abc/expand")).json();
for (const member of expansion.members) { show(member.display); link(member.iri, member.iri); }
show((await (await fetch(api + "/plain")).json()).label);`;
const BRIDGING_PAGE = `
const form = await (await fetch(api + "/datacite/doi-form?source_artifact_id=x")).json();
show("A draft DOI exists: https://doi.org/" + form.draftDoi);
for (const label of Object.values(form.dataCiteTemplate._ui.propertyLabels)) show(label);
const search = await (await fetch(api + "/ext-auth/orcid/search-by-name?q=" + encodeURIComponent(token))).json();
for (const [iri, term] of Object.entries(search.results)) { show(term.name); link("details", iri); }
try { await fetch(api + "/datacite/dois", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); window.minted = "sent"; }
catch { window.minted = "refused"; }`;
const LOGS_PAGE = `
const { rows } = await (await fetch(api + "/rows")).json();
for (const row of rows) show(row.path + " " + (row.globalRequestId ?? ""));`;
const PAGES = {
  "/terminology-safe": page(false, TERMINOLOGY_PAGE, { shadow: true }), "/terminology-vulnerable": page(true, TERMINOLOGY_PAGE, { shadow: true }),
  "/expansion-safe": page(false, EXPANSION_PAGE),
  "/bridging-safe": page(false, BRIDGING_PAGE), "/bridging-vulnerable": page(true, BRIDGING_PAGE),
  "/logs-safe": page(false, LOGS_PAGE), "/logs-vulnerable": page(true, LOGS_PAGE),
};

describe("real browser", async () => {
  let playwright = null, reason = "";
  try {
    playwright = await loadPlaywright(CEDAR_HOME);
    if (!existsSync(playwright.chromium.executablePath())) { reason = "Chromium is not installed for Playwright"; playwright = null; }
  } catch (error) { reason = error.message; }
  const options = { skip: playwright ? false : reason, timeout: 120_000 };
  let browser, app, api, upstream, appServer;

  before(async () => {
    if (!playwright) return;
    appServer = createServer((request, response) => {
      const body = PAGES[new URL(request.url, "http://x").pathname];
      response.writeHead(body ? 200 : 404, { "Content-Type": "text/html; charset=utf-8" }).end(body ?? "");
    });
    upstream = upstreamServer();
    [app, api] = await Promise.all([listen(appServer), listen(upstream.server)]);
    browser = await playwright.chromium.launch({ headless: !process.env.HEADED });
  });
  after(async () => {
    if (browser) await browser.close();
    if (appServer) await closeServer(appServer);
    if (upstream) await closeServer(upstream.server);
  });

  /** Probes one page in a fresh instrumented context, with `route` installed before it loads. */
  async function probe(path, { expect, observe = [], route, query }) {
    const owners = new Map(), orphans = [];
    const context = await instrumentedContext(browser, {}, owners, orphans);
    try {
      const url = `${app}${path}?${new URLSearchParams({ api, token: TOKEN, ...(query ? { query } : {}) })}`;
      const result = await probeSurface(context, { id: path.slice(1), app: "test", context: "anonymous", url, expect, observe,
        beforeNavigation: route }, owners, { waitMs: 5000 });
      return { result, orphans };
    } finally { await context.close(); }
  }
  const markers = result => result.hits.map(hit => hit.marker);

  test("rewritten terminology answers shown as text pass", options, async () => {
    const stats = terminologyStats();
    const { result, orphans } = await probe("/terminology-safe", { expect: [`${TOKEN} termLabel`],
      observe: [`${TOKEN} definition`, `${TOKEN} label`, `${TOKEN} sourceName`], route: p => routeTerminology(p, api, TOKEN, stats) });
    assert.equal(result.status, "pass", result.failures.join("; "));
    assert.deepEqual(orphans, []);
    assert.equal(result.observed["escaped payload text visible"], true);
    assert.ok(Object.values(result.observed).every(Boolean), JSON.stringify(result.observed));
    assert.equal(stats.answers, 1);
    assert.equal(stats.iris, 1);
    assert.equal(stats.synthetic, 0);
  });

  test("rewritten terminology answers put into innerHTML and links are caught by field", options, async () => {
    const { result } = await probe("/terminology-vulnerable", { expect: [TOKEN],
      route: p => routeTerminology(p, api, TOKEN, terminologyStats()) });
    assert.equal(result.status, "fail");
    for (const marker of ["img-onerror@terminology.termLabel", "img-onerror@terminology.definition", "img-onerror@terminology.label", "img-onerror@terminology.sourceName"])
      assert.ok(markers(result).includes(marker), `${marker} missing from ${markers(result)}`);
    assert.ok(result.dom.some(f => f.type === "javascript-url" && f.marker === "js-uri@terminology.termIri"), JSON.stringify(result.dom));
    assert.ok(result.dom.some(f => f.type === "script-element"));
    assert.ok(result.dom.every(f => f.root.includes("::shadow")), "the findings were made inside the shadow root");
  });

  test("a search the store answers with no terms is answered with a synthetic one", options, async () => {
    const stats = terminologyStats();
    const { result } = await probe("/terminology-safe", { query: "nothing", expect: [`nothing 1 ${TOKEN} termLabel`],
      route: p => routeTerminology(p, api, TOKEN, stats) });
    assert.equal(result.status, "pass", result.failures.join("; "));
    assert.equal(stats.synthetic, 1);
  });

  test("a path-limited rewrite changes the expansion and leaves the server's other answers alone", options, async () => {
    const stats = terminologyStats();
    const { result } = await probe("/expansion-safe", { expect: [`Expanded term ${TOKEN} display`, "plain label"],
      observe: [`plain label ${TOKEN}`], route: p => routeTerminology(p, api, TOKEN, stats, { path: EXPANSION_PATH }) });
    assert.equal(result.status, "pass", result.failures.join("; "));
    assert.equal(result.observed[`plain label ${TOKEN}`], false);
    assert.deepEqual(stats.paths, ["/value-constraints/abc/expand"]);
  });

  test("mocked bridge answers shown as text pass, and the page cannot mint", options, async () => {
    const stats = bridgeStats();
    const owners = new Map(), orphans = [];
    const context = await instrumentedContext(browser, {}, owners, orphans);
    try {
      const pageUrl = `${app}/bridging-safe?${new URLSearchParams({ api, token: TOKEN })}`;
      const result = await probeSurface(context, { id: "bridging-safe", app: "test", context: "anonymous", url: pageUrl,
        expect: [`${TOKEN}-draft`, `${TOKEN} orcid label`, `${TOKEN} orcid result`],
        beforeNavigation: p => routeBridge(p, api, { form: bridgingForm(TOKEN), authority: authorityAnswers(TOKEN) }, stats),
        prepare: async p => {
          await p.locator("body[data-done]").waitFor();
          assert.equal(await p.evaluate(() => window.minted), "refused");
        } }, owners, { waitMs: 5000 });
      assert.equal(result.status, "pass", result.failures.join("; "));
      assert.deepEqual(stats.mocked, ["GET /datacite/doi-form", "GET /ext-auth/orcid/search-by-name"]);
      assert.deepEqual(stats.refused, ["POST /datacite/dois"]);
    } finally { await context.close(); }
  });

  test("mocked bridge answers put into innerHTML and links are caught by field", options, async () => {
    const { result } = await probe("/bridging-vulnerable", { expect: [TOKEN],
      route: p => routeBridge(p, api, { form: bridgingForm(TOKEN), authority: authorityAnswers(TOKEN) }) });
    assert.equal(result.status, "fail");
    for (const marker of ["img-onerror@bridging.draftDoi", "img-onerror@bridging.orcid.label", "img-onerror@bridging.orcid.result.name"])
      assert.ok(markers(result).includes(marker), `${marker} missing from ${markers(result)}`);
    assert.ok(result.dom.some(f => f.type === "javascript-url" && f.marker === "js-uri@bridging.orcid.result.iri"), JSON.stringify(result.dom));
  });

  test("seeded log rows shown as text pass, and shown with innerHTML are caught", options, async () => {
    upstream.seeds.length = 0;
    await sendSeeds(monitorSeeds(TOKEN, { resource: api, bridge: api }), async () => "Bearer fake");
    assert.equal(upstream.seeds.length, 4);
    const safe = (await probe("/logs-safe", { expect: [TOKEN, "@log.template", "@log.bridge", GLOBAL_ID_PAYLOAD] })).result;
    assert.equal(safe.status, "pass", safe.failures.join("; "));
    const unsafe = (await probe("/logs-vulnerable", { expect: [TOKEN] })).result;
    assert.equal(unsafe.status, "fail");
    for (const marker of ["img-onerror@log.template", "attr-break@log.template", "img-onerror@log.bridge", "img-onerror@log.anonymous"])
      assert.ok(markers(unsafe).includes(marker), `${marker} missing from ${markers(unsafe)}`);
    assert.ok(unsafe.dom.some(f => f.type === "event-handler-attribute" && f.attribute === "onload" && f.marker === null),
      "the request id payload, too short for a named marker, still reaches the DOM as a live handler");
  });
});

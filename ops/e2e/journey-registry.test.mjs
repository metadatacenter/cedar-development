import {test} from "node:test";
import assert from "node:assert/strict";
import {readdirSync, readFileSync} from "node:fs";
import {dirname, join} from "node:path";
import {fileURLToPath} from "node:url";
import {BOUND, CATALOG, JOURNEYS, LISTING_PREFERENCES, OPT_IN, ORDINARY, enabledJourneys, journey, optInRefusal}
  from "./journey-registry.mjs";

// The runners and the split tier's lanes know a journey only through the registry, so a journey it
// does not list is one that no run executes.
const here = dirname(fileURLToPath(import.meta.url));
const files = readdirSync(here).filter(name => name.endsWith("-journey.mjs"));
const exported = file => [...readFileSync(join(here, file), "utf8")
  .matchAll(/^export\s+(?:async\s+function\s+|function\s+|const\s+)(\w+Journey)\b/gm)].map(match => match[1]);

test("every journey a journey file exports is registered under a key or bound to its runner", () => {
  const registered = new Set(CATALOG.map(entry => entry.run.name));
  const missing = files.flatMap(file => exported(file)
    .filter(name => !registered.has(name) && !BOUND.includes(name))
    .map(name => `${file}: ${name}`));
  assert.deepEqual(missing, [], "add these to journey-registry.mjs");
});

test("every journey file holds at least one journey", () => {
  assert.deepEqual(files.filter(file => !exported(file).length), []);
});

test("every key and every journey appears once", () => {
  const keys = CATALOG.map(entry => entry.key);
  assert.equal(new Set(keys).size, keys.length);
  assert.equal(new Set(CATALOG.map(entry => entry.run)).size, CATALOG.length);
  assert.ok(CATALOG.every(entry => typeof entry.run === "function" && /^[a-z]+(-[a-z]+)*$/.test(entry.key)));
  assert.ok(JOURNEYS.every(entry => journey(entry.key) === entry));
  assert.equal(journey("no-such-journey"), undefined);
});

test("browser authentication is classified, including same-user recovery", () => {
  const signsIn = file => /withBrowserAuthentication\(|signInSecondUser\(/
    .test(readFileSync(join(here, file), "utf8"));
  const fileOf = new Map(files.flatMap(file => exported(file).map(name => [name, file])));
  for (const entry of CATALOG.filter(entry => entry.authentication)) {
    assert.equal(typeof entry.authentication, "string", entry.key);
    assert.ok(signsIn(fileOf.get(entry.run.name)), `${entry.key} declares authentication but has no browser sign-in helper`);
  }
  for (const file of files.filter(signsIn))
    assert.ok(CATALOG.some(entry => entry.authentication && fileOf.get(entry.run.name) === file),
      `${file} authenticates, but none of its journeys declares why`);
  for (const key of ["metadata-conflict", "uncertain-create", "uncertain-workspace-create", "uncertain-version"])
    assert.equal(journey(key).authentication, null, "non-authenticating siblings remain parallel");
});

test("explicit browser login sites in the parallel tier use the shared authentication helper", () => {
  const scripts = ["focused-journey-smoke.mjs", "modern-workspace-smoke.mjs", "workspace-journey-fixtures.mjs",
    "ced-host-smoke.mjs", "account-pages-smoke.mjs", "workspace-lifecycle-smoke.mjs"];
  for (const file of [...files, ...scripts]) {
    const source = readFileSync(join(here, file), "utf8");
    if (source.includes("#kc-login"))
      assert.match(source, /withBrowserAuthentication\(/, `${file}: wrap explicit sign-in through authenticated readiness`);
  }
});

test("whatever a journey makes in the second user's home is named after the root it was given", () => {
  // When the split tier kills a lane's journey runner, its sweep finds the second user's fixtures by
  // that name, since only the first user's root holds the rest.
  const creates = files.flatMap(file => [...readFileSync(join(here, file), "utf8")
    .matchAll(/call\(\s*user2\.auth,\s*["']POST["'][\s\S]*?\}\)/g)].map(match => ({file, text: match[0]})));
  assert.ok(creates.length, "partial-version-draft creates a folder in the second user's home");
  for (const {file, text} of creates)
    assert.match(text, /['"]schema:name['"]:\s*name\s*\+\s*["']/, `${file}: ${text.slice(0, 200)}`);
});

// The manifest is reviewed separately from execution, so removing a loop case does not update it.
test("every selectable journey has a complete, unique scenario inventory", async () => {
  const { inventory, scenarioKey } = await import("./journey-contract.mjs");
  const expected = inventory();
  assert.deepEqual(Object.keys(expected).sort(), CATALOG.map(entry => entry.key).sort());
  for (const [key, cases] of Object.entries(expected)) {
    assert.ok(cases.length, key);
    assert.equal(new Set(cases.map(item => item.id)).size, cases.length, key);
    assert.ok(cases.every(item => item.id === scenarioKey(item.id) && item.promise.length > 10), key);
  }
});

test("a journey that puts listing preferences back declares that it shares them", () => {
  // keepingListingPreferences restores the account's preferences when the journey ends, which would
  // undo what another journey changing them is in the middle of checking.
  const undeclared = CATALOG
    .filter(entry => entry.run.toString().includes("keepingListingPreferences"))
    .filter(entry => entry.shares !== LISTING_PREFERENCES)
    .map(entry => entry.key);
  assert.deepEqual(undeclared, []);
  assert.deepEqual(CATALOG.filter(entry => entry.shares === LISTING_PREFERENCES).map(entry => entry.key).sort(),
    ["metadata-return-context", "workspace-answer-filters", "workspace-filter-link", "workspace-keyboard-folders",
      "workspace-listing-preferences", "workspace-more-filters", "workspace-resource-filters", "workspace-type-filter"]);
});

// ── opt-in journeys ──────────────────────────────────────────────────────────

const SWITCH = "CEDAR_VALUE_CONSTRAINT_JOURNEY";

test("value-constraint is an ordinary journey, while boolean and duration remain opt-in under their switch", () => {
  assert.deepEqual(OPT_IN.map(entry => [entry.key, entry.enabledBy, entry.authentication]),
    [["boolean", SWITCH, null], ["duration", SWITCH, null]]);
  const vc = ORDINARY.find(entry => entry.key === "value-constraint");
  assert.ok(vc, "value-constraint is registered in ORDINARY");
  assert.equal(vc.run.name, "valueConstraintJourney");
  assert.ok(Object.isFrozen(vc));
  assert.ok(ORDINARY.every(entry => !entry.enabledBy), "an ordinary journey has no switch");
  assert.deepEqual(CATALOG, [...ORDINARY, ...OPT_IN]);
});

test("switched off, every run executes exactly the ordinary journeys", () => {
  for (const environment of [{}, {[SWITCH]: ""}, {[SWITCH]: "0"}]) {
    assert.deepEqual(enabledJourneys(environment).map(entry => entry.key), ORDINARY.map(entry => entry.key),
      JSON.stringify(environment));
    assert.match(optInRefusal("boolean", environment), /opt-in journey; set CEDAR_VALUE_CONSTRAINT_JOURNEY=1/);
    assert.equal(optInRefusal("value-constraint", environment), undefined, "value-constraint is an ordinary journey");
  }
  assert.equal(optInRefusal("folder-ui", {}), undefined, "an ordinary journey is never refused");
  assert.equal(optInRefusal("no-such-journey", {}), undefined, "an unknown key is not mistaken for an opt-in one");
});

test("switched on, the opt-in journeys join every run after the ordinary journeys", () => {
  const keys = enabledJourneys({[SWITCH]: "1"}).map(entry => entry.key);
  assert.deepEqual(keys, [...ORDINARY.map(entry => entry.key), "boolean", "duration"]);
  assert.equal(optInRefusal("boolean", {[SWITCH]: "1"}), undefined);
});

test("a switch that is neither on nor off is refused rather than read as off", () => {
  for (const value of ["true", "yes", "01", " 1"])
    assert.throws(() => enabledJourneys({[SWITCH]: value}), new RegExp(`${SWITCH} must be 1`), value);
});

test("the registry and the engines follow this process's switch", async () => {
  const { execution } = await import("./journey-engines.mjs");
  const vc = ORDINARY.find(entry => entry.key === "value-constraint");
  assert.equal(journey("value-constraint"), vc);
  assert.equal(execution("value-constraint").entry, vc);
  if (process.env[SWITCH] === "1") {
    assert.equal(journey("boolean"), OPT_IN[0]);
    assert.equal(execution("boolean").entry, OPT_IN[0]);
  } else {
    assert.equal(journey("boolean"), undefined);
    assert.ok(!JOURNEYS.includes(OPT_IN[0]));
    // A runner asked for the disabled journey by key refuses, and says how to enable it.
    assert.throws(() => execution("boolean"), /set CEDAR_VALUE_CONSTRAINT_JOURNEY=1 to run it/);
  }
});

for (const key of ["value-constraint", "coded-value-constraint", "datacite-doi", ...OPT_IN.map(entry => entry.key)]) {
  test(key + " passes its inventoried scenarios in order, each once", async () => {
    const { inventory } = await import("./journey-contract.mjs");
    const source = readFileSync(join(here, key + "-journey.mjs"), "utf8");
    const passed = [...source.matchAll(/\bpass\(\s*"([a-z0-9-]+)"/g)].map(match => match[1]);
    assert.deepEqual(passed, inventory()[key].map(item => item.id));
  });
}

test("a value-constraint journey that stops early fails its run", async () => {
  const { scenarioTracker, inventory } = await import("./journey-contract.mjs");
  const expected = inventory()["value-constraint"];
  const none = scenarioTracker("value-constraint");
  assert.throws(() => none.finish(), /no scenarios executed/);
  const partial = scenarioTracker("value-constraint");
  partial.pass(expected[0].id, expected[0].promise);
  assert.throws(() => partial.finish(), /scenario inventory differs/);
  const complete = scenarioTracker("value-constraint");
  for (const item of expected) complete.pass(item.id, item.promise);
  complete.finish();
});

test("the opt-in journeys refuse to run when their switch is off, before touching the stack", async () => {
  const before = process.env[SWITCH];
  process.env[SWITCH] = "0";
  try {
    const touched = [];
    const spy = new Proxy({}, { get: (_, key) => { touched.push(key); return undefined; } });
    for (const entry of OPT_IN) await assert.rejects(entry.run({ page: spy, base: "https://workspace.metadatacenter.orgx",
      designer: "https://designer.metadatacenter.orgx", user: spy, folderId: "root", name: "n", created: [],
      write: () => assert.fail("no write"), pass: () => assert.fail("no scenario") }), new RegExp(`${SWITCH}=1`));
    assert.deepEqual(touched, []);
  } finally {
    if (before === undefined) delete process.env[SWITCH];
    else process.env[SWITCH] = before;
  }
});

test("the standalone smoke and the journey share one seeding and one set of Workspace checks", () => {
  for (const file of ["value-constraint-smoke.mjs", "value-constraint-journey.mjs"]) {
    const source = readFileSync(join(here, file), "utf8");
    assert.match(source, /from "\.\/value-constraint-fixtures\.mjs"/, file);
    assert.match(source, /seedBoundField\(/, file);
    assert.match(source, /checkWorkspaceDefinition\(/, file);
    assert.match(source, /createDraftInWorkspace\(/, file);
  }
});

test("whole-stack evidence requires exactly the ordinary journeys and opt-in coverage is separate", async () => {
  const {inventoryPath, optInInventoryPath} = await import("./journey-contract.mjs");
  for (const [path, entries] of [[inventoryPath, ORDINARY], [optInInventoryPath, OPT_IN]]) {
    const keys = Object.keys(JSON.parse(readFileSync(path, "utf8")));
    assert.deepEqual(keys.sort(), entries.map(entry => entry.key).sort());
  }
});

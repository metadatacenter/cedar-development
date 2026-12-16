// Runs inside the guarded write-enabled runner, after its standalone listing assertions.
import assert from "node:assert/strict";
import { isDeepStrictEqual } from "node:util";
import { call, check, cleanup, enc, mutate, permissions, RUN, suite } from "./lib.mjs";
import { binding, checkAnswer, literal, pin, resources, scalar, wire } from "../duration-fixtures.mjs";

const kinds = { "template-fields": "field", "value-constraints": "value-constraint",
  templates: "template", "template-instances": "instance" };
const invalid = [400, 422];
const duration = "datatype: xsd:duration";
const minute = duration + "\nminValue: PT0S\ncoarsestGranularity: minute\nfinestGranularity: minute";

export async function durationCases({ user1, user2, folderId }) {
  suite("artifacts: duration and temporal profiles");
  let sequence = 0;
  const name = () => `Duration ${++sequence} ${RUN}`;
  const { create, record } = resources({ auth: user1.auth, folderId,
    register: (collection, id) => cleanup(kinds[collection], "/" + collection + "/" + enc(id), "Duration " + RUN) });
  const definition = rules => create("value-constraints", wire("value-constraint", name(), rules));
  const field = (rules, type = "duration-field") => create("template-fields", wire(type, name(), rules));
  const temporal = rules => field(rules, "temporal-field");

  async function verdict(body, expected, canSave = true) {
    const result = await call(user1.auth, "POST", "/artifact-validations/instance", body);
    assert.equal(result.status, 200);
    const report = result.body;
    assert.equal(report.canSave, canSave);
    assert.equal(report.isValid, canSave && !Object.keys(expected).length);
    if (canSave) {
      const findings = report.findings ?? [];
      assert.equal(findings.length, Object.keys(expected).length);
      for (const [key, code] of Object.entries(expected))
        assert.ok(findings.some(f => f.path === "/" + key + "/@value" && f.code === code &&
          f.category === (code === "required" ? "completeness" : "constraint")), key + " " + code);
    } else assert.ok(report.errors.length);
  }

  const source = await definition(minute);
  const published = await source.publish();
  assert.equal(published["schema:schemaVersion"], "1.7.0");
  assert.equal(published._valueConstraints.datatype, "xsd:duration");
  const bound = binding(source.id);
  const first = await field(bound + "\ndefault: PT1H30M");
  const second = await field(bound + "\ndefault: PT0S");
  const inline = await field(duration + "\nmaxValue: P1M");
  const limit = await inline.json();
  assert.equal(limit["schema:schemaVersion"], "1.6.0");
  assert.equal(limit._valueConstraints.maxValue, "P1M");
  assert.equal(limit._valueConstraintRef, undefined);
  for (const [item, value] of [[first, "PT1H30M"], [second, "PT0S"]]) {
    const json = await item.json();
    assert.equal(json["schema:schemaVersion"], "1.7.0");
    assert.equal(json._ui.inputType, "duration");
    assert.deepEqual(json._valueConstraintRef, pin(source.id));
    const rules = json._valueConstraints;
    assert.equal(rules.durationType, "xsd:duration");
    assert.equal(rules.minValue, "PT0S");
    assert.equal(rules.coarsestGranularity, "minute");
    assert.equal(rules.finestGranularity, "minute");
    assert.equal(rules.defaultValue, value);
    const yaml = await item.yaml();
    assert.equal(scalar(yaml, "type"), "duration-field");
    assert.equal(scalar(yaml, "id", 2), source.id);
    assert.equal(scalar(yaml, "version", 2), "1.0.0");
    assert.equal(scalar(yaml, "default"), value);
    assert.doesNotMatch(yaml, /^(datatype|minValue|maxValue|coarsestGranularity|finestGranularity):/m);
  }
  check(true, "duration: two local defaults share one published revision");

  for (const rules of ["minValue: P1M\nmaxValue: P30D", "minValue: PT2H\nmaxValue: PT1H",
    "coarsestGranularity: second\nfinestGranularity: hour", "granularity: minute", "timezoneEnabled: false"])
    await create("value-constraints", wire("value-constraint", name(), duration + "\n" + rules), invalid);
  for (const rules of [bound + "\ndefault: PT30S", bound + "\ndefault: -P2D", bound + "\nminValue: PT1H",
    duration + "\ndefault: PT1.5H", duration + "\nmaxValue: P1M\ndefault: P30D",
    duration + "\ninputTimeFormat: 24h", "datatype: xsd:time"])
    await create("template-fields", wire("duration-field", name(), rules), invalid);
  await create("template-fields", wire("duration-field", name(), bound.replace("version: 1.0.0", "version: 9.9.9")),
    [400, 404, 409, 422]);
  await first.change(body => {
    body._valueConstraints.finestGranularity = "second";
    return body;
  }, [400, 409, 422]);
  assert.equal((await mutate(user1.auth, "DELETE", source.path)).status, 409);
  assert.ok(isDeepStrictEqual(await source.json(), published), "The pinned revision changed");
  check(true, "duration: invalid definitions, defaults, references and forged rules are refused");

  const procedureField = await first.json();
  procedureField._valueConstraints.requiredValue = true;
  const instance = await record(name(), { Procedure: procedureField, Limit: limit },
    { Procedure: literal("PT90M"), Limit: literal("P1M") });
  const templatePath = "/templates/" + enc((await instance.json())["schema:isBasedOn"]);
  const share = users => mutate(user1.auth, "PUT", templatePath + "/permissions",
    permissions(user1.profile["@id"], { users }));
  assert.equal((await share([[user2.profile["@id"], "viewer"]])).status, 200);
  try {
    const viewer = await call(user2.auth, "GET", templatePath);
    assert.equal(viewer.status, 200);
    const embedded = viewer.body.properties.Procedure;
    assert.deepEqual(embedded._valueConstraintRef, pin(source.id));
    assert.deepEqual(embedded._valueConstraints, procedureField._valueConstraints);
    const hidden = await call(user2.auth, "GET", source.path);
    assert.ok([403, 404].includes(hidden.status));
    assert.ok(!hidden.text.includes(published["schema:name"]));
  } finally {
    assert.equal((await share([])).status, 200);
  }
  assert.ok([403, 404].includes((await call(user2.auth, "GET", templatePath)).status));
  check(true, "duration: template viewers receive verified rules without source access");
  for (const [procedure, calendar, findings] of [
    ["PT90M", "P1M", {}], ["PT5400S", "P27D", {}], ["PT1H30M", "P42D", { Limit: "maxValue" }],
    ["PT30S", "P1D", { Procedure: "durationGranularity" }], ["PT0S", "P30D", { Limit: "maxValue" }],
    ["-P2D", "-P2D", { Procedure: "minValue" }], ["PT0S", "P32D", { Limit: "maxValue" }],
    ["P1M", "PT0.250000000000000001S", { Procedure: "durationGranularity" }],
    [null, null, { Procedure: "required" }],
  ]) {
    const saved = await instance.change(body => ({ ...body, Procedure: literal(procedure), Limit: literal(calendar) }));
    await verdict(saved, findings);
    assert.deepEqual(saved.Procedure, literal(procedure));
    assert.deepEqual(saved.Limit, literal(calendar));
    if (procedure !== null) {
      const yaml = await instance.yaml();
      checkAnswer(yaml, "Procedure", procedure);
      checkAnswer(yaml, "Limit", calendar);
      if (procedure === "PT90M") {
        const replay = await instance.change(() => yaml);
        assert.deepEqual(replay.Procedure, saved.Procedure);
        assert.deepEqual(replay.Limit, saved.Limit);
        const malformed = yaml.replace(/(value: *["']?)PT90M/, "$1PT1.5H");
        assert.notEqual(malformed, yaml);
        await instance.change(() => malformed, invalid);
      }
    }
  }
  check(true, "duration: valid, incomplete and out-of-policy answers survive exact writes");
  const cleared = await instance.json();
  for (const value of ["P6W", "PT1.5H", "P2.5D", "P1.5Y", "P1.5M", "P", "PT", "P1DT", "P-1D",
    "PT1H2H", "12:30:00", "90", "2 days", "", { unit: "day", count: 2 }]) {
    const broken = { ...cleared, Procedure: literal(value) };
    await verdict(broken, {}, false);
    await instance.change(() => broken, invalid);
  }
  await instance.change(body => ({ ...body, Procedure: { "@type": "xsd:time", "@value": "14:35:00" } }), invalid);
  check(true, "duration: structural errors preserve the previous record and revision");

  const clock = "inputTimeFormat: 24h";
  const time = "datatype: xsd:time";
  const shared = await definition(time + "\ngranularity: minute\ntimezoneEnabled: true");
  const modern = await shared.publish();
  assert.equal(modern._valueConstraints.granularity, "minute");
  assert.equal(modern._valueConstraints.timezoneEnabled, true);
  const legacy = await definition(time);
  const original = await legacy.publish();
  const old = [];
  for (const [precision, zone] of [["minute", true], ["second", false]]) {
    const settings = `granularity: ${precision}\ninputTimeZone: ${zone}\n${clock}`;
    for (const ref of [false, true]) {
      const item = await temporal((ref ? binding(legacy.id) : time) + "\n" + settings);
      const json = await item.change(body => ({ ...body, "schema:description": "Edited legacy clock" }));
      assert.equal(json["schema:schemaVersion"], ref ? "1.7.0" : "1.6.0");
      assert.equal(json._ui.temporalGranularity, precision);
      assert.equal(json._ui.timezoneEnabled, zone);
      assert.equal(json._valueConstraints.temporalGranularity, undefined);
      assert.equal(json._valueConstraints.timezoneEnabled, undefined);
      const yaml = await item.yaml();
      assert.equal(scalar(yaml, "inputTimeZone"), String(zone));
      assert.equal(scalar(yaml, "granularity"), precision);
      assert.equal(scalar(yaml, "timezoneEnabled"), undefined);
      if (ref) {
        assert.deepEqual(json._valueConstraintRef, pin(legacy.id));
        old.push(item);
      }
    }
  }
  const untouched = await old[1].json();
  const rebound = await old[0].change(body => {
    body._valueConstraintRef = pin(shared.id);
    delete body._ui.temporalGranularity;
    delete body._ui.timezoneEnabled;
    Object.assign(body._valueConstraints, { temporalGranularity: "minute", timezoneEnabled: true });
    return body;
  });
  assert.deepEqual(rebound._valueConstraintRef, pin(shared.id));
  assert.ok(isDeepStrictEqual(await old[1].json(), untouched), "Rebinding changed the other clock");
  assert.ok(isDeepStrictEqual(await legacy.json(), original), "Rebinding changed the old definition");
  check(true, "temporal: legacy clocks retain independent rules through edits and explicit rebinding");

  for (const [type, precision, zone] of [["date", "month"], ["dateTime", "day"], ["dateTime", "second", false],
    ["time", "minute", true]]) {
    const rules = `datatype: xsd:${type}\ngranularity: ${precision}` +
      (zone === undefined ? "" : "\ntimezoneEnabled: " + zone);
    const source = type === "time" ? shared : await definition(rules);
    if (source !== shared) await source.publish();
    for (const ref of [false, true]) {
      const item = await temporal((ref ? binding(source.id) : rules) + (zone === undefined ? "" : "\n" + clock));
      const json = await item.json();
      assert.equal(json["schema:schemaVersion"], ref ? "1.7.0" : "1.6.0");
      assert.deepEqual(json._valueConstraintRef, ref ? pin(source.id) : undefined);
      assert.equal(json._valueConstraints.temporalType, "xsd:" + type);
      // Inline day/date YAML cannot distinguish the old and new projections.
      const owner = !ref && zone === undefined && !("temporalGranularity" in json._valueConstraints)
        ? json._ui : json._valueConstraints;
      assert.equal(owner.temporalGranularity, precision);
      assert.equal(owner.timezoneEnabled, zone);
      const yaml = await item.yaml();
      assert.equal(scalar(yaml, "granularity"), ref ? undefined : precision);
      assert.equal(scalar(yaml, "timezoneEnabled"), ref || zone === undefined ? undefined : String(zone));
      assert.equal(scalar(yaml, "inputTimeZone"), undefined);
      if (zone !== undefined) {
        assert.equal(json._ui.inputTimeFormat, "24h");
        assert.equal(json._ui.temporalGranularity, undefined);
        assert.equal(json._ui.timezoneEnabled, undefined);
        await item.change(body => ({ ...body, _ui: { ...body._ui, timezoneEnabled: !zone } }), invalid);
      }
    }
  }
  const aliases = await temporal(time + "\ngranularity: minute\ntimezoneEnabled: false\ninputTimeZone: false\n" + clock);
  const canonical = await aliases.yaml();
  assert.equal(scalar(canonical, "timezoneEnabled"), "false");
  assert.equal(scalar(canonical, "inputTimeZone"), undefined);
  const twelve = await temporal(binding(shared.id) + "\ninputTimeFormat: 12h");
  const disabled = await temporal(time + "\ngranularity: minute\ntimezoneEnabled: false\n" + clock);
  const clocks = { Twelve: await twelve.json(), TwentyFour: rebound, Local: await disabled.json() };
  assert.equal(clocks.Twelve._ui.inputTimeFormat, "12h");
  assert.equal(clocks.TwentyFour._ui.inputTimeFormat, "24h");
  const times = value => Object.fromEntries(Object.keys(clocks).map(key => [key, { "@type": "xsd:time", "@value": value }]));
  const recordTime = await record(name(), clocks, times("14:35:00"));
  for (const [value, findings] of [["14:35:00", {}], ["14:35:00Z", { Local: "timezone" }],
    ["14:35:00-08:00", { Local: "timezone" }], ["14:35:12", {
      Twelve: "temporalGranularity", TwentyFour: "temporalGranularity", Local: "temporalGranularity",
    }]]) {
    const data = times(value);
    const saved = await recordTime.change(body => ({ ...body, ...data }));
    for (const key of Object.keys(clocks)) assert.deepEqual(saved[key], data[key]);
    await verdict(saved, findings);
  }
  check(true, "temporal: date, time and timestamp profiles preserve precision, offsets and local clocks");
  for (const rules of ["datatype: xsd:date\ngranularity: hour", "datatype: xsd:date\ngranularity: day\ntimezoneEnabled: false",
    time + "\nfinestGranularity: minute", time + "\ngranularity: day\ntimezoneEnabled: true"])
    await create("value-constraints", wire("value-constraint", name(), rules), invalid);
  for (const rules of [time + "\ngranularity: minute\ntimezoneEnabled: true\ninputTimeZone: false",
    binding(shared.id) + "\ngranularity: second", binding(shared.id) + "\ntimezoneEnabled: false"])
    await create("template-fields", wire("temporal-field", name(), rules + "\n" + clock), invalid);
  check(true, "temporal: incompatible precision, aliases and local overrides are refused");
}

import assert from "node:assert/strict";
import test from "node:test";
import { buildDataCiteMetadata } from "./datacite-doi-journey.mjs";

/** The publication year the journey sends at an instant, on a machine in a time zone. */
function yearSent(t, zone, instant) {
  const before = process.env.TZ;
  t.after(() => {
    if (before === undefined) delete process.env.TZ;
    else process.env.TZ = before;
  });
  process.env.TZ = zone;
  t.mock.timers.enable({ apis: ["Date"], now: new Date(instant) });
  return buildDataCiteMetadata({ dataCiteTemplateId: "https://example.org/template", titleText: "Year", prefix: "10.1" })
    .publicationYear["@value"];
}

// The bridge server accepts only the current year of its own clock, which reads the machine's time zone.
for (const [when, zone, instant, year] of [
  ["west of Greenwich, in the last hours of the old year", "America/Los_Angeles", "2027-01-01T02:30:00Z", "2026-01-01"],
  ["west of Greenwich, once the year has turned there", "America/Los_Angeles", "2027-01-01T08:00:00Z", "2027-01-01"],
  ["east of Greenwich, in the first hours of the new year", "Asia/Tokyo", "2026-12-31T16:00:00Z", "2027-01-01"],
]) {
  test(`the DataCite journey sends the machine's own year: ${when}`, (t) => {
    assert.equal(yearSent(t, zone, instant), year);
  });
}

// The run stamp a harness name carries, which is how a leftover is told from anything a person made.
//
// `RUN` is a UTC time written `2026-08-19T04-27-53`, and most names carry it that way. A name that
// is also a search term carries only its digits, because the search analyzer would split it at the
// hyphens. Those digits count as a stamp only after a prefix a suite uses, so that a long number in a
// name someone chose is never taken for one.
const STAMP = /\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}/;
const COMPACT_STAMP = /^(?:BasedOnProbe|FilterProbe|Finding|Independent[a-z]*|Modified|Paging|PermissionOutbox|SearchProbe|VersionChain[a-z]*)(\d{14})(?!\d)/i;
// The split tier and the focused journeys name a working folder "Focused journey <epoch milliseconds>",
// with a lane after it (split-lanes.mjs).
const JOURNEY_STAMP = /^Focused journey (\d{13})(?: |$)/;

export const stampOf = name =>
  name.match(STAMP)?.[0] ?? name.match(COMPACT_STAMP)?.[1] ?? name.match(JOURNEY_STAMP)?.[1] ?? null;

/** Minutes since a stamp, or null when there is none or it is not a time. */
export function ageMinutes(stamp, now = Date.now()) {
  if (!stamp) return null;
  if (/^\d{13}$/.test(stamp)) return (now - Number(stamp)) / 60000;
  const [year, month, day, hour, minute, second] = stamp.replace(/\D/g, '').match(/^(\d{4})|\d{2}/g) ?? [];
  const at = Date.parse(`${year}-${month}-${day}T${hour}:${minute}:${second}Z`);
  return Number.isNaN(at) ? null : (now - at) / 60000;
}

// What a client is entitled to find after an outage.
//
// A write that was acknowledged must hold. A write that was refused must have changed nothing. A
// write that failed or never answered may have either outcome, and every store must agree on which.
export const ABSENT = '(absent)';

/** The states an artifact may be in after one request, given the states it may have been in before. */
export function after(possible, { intended, status }) {
  if (status >= 200 && status < 300) return new Set([intended]);
  if (status >= 400 && status < 500) return new Set(possible);
  return new Set([...possible, intended]);
}

/** Compares each artifact's allowed states with what each store holds. The subject names the thing compared. */
export function unexpectedStates(expected, observed, subject = {}) {
  const findings = [];
  for (const [id, possible] of expected) {
    const seen = observed.get(id) ?? {};
    const answers = [...new Set(Object.values(seen))];
    if (answers.length > 1) {
      findings.push({ id, ...subject, problem: 'the stores disagree', seen });
    } else if (!possible.has(answers[0])) {
      findings.push({ id, ...subject, problem: 'an acknowledged write did not hold', allowed: [...possible], seen });
    }
  }
  return findings;
}

/**
 * Sorts the recovery records left once the relays have had time to work. A create whose reply was
 * lost is polled for thirty minutes by design, because the store may still insert the document. A
 * create that lost its reply before any identifier was known cannot be resolved by a relay, and is
 * parked for an operator. Everything else that remains is stuck.
 */
export function sortJobs(jobs) {
  const out = { rechecking: [], unidentified: [], stuck: [] };
  for (const job of jobs) {
    if (job.rechecking && !job.parked) out.rechecking.push(job);
    else if (job.label === 'CedarArtifactCreateCleanup' && job.parked && !job.resourceId) out.unidentified.push(job);
    else out.stuck.push(job);
  }
  return out;
}

/** A repeatable sequence, so a failing run can be replayed from its seed. */
export function random(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6D2B79F5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

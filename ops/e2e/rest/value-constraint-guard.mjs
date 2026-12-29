// The switch and the host check that guard the write-enabled value-constraint journey.
//
// A deployment refuses every value-constraint definition write until its feature switch is on, and
// the standard REST suites assert that default. The journey that writes real definitions runs only
// when CEDAR_VALUE_CONSTRAINT_JOURNEY=1, and only against a loopback or local `.orgx` stack whose
// names resolve to loopback alone. Nothing here imports the REST harness, which relaxes TLS
// verification as it loads, so a runner can refuse before it does.
import { lookup as dnsLookup } from 'node:dns/promises';
import { existsSync } from 'node:fs';
import { join } from 'node:path';

export const JOURNEY_SWITCH = 'CEDAR_VALUE_CONSTRAINT_JOURNEY';

/** Whether the write-enabled journey was asked for. Only the exact value `1` enables it. */
export function journeyEnabled(environment) {
  return environment?.[JOURNEY_SWITCH] === '1';
}

/** Keycloak's base, read from the environment the same way rest/lib.mjs reads it. */
export function keycloakBase(environment) {
  const dockerMode = Boolean(environment.CEDAR_DOCKER_MODE)
    || Boolean(environment.CEDAR_HOME && existsSync(join(environment.CEDAR_HOME, '.cedar', 'docker-deployment.json')));
  const keycloakHost = dockerMode ? '127.0.0.1' : (environment.CEDAR_KEYCLOAK_HOST ?? '127.0.0.1');
  return environment.CEDAR_KEYCLOAK_BASE
    ?? `http://${keycloakHost}:${environment.CEDAR_KEYCLOAK_HTTP_PORT ?? '8080'}`;
}

const LOOPBACK_NAMES = new Set(['localhost', '127.0.0.1', '::1']);
const ORGX_NAME = /^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+orgx$/;

/** The host an address names, for an http or https address without credentials. */
export function hostnameOf(address) {
  const url = new URL(address);
  if (url.protocol !== 'http:' && url.protocol !== 'https:') throw new Error('not an http or https address');
  if (url.username || url.password) throw new Error('the address carries credentials');
  return url.hostname.replace(/^\[|\]$/g, '').toLowerCase();
}

/** A loopback name or literal, or a name in the local `.orgx` development domain. */
export function isLocalName(host) {
  return LOOPBACK_NAMES.has(host) || ORGX_NAME.test(host);
}

export function isLoopbackAddress(entry) {
  const v4 = entry?.family === 4 || entry?.family === 'IPv4';
  return v4 ? /^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(entry.address) : entry?.address === '::1';
}

/**
 * Refuses every address that is not a loopback or local `.orgx` name resolving only to loopback.
 * A name outside those is refused before it is resolved. Messages carry labels, never addresses.
 */
export async function assertLocalHosts(entries, { lookup = dnsLookup } = {}) {
  for (const [label, address] of entries) {
    let host;
    try {
      host = hostnameOf(address);
    } catch {
      throw new Error(`${label} is not a usable http or https address; refusing to run`);
    }
    if (!isLocalName(host)) throw new Error(`${label} is not a loopback or local .orgx address; refusing to run`);
    let resolved;
    try {
      resolved = await lookup(host, { all: true });
    } catch {
      throw new Error(`${label} does not resolve; refusing to run`);
    }
    if (!Array.isArray(resolved) || !resolved.length || !resolved.every(isLoopbackAddress)) {
      throw new Error(`${label} does not resolve only to loopback; refusing to run`);
    }
  }
}

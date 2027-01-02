// What an upgrade may change, and what it may not.
//
// Documents, grants, memberships, version chains, accounts and visibility must come through equal.
// A release can add categories, permissions, indexes, constraints and columns, and it can move the
// caDSR classifications, so those are reported as changes instead of failures.
import { isDeepStrictEqual } from 'node:util';

const CADSR = 'NCI caDSR';

/** The paths at which two JSON values differ, shortest first, so a report names the field. */
export function differences(before, after, path = '') {
  if (isDeepStrictEqual(before, after)) return [];
  const container = value => value !== null && typeof value === 'object';
  if (!container(before) || !container(after) || Array.isArray(before) !== Array.isArray(after)) return [path || '(value)'];
  return [...new Set([...Object.keys(before), ...Object.keys(after)])]
    .flatMap(key => differences(before[key], after[key], path ? `${path}.${key}` : key));
}

/** Each category with its parent, so a move is distinct from a loss. */
export function categoryRows(tree) {
  const rows = new Map();
  const walk = (node, parent) => {
    if (!node?.['@id']) return;
    const { children, ...own } = node;
    rows.set(node['@id'], { name: node['schema:name'], parent, own });
    for (const child of children ?? []) walk(child, node['@id']);
  };
  walk(tree, null);
  return rows;
}

export function compareInventories(before, after) {
  const failures = [];
  const changes = [];
  let compared = 0;
  const same = (what, left, right) => {
    compared++;
    const paths = differences(left, right);
    if (paths.length) failures.push(`${what} changed at ${paths.slice(0, 6).join(', ')}${paths.length > 6 ? ` and ${paths.length - 6} more` : ''}`);
  };

  for (const part of ['artifacts', 'folders', 'homes', 'groups']) {
    for (const [id, record] of Object.entries(before[part])) same(`${part} ${id}`, record, after[part][id] ?? null);
  }
  same('recorded home folders', before.recordedHomes, after.recordedHomes);
  // An unreadable home folder would compare equal to itself, and an absent one would not be compared.
  for (const name of ['user3', 'user4']) {
    if (before.homes[name]?.folder.status !== 200) failures.push(`the first inventory holds no home folder for ${name}`);
  }
  for (const [name, ids] of Object.entries(before.found)) {
    compared++;
    const now = new Set(after.found[name] ?? []);
    const missing = ids.filter(id => !now.has(id));
    const extra = [...now].filter(id => !ids.includes(id));
    if (missing.length) failures.push(`${name} can no longer find ${missing.length} resource(s): ${missing.slice(0, 3).join(', ')}`);
    if (extra.length) failures.push(`${name} can now find ${extra.length} resource(s) they could not: ${extra.slice(0, 3).join(', ')}`);
  }
  same('anonymous access to the open artifact', before.open, after.open);

  for (const [name, was] of Object.entries(before.profiles)) {
    const now = after.profiles[name] ?? {};
    same(`profile ${name}`, { id: was.id, homeFolderId: was.homeFolderId, apiKeys: was.apiKeys },
      { id: now.id, homeFolderId: now.homeFolderId, apiKeys: now.apiKeys });
    for (const field of ['roles', 'permissions']) {
      const lost = was[field].filter(value => !(now[field] ?? []).includes(value));
      const gained = (now[field] ?? []).filter(value => !was[field].includes(value));
      if (lost.length) failures.push(`profile ${name} lost ${field}: ${lost.join(', ')}`);
      if (gained.length) changes.push(`profile ${name} gained ${field}: ${gained.join(', ')}`);
    }
  }
  const accounts = new Map(after.accounts.map(account => [account.id, account]));
  for (const account of before.accounts) {
    const next = accounts.get(account.id) ?? null;
    // Keycloak 26 reports the address as the username of an account in a realm that signs in by email.
    const renamed = next && next.username !== account.username && next.username === account.email;
    if (renamed) changes.push(`account ${account.username} is reported as ${next.username}`);
    same(`account ${account.id}`, account, renamed ? { ...next, username: account.username } : next);
  }

  const described = new Set();
  const [was, now] = [before, after].map(inventory => categoryRows(inventory.categories.body));
  for (const [id, row] of was) {
    const next = now.get(id);
    if (!next) { failures.push(`category ${row.name} is gone`); continue; }
    if (next.parent !== row.parent) {
      const move = `category ${row.name} moved under ${now.get(next.parent)?.name}`;
      (row.name === CADSR ? changes : failures).push(move);
    }
    const { parentCategoryId: _was, ...left } = row.own;
    // A release may describe a category more fully. What it said before must stay as it was.
    same(`category ${row.name}`, left, Object.fromEntries(Object.keys(left).map(key => [key, next.own[key]])));
    for (const key of Object.keys(next.own)) if (!(key in row.own)) described.add(key);
  }
  if (described.size) changes.push(`categories now carry ${[...described].join(', ')}`);
  const added = [...now].filter(([id]) => !was.has(id)).map(([, row]) => row.name);
  if (added.length) changes.push(`${added.length} categories added: ${added.slice(0, 8).join(', ')}`);

  for (const [part, name] of [['constraints', 'graph constraint'], ['indexes', 'graph index']]) {
    const names = inventory => new Set(inventory.schema.neo4j[part].map(row => row.name));
    const [left, right] = [names(before), names(after)];
    for (const gone of [...left].filter(n => !right.has(n))) failures.push(`${name} ${gone} is gone`);
    for (const fresh of [...right].filter(n => !left.has(n))) changes.push(`${name} ${fresh} added`);
  }
  for (const index of after.schema.neo4j.indexes) if (index.state !== 'ONLINE') failures.push(`graph index ${index.name} is ${index.state}`);
  for (const [name, record] of Object.entries(before.schema.mongo)) {
    const next = after.schema.mongo[name];
    if (!next) { failures.push(`collection ${name} is gone`); continue; }
    compared++;
    if (next.count < record.count) failures.push(`collection ${name} fell from ${record.count} to ${next.count} documents`);
    const keys = value => new Set(value.indexes.map(index => JSON.stringify(index)));
    for (const gone of [...keys(record)].filter(k => !keys(next).has(k))) failures.push(`collection ${name} lost index ${gone}`);
    for (const fresh of [...keys(next)].filter(k => !keys(record).has(k))) changes.push(`collection ${name} gained index ${fresh}`);
  }
  const [columns, nextColumns] = [before, after].map(inventory => new Set(inventory.schema.mysql.columns
    .filter(row => !row.startsWith('cedar_keycloak'))));
  for (const gone of [...columns].filter(c => !nextColumns.has(c))) failures.push(`MySQL column is gone or changed: ${gone.replaceAll('\t', ' ')}`);
  for (const fresh of [...nextColumns].filter(c => !columns.has(c))) changes.push(`MySQL column added or changed: ${fresh.replaceAll('\t', ' ')}`);

  for (const finding of after.stores) failures.push(`${finding.problem}: ${finding.kind ?? ''} ${finding.id}`);
  for (const job of after.jobs) failures.push(`${job.label} still holds ${job.resourceId}${job.parked ? ` (parked: ${job.reason})` : ''}`);
  for (const [name, depth] of Object.entries(after.queues)) if (depth) failures.push(`queue ${name} still holds ${depth}`);
  return { compared, failures, changes };
}

/** The share of a page's pixels that may differ. Text edges are the only thing that varies between runs. */
const PIXEL_LIMIT = 0.0005;

/** What tells a captured page from its approved image, or null when the two agree. */
export function pageDifference(result) {
  if (result.kind === 'resized') return `${result.before.join('×')} became ${result.after.join('×')}`;
  if (result.kind === 'same-pixels') return null;
  const share = result.changed / (result.width * result.height);
  return share <= PIXEL_LIMIT ? null
    : `${result.changed} pixels differ (${(share * 100).toFixed(2)}%) in ${result.regions.length} region(s)`;
}

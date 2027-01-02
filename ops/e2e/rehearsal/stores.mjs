// Direct reads of the four stores behind a Docker stack, for the rehearsals.
//
// The REST API answers from one store at a time and hides the bookkeeping the services keep for
// recovery. These reads compare the stores with each other. They never write.
import { execFileSync } from 'node:child_process';
import { env } from 'node:process';

export const COLLECTIONS = {
  Field: 'template-fields',
  Element: 'template-elements',
  Template: 'templates',
  Instance: 'template-instances',
  ValueConstraint: 'value-constraints',
};

/** Recovery records. Every other `Cedar…` label holds a lock or a receipt, which is not work. */
export const JOB_LABELS = [
  'CedarArtifactCreateCleanup',
  'CedarArtifactDeletionOutbox',
  'CedarArtifactRestoreOutbox',
  'CedarSearchPermissionOutbox',
  'CedarSearchPermissionOutboxDeadLetter',
  'CedarVersionProjection',
];

export async function cypher(statement, parameters = {}) {
  const host = env.CEDAR_NEO4J_HOST ?? '127.0.0.1';
  const response = await fetch(`http://${host}:${env.CEDAR_NEO4J_REST_PORT ?? 7474}/db/neo4j/tx/commit`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Basic ${Buffer.from(`${env.CEDAR_NEO4J_USER_NAME}:${env.CEDAR_NEO4J_USER_PASSWORD}`).toString('base64')}`,
    },
    body: JSON.stringify({ statements: [{ statement, parameters }] }),
    signal: AbortSignal.timeout(30_000),
  });
  const body = await response.json();
  // Error codes only: the request carries the graph's credentials.
  if (!response.ok || body.errors?.length) {
    throw new Error(`Neo4j answered ${response.status} ${(body.errors ?? []).map(e => e.code).join(', ')}`);
  }
  const { columns, data } = body.results[0];
  return data.map(({ row }) => Object.fromEntries(columns.map((column, i) => [column, row[i]])));
}

export function docker(...args) {
  return execFileSync('docker', args, { encoding: 'utf8', maxBuffer: 256 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
}

/** Runs JavaScript in the Mongo container, whose environment already holds the credentials. */
export function mongo(script) {
  const shell = 'mongosh --quiet --username "$CEDAR_MONGO_APP_USER_NAME" --password "$CEDAR_MONGO_APP_USER_PASSWORD" '
    + '--authenticationDatabase "${CEDAR_MONGO_APP_DATABASE_NAME:-cedar}" "${CEDAR_MONGO_APP_DATABASE_NAME:-cedar}" --eval "$0"';
  const output = docker('exec', 'infra-mongo', 'bash', '-c', shell, `print(EJSON.stringify((() => { ${script} })()))`);
  return JSON.parse(output.trim().split('\n').at(-1));
}

export async function search(path, body) {
  const host = env.CEDAR_OPENSEARCH_HOST ?? '127.0.0.1';
  const response = await fetch(`http://${host}:${env.CEDAR_OPENSEARCH_REST_PORT ?? 9200}${path}`, {
    method: body ? 'POST' : 'GET',
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body && JSON.stringify(body),
    signal: AbortSignal.timeout(30_000),
  });
  if (!response.ok) throw new Error(`OpenSearch answered ${response.status} for ${path}`);
  return response.json();
}

/** Every identifier in the search index, refreshed first so the answer includes the last write. */
export async function indexedIds() {
  await search('/cedar-search/_refresh', {});
  const ids = [];
  let after;
  for (;;) {
    const page = await search('/cedar-search/_search', {
      size: 1000, _source: ['cid'], sort: [{ cid: 'asc' }], ...(after ? { search_after: after } : {}),
    });
    const { hits } = page.hits;
    if (!hits.length) return ids;
    ids.push(...hits.map(hit => hit._source.cid));
    after = hits.at(-1).sort;
  }
}

export async function graphArtifacts() {
  const rows = await cypher('MATCH (a:Artifact) RETURN a._id AS id, labels(a) AS labels');
  return Object.fromEntries(Object.keys(COLLECTIONS).map(kind =>
    [kind, rows.filter(row => row.labels.includes(kind)).map(row => row.id)]));
}

export function storedArtifacts() {
  const names = JSON.stringify(COLLECTIONS);
  return mongo(`const names = ${names}; return Object.fromEntries(Object.entries(names).map(([kind, name]) => `
    + `[kind, db.getCollection(name).find({}, {'@id': 1, _id: 0}).toArray().map(d => d['@id'])]));`);
}

const without = (left, right) => { const known = new Set(right); return left.filter(id => !known.has(id)); };

/**
 * Compares the identifiers each store holds. `folders` belong to the graph and the index only.
 * A duplicate in Mongo is reported as well, since a set comparison would hide it.
 */
export function compareStores({ graph, stored, indexed, folders = [] }) {
  const findings = [];
  for (const kind of Object.keys(COLLECTIONS)) {
    for (const id of without(graph[kind] ?? [], stored[kind] ?? [])) findings.push({ problem: 'graph node without a document', kind, id });
    for (const id of without(stored[kind] ?? [], graph[kind] ?? [])) findings.push({ problem: 'document without a graph node', kind, id });
    const seen = new Set();
    for (const id of stored[kind] ?? []) {
      if (seen.has(id)) findings.push({ problem: 'identifier stored twice', kind, id });
      seen.add(id);
    }
  }
  if (indexed) {
    const known = [...Object.values(graph).flat(), ...folders];
    for (const id of without(Object.values(graph).flat(), indexed)) findings.push({ problem: 'graph node missing from search', id });
    for (const id of without(indexed, known)) findings.push({ problem: 'search result without a graph node', id });
  }
  return findings;
}

export async function storeFindings() {
  const [graph, indexed, folders] = await Promise.all([graphArtifacts(), indexedIds(),
    cypher('MATCH (f:Folder) RETURN f._id AS id').then(rows => rows.map(row => row.id))]);
  return compareStores({ graph, stored: storedArtifacts(), indexed, folders });
}

/** The home folder recorded for each user. Read before signing anyone in, since a sign-in sets it again. */
export async function storedHomes(ids) {
  const rows = await cypher('MATCH (u:User) WHERE u._id IN $ids RETURN u._id AS id, u.homeFolderId AS homeFolderId', { ids });
  return Object.fromEntries(ids.map(id => [id, rows.find(row => row.id === id)?.homeFolderId ?? null]));
}

/** Recovery records still held, by label, with the reason for each parked one. */
export async function pendingJobs() {
  return cypher('MATCH (j) WHERE any(label IN labels(j) WHERE label IN $labels) '
    + 'RETURN labels(j)[0] AS label, j.resourceId AS resourceId, j.operation AS operation, '
    + 'coalesce(j.parked, false) AS parked, j.parkedReason AS reason, coalesce(j.attempts, 0) AS attempts, '
    + 'coalesce(j.recheckUntil > timestamp(), false) AS rechecking',
  { labels: JOB_LABELS });
}

export function queueDepths() {
  const names = ['CEDAR-QUEUE-search-permission', 'CEDAR-QUEUE-cloneInstances'];
  const out = {};
  for (const name of names) {
    for (const suffix of ['', '-processing', '-dead-letter']) {
      out[name + suffix] = Number(docker('exec', 'infra-redis-persistent', 'redis-cli', 'llen', name + suffix).trim());
    }
  }
  return out;
}

/** What an upgrade can change without touching a document: indexes, constraints and columns. */
export async function schema() {
  const [constraints, indexes, labels, relationships] = await Promise.all([
    cypher('SHOW CONSTRAINTS YIELD name, type, labelsOrTypes, properties RETURN name, type, labelsOrTypes, properties ORDER BY name'),
    cypher("SHOW INDEXES YIELD name, type, labelsOrTypes, properties, state WHERE type <> 'LOOKUP' RETURN name, type, labelsOrTypes, properties, state ORDER BY name"),
    cypher('MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS count ORDER BY label'),
    cypher('MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS count ORDER BY type'),
  ]);
  const mongoIndexes = mongo('return Object.fromEntries(db.getCollectionNames().sort().map(name => '
    + '[name, {count: db.getCollection(name).countDocuments({}), indexes: db.getCollection(name).getIndexes()'
    + '.map(i => ({key: i.key, unique: !!i.unique, partial: i.partialFilterExpression ?? null}))}]));');
  const sql = 'SELECT table_schema, table_name, column_name, column_type, is_nullable FROM information_schema.columns '
    + "WHERE table_schema LIKE 'cedar%' ORDER BY 1, 2, ordinal_position";
  const columns = docker('exec', 'infra-mysql', 'bash', '-c',
    'mysql -N -B -u root -p"$CEDAR_MYSQL_ROOT_PASSWORD" -e "$0" 2>/dev/null', sql).trim().split('\n').filter(Boolean);
  const counted = rows => Object.fromEntries(rows.map(row => [row.label ?? row.type, row.count]));
  return { neo4j: { constraints, indexes, labels: counted(labels), relationships: counted(relationships) },
    mongo: mongoIndexes, mysql: { columns } };
}

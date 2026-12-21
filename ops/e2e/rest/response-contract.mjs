// A small success-response pilot. Call sites choose an operation explicitly and record one stable
// check; HTTP helpers and polling attempts do not add checks or change the expected inventory.
import Ajv from 'ajv';
import addFormats from 'ajv-formats';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const CEDAR_ROOT = process.env.CEDAR_HOME ?? fileURLToPath(new URL('../../../../', import.meta.url));
// The default GET must return the JSON-LD variant. Only an explicit format=json can omit identity.
const constraint = '/value-constraints/{id}';
const CONTRACTS = {
  definition: { server: 'resource', path: constraint, response: { required: ['@id', '@type'] } },
  createDefinition: { server: 'resource', path: '/value-constraints', method: 'post', status: 201 },
  publishDefinition: { server: 'resource', path: constraint + '/publication', method: 'patch' },
  definitionReferences: { server: 'resource', path: constraint + '/references' },
  definitionHistory: { server: 'resource', path: constraint + '/versions' },
  definitionDiff: { server: 'resource', path: constraint + '/diff' },
  definitionExpansion: { server: 'resource', path: constraint + '/expand' },
  definitionVerdict: { server: 'resource', path: constraint + '/validate-term', method: 'post' },
  publicExpansion: { server: 'openview', path: constraint + '/expand' },
  draftExpansion: { server: 'terminology', path: '/value-constraints/expand', method: 'post' },
  termSearch: { server: 'terminology', path: '/search', method: 'post' },
  propertySearch: { server: 'terminology', path: '/properties/search', method: 'post' },
  termHierarchy: { server: 'terminology', path: '/search/hierarchy' },
  users: { server: 'resource', path: '/users' },
  profile: { server: 'user', path: '/users/{id}' },
  logBoards: { server: 'monitor', path: '/logs/boards' },
  logRequests: { server: 'monitor', path: '/logs/explorer/requests' },
  terminologyReport: { server: 'monitor', path: '/terminology-report' },
  terminologyHistory: { server: 'monitor', path: '/terminology-report/{acronym}' },
  ontologies: { server: 'terminology', path: '/bioportal/ontologies' },
  valueSets: { server: 'terminology', path: '/bioportal/value-sets' },
  valueSetCollections: { server: 'terminology', path: '/bioportal/vs-collections' },
  group: { server: 'group', path: '/groups/{id}' },
  permissions: { server: 'resource', path: '/folders/{id}/permissions' },
  listing: { server: 'resource', path: '/folders/{id}/contents' },
};
// OpenAPI 3.0 Schema Objects include annotations outside JSON Schema. Ajv supports their nullable
// keyword; leave annotation strictness off, preserve additionalProperties, and never coerce data.
const ajv = new Ajv({ allErrors: true, strict: false });
addFormats(ajv);
const documents = new Map();
const validators = new Map();

function document(server) {
  if (!documents.has(server)) {
    const spec = JSON.parse(readFileSync(resolve(CEDAR_ROOT, `cedar-${server}-server`,
        `cedar-${server}-server-application/src/main/resources/assets/swagger-api/swagger.json`), 'utf8'));
    if (!spec.openapi?.startsWith('3.0.')) throw new Error(`${server}: this pilot expects OpenAPI 3.0`);
    documents.set(server, spec);
  }
  return documents.get(server);
}

function validator(name) {
  if (validators.has(name)) return validators.get(name);
  const contract = CONTRACTS[name];
  if (!contract) throw new Error(`Unknown response contract: ${name}`);
  const { server, path, method = 'get', status = 200, response } = contract;
  const spec = document(server);
  const schema = spec.paths?.[path]?.[method]?.responses?.[status]?.content?.['application/json']?.schema;
  if (!schema) throw new Error(`${server} ${method.toUpperCase()} ${path}: no documented ${status} JSON schema`);
  // Keep the reference graph intact, including allOf and nested component references.
  const validate = ajv.compile({ allOf: response ? [schema, response] : [schema], components: spec.components });
  validators.set(name, validate);
  return validate;
}

/** Null when the response satisfies its documented contract; otherwise a bounded diagnostic. */
export function responseContractProblem(name, response) {
  try {
    const validate = validator(name);
    const expected = CONTRACTS[name].status ?? 200;
    if (response.status !== expected) return `expected HTTP ${expected}, got ${response.status}`;
    const type = response.headers?.get('content-type') ?? '';
    if (type.split(';')[0].trim().toLowerCase() !== 'application/json') return `expected JSON, got ${type || 'no content type'}`;
    if (validate(response.body)) return null;
    return ajv.errorsText(validate.errors, { dataVar: 'response' }).slice(0, 1500);
  } catch (error) {
    return `response contract ${name}: ${error.message}`;
  }
}

/** Validate a shared component, including real error bodies, with the same unmodified schema graph. */
export function componentContractProblem(server, name, body) {
  try {
    const key = `${server}:${name}`;
    if (!validators.has(key)) {
      const spec = document(server);
      if (!spec.components?.schemas?.[name]) throw new Error(`No schema ${name}`);
      validators.set(key, ajv.compile({ $ref: `#/components/schemas/${name}`, components: spec.components }));
    }
    const validate = validators.get(key);
    return validate(body) ? null : ajv.errorsText(validate.errors, { dataVar: 'response' }).slice(0, 1500);
  } catch (error) {
    return `response contract ${server}:${name}: ${error.message}`;
  }
}

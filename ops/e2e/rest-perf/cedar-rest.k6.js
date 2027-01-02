import { exactNoMatch, matchesSpecimen, resolvedBoolean } from './boolean-model.js';
import { jsonContentType } from '../content-type.js';
import http from 'k6/http';
import { check, fail, sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';
import {
  artifactCapabilities, categoryCapabilities, fieldActions, folderActions, folderCapabilities,
  sameMembers, samePermissionActions,
} from './permission-model.js';
import { scheduledValue } from './schedule.js';
import { authoringInstance, authoringValues } from './authoring-model.js';
import {
  evaluateContentionBatch, evaluateContentionReadback, evaluateDeniedIdentity, isBoundField,
  isDraftDefinition, isPublishedDefinition, isPublishedDefinitionYaml, isReferencesListing,
  refusalDiscloses, valueConstraintContentionMarker,
} from './value-constraint-model.js';

const manifestPath = __ENV.CEDAR_PERF_MANIFEST;
if (!manifestPath) throw new Error('CEDAR_PERF_MANIFEST must name a prepared run.json');
const manifest = JSON.parse(open(manifestPath));
const profile = __ENV.CEDAR_PERF_PROFILE || 'quick';
const password = __ENV.CEDAR_PERF_USER_PASSWORD;
if (!password) throw new Error('CEDAR_PERF_USER_PASSWORD is required');

const resource = __ENV.CEDAR_RESOURCE_BASE || manifest.target.resource;
const groupServer = __ENV.CEDAR_GROUP_BASE || manifest.target.group || 'https://group.metadatacenter.orgx';
const terminologyServer = __ENV.CEDAR_TERMINOLOGY_BASE || manifest.target.terminology
    || 'https://terminology.metadatacenter.orgx';
const openViewServer = __ENV.CEDAR_OPENVIEW_BASE || manifest.target.openView || 'http://localhost:9013';
const keycloak = __ENV.CEDAR_KEYCLOAK_BASE || 'http://127.0.0.1:8080';
const realm = __ENV.CEDAR_KEYCLOAK_REALM || 'CEDAR';
// The development realm's test client; CEDAR's web client refuses password grants.
const client = __ENV.CEDAR_KEYCLOAK_CLIENT || 'cedar-e2e';
const configuredVus = Number(__ENV.CEDAR_PERF_VUS || (profile === 'soak' ? 50 : profile === 'permissions' ? 1 : 10));
const configuredDuration = __ENV.CEDAR_PERF_DURATION;
const contentionWidth = Math.min(Number(__ENV.CEDAR_PERF_CONTENTION_WIDTH || 20), manifest.actors.length);
const valueConstraintWriters = Number(__ENV.CEDAR_PERF_VALUE_CONSTRAINT_WRITERS || 4);
const matrixRounds = Number(__ENV.CEDAR_PERF_ROUNDS || manifest.matrixRounds || 3);
const scheduleSeed = String(__ENV.CEDAR_PERF_SEED || manifest.scheduleSeed || manifest.runId);
const faultStartEpochMs = Number(__ENV.CEDAR_PERF_FAULT_START_EPOCH_MS || 0);
const recoveryBudgetMs = Number(__ENV.CEDAR_PERF_RECOVERY_BUDGET_MS || 0);
const churnRate = Number(__ENV.CEDAR_PERF_CHURN_RATE || 2);
const lifecycleRate = Number(__ENV.CEDAR_PERF_LIFECYCLE_RATE || 1);
const burstBaselineRate = Number(__ENV.CEDAR_PERF_BURST_BASELINE_RATE || 5);
const burstPeakRate = Number(__ENV.CEDAR_PERF_BURST_PEAK_RATE || 40);
const burstPhaseDuration = __ENV.CEDAR_PERF_BURST_PHASE_DURATION || '30s';
const burstPhaseSeconds = Number(__ENV.CEDAR_PERF_BURST_PHASE_SECONDS || 30);
const slowRequestMs = Number(__ENV.CEDAR_PERF_SLOW_REQUEST_MS || 500);
const slowRequestLogLimit = Number(__ENV.CEDAR_PERF_SLOW_REQUEST_LOG_LIMIT || 3);
let slowRequestLogs = 0;

const allowedHosts = ['localhost', '127.0.0.1', 'metadatacenter.orgx'];
for (const target of [resource, groupServer, terminologyServer, openViewServer]) {
  const targetHost = target.replace(/^[a-z]+:\/\//i, '').split('/')[0].split(':')[0];
  if (__ENV.CEDAR_PERF_ALLOW_REMOTE !== '1'
      && !allowedHosts.includes(targetHost)
      && !targetHost.endsWith('.metadatacenter.orgx')) {
    throw new Error(`refusing REST performance target ${targetHost}; set CEDAR_PERF_ALLOW_REMOTE=1 explicitly`);
  }
}

const unexpectedResponses = new Rate('cedar_unexpected_responses');
const invariantFailures = new Rate('cedar_invariant_failures');
const hotsetConflictRate = new Rate('cedar_hotset_conflict_rate');
const resilienceUnexpected = new Rate('cedar_resilience_unexpected');
const resilienceOutageResponses = new Counter('cedar_resilience_outage_responses');
const resilienceRecoveredResponses = new Counter('cedar_resilience_recovered_responses');
const churnCompleted = new Counter('cedar_churn_completed');
const lifecycleCompleted = new Counter('cedar_lifecycle_completed');
const burstBaselineCompleted = new Counter('cedar_burst_baseline_completed');
const burstPeakCompleted = new Counter('cedar_burst_peak_completed');
const burstRecoveryCompleted = new Counter('cedar_burst_recovery_completed');
const permissionMatrixCompleted = new Counter('cedar_permission_matrix_completed');
const booleanCycles = new Counter('cedar_boolean_cycles');
const valueConstraintReadsCompleted = new Counter('cedar_value_constraint_reads_completed');
const valueConstraintRefusalsCompleted = new Counter('cedar_value_constraint_refusals_completed');
const valueConstraintContentionRoundsCompleted = new Counter('cedar_value_constraint_contention_rounds_completed');
const valueConstraintContentionWinners = new Counter('cedar_value_constraint_contention_winners');
const valueConstraintContentionStaleRefusals = new Counter('cedar_value_constraint_contention_stale_refusals');
const valueConstraintContentionDeniedReads = new Counter('cedar_value_constraint_contention_denied_reads');
const valueConstraintContentionDeniedWrites = new Counter('cedar_value_constraint_contention_denied_writes');
const burstBaselineDuration = new Trend('cedar_burst_baseline_duration', true);
const burstPeakDuration = new Trend('cedar_burst_peak_duration', true);
const burstRecoveryDuration = new Trend('cedar_burst_recovery_duration', true);
const operationDuration = new Trend('cedar_operation_duration', true);
const operationWaiting = new Trend('cedar_operation_waiting', true);
const operationBlocked = new Trend('cedar_operation_blocked', true);
const artifactKinds = ['template', 'element', 'field', 'instance'];
const destructiveKinds = ['template', 'element', 'field', 'instance', 'folder', 'group', 'category'];
const wildcardTypes = [
  'wildcard-content', 'wildcard-artifact-graph', 'wildcard-folder-graph',
  'wildcard-artifact-acl', 'wildcard-folder-acl', 'wildcard-group-record',
  'wildcard-group-membership', 'wildcard-category-record', 'wildcard-category-acl',
];
const soakOperations = [
  'template-read', 'element-read', 'field-read', 'instance-read',
  'template-read', 'element-read', 'field-read', 'instance-read',
  'folder-list', 'search', 'template-update', 'element-update',
  'field-update', 'instance-update', 'folder-list', 'search',
  'artifact-move', 'openview-toggle', 'artifact-acl', 'folder-acl',
  'group-record', 'group-membership', 'category-record', 'category-acl',
];
const hotsetOperations = ['template', 'element', 'field', 'instance', 'folder', 'group', 'category'];
const resilienceOperations = ['read', 'read', 'read', 'update'];
const burstOperations = ['read', 'read', 'read', 'update'];
// Half of the formats cycle reads a representation the server renders on request, a quarter writes
// YAML, and the rest asks for a verdict without storing anything.
const formatsOperations = [
  'yaml-read', 'yaml-read', 'yaml-read', 'yaml-read',
  'compact-yaml-read', 'compact-yaml-read',
  'instance-nquads', 'instance-jsonld', 'download',
  'yaml-update', 'yaml-update', 'yaml-update',
  'yaml-create', 'validate-json', 'validate-yaml', 'yaml-read',
];
const authoringOperations = [
  'instance-read', 'instance-read', 'instance-read', 'instance-read',
  'instance-update', 'instance-update', 'instance-update', 'instance-update',
  'instance-lifecycle', 'instance-lifecycle',
  'instance-validate', 'template-update',
];
const terminologyOperations = [
  'integrated-exact', 'integrated-exact', 'integrated-exact', 'integrated-exact',
  'integrated-prefix', 'integrated-prefix', 'integrated-prefix',
  'search-scoped', 'search-scoped', 'search-corpus',
  'hierarchy', 'hierarchy',
  'validate-term', 'validate-term', 'validate-term', 'validate-term',
  'validate-branch', 'validate-branch',
  'class', 'class', 'children', 'children',
];
const findingOperations = [
  'search-small', 'search-full', 'search-full', 'search-sorted', 'search-window',
  'search-q-fields', 'search-version-sort', 'search-folders-first', 'search-owned-by-me',
  'search-shared', 'search-shared', 'search-shared-descendants', 'search-open-folder',
  'search-datatype', 'search-by-template', 'deep-walk', 'deep-past-end', 'term-sources',
  'contents-sorted', 'contents-sorted', 'contents-extract',
  'details', 'report', 'versions', 'category-tree',
  'open-artifact', 'open-artifact', 'openview-artifact', 'openview-artifact', 'openview-folder',
  'membership',
];
// Owner reads of the definition (JSON & YAML), its reverse references, and the field bound to it,
// plus an unrelated user's refused reads of all three. Refusals stay roughly a quarter of the cycle,
// enough to hold the no-disclosure invariant under load.
const valueConstraintOperations = [
  'definition', 'definition-yaml', 'definition', 'field', 'field', 'references', 'references',
  'denied-definition', 'denied-field', 'denied-references',
];
const yamlKinds = ['template', 'element', 'field', 'instance'];
// The sources setup found served from the local store, smallest first. A source BioPortal would
// answer is never in this list: the harness does not load a third party.
const terminologySources = Object.keys(manifest.terminology?.sources || {});
// A corpus-wide search ranks every matching name before it pages, so a short label that matches
// millions of names costs seconds and one that matches a few costs tens of milliseconds. The
// profile asks for the longer labels: a guardrail needs a cost that repeats, and the cost of broad
// queries is measured where it can be read, in cedar_term_bench.py.
const corpusWideTerms = Object.fromEntries(terminologySources.map(acronym => {
  const terms = manifest.terminology.sources[acronym].terms;
  const specific = terms.filter(term => term.label.length >= 12);
  return [acronym, specific.length ? specific : terms];
}));
const yamlTemplateFixture = open('../fixtures/template-minimal.yml');
const churnCollections = {
  template: '/templates',
  element: '/template-elements',
  field: '/template-fields',
  instance: '/template-instances',
};
const churnFixtures = Object.fromEntries(artifactKinds.map(kind => [
  kind, JSON.parse(open(`../fixtures/minimal-${kind}.json`)),
]));

function routeMetricName(operation) {
  return `cedar_route_${operation.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '')}_duration`;
}

const measuredOperations = [
  'artifact GET', 'folder contents', 'search', 'artifact update preflight',
  'conditional artifact update', 'move preflight', 'conditional artifact move',
  'OpenView preflight', 'conditional OpenView toggle',
  'contention preflight', 'contention verification',
  'artifact graph preflight', 'artifact graph move', 'artifact graph OpenView',
  'folder graph preflight', 'folder graph update', 'folder graph move', 'folder graph OpenView',
  'artifact ACL preflight', 'artifact ACL update', 'folder ACL preflight', 'folder ACL update',
  'group record preflight', 'group record PUT', 'group record PATCH',
  'group membership preflight', 'group membership update',
  'category record preflight', 'category record update',
  'category ACL preflight', 'category ACL update',
  'update-delete preflight', 'update-delete update', 'update-delete delete',
  'double-delete preflight', 'double-delete delete',
  'wildcard-delete preflight', 'wildcard delete', 'wildcard recreate',
  'wildcard preflight', 'wildcard update', 'wildcard verification',
  ...artifactKinds.flatMap(kind =>
    [`contention ${kind} GET`, `contention ${kind} PUT`, `contention ${kind} verification`]),
  ...artifactKinds.flatMap(kind =>
    [`soak ${kind} GET`, `soak ${kind} update preflight`, `soak ${kind} conditional PUT`]),
  ...artifactKinds.flatMap(kind => [`hotset ${kind} GET`, `hotset ${kind} PUT`]),
  'hotset folder GET', 'hotset folder PUT', 'hotset group GET', 'hotset group PATCH',
  'hotset category GET', 'hotset category PUT',
  'resilience artifact GET', 'resilience update preflight', 'resilience conditional PUT',
  ...artifactKinds.flatMap(kind => [
    `churn ${kind} POST`, `churn ${kind} GET`, `churn ${kind} PUT`,
    `churn ${kind} DELETE`, `churn ${kind} verification`,
  ]),
  ...['baseline', 'peak', 'recovery'].flatMap(phase => artifactKinds.flatMap(kind => [
    `burst ${phase} ${kind} GET`, `burst ${phase} ${kind} PUT`,
  ])),
  'permission report', 'permission denied content update', 'permission Editor content update',
  'permission denied ACL update', 'permission Manager ACL update',
  'permission transition ACL update', 'permission concurrent content update',
  'permission denied move', 'permission allowed move', 'permission return move',
  'permission OpenView preflight', 'permission OpenView enable', 'permission OpenView disable',
  'permission category report', 'permission category denied attach',
  'permission category Classifier attach', 'permission category Classifier detach',
  'permission category denied record update', 'permission category Editor record update',
  'permission category denied ACL update', 'permission category Manager ACL update',
  'permission category transition ACL update',
  'permission category ownership preflight', 'permission category transfer',
  'permission category transfer return',
  'soak artifact ACL preflight', 'soak artifact ACL update',
  'soak artifact ACL verification', 'soak artifact ACL access verification',
  'soak folder ACL preflight', 'soak folder ACL update',
  'soak folder ACL verification', 'soak folder ACL access verification',
  'soak group record preflight', 'soak group record PATCH',
  'soak group membership preflight', 'soak group membership update',
  'soak group membership verification', 'soak group membership access verification',
  'soak category record preflight', 'soak category record update',
  'soak category ACL preflight', 'soak category ACL update',
  'soak category ACL verification', 'soak category ACL authority update',
  ...destructiveKinds.flatMap(kind => [
    `update-delete ${kind} GET`, `update-delete ${kind} PUT`, `update-delete ${kind} DELETE`,
    `update-delete ${kind} verification`, `double-delete ${kind} GET`, `double-delete ${kind} DELETE`,
    `double-delete ${kind} verification`,
    `wildcard-delete ${kind} GET`, `wildcard-delete ${kind} DELETE`, `wildcard-delete ${kind} PUT`,
  ]),
  ...wildcardTypes.flatMap(type => [`${type} GET`, `${type} mutation`, `${type} verification`]),
  ...yamlKinds.flatMap(kind => [
    `formats ${kind} YAML GET`, `formats ${kind} compact YAML GET`, `formats ${kind} download GET`,
    `formats ${kind} YAML update preflight`, `formats ${kind} YAML source GET`, `formats ${kind} YAML PUT`,
    `formats ${kind} JSON source GET`, `formats ${kind} JSON validation`, `formats ${kind} YAML validation`,
  ]),
  'formats instance n-quads GET', 'formats instance JSON-LD GET',
  'formats template YAML POST', 'formats template YAML DELETE',
  'authoring instance GET', 'authoring instance update preflight', 'authoring instance PUT',
  'authoring instance POST', 'authoring instance created GET', 'authoring instance DELETE',
  'authoring instance deletion verification', 'authoring instance validation',
  'authoring template update preflight', 'authoring template PUT',
  ...terminologySources.flatMap(acronym => [
    `terminology integrated exact ${acronym}`, `terminology integrated prefix ${acronym}`,
  ]),
  'terminology search scoped', 'terminology search corpus-wide', 'terminology hierarchy GET',
  'terminology term check', 'terminology branch check',
  'terminology class GET', 'terminology children GET',
  'finding search of 10', 'finding search of 50', 'finding sorted search', 'finding search in a time window',
  'finding search by name and description', 'finding version-ranged search', 'finding folders-first sorted search',
  'finding owned-by-me filtered search', 'finding shared-with-me search', 'finding shared-with-me descendant search',
  'finding open-in-folder search', 'finding datatype filtered search', 'finding search by template',
  'finding deep search', 'finding deep search past end', 'finding term-sources GET',
  'finding sorted contents', 'finding contents extract', 'finding details GET', 'finding report GET',
  'finding versions GET', 'finding category tree GET', 'finding open artifact GET',
  'finding OpenView artifact GET', 'finding OpenView folder contents', 'finding group membership GET',
  'lifecycle folder POST', 'lifecycle template POST', 'lifecycle instance POST',
  'lifecycle first publish', 'lifecycle first draft', 'lifecycle first draft preflight',
  'lifecycle first draft PUT', 'lifecycle second publish', 'lifecycle second draft',
  'lifecycle second draft preflight', 'lifecycle second draft PUT', 'lifecycle versions GET',
  'lifecycle copy', 'lifecycle deletion inventory GET', 'lifecycle recursive deletion',
  'lifecycle deletion verification',
  'boolean field POST', 'boolean field DELETE', 'boolean instance GET', 'boolean instance PUT',
  'boolean readback GET', 'boolean search No GET',
  'value-constraints definition GET', 'value-constraints definition YAML GET',
  'value-constraints field GET', 'value-constraints references GET',
  'value-constraints denied definition GET', 'value-constraints denied field GET',
  'value-constraints denied references GET',
  'value-constraints-contention draft GET', 'value-constraints-contention draft PUT',
  'value-constraints-contention readback GET', 'value-constraints-contention denied GET',
  'value-constraints-contention denied PUT',
];
const routeMetrics = Object.fromEntries(
    measuredOperations.map(operation => [operation, new Trend(routeMetricName(operation), true)]));

const quickRouteOperations = [
  'artifact GET', 'folder contents', 'search', 'artifact update preflight',
  'conditional artifact update', 'move preflight', 'conditional artifact move',
  'OpenView preflight', 'conditional OpenView toggle',
];
const contentionRouteOperations = measuredOperations.filter(operation =>
  /^(contention |artifact graph |folder graph |artifact ACL |folder ACL |group record |group membership |category record |category ACL |update-delete |double-delete |wildcard)/.test(operation));
const soakRouteOperations = measuredOperations.filter(operation => operation.startsWith('soak '))
    .concat(['folder contents', 'search', 'move preflight', 'conditional artifact move',
      'OpenView preflight', 'conditional OpenView toggle']);

function routeThresholds(operations, readLimit, mutationLimit) {
  return Object.fromEntries([...new Set(operations)].map(operation => {
    const readLike = /GET|preflight|verification|contents|search/i.test(operation);
    return [routeMetricName(operation), [`p(95)<${readLike ? readLimit : mutationLimit}`]];
  }));
}

const profileRouteThresholds = {
  quick: routeThresholds(quickRouteOperations, 750, 2000),
  contention: routeThresholds(contentionRouteOperations, 2500, 5000),
  hotset: routeThresholds(measuredOperations.filter(operation => operation.startsWith('hotset ')), 750, 2500),
  resilience: routeThresholds(
      measuredOperations.filter(operation => operation.startsWith('resilience ')), 750, 1500),
  churn: routeThresholds(measuredOperations.filter(operation => operation.startsWith('churn ')), 750, 1500),
  burst: routeThresholds(measuredOperations.filter(operation => operation.startsWith('burst ')), 750, 1500),
  soak: routeThresholds(soakRouteOperations, 750, 1500),
  permissions: routeThresholds(
      measuredOperations.filter(operation => operation.startsWith('permission ')), 750, 2000),
  formats: routeThresholds(measuredOperations.filter(operation => operation.startsWith('formats ')), 750, 1500),
  authoring: routeThresholds(
      measuredOperations.filter(operation => operation.startsWith('authoring ')), 750, 1500),
  // A lookup is a read whatever its HTTP method, so every terminology route takes one limit. The
  // two POST /search routes rank every matching name before they page, which costs a scoped query
  // hundreds of milliseconds and a corpus-wide one more than a second at sixteen users.
  terminology: {
    ...routeThresholds(measuredOperations.filter(operation => operation.startsWith('terminology ')), 1500, 1500),
    [routeMetricName('terminology search scoped')]: ['p(95)<2500'],
    [routeMetricName('terminology search corpus-wide')]: ['p(95)<5000'],
  },
  // Every finding route is a read, including the ones whose names say what they search for.
  // Enforce both p(95) and p(99) tail budgets on finding routes, with tighter gates on fast paths
  // (past-the-end deep exit, term-sources aggregation, shared-with-me, and foldersFirst).
  finding: {
    ...Object.fromEntries(measuredOperations.filter(operation => operation.startsWith('finding '))
        .map(operation => [routeMetricName(operation), ['p(95)<750', 'p(99)<1500']])),
    [routeMetricName('finding deep search past end')]: ['p(95)<250', 'p(99)<500'],
    [routeMetricName('finding term-sources GET')]: ['p(95)<250', 'p(99)<500'],
    [routeMetricName('finding shared-with-me search')]: ['p(95)<500', 'p(99)<1000'],
    [routeMetricName('finding shared-with-me descendant search')]: ['p(95)<500', 'p(99)<1000'],
    [routeMetricName('finding folders-first sorted search')]: ['p(95)<500', 'p(99)<1000'],
  },
  // A publication, a draft and a recursive deletion each touch several artifacts and both stores.
  lifecycle: routeThresholds(
      measuredOperations.filter(operation => operation.startsWith('lifecycle ')), 750, 3000),
  boolean: routeThresholds(measuredOperations.filter(operation => operation.startsWith('boolean ')), 750, 2000),
  // Every value-constraints route is a read.
  'value-constraints': routeThresholds(
      measuredOperations.filter(operation => operation.startsWith('value-constraints ')), 750, 750),
  'value-constraints-contention': routeThresholds(
      measuredOperations.filter(operation => operation.startsWith('value-constraints-contention ')), 750, 2000),
};

function recordDuration(operation, response) {
  operationDuration.add(response.timings.duration, { operation });
  operationWaiting.add(response.timings.waiting, { operation });
  operationBlocked.add(response.timings.blocked, { operation });
  routeMetrics[operation]?.add(response.timings.duration);
  if (response.timings.duration >= slowRequestMs && slowRequestLogs < slowRequestLogLimit) {
    slowRequestLogs += 1;
    console.warn([
      'CEDAR slow request', new Date().toISOString(), `operation="${operation}"`,
      `status=${response.status}`, `total=${response.timings.duration.toFixed(1)}ms`,
      `waiting=${response.timings.waiting.toFixed(1)}ms`,
      `blocked=${response.timings.blocked.toFixed(1)}ms`,
      `connecting=${response.timings.connecting.toFixed(1)}ms`,
      `tls=${response.timings.tls_handshaking.toFixed(1)}ms`,
      `receiving=${response.timings.receiving.toFixed(1)}ms`, `vu=${__VU}`, `iter=${__ITER}`,
    ].join(' '));
  }
}

const matrixCases = [
  ...['template', 'element', 'field', 'instance'].map(kind => ({ type: 'content', kind })),
  { type: 'artifact-graph' }, { type: 'folder-graph' },
  { type: 'artifact-acl' }, { type: 'folder-acl' },
  { type: 'group-record' }, { type: 'group-membership' },
  { type: 'category-record' }, { type: 'category-acl' },
  ...destructiveKinds.map(kind => ({ type: 'update-delete', kind })),
  ...destructiveKinds.map(kind => ({ type: 'double-delete', kind })),
  ...destructiveKinds.map(kind => ({ type: 'wildcard-delete', kind })),
  ...wildcardTypes.map(type => ({ type })),
];

// A stale response is expected only by the contention and hot-set workloads. All successful statuses remain
// expected; authentication/authorization errors and server errors contribute to http_req_failed.
http.setResponseCallback(http.expectedStatuses({ min: 200, max: 399 }, 412));

const profiles = {
  permissions: {
    scenarios: {
      permissions: {
        executor: 'per-vu-iterations',
        exec: 'permissions',
        vus: 1,
        iterations: matrixRounds,
        maxDuration: configuredDuration || '10m',
      },
    },
  },
  quick: {
    scenarios: {
      mixed: {
        executor: 'ramping-vus',
        exec: 'mixed',
        startVUs: 1,
        stages: configuredDuration
          ? [{ duration: configuredDuration, target: configuredVus }]
          : [
              { duration: '30s', target: 1 },
              { duration: '1m', target: Math.min(5, configuredVus) },
              { duration: '2m', target: configuredVus },
              { duration: '1m', target: 0 },
            ],
        gracefulRampDown: '15s',
      },
    },
  },
  contention: {
    scenarios: {
      contention: {
        executor: 'per-vu-iterations',
        exec: 'contention',
        vus: 1,
        iterations: matrixCases.length * matrixRounds,
        maxDuration: configuredDuration || '20m',
      },
    },
  },
  soak: {
    scenarios: {
      soak: {
        executor: 'constant-vus',
        exec: 'soak',
        vus: configuredVus,
        duration: configuredDuration || '30m',
      },
    },
  },
  hotset: {
    scenarios: {
      hotset: {
        executor: 'constant-vus',
        exec: 'hotset',
        vus: configuredVus,
        duration: configuredDuration || '10m',
      },
    },
  },
  resilience: {
    scenarios: {
      resilience: {
        executor: 'constant-vus',
        exec: 'resilience',
        vus: configuredVus,
        duration: configuredDuration || '90s',
      },
    },
  },
  churn: {
    scenarios: {
      churn: {
        executor: 'constant-arrival-rate',
        exec: 'churn',
        rate: churnRate,
        timeUnit: '1s',
        duration: configuredDuration || '5m',
        preAllocatedVUs: configuredVus,
        maxVUs: configuredVus,
      },
    },
  },
  burst: {
    scenarios: {
      burst_baseline: {
        executor: 'constant-arrival-rate',
        exec: 'burstBaseline',
        rate: burstBaselineRate,
        timeUnit: '1s',
        duration: burstPhaseDuration,
        preAllocatedVUs: configuredVus,
        maxVUs: configuredVus,
        gracefulStop: '5s',
      },
      burst_peak: {
        executor: 'constant-arrival-rate',
        exec: 'burstPeak',
        startTime: `${burstPhaseSeconds + 5}s`,
        rate: burstPeakRate,
        timeUnit: '1s',
        duration: burstPhaseDuration,
        preAllocatedVUs: configuredVus,
        maxVUs: configuredVus,
        gracefulStop: '5s',
      },
      burst_recovery: {
        executor: 'constant-arrival-rate',
        exec: 'burstRecovery',
        startTime: `${2 * (burstPhaseSeconds + 5)}s`,
        rate: burstBaselineRate,
        timeUnit: '1s',
        duration: burstPhaseDuration,
        preAllocatedVUs: configuredVus,
        maxVUs: configuredVus,
        gracefulStop: '5s',
      },
    },
  },
  formats: {
    scenarios: {
      formats: {
        executor: 'constant-vus',
        exec: 'formats',
        vus: configuredVus,
        duration: configuredDuration || '3m',
      },
    },
  },
  authoring: {
    scenarios: {
      authoring: {
        executor: 'constant-vus',
        exec: 'authoring',
        vus: configuredVus,
        duration: configuredDuration || '5m',
      },
    },
  },
  terminology: {
    scenarios: {
      terminology: {
        executor: 'constant-vus',
        exec: 'terminology',
        vus: configuredVus,
        duration: configuredDuration || '3m',
      },
    },
  },
  finding: {
    scenarios: {
      finding: {
        executor: 'constant-vus',
        exec: 'finding',
        vus: configuredVus,
        duration: configuredDuration || '3m',
      },
    },
  },
  lifecycle: {
    scenarios: {
      lifecycle: {
        executor: 'constant-arrival-rate',
        exec: 'lifecycle',
        rate: lifecycleRate,
        timeUnit: '1s',
        duration: configuredDuration || '3m',
        preAllocatedVUs: configuredVus,
        maxVUs: configuredVus,
      },
    },
  },
  boolean: {
    scenarios: {
      boolean_cycle: { executor: 'constant-vus', exec: 'booleanCycle', vus: configuredVus,
        duration: configuredDuration || '1m' },
    },
  },
  // Opt-in and short: a few VUs for one minute, each pausing between reads.
  'value-constraints': {
    scenarios: {
      value_constraints: {
        executor: 'constant-vus',
        exec: 'valueConstraints',
        vus: configuredVus,
        duration: configuredDuration || '1m',
      },
    },
  },
  // Separately opt-in, finite and deterministic: one VU drives bounded concurrent conditional
  // write batches against synthetic disposable drafts prepared for this run.
  'value-constraints-contention': {
    scenarios: {
      value_constraints_contention: {
        executor: 'per-vu-iterations',
        exec: 'valueConstraintsContention',
        vus: 1,
        iterations: matrixRounds,
        maxDuration: configuredDuration || '5m',
      },
    },
  },
};

if (!profiles[profile]) throw new Error(`unknown CEDAR_PERF_PROFILE ${profile}`);
if (profile === 'value-constraints-contention') {
  if (!Number.isInteger(valueConstraintWriters) || valueConstraintWriters < 2 || valueConstraintWriters > 16) {
    throw new Error(`CEDAR_PERF_VALUE_CONSTRAINT_WRITERS must be an integer from 2 to 16; got ${valueConstraintWriters}`);
  }
  if (!Number.isInteger(matrixRounds) || matrixRounds < 1 || matrixRounds > 20) {
    throw new Error(`CEDAR_PERF_ROUNDS must be an integer from 1 to 20; got ${matrixRounds}`);
  }
}
if (profile === 'resilience' && (!Number.isFinite(faultStartEpochMs) || faultStartEpochMs <= 0
    || !Number.isFinite(recoveryBudgetMs) || recoveryBudgetMs <= 0)) {
  throw new Error('resilience requires fault start and recovery budget timing from run-rest.mjs');
}

export const options = {
  ...profiles[profile],
  insecureSkipTLSVerify: true,
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  batch: Math.max(20, contentionWidth),
  batchPerHost: Math.max(20, contentionWidth),
  discardResponseBodies: false,
  thresholds: {
    checks: ['rate>0.99'],
    cedar_unexpected_responses: ['rate<0.01'],
    cedar_invariant_failures: ['rate==0'],
    // Initial guardrail only. Establish operation-specific baselines before tightening latency gates.
    cedar_operation_duration: ['p(95)<3000'],
    http_req_failed: ['rate<0.01'],
    ...profileRouteThresholds[profile],
    ...(profile === 'hotset' ? {
      cedar_hotset_conflict_rate: ['rate>0.01', 'rate<0.95'],
    } : {}),
    ...(profile === 'resilience' ? {
      cedar_resilience_unexpected: ['rate==0'],
      cedar_resilience_outage_responses: ['count>0'],
      cedar_resilience_recovered_responses: ['count>20'],
    } : {}),
    ...(profile === 'churn' ? {
      cedar_churn_completed: ['count>10'],
      dropped_iterations: ['count==0'],
    } : {}),
    ...(profile === 'burst' ? {
      cedar_burst_baseline_completed: ['count>10'],
      cedar_burst_peak_completed: ['count>10'],
      cedar_burst_recovery_completed: ['count>10'],
      dropped_iterations: ['count==0'],
    } : {}),
    ...(profile === 'permissions' ? {
      cedar_permission_matrix_completed: [`count==${matrixRounds}`],
    } : {}),
    ...(profile === 'lifecycle' ? {
      cedar_lifecycle_completed: ['count>10'],
      dropped_iterations: ['count==0'],
    } : {}),
    ...(profile === 'boolean' ? {
      checks: ['rate==1'], cedar_unexpected_responses: ['rate==0'], http_req_failed: ['rate==0'],
      cedar_boolean_cycles: ['count>0'],
    } : {}),
    ...(profile === 'value-constraints' ? {
      cedar_value_constraint_reads_completed: ['count>10'],
      cedar_value_constraint_refusals_completed: ['count>0'],
    } : {}),
    ...(profile === 'value-constraints-contention' ? {
      checks: ['rate==1'],
      cedar_unexpected_responses: ['rate==0'],
      cedar_invariant_failures: ['rate==0'],
      http_req_failed: ['rate==0'],
      cedar_value_constraint_contention_rounds_completed: [`count==${matrixRounds}`],
      cedar_value_constraint_contention_winners: [`count==${matrixRounds}`],
      cedar_value_constraint_contention_stale_refusals: [`count==${matrixRounds * (valueConstraintWriters - 1)}`],
      cedar_value_constraint_contention_denied_reads: [`count==${matrixRounds}`],
      cedar_value_constraint_contention_denied_writes: [`count==${matrixRounds}`],
    } : {}),
  },
};

function form(value) {
  return encodeURIComponent(value);
}

function authorization(credential) {
  return credential && credential.split('.').length === 3 ? `Bearer ${credential}` : `apiKey ${credential}`;
}

function login(username) {
  const response = http.post(`${keycloak}/realms/${realm}/protocol/openid-connect/token`,
      `grant_type=password&client_id=${form(client)}&username=${form(username)}&password=${form(password)}`, {
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        tags: { operation: 'authentication', name: 'Keycloak token' },
        responseCallback: http.expectedStatuses(200),
      });
  if (response.status !== 200) return null;
  return response.json('access_token');
}

export function setup() {
  if (!manifest.setupComplete) fail(`fixture setup did not complete: ${manifestPath}`);
  const tokens = [];
  for (const actor of manifest.actors) {
    const token = login(actor.username);
    if (!token) fail(`could not authenticate ${actor.username}`);
    tokens.push(token);
  }
  warmBurstFixtures(tokens);
  return { tokens };
}

/**
 * Read every burst fixture once before the first measured phase.
 *
 * The burst baseline runs 30 seconds at a low arrival rate, so its route trends hold only a few
 * hundred iterations, of which one per participant is that artifact's first read of the run. A cold
 * read costs whole seconds against a warm read's tens of milliseconds, which is enough to carry the
 * baseline p95 past a route threshold and report warm-up as degradation - the recovery phase then
 * measures faster than the baseline it is compared against, which is the giveaway. Warming here
 * keeps that cost out of the measurement: setup runs before any scenario starts, and these requests
 * feed no cedar_route_* trend.
 */
function warmBurstFixtures(tokens) {
  if (profile !== 'burst') return;
  for (let index = 0; index < manifest.actors.length; index++) {
    const artifacts = manifest.actors[index].burst?.artifacts;
    if (!artifacts) continue;
    for (const kind of artifactKinds) {
      const fixture = artifacts[kind];
      if (!fixture?.path) continue;
      const response = http.get(`${resource}${fixture.path}`, {
        headers: { Authorization: authorization(tokens[index]) },
        tags: { operation: 'burst warm-up', name: 'burst warm-up' },
      });
      if (response.status !== 200) {
        fail(`burst warm-up could not read ${kind} for ${manifest.actors[index].username}: ${response.status}`);
      }
    }
  }
}

const localTokens = {};
const actorState = {};

function tokenFor(data, index) {
  return localTokens[index] || data.tokens[index];
}

function refresh(index) {
  const token = login(manifest.actors[index].username);
  if (token) localTokens[index] = token;
  return token;
}

function etag(response) {
  for (const [name, value] of Object.entries(response.headers || {})) {
    if (name.toLowerCase() === 'etag') return value;
  }
  return null;
}

function revisionNumber(value) {
  const match = value?.match(/^(?:W\/)?"(\d+)/);
  return match ? Number(match[1]) : null;
}

function cedar(data, actorIndex, method, path, body, operation, extraHeaders = {}, base = resource,
    expectedStatuses) {
  const perform = token => http.request(method, `${base}${path}`,
      body === undefined ? null : JSON.stringify(body), {
        headers: {
          Authorization: authorization(token),
          ...(body === undefined ? {} : { 'Content-Type': jsonContentType(method, path) }),
          ...extraHeaders,
        },
        tags: { operation, name: operation },
        ...(expectedStatuses ? { responseCallback: http.expectedStatuses(...expectedStatuses) } : {}),
      });
  let response = perform(actorIndex === 'admin' ? adminCredential() : tokenFor(data, actorIndex));
  if (response.status === 401 && typeof actorIndex === 'number') {
    const renewed = refresh(actorIndex);
    if (renewed) response = perform(renewed);
  }
  recordDuration(operation, response);
  return response;
}

function adminCredential() {
  const credential = __ENV.CEDAR_ADMIN_USER_API_KEY;
  if (!credential) fail('CEDAR_ADMIN_USER_API_KEY is required for category performance cases');
  return credential;
}

function accepted(response, statuses, label) {
  const ok = check(response, { [label]: result => statuses.includes(result.status) });
  if (!ok) {
    console.error(`${label}: expected ${statuses.join('/')} but received ${response.status}`
      + ` (seed=${scheduleSeed} VU=${__VU} iteration=${__ITER})`);
  }
  unexpectedResponses.add(!ok, { operation: label });
  return ok;
}

// A security refusal is a semantic invariant, not a response the error budget may absorb: one revoked
// read in two hundred would pass checks: rate>0.99 and cedar_unexpected_responses: rate<0.01.
function refused(response, label) {
  return invariant(response, label, result => result.status === 403);
}

function invariant(target, label, predicate) {
  const ok = check(target, { [label]: predicate });
  invariantFailures.add(!ok, { operation: label });
  if (!ok) {
    console.error(`${label}: semantic state did not match the completed mutation`
      + ` (seed=${scheduleSeed} VU=${__VU} iteration=${__ITER})`);
  }
  return ok;
}

function entriesFor(body, key) {
  return Array.isArray(body?.[key]) ? body[key] : [];
}

function hasUserEntry(body, key, userId) {
  return entriesFor(body, key).some(entry => entry?.user?.['@id'] === userId);
}

function userEntryRole(body, userId) {
  return entriesFor(body, 'userPermissions')
      .find(entry => entry?.user?.['@id'] === userId)?.role;
}

// k6 caches Response.json() values and does not promise that callers can mutate that cached object.
// Parse the wire body again whenever it is going to become a mutation request. Without this copy,
// assignments can leave the outgoing representation unchanged while the server still advances its
// revision for an otherwise valid replacement PUT.
function mutableResponseBody(response) {
  return JSON.parse(response.body);
}

// A permissions document comes back wider than the one a PUT accepts. A grant carries the grantee's
// name and email in the response and an identifier alone in the request, and these endpoints refuse
// an unrecognized property rather than ignoring it. A body copied from a response is therefore
// reduced to the request before it is sent. The owner is left out on purpose: it is optional, an
// omitted owner leaves ownership unchanged, and this harness transfers ownership through
// PATCH /categories/{id}/permissions rather than through an ACL write.
function permissionGrants(body, key, principal) {
  return entriesFor(body, key)
      .filter(entry => entry?.[principal]?.['@id'] && entry.role)
      .map(entry => ({ [principal]: { '@id': entry[principal]['@id'] }, role: entry.role }));
}

function permissionsRequestFrom(body) {
  return {
    userPermissions: permissionGrants(body, 'userPermissions', 'user'),
    groupPermissions: permissionGrants(body, 'groupPermissions', 'group'),
  };
}

// A membership roster narrows the same way: the response describes each member, the request carries
// the identifier and the two flags.
function membershipRequestFrom(body) {
  return {
    users: entriesFor(body, 'users')
        .filter(entry => entry?.user?.['@id'])
        .map(entry => ({
          user: { '@id': entry.user['@id'] },
          administrator: entry.administrator === true,
          member: entry.member === true,
        })),
  };
}

function categoryAclBody(response) {
  return permissionsRequestFrom(mutableResponseBody(response));
}

function toggledUserRoleBody(currentBody, userId, role) {
  const granting = !hasUserEntry(currentBody, 'userPermissions', userId);
  const body = permissionsRequestFrom(currentBody);
  body.userPermissions = body.userPermissions.filter(entry => entry?.user?.['@id'] !== userId);
  if (granting) {
    body.userPermissions.push({ user: { '@id': userId }, role });
  }
  return { body, granting };
}

function toggledMembershipBody(currentBody, userId) {
  const joining = !hasUserEntry(currentBody, 'users', userId);
  const body = membershipRequestFrom(currentBody);
  body.users = body.users.filter(entry => entry?.user?.['@id'] !== userId);
  if (joining) {
    body.users.push({ user: { '@id': userId }, administrator: false, member: true });
  }
  return { body, joining };
}

function readArtifact(data, index, actor) {
  const response = cedar(data, index, 'GET', `/templates/${encodeURIComponent(actor.readTemplate.id)}`,
      undefined, 'artifact GET');
  accepted(response, [200], 'artifact GET succeeds');
}

function listFolder(data, index, actor) {
  const response = cedar(data, index, 'GET',
      `/folders/${encodeURIComponent(actor.rootFolderId)}/contents?limit=50`, undefined, 'folder contents');
  accepted(response, [200], 'folder contents succeeds');
}

function search(data, index) {
  const response = cedar(data, index, 'GET',
      `/search?q=${encodeURIComponent(manifest.runId)}&limit=20`, undefined, 'search');
  accepted(response, [200], 'search succeeds');
}

function updateArtifact(data, index, actor) {
  const path = `/templates/${encodeURIComponent(actor.mutableTemplate.id)}`;
  const current = cedar(data, index, 'GET', path, undefined, 'artifact update preflight');
  const revision = etag(current);
  if (!accepted(current, [200], 'artifact update preflight succeeds') || !revision) {
    unexpectedResponses.add(true, { operation: 'artifact update missing ETag' });
    return;
  }
  const body = mutableResponseBody(current);
  body['schema:description'] = `${manifest.prefix} update ${__VU}-${__ITER}`;
  const updated = cedar(data, index, 'PUT', path, body, 'conditional artifact update', { 'If-Match': revision });
  accepted(updated, [200], 'conditional artifact update succeeds');
  check(updated, { 'artifact update returns a fresh ETag': result => etag(result) && etag(result) !== revision });
}

function moveArtifact(data, index, actor) {
  const state = actorState[index] || (actorState[index] = { inSource: true, open: false });
  const id = actor.movableTemplate.id;
  const details = cedar(data, index, 'GET', `/templates/${encodeURIComponent(id)}/details`,
      undefined, 'move preflight');
  const revision = etag(details);
  if (!accepted(details, [200], 'move preflight succeeds') || !revision) {
    unexpectedResponses.add(true, { operation: 'move missing ETag' });
    return;
  }
  const targetFolderId = state.inSource ? actor.destinationFolderId : actor.sourceFolderId;
  const moved = cedar(data, index, 'POST', '/command/move-resource-to-folder',
      { '@id': id, targetFolderId }, 'conditional artifact move', { 'If-Match': revision });
  if (accepted(moved, [200, 201, 204], 'conditional artifact move succeeds')) state.inSource = !state.inSource;
  check(moved, { 'artifact move returns a fresh ETag': result => etag(result) && etag(result) !== revision });
}

function toggleOpenView(data, index, actor) {
  const state = actorState[index] || (actorState[index] = { inSource: true, open: false });
  const at = `/templates/${encodeURIComponent(actor.openViewTemplate.id)}`;
  const details = cedar(data, index, 'GET', `${at}/details`, undefined, 'OpenView preflight');
  const revision = etag(details);
  if (!accepted(details, [200], 'OpenView preflight succeeds') || !revision) {
    unexpectedResponses.add(true, { operation: 'OpenView missing ETag' });
    return;
  }
  const changed = cedar(data, index, 'PATCH', at, { isOpen: !state.open },
      'conditional OpenView toggle', { 'If-Match': revision });
  if (accepted(changed, [200], 'conditional OpenView toggle succeeds')) state.open = !state.open;
  check(changed, { 'OpenView toggle returns a fresh ETag': result => etag(result) && etag(result) !== revision });
}

export function mixed(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  switch (__ITER % 10) {
    case 0:
    case 1:
    case 2:
    case 3:
      readArtifact(data, index, actor);
      break;
    case 4:
    case 5:
      listFolder(data, index, actor);
      break;
    case 6:
      search(data, index);
      break;
    case 7:
      updateArtifact(data, index, actor);
      break;
    case 8:
      moveArtifact(data, index, actor);
      break;
    case 9:
      toggleOpenView(data, index, actor);
      break;
  }
}

function permissionFixture() {
  if (!manifest.permissions) fail('permissions fixture is missing from the manifest');
  return manifest.permissions;
}

function verifyPermissionReport(data, actorIndex, fixture, kind, authority, operation = 'permission report') {
  const response = cedar(data, actorIndex, 'GET', `${fixture.path}/details`, undefined, operation);
  if (!accepted(response, [200], `${kind} ${authority} permission report succeeds`)) return false;
  const report = response.json()?.currentUserPermissions;
  const owner = authority === 'owner';
  const expectedCapabilities = kind === 'folder'
    ? folderCapabilities[authority] : artifactCapabilities[authority];
  const expectedActions = kind === 'folder' ? folderActions[authority] : fieldActions[authority];
  let valid = true;
  valid = invariant(report, `${kind} ${authority} reports ownership separately`, value =>
    value?.owner === owner && (owner ? value?.role == null : value?.role === authority)) && valid;
  valid = invariant(report, `${kind} ${authority} reports the exact capability set`, value =>
    sameMembers(value?.capabilities, expectedCapabilities)) && valid;
  valid = invariant(report, `${kind} ${authority} reports the exact permission action set`, value =>
    samePermissionActions(value?.availableActions, expectedActions)) && valid;
  return valid;
}

function aclWithUserRole(current, userId, role) {
  const body = permissionsRequestFrom(mutableResponseBody(current));
  body.userPermissions = body.userPermissions.filter(entry => entry?.user?.['@id'] !== userId);
  if (role) body.userPermissions.push({ user: { '@id': userId }, role });
  return body;
}

function setPermissionRole(data, fixture, role, operation = 'permission transition ACL update') {
  const current = cedar(data, fixture.ownerIndex, 'GET', `${fixture.transitionField.path}/permissions`,
      undefined, operation);
  const revision = requireEtag(current, `${operation} preflight`);
  if (!revision) return false;
  const body = aclWithUserRole(current, manifest.actors[fixture.viewerIndex].cedarUserId, role);
  const updated = cedar(data, fixture.ownerIndex, 'PUT', `${fixture.transitionField.path}/permissions`,
      body, operation, { 'If-Match': revision });
  return accepted(updated, [200], `${operation} sets ${role || 'no role'}`);
}

function updateFieldAs(data, actorIndex, field, operation, expectedStatus) {
  const current = cedar(data, actorIndex, 'GET', field.path, undefined, 'permission report');
  if (!accepted(current, [200], `${operation} preflight succeeds`)) return false;
  const revision = etag(current);
  if (!revision) return invariant(current, `${operation} preflight returns an ETag`, () => false);
  const body = mutableResponseBody(current);
  body['schema:description'] = `${manifest.prefix} ${operation} ${__ITER}`;
  const updated = cedar(data, actorIndex, 'PUT', field.path, body, operation,
      { 'If-Match': revision }, resource, [expectedStatus]);
  return accepted(updated, [expectedStatus], `${operation} returns ${expectedStatus}`);
}

function exerciseStaticPermissionMatrix(data, fixture) {
  for (const [authority, actorIndex] of [
    ['owner', fixture.ownerIndex],
    ['viewer', fixture.viewerIndex],
    ['editor', fixture.editorIndex],
    ['manager', fixture.managerIndex],
  ]) {
    verifyPermissionReport(data, actorIndex, fixture.directField, 'field', authority);
    verifyPermissionReport(data, actorIndex, fixture.directFolder, 'folder', authority);
  }
  // The direct Viewer grant on this field cannot lower the Editor role inherited from its folder.
  verifyPermissionReport(data, fixture.editorIndex, fixture.inheritedField, 'field', 'editor');
  // This Viewer role comes solely from membership in the group holding the grant.
  verifyPermissionReport(data, fixture.viewerIndex, fixture.groupField, 'field', 'viewer');
}

function exerciseRoleTransitions(data, fixture) {
  const viewerId = manifest.actors[fixture.viewerIndex].cedarUserId;
  if (!setPermissionRole(data, fixture, 'viewer')) return;
  verifyPermissionReport(data, fixture.viewerIndex, fixture.transitionField, 'field', 'viewer');
  updateFieldAs(data, fixture.viewerIndex, fixture.transitionField,
      'permission denied content update', 403);

  if (!setPermissionRole(data, fixture, 'editor')) return;
  verifyPermissionReport(data, fixture.viewerIndex, fixture.transitionField, 'field', 'editor');
  updateFieldAs(data, fixture.viewerIndex, fixture.transitionField,
      'permission Editor content update', 200);
  const editorAcl = cedar(data, fixture.viewerIndex, 'GET', `${fixture.transitionField.path}/permissions`,
      undefined, 'permission report');
  const editorRevision = requireEtag(editorAcl, 'permission Editor ACL preflight');
  if (editorRevision) {
    const denied = cedar(data, fixture.viewerIndex, 'PUT', `${fixture.transitionField.path}/permissions`,
        permissionsRequestFrom(mutableResponseBody(editorAcl)), 'permission denied ACL update',
        { 'If-Match': editorRevision },
        resource, [403]);
    refused(denied, 'Editor cannot change grants');
  }

  if (!setPermissionRole(data, fixture, 'manager')) return;
  verifyPermissionReport(data, fixture.viewerIndex, fixture.transitionField, 'field', 'manager');
  const managerAcl = cedar(data, fixture.viewerIndex, 'GET', `${fixture.transitionField.path}/permissions`,
      undefined, 'permission report');
  const managerRevision = requireEtag(managerAcl, 'permission Manager ACL preflight');
  if (managerRevision) {
    const updated = cedar(data, fixture.viewerIndex, 'PUT', `${fixture.transitionField.path}/permissions`,
        permissionsRequestFrom(mutableResponseBody(managerAcl)), 'permission Manager ACL update',
        { 'If-Match': managerRevision });
    accepted(updated, [200], 'Manager can change grants');
  }

  // Race a Viewer-to-Manager transition against a content update. The update may observe either
  // authority, but after the ACL write completes the reported authority must be Manager.
  if (!setPermissionRole(data, fixture, 'viewer')) return;
  const currentAcl = cedar(data, fixture.ownerIndex, 'GET', `${fixture.transitionField.path}/permissions`,
      undefined, 'permission report');
  const aclRevision = requireEtag(currentAcl, 'permission concurrent ACL preflight');
  const currentField = cedar(data, fixture.viewerIndex, 'GET', fixture.transitionField.path,
      undefined, 'permission report');
  const fieldRevision = requireEtag(currentField, 'permission concurrent content preflight');
  if (aclRevision && fieldRevision) {
    const fieldBody = mutableResponseBody(currentField);
    fieldBody['schema:description'] = `${manifest.prefix} concurrent authority transition ${__ITER}`;
    const operations = ['permission transition ACL update', 'permission concurrent content update'];
    const responses = executeBatch([
      batchRequest(data, fixture.ownerIndex, 'PUT', resource, `${fixture.transitionField.path}/permissions`,
          aclWithUserRole(currentAcl, viewerId, 'manager'), operations[0], aclRevision, { expected: [200] }),
      batchRequest(data, fixture.viewerIndex, 'PUT', resource, fixture.transitionField.path,
          fieldBody, operations[1], fieldRevision, { expected: [200, 403] }),
    ], operations);
    accepted(responses[0], [200], 'concurrent role transition succeeds');
    accepted(responses[1], [200, 403], 'concurrent update observes old or new authority');
    verifyPermissionReport(data, fixture.viewerIndex, fixture.transitionField, 'field', 'manager');
  }

  if (!setPermissionRole(data, fixture, null)) return;
  const revoked = cedar(data, fixture.viewerIndex, 'GET', `${fixture.transitionField.path}/details`,
      undefined, 'permission report', {}, resource, [403]);
  refused(revoked, 'revoked user loses access');
}

function exerciseMoveAuthority(data, fixture) {
  const actor = fixture.managerIndex;
  const move = fixture.move;
  let details = cedar(data, actor, 'GET', `${move.field.path}/details`, undefined, 'permission report');
  let revision = requireEtag(details, 'permission denied move preflight');
  if (!revision) return;
  const denied = cedar(data, actor, 'POST', '/command/move-resource-to-folder', {
    '@id': move.field.id, targetFolderId: move.blocked.id,
  }, 'permission denied move', { 'If-Match': revision }, resource, [403]);
  refused(denied, 'Manager cannot move into a Viewer folder');

  details = cedar(data, actor, 'GET', `${move.field.path}/details`, undefined, 'permission report');
  revision = requireEtag(details, 'permission allowed move preflight');
  if (!revision) return;
  const moved = cedar(data, actor, 'POST', '/command/move-resource-to-folder', {
    '@id': move.field.id, targetFolderId: move.allowed.id,
  }, 'permission allowed move', { 'If-Match': revision }, resource, [200, 201, 204]);
  if (!accepted(moved, [200, 201, 204], 'Manager can move into an Editor folder')) return;

  details = cedar(data, actor, 'GET', `${move.field.path}/details`, undefined, 'permission report');
  revision = requireEtag(details, 'permission return move preflight');
  if (!revision) return;
  const returned = cedar(data, actor, 'POST', '/command/move-resource-to-folder', {
    '@id': move.field.id, targetFolderId: move.source.id,
  }, 'permission return move', { 'If-Match': revision }, resource, [200, 201, 204]);
  accepted(returned, [200, 201, 204], 'Manager can return the resource to an Editor folder');
}

function exerciseOpenViewAuthority(data, fixture) {
  const actor = fixture.managerIndex;
  let details = cedar(data, actor, 'GET', `${fixture.directField.path}/details`,
      undefined, 'permission OpenView preflight');
  let revision = requireEtag(details, 'permission OpenView enable preflight');
  if (!revision) return;
  const enabled = cedar(data, actor, 'PATCH', fixture.directField.path,
      { isOpen: true }, 'permission OpenView enable', { 'If-Match': revision });
  if (!accepted(enabled, [200], 'Manager can enable OpenView')) return;
  details = cedar(data, actor, 'GET', `${fixture.directField.path}/details`,
      undefined, 'permission OpenView preflight');
  revision = requireEtag(details, 'permission OpenView disable preflight');
  invariant(details, 'open resource offers disableOpenView instead of enableOpenView', result =>
    samePermissionActions(result.json()?.currentUserPermissions?.availableActions,
        ['copyFromResource', 'disableOpenView']));
  if (!revision) return;
  const disabled = cedar(data, actor, 'PATCH', fixture.directField.path,
      { isOpen: false }, 'permission OpenView disable', { 'If-Match': revision });
  accepted(disabled, [200], 'Manager can disable OpenView');
}

function verifyCategoryPermissionReport(data, actorIndex, category, authority, expectedRole = authority) {
  const response = cedar(data, actorIndex, 'GET', category.path, undefined,
      'permission category report');
  if (!accepted(response, [200], `category ${authority} permission report succeeds`)) return false;
  const report = response.json()?.currentUserPermissions;
  const owner = authority === 'owner';
  let valid = true;
  valid = invariant(report, `category ${authority} reports ownership separately`, value =>
    value?.owner === owner && value?.role === expectedRole) && valid;
  valid = invariant(report, `category ${authority} reports the exact capability set`, value =>
    sameMembers(value?.capabilities, categoryCapabilities[authority])) && valid;
  return valid;
}

function setCategoryPermissionRole(data, fixture, role) {
  const category = fixture.category.transition;
  const actorId = manifest.actors[fixture.classifierIndex].cedarUserId;
  const path = `${category.path}/permissions`;
  const current = cedar(data, 'admin', 'GET', path, undefined,
      'permission category transition ACL update');
  const revision = requireEtag(current, 'permission category transition ACL preflight');
  if (!revision) return false;
  const updated = cedar(data, 'admin', 'PUT', path,
      aclWithUserRole(current, actorId, role),
      'permission category transition ACL update', { 'If-Match': revision });
  return accepted(updated, [200], `category transition sets ${role || 'no direct role'}`);
}

function updateCategoryAs(data, actorIndex, category, operation, expectedStatus) {
  const current = cedar(data, actorIndex, 'GET', category.path, undefined,
      'permission category report');
  if (!accepted(current, [200], `${operation} preflight succeeds`)) return false;
  const revision = requireEtag(current, `${operation} preflight`);
  if (!revision) return false;
  const currentBody = current.json();
  const body = {
    'schema:name': currentBody['schema:name'],
    'schema:description': `${manifest.prefix} ${operation} ${__ITER}`,
  };
  const updated = cedar(data, actorIndex, 'PUT', category.path, body, operation,
      { 'If-Match': revision }, resource, [expectedStatus]);
  return accepted(updated, [expectedStatus], `${operation} returns ${expectedStatus}`);
}

function changeCategoryAclAs(data, actorIndex, category, operation, expectedStatus) {
  const path = `${category.path}/permissions`;
  const current = cedar(data, actorIndex, 'GET', path, undefined,
      'permission category report');
  if (!accepted(current, [200], `${operation} preflight succeeds`)) return false;
  const revision = requireEtag(current, `${operation} preflight`);
  if (!revision) return false;
  const updated = cedar(data, actorIndex, 'PUT', path, categoryAclBody(current), operation,
      { 'If-Match': revision }, resource, [expectedStatus]);
  return accepted(updated, [expectedStatus], `${operation} returns ${expectedStatus}`);
}

function classifyArtifactAs(data, actorIndex, category, artifact, attach, operation, expectedStatus) {
  const command = attach ? 'attach-categories' : 'detach-categories';
  const body = { artifactId: artifact.id, categoryIds: [category.id] };
  const response = cedar(data, actorIndex, 'POST', `/command/${command}`, body,
      operation, {}, resource, [expectedStatus]);
  return accepted(response, [expectedStatus], `${operation} returns ${expectedStatus}`);
}

function exerciseStaticCategoryPermissionMatrix(data, fixture) {
  const category = fixture.category;
  // The administrator directly owns this category and inherits Manager by owning the root.
  verifyCategoryPermissionReport(data, 'admin', category.direct, 'owner', 'manager');
  for (const [authority, actorIndex] of [
    ['viewer', fixture.viewerIndex],
    ['classifier', fixture.classifierIndex],
    ['editor', fixture.editorIndex],
    ['manager', fixture.managerIndex],
  ]) {
    verifyCategoryPermissionReport(data, actorIndex, category.direct, authority);
  }
  // The direct Viewer grant on the child cannot lower the Editor role inherited from its parent.
  verifyCategoryPermissionReport(data, fixture.editorIndex, category.inherited, 'editor');
  // This Classifier role comes from membership in the group holding the grant.
  verifyCategoryPermissionReport(data, fixture.viewerIndex, category.group, 'classifier');
}

function exerciseCategoryRoleTransitions(data, fixture) {
  const actor = fixture.classifierIndex;
  const category = fixture.category.transition;
  const artifact = fixture.category.transitionArtifact;

  if (!setCategoryPermissionRole(data, fixture, 'viewer')) return;
  verifyCategoryPermissionReport(data, actor, category, 'viewer');
  classifyArtifactAs(data, actor, category, artifact, true,
      'permission category denied attach', 403);
  updateCategoryAs(data, actor, category, 'permission category denied record update', 403);
  changeCategoryAclAs(data, actor, category, 'permission category denied ACL update', 403);

  if (!setCategoryPermissionRole(data, fixture, 'classifier')) return;
  verifyCategoryPermissionReport(data, actor, category, 'classifier');
  if (classifyArtifactAs(data, actor, category, artifact, true,
      'permission category Classifier attach', 200)) {
    classifyArtifactAs(data, actor, category, artifact, false,
        'permission category Classifier detach', 200);
  }
  updateCategoryAs(data, actor, category, 'permission category denied record update', 403);
  changeCategoryAclAs(data, actor, category, 'permission category denied ACL update', 403);

  if (!setCategoryPermissionRole(data, fixture, 'editor')) return;
  verifyCategoryPermissionReport(data, actor, category, 'editor');
  updateCategoryAs(data, actor, category, 'permission category Editor record update', 200);
  changeCategoryAclAs(data, actor, category, 'permission category denied ACL update', 403);

  if (!setCategoryPermissionRole(data, fixture, 'manager')) return;
  verifyCategoryPermissionReport(data, actor, category, 'manager');
  changeCategoryAclAs(data, actor, category, 'permission category Manager ACL update', 200);

  if (!setCategoryPermissionRole(data, fixture, null)) return;
  // Every authenticated user inherits Viewer from the category root.
  verifyCategoryPermissionReport(data, actor, category, 'viewer');
  classifyArtifactAs(data, actor, category, artifact, true,
      'permission category denied attach', 403);
}

function exerciseCategoryOwnershipTransfer(data, fixture) {
  const category = fixture.category.transfer;
  const path = `${category.path}/permissions`;
  const current = cedar(data, 'admin', 'GET', path, undefined,
      'permission category ownership preflight');
  const revision = requireEtag(current, 'permission category ownership preflight');
  if (!revision) return;
  const originalOwnerId = current.json()?.owner?.['@id'];
  if (!originalOwnerId) {
    invariant(current, 'category ownership preflight reports the owner', () => false);
    return;
  }
  const newOwnerId = manifest.actors[fixture.managerIndex].cedarUserId;
  const transferred = cedar(data, 'admin', 'PATCH', `/categories/${encodeURIComponent(category.id)}/permissions`, { newOwnerId,
  }, 'permission category transfer', { 'If-Match': revision });
  if (!accepted(transferred, [200], 'category owner can transfer ownership')) return;
  // The new owner still receives Viewer through Everyone, independently of ownership.
  verifyCategoryPermissionReport(data, fixture.managerIndex, category, 'owner', 'viewer');
  // Owning the root supplies Manager on this descendant, but does not preserve ownership.
  verifyCategoryPermissionReport(data, 'admin', category, 'manager');
  const transferredRevision = requireEtag(transferred, 'permission category transfer return preflight');
  if (!transferredRevision) return;
  const returned = cedar(data, fixture.managerIndex, 'PATCH', `/categories/${encodeURIComponent(category.id)}/permissions`, { newOwnerId: originalOwnerId,
  }, 'permission category transfer return', { 'If-Match': transferredRevision });
  if (accepted(returned, [200], 'new category owner can return ownership')) {
    verifyCategoryPermissionReport(data, 'admin', category, 'owner', 'manager');
  }
}

// This finite profile follows the model in two stages: authority determines capabilities, then
// capabilities and resource state determine the operation that the REST API accepts.
export function permissions(data) {
  const fixture = permissionFixture();
  exerciseStaticPermissionMatrix(data, fixture);
  exerciseRoleTransitions(data, fixture);
  exerciseMoveAuthority(data, fixture);
  exerciseOpenViewAuthority(data, fixture);
  exerciseStaticCategoryPermissionMatrix(data, fixture);
  exerciseCategoryRoleTransitions(data, fixture);
  exerciseCategoryOwnershipTransfer(data, fixture);
  permissionMatrixCompleted.add(1);
}

const resilienceFailureStatuses = [0, 502, 503, 504];

function recordResilienceResponse(response, requestedAt, label) {
  const recoveryDeadline = faultStartEpochMs + recoveryBudgetMs;
  const inFaultBudget = requestedAt >= faultStartEpochMs - 1000 && requestedAt < recoveryDeadline;
  const outageResponse = resilienceFailureStatuses.includes(response.status);
  const expected = response.status === 200 || (inFaultBudget && outageResponse);
  check(response, { [`${label} matches its resilience phase`]: () => expected });
  resilienceUnexpected.add(!expected, { operation: label });
  if (outageResponse) {
    resilienceOutageResponses.add(1, { operation: label });
    // A dead gateway answers much faster than a healthy application. Back off with deterministic
    // per-VU jitter so the fault test does not turn ten disciplined clients into a retry storm.
    sleep(0.2 + ((__VU * 17 + __ITER) % 100) / 1000);
  }
  if (requestedAt >= recoveryDeadline && response.status === 200) {
    resilienceRecoveredResponses.add(1, { operation: label });
  }
  if (!expected) {
    console.error(`${label}: HTTP ${response.status} outside the bounded outage window`
      + ` (seed=${scheduleSeed} VU=${__VU} iteration=${__ITER})`);
  }
  return response.status === 200;
}

function resilienceRequest(data, index, method, path, body, operation, headers = {}) {
  const requestedAt = Date.now();
  const response = cedar(data, index, method, path, body, operation, headers, resource,
      [0, 200, 502, 503, 504]);
  return { response, healthy: recordResilienceResponse(response, requestedAt, operation) };
}

export function resilience(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  const operation = scheduledValue(resilienceOperations, scheduleSeed, index, __ITER);
  const path = `/templates/${encodeURIComponent(
      operation === 'read' ? actor.readTemplate.id : actor.mutableTemplate.id)}`;
  if (operation === 'read') {
    resilienceRequest(data, index, 'GET', path, undefined, 'resilience artifact GET');
    return;
  }

  const currentResult = resilienceRequest(
      data, index, 'GET', path, undefined, 'resilience update preflight');
  if (!currentResult.healthy) return;
  const revision = etag(currentResult.response);
  if (!revision) {
    invariant(currentResult.response, 'resilience healthy preflight returns an ETag', () => false);
    return;
  }
  const marker = `${manifest.prefix} resilience ${scheduleSeed} ${__VU}-${__ITER}`;
  const body = mutableResponseBody(currentResult.response);
  body['schema:description'] = marker;
  const updated = resilienceRequest(data, index, 'PUT', path, body, 'resilience conditional PUT', {
    'If-Match': revision,
  });
  if (updated.healthy) {
    invariant(updated.response, 'resilience successful update advances exactly one revision', result => {
      const beforeRevision = revisionNumber(revision);
      const afterRevision = revisionNumber(etag(result));
      return beforeRevision !== null && afterRevision === beforeRevision + 1;
    });
    invariant(updated.response, 'resilience successful update returns submitted state',
        result => result.json()?.['schema:description'] === marker);
  }
}

function churnBody(kind, actor) {
  const body = JSON.parse(JSON.stringify(churnFixtures[kind]));
  body['@id'] = null;
  body['schema:name'] = `${manifest.prefix} churn ${kind} ${manifest.runId} ${__VU}-${__ITER}`;
  body['schema:description'] = `${manifest.prefix} bounded churn fixture for ${manifest.runId}`;
  if (kind === 'instance') body['schema:isBasedOn'] = actor.mutableTemplate.id;
  return body;
}

// Exercise full repository turnover at a deliberately low arrival rate. Every lifecycle is placed
// below its actor's stamped root and normally removes itself. cleanup-run.mjs also walks those roots,
// so an interrupt between POST and DELETE is recoverable without recording dynamic IDs from k6.
export function churn(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  const kind = scheduledValue(artifactKinds, scheduleSeed, index, __ITER);
  const collection = churnCollections[kind];
  let lifecycleOk = true;

  const created = cedar(data, index, 'POST',
      `${collection}?folder_id=${encodeURIComponent(actor.rootFolderId)}`, churnBody(kind, actor),
      `churn ${kind} POST`);
  lifecycleOk = accepted(created, [201], `churn ${kind} create succeeds`) && lifecycleOk;
  const id = created.status === 201 ? created.json()?.['@id'] : null;
  if (!id) {
    invariant(created, `churn ${kind} create returns an identifier`, () => false);
    return;
  }

  const path = `${collection}/${encodeURIComponent(id)}`;
  const current = cedar(data, index, 'GET', path, undefined, `churn ${kind} GET`);
  lifecycleOk = accepted(current, [200], `churn ${kind} read succeeds`) && lifecycleOk;
  const revision = etag(current);
  lifecycleOk = invariant(current, `churn ${kind} read returns an ETag`, () => Boolean(revision)) && lifecycleOk;

  let deleteRevision = revision || '*';
  if (current.status === 200 && revision) {
    const marker = `${manifest.prefix} churn update ${scheduleSeed} ${__VU}-${__ITER}`;
    const body = mutableResponseBody(current);
    body['schema:description'] = marker;
    const updated = cedar(data, index, 'PUT', path, body, `churn ${kind} PUT`, { 'If-Match': revision });
    lifecycleOk = accepted(updated, [200], `churn ${kind} conditional update succeeds`) && lifecycleOk;
    if (updated.status === 200) {
      deleteRevision = etag(updated) || '*';
      lifecycleOk = invariant(updated, `churn ${kind} update advances exactly one revision`, result => {
        const beforeRevision = revisionNumber(revision);
        const afterRevision = revisionNumber(etag(result));
        return beforeRevision !== null && afterRevision === beforeRevision + 1;
      }) && lifecycleOk;
      lifecycleOk = invariant(updated, `churn ${kind} update returns submitted state`,
          result => result.json()?.['schema:description'] === marker) && lifecycleOk;
    }
  }

  const deleted = cedar(data, index, 'DELETE', path, undefined, `churn ${kind} DELETE`,
      { 'If-Match': deleteRevision });
  lifecycleOk = accepted(deleted, [204], `churn ${kind} conditional delete succeeds`) && lifecycleOk;
  const absent = cedar(data, index, 'GET', path, undefined, `churn ${kind} verification`, {}, resource, [404]);
  lifecycleOk = accepted(absent, [404], `churn ${kind} deletion is durable`) && lifecycleOk;
  if (lifecycleOk) churnCompleted.add(1, { kind });
}

function burstMetric(phase) {
  if (phase === 'baseline') return { duration: burstBaselineDuration, completed: burstBaselineCompleted };
  if (phase === 'peak') return { duration: burstPeakDuration, completed: burstPeakCompleted };
  return { duration: burstRecoveryDuration, completed: burstRecoveryCompleted };
}

function burstPhase(data, phase) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  const artifacts = actor.burst?.artifacts;
  if (!artifacts) fail(`burst fixture is incomplete for ${actor.username}`);
  const kind = scheduledValue(artifactKinds, `${scheduleSeed}:kind`, index, __ITER);
  const operation = scheduledValue(burstOperations, `${scheduleSeed}:operation`, index, __ITER);
  const fixture = artifacts[kind];
  const metrics = burstMetric(phase);
  const getOperation = `burst ${phase} ${kind} GET`;
  const current = cedar(data, index, 'GET', fixture.path, undefined, getOperation);
  metrics.duration.add(current.timings.duration, { phase, kind, method: 'GET' });
  let complete = accepted(current, [200], `${getOperation} succeeds`);

  if (operation === 'update' && current.status === 200) {
    const revision = etag(current);
    complete = invariant(current, `${getOperation} returns an ETag`, () => Boolean(revision)) && complete;
    if (revision) {
      const marker = `${manifest.prefix} burst ${phase} ${kind} ${scheduleSeed} ${__VU}-${__ITER}`;
      const body = mutableResponseBody(current);
      body['schema:description'] = marker;
      const putOperation = `burst ${phase} ${kind} PUT`;
      const updated = cedar(data, index, 'PUT', fixture.path, body, putOperation, { 'If-Match': revision });
      metrics.duration.add(updated.timings.duration, { phase, kind, method: 'PUT' });
      complete = accepted(updated, [200], `${putOperation} succeeds`) && complete;
      if (updated.status === 200) {
        complete = invariant(updated, `${putOperation} advances exactly one revision`, result => {
          const beforeRevision = revisionNumber(revision);
          const afterRevision = revisionNumber(etag(result));
          return beforeRevision !== null && afterRevision === beforeRevision + 1;
        }) && complete;
        complete = invariant(updated, `${putOperation} returns submitted state`,
            result => result.json()?.['schema:description'] === marker) && complete;
      }
    }
  }
  if (complete) metrics.completed.add(1, { phase, kind, operation });
}

export function burstBaseline(data) { burstPhase(data, 'baseline'); }
export function burstPeak(data) { burstPhase(data, 'peak'); }
export function burstRecovery(data) { burstPhase(data, 'recovery'); }

function requireSoakFixture(actor) {
  if (!actor.soak?.artifacts || !actor.soak.group || !actor.soak.category || !actor.soak.peer
      || !actor.soak.groupAccessFolder) {
    fail(`soak fixture is incomplete for ${actor.username}`);
  }
  return actor.soak;
}

function soakArtifactRead(data, index, actor, kind) {
  const fixture = requireSoakFixture(actor).artifacts[kind];
  const operation = `soak ${kind} GET`;
  const response = cedar(data, index, 'GET', fixture.path, undefined, operation);
  accepted(response, [200], `${operation} succeeds`);
}

function soakArtifactUpdate(data, index, actor, kind) {
  const fixture = requireSoakFixture(actor).artifacts[kind];
  const preflightOperation = `soak ${kind} update preflight`;
  const updateOperation = `soak ${kind} conditional PUT`;
  const current = cedar(data, index, 'GET', fixture.path, undefined, preflightOperation);
  const revision = requireEtag(current, preflightOperation);
  if (!revision) return;
  const body = mutableResponseBody(current);
  body['schema:description'] = `${manifest.prefix} soak ${kind} ${__VU}-${__ITER}`;
  const updated = cedar(data, index, 'PUT', fixture.path, body, updateOperation, { 'If-Match': revision });
  if (accepted(updated, [200], `${updateOperation} succeeds`)) {
    check(updated, {
      [`${updateOperation} returns a fresh ETag`]: result => etag(result) && etag(result) !== revision,
    });
  }
}

function soakAclUpdate(data, index, actor, kind) {
  const soakFixture = requireSoakFixture(actor);
  const fixture = kind === 'artifact' ? soakFixture.aclArtifact : soakFixture.aclFolder;
  const path = `${fixture.path}/permissions`;
  const preflightOperation = `soak ${kind} ACL preflight`;
  const updateOperation = `soak ${kind} ACL update`;
  const current = cedar(data, index, 'GET', path, undefined, preflightOperation);
  const revision = requireEtag(current, preflightOperation);
  if (!revision) return;
  const { body, granting } = toggledUserRoleBody(
      mutableResponseBody(current), soakFixture.peer.cedarUserId, 'viewer');
  const updated = cedar(data, index, 'PUT', path, body, updateOperation, { 'If-Match': revision });
  if (accepted(updated, [200], `${updateOperation} succeeds`)) {
    check(updated, {
      [`${updateOperation} returns a fresh ETag`]: result => etag(result) && etag(result) !== revision,
    });
    const verificationOperation = `soak ${kind} ACL verification`;
    const verified = cedar(data, index, 'GET', path, undefined, verificationOperation);
    if (accepted(verified, [200], `${verificationOperation} succeeds`)) {
      invariant(verified, `${verificationOperation} reflects ${granting ? 'grant' : 'revocation'}`,
          result => hasUserEntry(result.json(), 'userPermissions', soakFixture.peer.cedarUserId) === granting);
    }
    const accessOperation = `soak ${kind} ACL access verification`;
    const expectedStatus = granting ? 200 : 403;
    const access = cedar(data, soakFixture.peer.index, 'GET', path, undefined, accessOperation, {}, resource,
        [expectedStatus]);
    if (accepted(access, [expectedStatus],
        `${accessOperation} sees ${granting ? 'grant' : 'revocation'}`)) {
      invariant(access, `${accessOperation} enforces ${granting ? 'grant' : 'revocation'}`,
          result => result.status === expectedStatus);
    }
  }
}

function soakGroupUpdate(data, index, actor, membership) {
  const soakFixture = requireSoakFixture(actor);
  const path = membership ? `${soakFixture.group.path}/users` : soakFixture.group.path;
  const preflightOperation = membership ? 'soak group membership preflight' : 'soak group record preflight';
  const updateOperation = membership ? 'soak group membership update' : 'soak group record PATCH';
  const current = cedar(data, index, 'GET', path, undefined, preflightOperation, {}, groupServer);
  const revision = requireEtag(current, preflightOperation);
  if (!revision) return;
  const transition = membership
    ? toggledMembershipBody(mutableResponseBody(current), soakFixture.peer.cedarUserId)
    : null;
  const body = membership ? transition.body : {
    'schema:description': `${manifest.prefix} soak group ${__VU}-${__ITER}`,
  };
  const updated = cedar(data, index, membership ? 'PUT' : 'PATCH', path, body, updateOperation, {
    'If-Match': revision,
    ...(membership ? {} : { 'Content-Type': 'application/merge-patch+json' }),
  }, groupServer);
  if (accepted(updated, [200], `${updateOperation} succeeds`)) {
    check(updated, {
      [`${updateOperation} returns a fresh ETag`]: result => etag(result) && etag(result) !== revision,
    });
    if (membership) {
      const verificationOperation = 'soak group membership verification';
      const verified = cedar(data, index, 'GET', path, undefined, verificationOperation, {}, groupServer);
      if (accepted(verified, [200], `${verificationOperation} succeeds`)) {
        invariant(verified, `${verificationOperation} reflects ${transition.joining ? 'join' : 'leave'}`,
            result => hasUserEntry(result.json(), 'users', soakFixture.peer.cedarUserId) === transition.joining);
      }
      const accessOperation = 'soak group membership access verification';
      const accessPath = `${soakFixture.groupAccessFolder.path}/permissions`;
      const expectedStatus = transition.joining ? 200 : 403;
      const access = cedar(data, soakFixture.peer.index, 'GET', accessPath, undefined, accessOperation, {}, resource,
          [expectedStatus]);
      if (accepted(access, [expectedStatus],
          `${accessOperation} sees ${transition.joining ? 'join' : 'leave'}`)) {
        invariant(access, `${accessOperation} enforces ${transition.joining ? 'join' : 'leave'}`,
            result => result.status === expectedStatus);
      }
    }
  }
}

function soakCategoryUpdate(data, index, actor, permissions) {
  const soakFixture = requireSoakFixture(actor);
  const path = permissions ? `${soakFixture.category.path}/permissions` : soakFixture.category.path;
  const requestActor = permissions ? 'admin' : index;
  const preflightOperation = permissions ? 'soak category ACL preflight' : 'soak category record preflight';
  const updateOperation = permissions ? 'soak category ACL update' : 'soak category record update';
  const current = cedar(data, requestActor, 'GET', path, undefined, preflightOperation);
  const revision = requireEtag(current, preflightOperation);
  if (!revision) return;
  const currentBody = mutableResponseBody(current);
  const transition = permissions
    ? {
        body: aclWithUserRole(current, soakFixture.peer.cedarUserId,
            hasUserEntry(currentBody, 'userPermissions', soakFixture.peer.cedarUserId) ? null : 'manager'),
        granting: !hasUserEntry(currentBody, 'userPermissions', soakFixture.peer.cedarUserId),
      }
    : null;
  const body = permissions ? transition.body : {
    'schema:name': currentBody['schema:name'],
    'schema:description': `${manifest.prefix} soak category ${__VU}-${__ITER}`,
  };
  const updated = cedar(data, requestActor, 'PUT', path, body, updateOperation, { 'If-Match': revision });
  if (accepted(updated, [200], `${updateOperation} succeeds`)) {
    check(updated, {
      [`${updateOperation} returns a fresh ETag`]: result => etag(result) && etag(result) !== revision,
    });
    if (permissions) {
      const verificationOperation = 'soak category ACL verification';
      const verified = cedar(data, 'admin', 'GET', path, undefined, verificationOperation);
      if (accepted(verified, [200], `${verificationOperation} succeeds`)) {
        invariant(verified, `${verificationOperation} reflects ${transition.granting ? 'grant' : 'revocation'}`,
            result => userEntryRole(result.json(), soakFixture.peer.cedarUserId)
              === (transition.granting ? 'manager' : undefined));
      }
      const accessOperation = 'soak category ACL authority update';
      const expectedStatus = transition.granting ? 200 : 403;
      const accessRevision = requireEtag(updated, `${accessOperation} preflight`);
      if (!accessRevision) return;
      const access = cedar(data, soakFixture.peer.index, 'PUT', path, categoryAclBody(updated),
          accessOperation, { 'If-Match': accessRevision }, resource, [expectedStatus]);
      if (accepted(access, [expectedStatus],
          `${accessOperation} sees ${transition.granting ? 'Manager' : 'Viewer'}`)) {
        invariant(access, `${accessOperation} enforces ${transition.granting ? 'Manager' : 'Viewer'}`,
            result => result.status === expectedStatus);
      }
    }
  }
}

// Steady-state breadth is deliberately separate from the destructive contention matrix. Every VU
// owns its artifacts, folders, group and category, so a 412 here is a failure rather than an
// expected loser. Every 24-iteration cycle retains the exact half-read, half-mutation multiset, but
// its seeded order differs by actor and cycle. A failure reports its seed, VU and iteration.
export function soak(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  switch (scheduledValue(soakOperations, scheduleSeed, index, __ITER)) {
    case 'template-read': soakArtifactRead(data, index, actor, 'template'); break;
    case 'element-read': soakArtifactRead(data, index, actor, 'element'); break;
    case 'field-read': soakArtifactRead(data, index, actor, 'field'); break;
    case 'instance-read': soakArtifactRead(data, index, actor, 'instance'); break;
    case 'folder-list': listFolder(data, index, actor); break;
    case 'search': search(data, index); break;
    case 'template-update': soakArtifactUpdate(data, index, actor, 'template'); break;
    case 'element-update': soakArtifactUpdate(data, index, actor, 'element'); break;
    case 'field-update': soakArtifactUpdate(data, index, actor, 'field'); break;
    case 'instance-update': soakArtifactUpdate(data, index, actor, 'instance'); break;
    case 'artifact-move': moveArtifact(data, index, actor); break;
    case 'openview-toggle': toggleOpenView(data, index, actor); break;
    case 'artifact-acl': soakAclUpdate(data, index, actor, 'artifact'); break;
    case 'folder-acl': soakAclUpdate(data, index, actor, 'folder'); break;
    case 'group-record': soakGroupUpdate(data, index, actor, false); break;
    case 'group-membership': soakGroupUpdate(data, index, actor, true); break;
    case 'category-record': soakCategoryUpdate(data, index, actor, false); break;
    case 'category-acl': soakCategoryUpdate(data, index, actor, true); break;
  }
}

function hotsetOutcome(response, revision, marker, label) {
  if (!accepted(response, [200, 412], `${label} converges or rejects stale state`)) return;
  hotsetConflictRate.add(response.status === 412, { operation: label });
  invariant(response, `${label} success advances exactly one revision`, result => {
    if (result.status === 412) return true;
    const beforeRevision = revisionNumber(revision);
    const afterRevision = revisionNumber(etag(result));
    return beforeRevision !== null && afterRevision === beforeRevision + 1;
  });
  invariant(response, `${label} success returns the submitted state`, result =>
    result.status === 412 || result.json()?.['schema:description'] === marker);
}

function hotsetArtifact(data, index, kind) {
  const fixture = manifest.shared.content?.[kind];
  if (!fixture) fail(`hotset fixture is missing shared ${kind} content`);
  const getOperation = `hotset ${kind} GET`;
  const putOperation = `hotset ${kind} PUT`;
  const current = cedar(data, index, 'GET', fixture.path, undefined, getOperation);
  const revision = requireEtag(current, getOperation);
  if (!revision) return;
  const marker = `${manifest.prefix} hotset ${kind} ${scheduleSeed} ${__VU}-${__ITER}`;
  const body = mutableResponseBody(current);
  body['schema:description'] = marker;
  const updated = cedar(data, index, 'PUT', fixture.path, body, putOperation,
      { 'If-Match': revision }, resource, [200, 412]);
  hotsetOutcome(updated, revision, marker, putOperation);
}

function hotsetFolder(data, index) {
  const fixture = manifest.shared.graphFolder;
  if (!fixture) fail('hotset fixture is missing the shared folder');
  const current = cedar(data, index, 'GET', fixture.path, undefined, 'hotset folder GET');
  const revision = requireEtag(current, 'hotset folder GET');
  if (!revision) return;
  const currentBody = current.json();
  const marker = `${manifest.prefix} hotset folder ${scheduleSeed} ${__VU}-${__ITER}`;
  const updated = cedar(data, index, 'PUT', fixture.path, {
    'schema:name': currentBody['schema:name'],
    'schema:description': marker,
  }, 'hotset folder PUT', { 'If-Match': revision }, resource, [200, 412]);
  hotsetOutcome(updated, revision, marker, 'hotset folder PUT');
}

function hotsetGroup(data, index) {
  const fixture = manifest.shared.group;
  if (!fixture) fail('hotset fixture is missing the shared group');
  const current = cedar(data, index, 'GET', fixture.path, undefined, 'hotset group GET', {}, groupServer);
  const revision = requireEtag(current, 'hotset group GET');
  if (!revision) return;
  const marker = `${manifest.prefix} hotset group ${scheduleSeed} ${__VU}-${__ITER}`;
  const updated = cedar(data, index, 'PATCH', fixture.path, { 'schema:description': marker },
      'hotset group PATCH', {
        'If-Match': revision,
        'Content-Type': 'application/merge-patch+json',
      }, groupServer, [200, 412]);
  hotsetOutcome(updated, revision, marker, 'hotset group PATCH');
}

function hotsetCategory(data, index) {
  const fixture = manifest.shared.category;
  if (!fixture) fail('hotset fixture is missing the shared category');
  const current = cedar(data, index, 'GET', fixture.path, undefined, 'hotset category GET');
  const revision = requireEtag(current, 'hotset category GET');
  if (!revision) return;
  const marker = `${manifest.prefix} hotset category ${scheduleSeed} ${__VU}-${__ITER}`;
  const updated = cedar(data, index, 'PUT', fixture.path, {
    'schema:name': current.json()?.['schema:name'],
    'schema:description': marker,
  }, 'hotset category PUT', { 'If-Match': revision }, resource, [200, 412]);
  hotsetOutcome(updated, revision, marker, 'hotset category PUT');
}

// Unlike the finite contention matrix, this keeps a small set of live revision domains hot for the
// entire duration. Conflicts are required, but successful writers must keep making forward progress.
export function hotset(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const operation = scheduledValue(hotsetOperations, scheduleSeed, index, __ITER);
  if (artifactKinds.includes(operation)) hotsetArtifact(data, index, operation);
  else if (operation === 'folder') hotsetFolder(data, index);
  else if (operation === 'group') hotsetGroup(data, index);
  else hotsetCategory(data, index);
}

function batchRequest(data, actorIndex, method, base, path, body, operation, revision,
    { contentType = jsonContentType(method, path), expected = [200, 412] } = {}) {
  const credential = actorIndex === 'admin' ? adminCredential() : tokenFor(data, actorIndex);
  return {
    method,
    url: `${base}${path}`,
    body: body === undefined ? null : JSON.stringify(body),
    params: {
      headers: {
        Authorization: authorization(credential),
        ...(body === undefined ? {} : { 'Content-Type': contentType }),
        ...(revision === undefined ? {} : { 'If-Match': revision }),
      },
      tags: { operation, name: operation },
      responseCallback: http.expectedStatuses(...expected),
    },
  };
}

function executeBatch(requests, operations) {
  const responses = http.batch(requests);
  for (let index = 0; index < responses.length; index++) recordDuration(operations[index], responses[index]);
  return responses;
}

function exactCas(responses, successStatuses, label, { loserStatuses = [412], expectedSuccesses = 1 } = {}) {
  const successes = responses.filter(response => successStatuses.includes(response.status)).length;
  const losers = responses.filter(response => loserStatuses.includes(response.status)).length;
  const exact = successes === expectedSuccesses && losers === responses.length - expectedSuccesses;
  if (!exact) {
    const histogram = {};
    for (const response of responses) histogram[response.status] = (histogram[response.status] || 0) + 1;
    console.error(`${label}: statuses ${JSON.stringify(histogram)}`);
  }
  check(responses, {
    [`${label}: exactly ${expectedSuccesses} mutation succeeds`]: () => successes === expectedSuccesses,
    [`${label}: every losing mutation is rejected`]: () => losers === responses.length - expectedSuccesses,
  });
  unexpectedResponses.add(!exact, { operation: label });
  return exact;
}

function requireEtag(response, label) {
  const revision = etag(response);
  if (!accepted(response, [200], `${label} succeeds`) || !revision) {
    unexpectedResponses.add(true, { operation: `${label} missing ETag` });
    return null;
  }
  return revision;
}

function verifyRevision(data, actorIndex, base, path, before, operation, label) {
  const after = cedar(data, actorIndex, 'GET', path, undefined, operation, {}, base);
  accepted(after, [200], `${label} verification succeeds`);
  check(after, {
    [`${label}: revision advances exactly once`]: result => {
      const beforeRevision = revisionNumber(before);
      const afterRevision = revisionNumber(etag(result));
      return beforeRevision !== null && afterRevision === beforeRevision + 1;
    },
  });
}

function contentRace(data, kind) {
  const fixture = manifest.shared.content[kind];
  const getOperation = `contention ${kind} GET`;
  const putOperation = `contention ${kind} PUT`;
  const verifyOperation = `contention ${kind} verification`;
  const current = cedar(data, 0, 'GET', fixture.path, undefined, getOperation);
  const revision = requireEtag(current, `${kind} content preflight`);
  if (!revision) return;
  const body = mutableResponseBody(current);
  body['schema:description'] = `${manifest.prefix} ${kind} contention ${__ITER}`;
  const operations = Array(contentionWidth).fill(putOperation);
  const requests = operations.map((operation, index) =>
    batchRequest(data, index, 'PUT', resource, fixture.path, body, operation, revision));
  exactCas(executeBatch(requests, operations), [200], `${kind} content contention`);
  verifyRevision(data, 0, resource, fixture.path, revision, verifyOperation, `${kind} content contention`);
}

function graphRace(data, kind) {
  const fixture = kind === 'artifact' ? manifest.shared.graphArtifact : manifest.shared.graphFolder;
  const stateKey = `${kind}Graph`;
  const state = actorState[stateKey] || (actorState[stateKey] = { inSource: true, open: false });
  const getPath = kind === 'artifact' ? `${fixture.path}/details` : fixture.path;
  const preflightOperation = `${kind} graph preflight`;
  const current = cedar(data, 0, 'GET', getPath, undefined, preflightOperation);
  const revision = requireEtag(current, `${kind} graph preflight`);
  if (!revision) return;
  const currentBody = current.json();
  const targetFolderId = state.inSource ? fixture.destinationFolderId : fixture.sourceFolderId;
  const requests = [];
  const operations = [];
  for (let index = 0; index < contentionWidth; index++) {
    if (index % 3 === 0 && kind === 'folder') {
      const operation = 'folder graph update';
      operations.push(operation);
      requests.push(batchRequest(data, index, 'PUT', resource, fixture.path, {
        'schema:name': currentBody['schema:name'],
        'schema:description': `${manifest.prefix} folder graph ${__ITER}-${index}`,
      }, operation, revision));
    } else if (index % 2 === 0) {
      const operation = `${kind} graph move`;
      operations.push(operation);
      requests.push(batchRequest(data, index, 'POST', resource, '/command/move-resource-to-folder', {
        '@id': fixture.id, targetFolderId,
      }, operation, revision, { expected: [201, 412] }));
    } else {
      const operation = `${kind} graph OpenView`;
      operations.push(operation);
      requests.push(batchRequest(data, index, 'PATCH', resource, fixture.path, { isOpen: !state.open },
          operation, revision));
    }
  }
  const responses = executeBatch(requests, operations);
  exactCas(responses, [200, 201], `${kind} graph cross-operation contention`);
  const winner = responses.findIndex(response => response.status === 200 || response.status === 201);
  if (winner >= 0) {
    if (operations[winner].endsWith('move')) state.inSource = !state.inSource;
    if (operations[winner].endsWith('OpenView')) state.open = !state.open;
  }
  verifyRevision(data, 0, resource, getPath, revision, 'contention verification',
      `${kind} graph cross-operation contention`);
}

function aclRace(data, kind) {
  const fixture = kind === 'artifact' ? manifest.shared.aclArtifact : manifest.shared.aclFolder;
  const path = `${fixture.path}/permissions`;
  const preflightOperation = `${kind} ACL preflight`;
  const updateOperation = `${kind} ACL update`;
  const current = cedar(data, 0, 'GET', path, undefined, preflightOperation);
  const revision = requireEtag(current, `${kind} ACL preflight`);
  if (!revision) return;
  const operations = Array(contentionWidth).fill(updateOperation);
  const requests = operations.map((operation, index) =>
    batchRequest(data, index, 'PUT', resource, path,
        permissionsRequestFrom(mutableResponseBody(current)), operation, revision));
  exactCas(executeBatch(requests, operations), [200], `${kind} ACL contention`);
  verifyRevision(data, 0, resource, path, revision, 'contention verification', `${kind} ACL contention`);
}

function groupRace(data, membership) {
  const fixture = manifest.shared.group;
  const path = membership ? `${fixture.path}/users` : fixture.path;
  const preflightOperation = membership ? 'group membership preflight' : 'group record preflight';
  const current = cedar(data, 0, 'GET', path, undefined, preflightOperation, {}, groupServer);
  const revision = requireEtag(current, preflightOperation);
  if (!revision) return;
  const requests = [];
  const operations = [];
  for (let index = 0; index < contentionWidth; index++) {
    if (membership) {
      const operation = 'group membership update';
      operations.push(operation);
      requests.push(batchRequest(data, index, 'PUT', groupServer, path, manifest.shared.groupUsers,
          operation, revision));
    } else if (index % 2 === 0) {
      const operation = 'group record PUT';
      operations.push(operation);
      requests.push(batchRequest(data, index, 'PUT', groupServer, path, {
        'schema:name': `${manifest.prefix} contended group ${manifest.runId} ${__ITER}-${index}`,
        'schema:description': `${manifest.prefix} group PUT`,
      }, operation, revision));
    } else {
      const operation = 'group record PATCH';
      operations.push(operation);
      requests.push(batchRequest(data, index, 'PATCH', groupServer, path, {
        'schema:description': `${manifest.prefix} group PATCH ${__ITER}-${index}`,
      }, operation, revision, { contentType: 'application/merge-patch+json' }));
    }
  }
  const label = membership ? 'group membership contention' : 'group PUT/PATCH contention';
  exactCas(executeBatch(requests, operations), [200], label);
  verifyRevision(data, 0, groupServer, path, revision, 'contention verification', label);
}

function categoryRace(data, permissions) {
  const fixture = manifest.shared.category;
  const path = permissions ? `${fixture.path}/permissions` : fixture.path;
  const preflightOperation = permissions ? 'category ACL preflight' : 'category record preflight';
  const updateOperation = permissions ? 'category ACL update' : 'category record update';
  const current = cedar(data, 0, 'GET', path, undefined, preflightOperation);
  const revision = requireEtag(current, preflightOperation);
  if (!revision) return;
  const operations = Array(contentionWidth).fill(updateOperation);
  const requests = operations.map((operation, index) => batchRequest(data, index, 'PUT', resource, path,
      permissions ? categoryAclBody(current) : {
        'schema:name': `${manifest.prefix} contended category ${manifest.runId} ${__ITER}-${index}`,
        'schema:description': `${manifest.prefix} category update`,
      }, operation, revision));
  const label = permissions ? 'category ACL contention' : 'category record contention';
  exactCas(executeBatch(requests, operations), [200], label);
  verifyRevision(data, 0, resource, path, revision, 'contention verification', label);
}

function destructiveFixture(race, kind, round) {
  const offset = round * destructiveKinds.length + destructiveKinds.indexOf(kind);
  const fixture = manifest.destructive[race][offset];
  if (!fixture) fail(`manifest has no ${race} ${kind} fixture for round ${round + 1}`);
  return fixture;
}

function fixtureBase(kind) {
  return kind === 'group' ? groupServer : resource;
}

function fixtureActor(kind) {
  return kind === 'category' ? 'admin' : 0;
}

function replacementBody(kind, current, iteration) {
  const currentBody = mutableResponseBody(current);
  if (['template', 'element', 'field', 'instance'].includes(kind)) {
    const body = currentBody;
    body['schema:description'] = `${manifest.prefix} destructive ${kind} ${iteration}`;
    return body;
  }
  // A folder or category PUT refuses any property but these.
  return {
    'schema:name': currentBody['schema:name'],
    'schema:description': `${manifest.prefix} destructive ${kind} ${iteration}`,
  };
}

function updateDeleteRace(data, kind, round) {
  const fixture = destructiveFixture('updateDelete', kind, round);
  const base = fixtureBase(kind);
  const actor = fixtureActor(kind);
  const getOperation = `update-delete ${kind} GET`;
  const putOperation = `update-delete ${kind} PUT`;
  const deleteOperation = `update-delete ${kind} DELETE`;
  const current = cedar(data, actor, 'GET', fixture.path, undefined, getOperation, {}, base);
  const revision = requireEtag(current, `${kind} update/delete preflight`);
  if (!revision) return;
  const requests = [
    batchRequest(data, actor, 'PUT', base, fixture.path, replacementBody(kind, current, __ITER), putOperation,
        revision, { expected: [200, 412] }),
    batchRequest(data, actor, 'DELETE', base, fixture.path, undefined, deleteOperation, revision,
        { expected: [204, 412] }),
  ];
  const responses = executeBatch(requests, [putOperation, deleteOperation]);
  exactCas(responses, [200, 204], `${kind} update/delete race`);
  const after = cedar(data, actor, 'GET', fixture.path, undefined, `update-delete ${kind} verification`, {}, base,
      [200, 404]);
  if (responses[0].status === 200) {
    accepted(after, [200], `${kind} update winner remains`);
    check(after, {
      [`${kind} update winner advances once`]: result => revisionNumber(etag(result)) === revisionNumber(revision) + 1,
    });
  } else {
    accepted(after, [404], `${kind} delete winner remains deleted`);
  }
}

function doubleDeleteRace(data, kind, round) {
  const fixture = destructiveFixture('doubleDelete', kind, round);
  const base = fixtureBase(kind);
  const actor = fixtureActor(kind);
  const getOperation = `double-delete ${kind} GET`;
  const deleteOperation = `double-delete ${kind} DELETE`;
  const current = cedar(data, actor, 'GET', fixture.path, undefined, getOperation, {}, base);
  const revision = requireEtag(current, `${kind} double-delete preflight`);
  if (!revision) return;
  const operations = Array(contentionWidth).fill(deleteOperation);
  const requests = operations.map(operation => batchRequest(data, actor, 'DELETE', base, fixture.path, undefined,
      operation, revision, { expected: [204, 404, 412] }));
  const responses = executeBatch(requests, operations);
  if (['template', 'element', 'field', 'instance'].includes(kind)) {
    const acceptedDeletes = responses.filter(response => response.status === 204).length;
    const rejectedDeletes = responses.filter(response => response.status === 404 || response.status === 412).length;
    const exact = acceptedDeletes >= 1 && acceptedDeletes + rejectedDeletes === responses.length;
    check(responses, {
      [`${kind} double-delete: at least one durable deletion is accepted`]: () => acceptedDeletes >= 1,
      [`${kind} double-delete: every response converges or rejects stale state`]: () => exact,
    });
    unexpectedResponses.add(!exact, { operation: `${kind} double-delete race` });
  } else {
    exactCas(responses, [204], `${kind} double-delete race`, { loserStatuses: [404, 412] });
  }
  const after = cedar(data, actor, 'GET', fixture.path, undefined, `double-delete ${kind} verification`, {}, base,
      [404]);
  accepted(after, [404], `${kind} double-delete leaves the resource absent`);
}

function wildcardDelete(data, kind, round) {
  const fixture = destructiveFixture('wildcardDelete', kind, round);
  const base = fixtureBase(kind);
  const actor = fixtureActor(kind);
  const getOperation = `wildcard-delete ${kind} GET`;
  const deleteOperation = `wildcard-delete ${kind} DELETE`;
  const putOperation = `wildcard-delete ${kind} PUT`;
  const current = cedar(data, actor, 'GET', fixture.path, undefined, getOperation, {}, base);
  if (!requireEtag(current, `${kind} wildcard-delete preflight`)) return;
  const deletion = cedar(data, actor, 'DELETE', fixture.path, undefined, deleteOperation,
      { 'If-Match': '*' }, base);
  accepted(deletion, [204], `${kind} wildcard delete succeeds while present`);
  const recreate = cedar(data, actor, 'PUT', fixture.path, replacementBody(kind, current, __ITER), putOperation,
      { 'If-Match': '*' }, base, [412]);
  accepted(recreate, [412], `${kind} wildcard cannot recreate a deleted resource`);
}

function wildcardMutation(data, type) {
  let actor = 0;
  let base = resource;
  let path;
  let method = 'PUT';
  let body;
  let contentType = 'application/json';
  const state = actorState;
  const getOperation = `${type} GET`;
  const mutationOperation = `${type} mutation`;
  const verificationOperation = `${type} verification`;
  if (type === 'wildcard-content') {
    path = manifest.shared.content.template.path;
  } else if (type === 'wildcard-artifact-graph') {
    const fixture = manifest.shared.graphArtifact;
    const graph = state.artifactGraph || (state.artifactGraph = { inSource: true, open: false });
    path = `${fixture.path}/details`;
    const current = cedar(data, actor, 'GET', path, undefined, getOperation);
    const revision = requireEtag(current, `${type} preflight`);
    if (!revision) return;
    const changed = cedar(data, actor, 'PATCH', fixture.path, { isOpen: !graph.open },
        mutationOperation, { 'If-Match': '*' });
    if (accepted(changed, [200], `${type} succeeds`)) graph.open = !graph.open;
    verifyRevision(data, actor, resource, path, revision, verificationOperation, type);
    return;
  } else if (type === 'wildcard-folder-graph') {
    path = manifest.shared.graphFolder.path;
  } else if (type === 'wildcard-artifact-acl') {
    path = `${manifest.shared.aclArtifact.path}/permissions`;
  } else if (type === 'wildcard-folder-acl') {
    path = `${manifest.shared.aclFolder.path}/permissions`;
  } else if (type === 'wildcard-group-record') {
    base = groupServer;
    path = manifest.shared.group.path;
    method = 'PATCH';
    contentType = 'application/merge-patch+json';
  } else if (type === 'wildcard-group-membership') {
    base = groupServer;
    path = `${manifest.shared.group.path}/users`;
  } else if (type === 'wildcard-category-record') {
    path = manifest.shared.category.path;
  } else if (type === 'wildcard-category-acl') {
    path = `${manifest.shared.category.path}/permissions`;
  }
  const current = cedar(data, actor, 'GET', path, undefined, getOperation, {}, base);
  const revision = requireEtag(current, `${type} preflight`);
  if (!revision) return;
  if (type === 'wildcard-content') {
    body = mutableResponseBody(current);
    body['schema:description'] = `${manifest.prefix} wildcard content ${__ITER}`;
  } else if (type === 'wildcard-folder-graph') {
    body = replacementBody('folder', current, __ITER);
  } else if (type.endsWith('-acl')) {
    body = permissionsRequestFrom(mutableResponseBody(current));
  } else if (type === 'wildcard-group-membership') {
    body = membershipRequestFrom(mutableResponseBody(current));
  } else if (type === 'wildcard-group-record') {
    body = { 'schema:description': `${manifest.prefix} wildcard group ${__ITER}` };
  } else if (type === 'wildcard-category-record') {
    body = replacementBody('category', current, __ITER);
  }
  const changed = cedar(data, actor, method, path, body, mutationOperation, {
    'If-Match': '*', 'Content-Type': contentType,
  }, base);
  accepted(changed, [200], `${type} succeeds`);
  verifyRevision(data, actor, base, path, revision, verificationOperation, type);
}

export function contention(data) {
  const caseIndex = __ITER % matrixCases.length;
  const round = Math.floor(__ITER / matrixCases.length);
  const testCase = matrixCases[caseIndex];
  switch (testCase.type) {
    case 'content': contentRace(data, testCase.kind); break;
    case 'artifact-graph': graphRace(data, 'artifact'); break;
    case 'folder-graph': graphRace(data, 'folder'); break;
    case 'artifact-acl': aclRace(data, 'artifact'); break;
    case 'folder-acl': aclRace(data, 'folder'); break;
    case 'group-record': groupRace(data, false); break;
    case 'group-membership': groupRace(data, true); break;
    case 'category-record': categoryRace(data, false); break;
    case 'category-acl': categoryRace(data, true); break;
    case 'update-delete': updateDeleteRace(data, testCase.kind, round); break;
    case 'double-delete': doubleDeleteRace(data, testCase.kind, round); break;
    case 'wildcard-delete': wildcardDelete(data, testCase.kind, round); break;
    default: wildcardMutation(data, testCase.type);
  }
}

function header(response, wanted) {
  for (const [name, value] of Object.entries(response.headers || {})) {
    if (name.toLowerCase() === wanted) return value;
  }
  return null;
}

// A request whose body is already text, such as a YAML document, sent under the content type given.
function cedarText(data, actorIndex, method, path, text, contentType, operation, extraHeaders = {},
    expectedStatuses) {
  const perform = token => http.request(method, `${resource}${path}`, text, {
    headers: { Authorization: authorization(token), 'Content-Type': contentType, ...extraHeaders },
    tags: { operation, name: operation },
    ...(expectedStatuses ? { responseCallback: http.expectedStatuses(...expectedStatuses) } : {}),
  });
  let response = perform(tokenFor(data, actorIndex));
  if (response.status === 401) {
    const renewed = refresh(actorIndex);
    if (renewed) response = perform(renewed);
  }
  recordDuration(operation, response);
  return response;
}

function advancesOneRevision(before, response) {
  const beforeRevision = revisionNumber(before);
  const afterRevision = revisionNumber(etag(response));
  return beforeRevision !== null && afterRevision === beforeRevision + 1;
}

const yamlAccept = { Accept: 'application/yaml' };

function formatsFixture(actor, kind) {
  const fixture = actor.formats?.artifacts?.[kind];
  if (!fixture?.path) fail(`formats fixture is incomplete for ${actor.username}`);
  return fixture;
}

function isYaml(response, fixture) {
  const text = String(response.body || '');
  return /yaml/i.test(header(response, 'content-type') || '') && !text.trimStart().startsWith('{')
      && text.includes(fixture.id);
}

function formatsYamlRead(data, index, actor, kind, compact) {
  const fixture = formatsFixture(actor, kind);
  const operation = `formats ${kind} ${compact ? 'compact YAML' : 'YAML'} GET`;
  const response = cedar(data, index, 'GET', `${fixture.path}${compact ? '?compact=true' : ''}`,
      undefined, operation, yamlAccept);
  if (!accepted(response, [200], `${operation} succeeds`)) return;
  invariant(response, `${operation} is YAML and names the artifact`, result => isYaml(result, fixture));
}

function formatsInstanceRdf(data, index, actor, nquads) {
  const fixture = formatsFixture(actor, 'instance');
  const operation = nquads ? 'formats instance n-quads GET' : 'formats instance JSON-LD GET';
  const response = nquads
    ? cedar(data, index, 'GET', fixture.path, undefined, operation, { Accept: 'application/n-quads' })
    : cedar(data, index, 'GET', `${fixture.path}?format=jsonld`, undefined, operation);
  if (!accepted(response, [200], `${operation} succeeds`)) return;
  invariant(response, `${operation} carries the instance in the requested form`, result => nquads
    ? /n-quads/i.test(header(result, 'content-type') || '') && String(result.body).includes(`<${fixture.id}>`)
    : result.json()?.['@id'] === fixture.id);
}

function formatsDownload(data, index, actor, kind) {
  const fixture = formatsFixture(actor, kind);
  const operation = `formats ${kind} download GET`;
  const response = cedar(data, index, 'GET', `${fixture.path}/download`, undefined, operation, yamlAccept);
  if (!accepted(response, [200], `${operation} succeeds`)) return;
  invariant(response, `${operation} is a YAML attachment`, result =>
      /attachment/i.test(header(result, 'content-disposition') || '') && isYaml(result, fixture));
}

// Read the full YAML form, change its description and write it back. The revision comes from the
// JSON read: the YAML rendering has an ETag of its own, and a conditional write names the stored
// revision rather than one of its renderings.
function formatsYamlUpdate(data, index, actor, kind) {
  const fixture = formatsFixture(actor, kind);
  const preflightOperation = `formats ${kind} YAML update preflight`;
  const sourceOperation = `formats ${kind} YAML source GET`;
  const updateOperation = `formats ${kind} YAML PUT`;
  const current = cedar(data, index, 'GET', fixture.path, undefined, preflightOperation);
  const revision = requireEtag(current, preflightOperation);
  if (!revision) return;
  const source = cedar(data, index, 'GET', fixture.path, undefined, sourceOperation, yamlAccept);
  if (!accepted(source, [200], `${sourceOperation} succeeds`)) return;
  const marker = `${manifest.prefix} formats ${kind} ${__VU}-${__ITER}`;
  const edited = String(source.body).replace(/^description: .*$/m, `description: ${JSON.stringify(marker)}`);
  if (!invariant(source, `${sourceOperation} has a description to edit`, () => edited.includes(marker))) return;
  const updated = cedarText(data, index, 'PUT', fixture.path, edited, 'application/yaml', updateOperation,
      { 'If-Match': revision });
  if (!accepted(updated, [200], `${updateOperation} succeeds`)) return;
  invariant(updated, `${updateOperation} advances exactly one revision`,
      result => advancesOneRevision(revision, result));
  invariant(updated, `${updateOperation} stores the submitted description`,
      result => result.json()?.['schema:description'] === marker);
}

function formatsYamlCreate(data, index, actor) {
  const name = `${manifest.prefix} formats YAML ${manifest.runId} ${__VU}-${__ITER}`;
  const text = yamlTemplateFixture.replace(/^name: .*$/m, `name: ${JSON.stringify(name)}`);
  const created = cedarText(data, index, 'POST',
      `/templates?folder_id=${encodeURIComponent(actor.rootFolderId)}`, text, 'application/yaml',
      'formats template YAML POST');
  if (!accepted(created, [201], 'formats template YAML POST succeeds')) return;
  const id = created.json()?.['@id'];
  if (!invariant(created, 'formats template YAML POST returns an identifier and its name',
      result => Boolean(id) && result.json()?.['schema:name'] === name)) return;
  const deleted = cedar(data, index, 'DELETE', `/templates/${encodeURIComponent(id)}`, undefined,
      'formats template YAML DELETE', { 'If-Match': etag(created) || '*' });
  accepted(deleted, [204], 'formats template YAML DELETE succeeds');
}

function formatsValidate(data, index, actor, kind, yaml) {
  const fixture = formatsFixture(actor, kind);
  const form = yaml ? 'YAML' : 'JSON';
  const sourceOperation = `formats ${kind} ${form} source GET`;
  const validateOperation = `formats ${kind} ${form} validation`;
  const source = cedar(data, index, 'GET', fixture.path, undefined, sourceOperation, yaml ? yamlAccept : {});
  if (!accepted(source, [200], `${sourceOperation} succeeds`)) return;
  const path = `/artifact-validations/${kind}`;
  const report = yaml
    ? cedarText(data, index, 'POST', path, String(source.body), 'application/yaml', validateOperation)
    : cedar(data, index, 'POST', path, mutableResponseBody(source), validateOperation);
  if (!accepted(report, [200], `${validateOperation} succeeds`)) return;
  invariant(report, `${validateOperation} reports a stored artifact as one that can be saved`,
      result => result.json()?.canSave === true);
}

// Every representation the server renders on request, and YAML as a way in. A JSON read returns the
// stored document; each of these is produced per request by the artifact library, so they cost
// processor time the JSON profiles never spend.
export function formats(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  const kind = scheduledValue(yamlKinds, `${scheduleSeed}:kind`, index, __ITER);
  switch (scheduledValue(formatsOperations, scheduleSeed, index, __ITER)) {
    case 'yaml-read': formatsYamlRead(data, index, actor, kind, false); break;
    case 'compact-yaml-read': formatsYamlRead(data, index, actor, kind, true); break;
    case 'instance-nquads': formatsInstanceRdf(data, index, actor, true); break;
    case 'instance-jsonld': formatsInstanceRdf(data, index, actor, false); break;
    case 'download': formatsDownload(data, index, actor, kind); break;
    case 'yaml-update': formatsYamlUpdate(data, index, actor, kind); break;
    case 'yaml-create': formatsYamlCreate(data, index, actor); break;
    case 'validate-json': formatsValidate(data, index, actor, kind, false); break;
    case 'validate-yaml': formatsValidate(data, index, actor, kind, true); break;
  }
}

function authoringFixture(actor) {
  const fixture = actor.authoring;
  if (!fixture?.template?.path || !fixture.instances?.length || !manifest.terms?.length) {
    fail(`authoring fixture is incomplete for ${actor.username}`);
  }
  return fixture;
}

// Each write presents terms the previous write of that instance did not, so the server verifies
// them again rather than repeating one answer.
function authoringValueIndex() {
  return __VU * 100003 + __ITER * 3;
}

function authoringInstanceUpdate(data, index, fixture) {
  const instance = fixture.instances[(__ITER + index) % fixture.instances.length];
  const current = cedar(data, index, 'GET', instance.path, undefined, 'authoring instance update preflight');
  const revision = requireEtag(current, 'authoring instance update preflight');
  if (!revision) return;
  const marker = `${manifest.prefix} authoring ${__VU}-${__ITER}`;
  const values = authoringValues(manifest.terms, authoringValueIndex());
  const body = Object.assign(mutableResponseBody(current), values, { 'schema:description': marker });
  const updated = cedar(data, index, 'PUT', instance.path, body, 'authoring instance PUT', { 'If-Match': revision });
  if (!accepted(updated, [200], 'authoring instance PUT succeeds')) return;
  invariant(updated, 'authoring instance PUT advances exactly one revision',
      result => advancesOneRevision(revision, result));
  // A write answers with the artifact's record rather than its document, so the description is the
  // only submitted value the answer can confirm. The lifecycle operation reads its values back.
  invariant(updated, 'authoring instance PUT returns the submitted description',
      result => result.json()?.['schema:description'] === marker);
}

function authoringInstanceLifecycle(data, index, actor, fixture) {
  const name = `${manifest.prefix} authoring instance ${manifest.runId} ${__VU}-${__ITER}`;
  const body = authoringInstance(churnFixtures.instance, fixture.template.id, name,
      `${manifest.prefix} bounded authoring fixture for ${manifest.runId}`,
      authoringValues(manifest.terms, authoringValueIndex()));
  const created = cedar(data, index, 'POST',
      `/template-instances?folder_id=${encodeURIComponent(actor.rootFolderId)}`, body, 'authoring instance POST');
  if (!accepted(created, [201], 'authoring instance POST succeeds')) return;
  const id = created.json()?.['@id'];
  if (!invariant(created, 'authoring instance POST returns an identifier', () => Boolean(id))) return;
  const path = `/template-instances/${encodeURIComponent(id)}`;
  const current = cedar(data, index, 'GET', path, undefined, 'authoring instance created GET');
  accepted(current, [200], 'authoring instance created GET succeeds');
  invariant(current, 'authoring instance created GET returns the submitted values', result => {
    const stored = result.status === 200 ? result.json() : null;
    return stored?.Disease?.['@id'] === body.Disease['@id'] && stored?.Related?.length === body.Related.length
        && stored?.Count?.['@value'] === body.Count['@value'];
  });
  const deleted = cedar(data, index, 'DELETE', path, undefined, 'authoring instance DELETE',
      { 'If-Match': etag(current) || '*' });
  accepted(deleted, [204], 'authoring instance DELETE succeeds');
  const absent = cedar(data, index, 'GET', path, undefined, 'authoring instance deletion verification',
      {}, resource, [404]);
  accepted(absent, [404], 'authoring instance deletion is durable');
}

function authoringInstanceValidate(data, index, fixture) {
  const instance = fixture.instances[(__ITER + index) % fixture.instances.length];
  const current = cedar(data, index, 'GET', instance.path, undefined, 'authoring instance GET');
  if (!accepted(current, [200], 'authoring instance GET succeeds')) return;
  const report = cedar(data, index, 'POST', '/artifact-validations/instance',
      mutableResponseBody(current), 'authoring instance validation');
  if (!accepted(report, [200], 'authoring instance validation succeeds')) return;
  invariant(report, 'authoring instance validation finds the stored instance valid', result => {
    const verdict = result.json();
    return verdict?.canSave === true && verdict?.isValid === true;
  });
}

// A description edit leaves the definition alone, so the server may apply it in place however many
// instances the template has. It still has to notice every one of them.
function authoringTemplateUpdate(data, index, fixture) {
  const current = cedar(data, index, 'GET', fixture.template.path, undefined,
      'authoring template update preflight');
  const revision = requireEtag(current, 'authoring template update preflight');
  if (!revision) return;
  const marker = `${manifest.prefix} authoring template ${__VU}-${__ITER}`;
  const body = mutableResponseBody(current);
  body['schema:description'] = marker;
  const updated = cedar(data, index, 'PUT', fixture.template.path, body, 'authoring template PUT',
      { 'If-Match': revision });
  if (!accepted(updated, [200], 'authoring template PUT succeeds')) return;
  invariant(updated, 'authoring template PUT advances exactly one revision',
      result => advancesOneRevision(revision, result));
}

// Instances of a template with a pattern, numeric bounds and controlled terms. Every write here
// runs the regular expression, the bounds and one terminology lookup per distinct term.
export function authoring(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  const fixture = authoringFixture(actor);
  switch (scheduledValue(authoringOperations, scheduleSeed, index, __ITER)) {
    case 'instance-read': {
      const instance = fixture.instances[(__ITER + index) % fixture.instances.length];
      const response = cedar(data, index, 'GET', instance.path, undefined, 'authoring instance GET');
      accepted(response, [200], 'authoring instance GET succeeds');
      break;
    }
    case 'instance-update': authoringInstanceUpdate(data, index, fixture); break;
    case 'instance-lifecycle': authoringInstanceLifecycle(data, index, actor, fixture); break;
    case 'instance-validate': authoringInstanceValidate(data, index, fixture); break;
    case 'template-update': authoringTemplateUpdate(data, index, fixture); break;
  }
}

function terminologySource(index) {
  const acronym = scheduledValue(terminologySources, `${scheduleSeed}:source`, index, __ITER);
  const source = manifest.terminology.sources[acronym];
  return { acronym, source, term: source.terms[(__ITER * 7 + index) % source.terms.length] };
}

function ontologyConstraint(acronym) {
  return {
    uri: `https://data.bioontology.org/ontologies/${acronym}`, acronym, numTerms: 0, name: acronym,
  };
}

function terminologyCall(data, index, method, path, body, operation) {
  return cedar(data, index, method, path, body, operation, {}, terminologyServer);
}

function integratedSearch(data, index, acronym, inputText, operation) {
  return terminologyCall(data, index, 'POST', '/bioportal/integrated-search', {
    valueConstraints: { ontologies: [ontologyConstraint(acronym)], branches: [], classes: [], valueSets: [] },
    inputText,
    limit: 25,
    offset: 0,
  }, operation);
}

function termCheck(data, index, term, valueConstraints, operation) {
  const verdict = terminologyCall(data, index, 'POST', '/bioportal/validate-term',
      { termIri: term.iri, valueConstraints }, operation);
  if (!accepted(verdict, [200], `${operation} succeeds`)) return;
  invariant(verdict, `${operation} finds a term of the source permitted`,
      result => result.json()?.status === 'passed');
}

function classPath(acronym, term, suffix = '') {
  return `/bioportal/ontologies/${acronym}/classes/${encodeURIComponent(term.iri)}${suffix}`;
}

// The lookups an author and a save cause, against sources the local store serves. Query text comes
// from the served index, so every lookup matches something.
export function terminology(data) {
  if (!terminologySources.length) fail('the terminology profile found no locally served source');
  const index = (__VU - 1) % manifest.actors.length;
  const { acronym, source, term } = terminologySource(index);
  const operation = scheduledValue(terminologyOperations, scheduleSeed, index, __ITER);
  switch (operation) {
    case 'integrated-exact': {
      const name = `terminology integrated exact ${acronym}`;
      const found = integratedSearch(data, index, acronym, term.label, name);
      if (accepted(found, [200], `${name} succeeds`)) {
        invariant(found, `${name} finds the term it asked for`,
            result => (result.json()?.collection || []).some(entry => entry['@id'] === term.iri));
      }
      break;
    }
    case 'integrated-prefix': {
      const name = `terminology integrated prefix ${acronym}`;
      const found = integratedSearch(data, index, acronym, term.label.slice(0, 4), name);
      if (accepted(found, [200], `${name} succeeds`)) {
        invariant(found, `${name} matches at least one term`,
            result => (result.json()?.collection || []).length > 0);
      }
      break;
    }
    case 'search-scoped':
    case 'search-corpus': {
      const scoped = operation === 'search-scoped';
      const name = scoped ? 'terminology search scoped' : 'terminology search corpus-wide';
      const specific = corpusWideTerms[acronym];
      const found = terminologyCall(data, index, 'POST', '/search', {
        query: scoped ? term.label : specific[(__ITER * 7 + index) % specific.length].label,
        limit: 25,
        offset: 0,
        ...(scoped ? { sources: [{ sourceAcronym: acronym }] } : {}),
      }, name);
      if (accepted(found, [200], `${name} succeeds`) && scoped) {
        invariant(found, `${name} is answered from the local store`,
            result => (result.json()?.sources || []).every(entry => entry.served === 'local'));
      }
      break;
    }
    case 'hierarchy': {
      const found = terminologyCall(data, index, 'GET',
          `/search/hierarchy?source_acronym=${encodeURIComponent(acronym)}&term_iri=${encodeURIComponent(term.iri)}`,
          undefined, 'terminology hierarchy GET');
      if (accepted(found, [200], 'terminology hierarchy GET succeeds')) {
        invariant(found, 'terminology hierarchy GET answers for the source it was asked about',
            result => result.json()?.sourceAcronym === acronym);
      }
      break;
    }
    case 'validate-term':
      termCheck(data, index, term, { ontologies: [ontologyConstraint(acronym)] }, 'terminology term check');
      break;
    case 'validate-branch': {
      const child = source.children[(__ITER * 7 + index) % source.children.length];
      termCheck(data, index, child, {
        branches: [{ source: acronym, acronym, uri: child.parentIri, name: 'branch', maxDepth: 0 }],
      }, 'terminology branch check');
      break;
    }
    case 'class': {
      const found = terminologyCall(data, index, 'GET', classPath(acronym, term), undefined,
          'terminology class GET');
      if (accepted(found, [200], 'terminology class GET succeeds')) {
        invariant(found, 'terminology class GET returns the class it was asked for',
            result => result.json()?.['@id'] === term.iri);
      }
      break;
    }
    case 'children': {
      const parent = source.parents[(__ITER * 7 + index) % source.parents.length];
      const found = terminologyCall(data, index, 'GET', classPath(acronym, parent, '/children'), undefined,
          'terminology children GET');
      if (accepted(found, [200], 'terminology children GET succeeds')) {
        invariant(found, 'terminology children GET lists the children of a class that has some',
            result => (result.json()?.collection || []).length > 0);
      }
      break;
    }
  }
}

// A request with no credential, as an OpenView reader makes it.
function anonymous(url, operation) {
  const response = http.get(url, { tags: { operation, name: operation } });
  recordDuration(operation, response);
  return response;
}

function findingFixture(actor) {
  const fixture = actor.finding;
  if (!fixture?.artifacts || !fixture.openFolder || !fixture.group || !fixture.sharedByPeer) {
    fail(`finding fixture is incomplete for ${actor.username}`);
  }
  return fixture;
}

function findingSearch(data, index, query, operation, predicate, label) {
  const found = cedar(data, index, 'GET', `/search?${query}`, undefined, operation);
  if (!accepted(found, [200], `${operation} succeeds`)) return null;
  if (predicate) invariant(found, `${operation} ${label}`, result => predicate(result.json()));
  return found;
}

const runStartedMs = Date.parse(manifest.createdAt);

// The ways a user finds things: term search at two page sizes, sorted and filtered listings, the
// graph-backed views, deep paging, and what an anonymous reader may open. Nothing here writes.
export function finding(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  const fixture = findingFixture(actor);
  const term = encodeURIComponent(manifest.runId);
  const template = actor.readTemplate;
  const scheduled = scheduledValue(findingOperations, scheduleSeed, index, __ITER);
  switch (scheduled) {
    case 'search-small':
      findingSearch(data, index, `q=${term}&limit=10`, 'finding search of 10',
          body => Array.isArray(body?.resources) && body.resources.length <= 10, 'returns at most one page');
      break;
    case 'search-full':
      findingSearch(data, index, `q=${term}&limit=50`, 'finding search of 50',
          body => Array.isArray(body?.resources) && body.resources.length <= 50, 'returns at most one page');
      break;
    case 'search-sorted':
      findingSearch(data, index,
          `q=${term}&limit=50&sort=-lastUpdatedOnTS&resource_types=template,element,field`,
          'finding sorted search',
          body => (body?.resources || []).every(entry => ['template', 'element', 'field'].includes(entry.resourceType)),
          'returns only the kinds it asked for');
      break;
    case 'search-window':
      findingSearch(data, index,
          `q=${term}&limit=20&modified_after=${encodeURIComponent(new Date(runStartedMs - 60000).toISOString())}`,
          'finding search in a time window', body => Array.isArray(body?.resources), 'returns a page');
      break;
    case 'search-q-fields':
      findingSearch(data, index, `q=${term}&q_fields=name,description&limit=50`,
          'finding search by name and description',
          body => Array.isArray(body?.resources) && body.resources.length <= 50,
          'returns at most one page');
      break;
    case 'search-version-sort':
      findingSearch(data, index, `q=${term}&min_version=0&max_version=1&sort=-version&limit=50`,
          'finding version-ranged search',
          body => Array.isArray(body?.resources)
              && body.resources.every(entry => !['folder', 'instance'].includes(entry.resourceType)),
          'returns versioned artifacts only');
      break;
    case 'search-folders-first':
      findingSearch(data, index,
          `folder_id=${encodeURIComponent(actor.rootFolderId)}&sort=foldersFirst,name&limit=50`,
          'finding folders-first sorted search',
          body => {
            const resources = body?.resources || [];
            let sawNonFolder = false;
            for (const entry of resources) {
              if (entry.resourceType === 'folder') {
                if (sawNonFolder) return false;
              } else {
                sawNonFolder = true;
              }
            }
            return resources.some(entry => entry['@id'] === fixture.corpusFolderId);
          },
          'orders folders ahead of artifacts and lists the corpus folder');
      break;
    case 'search-owned-by-me':
      findingSearch(data, index,
          `q=${term}&sharing=owned-by-me&owned_by=me&created_by=me`
          + `&created_after=${encodeURIComponent(new Date(runStartedMs - 60000).toISOString())}&limit=50`,
          'finding owned-by-me filtered search',
          body => Array.isArray(body?.resources) && body.resources.length > 0
              && body.resources.every(entry => entry.ownedBy === actor.cedarUserId),
          'returns only artifacts owned by the caller');
      break;
    case 'search-shared':
      findingSearch(data, index, 'sharing=shared-with-me&limit=50', 'finding shared-with-me search',
          body => (body?.resources || []).some(entry => entry['@id'] === fixture.sharedByPeer.id),
          'lists the artifact a peer shared');
      break;
    case 'search-shared-descendants':
      findingSearch(data, index, 'sharing=shared-with-me&q=*&sort=-lastUpdatedOnTS&limit=50',
          'finding shared-with-me descendant search',
          body => (body?.resources || []).some(entry => entry['@id'] === fixture.sharedByPeer.id),
          'lists the peer-shared artifact in descendant search');
      break;
    case 'search-open-folder':
      findingSearch(data, index,
          `folder_id=${encodeURIComponent(actor.rootFolderId)}&is_open=true&limit=50`,
          'finding open-in-folder search',
          body => (body?.resources || []).some(entry =>
              entry['@id'] === actor.openViewTemplate.id || entry['@id'] === fixture.openFolder.id),
          'lists open artifacts within the folder subtree');
      break;
    case 'search-datatype':
      findingSearch(data, index,
          `folder_id=${encodeURIComponent(fixture.corpusFolderId)}&datatype=xsd:string&sort=foldersFirst,name&limit=50`,
          'finding datatype filtered search',
          body => Array.isArray(body?.resources) && body.resources.length > 0
              && body.resources.every(entry => entry.resourceType === 'field'),
          'returns text fields inside the corpus folder');
      break;
    case 'search-by-template':
      findingSearch(data, index,
          `is_based_on=${encodeURIComponent(actor.mutableTemplate.id)}&limit=20`, 'finding search by template',
          body => (body?.resources || []).some(entry => entry['@id'] === fixture.artifacts.instance.id),
          'lists the instance of that template');
      break;
    case 'deep-walk': {
      let continuation = 'start';
      for (let page = 0; page < 3 && continuation; page++) {
        const found = cedar(data, index, 'GET',
            `/search-deep?q=${term}&limit=10&continuation=${encodeURIComponent(continuation)}`,
            undefined, 'finding deep search');
        if (!accepted(found, [200], 'finding deep search succeeds')) break;
        continuation = found.json()?.continuation;
      }
      break;
    }
    case 'deep-past-end': {
      const found = cedar(data, index, 'GET',
          `/search-deep?q=${term}&limit=10&offset=50000&sort=name`,
          undefined, 'finding deep search past end');
      if (accepted(found, [200], 'finding deep search past end succeeds')) {
        invariant(found, 'finding deep search past end returns empty page with positive totalCount',
            result => {
              const body = result.json();
              return Array.isArray(body?.resources) && body.resources.length === 0 && (body?.totalCount ?? 0) > 0;
            });
      }
      break;
    }
    case 'term-sources': {
      const response = cedar(data, index, 'GET', '/search/term-sources?limit=50',
          undefined, 'finding term-sources GET');
      if (accepted(response, [200], 'finding term-sources GET succeeds')) {
        invariant(response, 'finding term-sources GET returns a termSources list and count',
            result => Array.isArray(result.json()?.termSources) && typeof result.json()?.totalCount === 'number');
      }
      break;
    }
    case 'contents-sorted': {
      const listed = cedar(data, index, 'GET',
          `/folders/${encodeURIComponent(fixture.corpusFolderId)}/contents?limit=50&sort=-lastUpdatedOnTS`
          + '&resource_types=template,element,field,instance,folder', undefined, 'finding sorted contents');
      if (accepted(listed, [200], 'finding sorted contents succeeds')) {
        invariant(listed, 'finding sorted contents counts the whole folder',
            result => result.json()?.totalCount === fixture.corpusSize);
      }
      break;
    }
    case 'contents-extract': {
      const listed = cedar(data, index, 'GET',
          `/folders/${encodeURIComponent(fixture.corpusFolderId)}/contents-extract?limit=50`
          + `&field_names=${encodeURIComponent('schema:name,pav:lastUpdatedOn')}`, undefined,
          'finding contents extract');
      if (accepted(listed, [200], 'finding contents extract succeeds')) {
        invariant(listed, 'finding contents extract counts the whole folder',
            result => result.json()?.totalCount === fixture.corpusSize);
      }
      break;
    }
    case 'details':
    case 'report':
    case 'versions': {
      const operation = `finding ${scheduled} GET`;
      const response = cedar(data, index, 'GET', `${template.path}/${scheduled}`, undefined, operation);
      accepted(response, [200], `${operation} succeeds`);
      break;
    }
    case 'category-tree': {
      const response = cedar(data, index, 'GET', '/categories/tree', undefined, 'finding category tree GET');
      accepted(response, [200], 'finding category tree GET succeeds');
      break;
    }
    case 'open-artifact': {
      const response = anonymous(
          `${resource}/open/templates/${encodeURIComponent(actor.openViewTemplate.id)}`, 'finding open artifact GET');
      if (accepted(response, [200], 'finding open artifact GET succeeds')) {
        invariant(response, 'finding open artifact GET returns the open template',
            result => result.json()?.['@id'] === actor.openViewTemplate.id);
      }
      break;
    }
    case 'openview-artifact': {
      // Half of these reach the template through the open folder that holds it, which the server
      // has to establish by walking up from the template.
      const target = __ITER % 2 === 0 ? actor.openViewTemplate : fixture.openFolder.template;
      const response = anonymous(`${openViewServer}/templates/${encodeURIComponent(target.id)}`,
          'finding OpenView artifact GET');
      if (accepted(response, [200], 'finding OpenView artifact GET succeeds')) {
        invariant(response, 'finding OpenView artifact GET returns the template',
            result => result.json()?.['@id'] === target.id);
      }
      break;
    }
    case 'openview-folder': {
      const response = anonymous(`${openViewServer}/folders/${encodeURIComponent(fixture.openFolder.id)}`,
          'finding OpenView folder contents');
      if (accepted(response, [200], 'finding OpenView folder contents succeeds')) {
        invariant(response, 'finding OpenView folder contents lists the template inside',
            result => (result.json()?.resources || []).some(entry => entry['@id'] === fixture.openFolder.template.id));
      }
      break;
    }
    case 'membership': {
      const response = cedar(data, index, 'GET', `${fixture.group.path}/membership/me`, undefined,
          'finding group membership GET', {}, groupServer);
      if (accepted(response, [200], 'finding group membership GET succeeds')) {
        invariant(response, 'finding group membership GET reports the group administrator as a member',
            result => result.json()?.member === true && result.json()?.administrator === true);
      }
      break;
    }
  }
}

function lifecycleCommand(data, index, command, body, operation, statuses) {
  const publication = command === 'publish-artifact';
  const response = cedar(data, index, publication ? 'PATCH' : 'POST',
    publication ? `/templates/${encodeURIComponent(body['@id'])}/publication` : `/command/${command}`,
    publication ? {newVersion: body.newVersion} : body, operation,
    publication ? { 'If-Match': '*' } : {});
  return accepted(response, statuses, `${operation} succeeds`) ? response : null;
}

function lifecycleDraftUpdate(data, index, draftId, stage) {
  const path = `/templates/${encodeURIComponent(draftId)}`;
  const current = cedar(data, index, 'GET', path, undefined, `lifecycle ${stage} draft preflight`);
  const revision = requireEtag(current, `lifecycle ${stage} draft preflight`);
  if (!revision) return false;
  const body = mutableResponseBody(current);
  body['schema:description'] = `${manifest.prefix} lifecycle ${stage} draft ${__VU}-${__ITER}`;
  const updated = cedar(data, index, 'PUT', path, body, `lifecycle ${stage} draft PUT`, { 'If-Match': revision });
  return accepted(updated, [200], `lifecycle ${stage} draft PUT succeeds`);
}

// A template's life in one folder: created, filled in twice, published, drafted, edited, published
// and drafted again, copied, and removed with everything else by one recursive deletion. Every step
// after the first publication works on a version chain, which no other profile builds. The folder
// sits under the participant's stamped root, so cleanup finds whatever an interrupted iteration left.
export function lifecycle(data) {
  const index = (__VU - 1) % manifest.actors.length;
  const actor = manifest.actors[index];
  const label = `${manifest.prefix} lifecycle ${manifest.runId} ${__VU}-${__ITER}`;
  const description = `${manifest.prefix} bounded lifecycle fixture for ${manifest.runId}`;

  const folder = cedar(data, index, 'POST', '/folders',
      { folderId: actor.rootFolderId, 'schema:name': label, 'schema:description': description }, 'lifecycle folder POST');
  if (!accepted(folder, [201], 'lifecycle folder POST succeeds')) return;
  const folderId = folder.json()?.['@id'];
  const inFolder = `folder_id=${encodeURIComponent(folderId)}`;

  const templateBody = churnBody('template', actor);
  templateBody['schema:name'] = `${label} template`;
  const created = cedar(data, index, 'POST', `/templates?${inFolder}`, templateBody, 'lifecycle template POST');
  if (!accepted(created, [201], 'lifecycle template POST succeeds')) return;
  const firstId = created.json()?.['@id'];

  for (let number = 1; number <= 2; number++) {
    const instanceBody = churnBody('instance', actor);
    instanceBody['schema:isBasedOn'] = firstId;
    instanceBody['schema:name'] = `${label} instance ${number}`;
    const instance = cedar(data, index, 'POST', `/template-instances?${inFolder}`, instanceBody,
        'lifecycle instance POST');
    if (!accepted(instance, [201], 'lifecycle instance POST succeeds')) return;
  }

  if (!lifecycleCommand(data, index, 'publish-artifact', { '@id': firstId, newVersion: '1.0.0' },
      'lifecycle first publish', [200])) return;
  const firstDraft = lifecycleCommand(data, index, 'create-draft-artifact',
      { '@id': firstId, folderId, newVersion: '1.1.0', propagateSharing: false }, 'lifecycle first draft', [201]);
  const secondId = firstDraft?.json()?.['@id'];
  if (!secondId || !lifecycleDraftUpdate(data, index, secondId, 'first')) return;

  if (!lifecycleCommand(data, index, 'publish-artifact', { '@id': secondId, newVersion: '1.1.0' },
      'lifecycle second publish', [200])) return;
  const secondDraft = lifecycleCommand(data, index, 'create-draft-artifact',
      { '@id': secondId, folderId, newVersion: '1.2.0', propagateSharing: false }, 'lifecycle second draft', [201]);
  const thirdId = secondDraft?.json()?.['@id'];
  if (!thirdId || !lifecycleDraftUpdate(data, index, thirdId, 'second')) return;

  const versions = cedar(data, index, 'GET', `/templates/${encodeURIComponent(thirdId)}/versions`, undefined,
      'lifecycle versions GET');
  let complete = accepted(versions, [200], 'lifecycle versions GET succeeds')
      && invariant(versions, 'lifecycle versions GET lists the three versions, newest first', result => {
        const listing = result.json();
        return listing?.totalCount === 3 && listing.resources?.[0]?.['@id'] === thirdId;
      });

  const copy = lifecycleCommand(data, index, 'copy-artifact-to-folder',
      { '@id': thirdId, targetFolderId: folderId, nameTemplate: `${label} copy` }, 'lifecycle copy', [201]);
  complete = Boolean(copy) && complete;

  const deletionPath = `/folders/${encodeURIComponent(folderId)}/deletion`;
  const plan = cedar(data, index, 'GET', deletionPath, undefined, 'lifecycle deletion inventory GET');
  if (!accepted(plan, [200], 'lifecycle deletion inventory GET succeeds')) return;
  const inventory = plan.json();
  complete = invariant(plan, 'lifecycle deletion inventory GET counts everything the iteration made', () =>
      inventory?.allowed === true && inventory.counts?.folder === 1
      && inventory.counts?.template === (copy ? 4 : 3) && inventory.counts?.instance === 2) && complete;
  const deleted = cedar(data, index, 'POST', deletionPath, { token: inventory?.token },
      'lifecycle recursive deletion');
  if (!accepted(deleted, [200], 'lifecycle recursive deletion succeeds')) return;
  complete = invariant(deleted, 'lifecycle recursive deletion completes with nothing remaining',
      result => result.json()?.status === 'completed' && result.json()?.remaining === 0) && complete;
  const absent = cedar(data, index, 'GET', `/folders/${encodeURIComponent(folderId)}`, undefined,
      'lifecycle deletion verification', {}, resource, [404]);
  complete = accepted(absent, [404], 'lifecycle recursive deletion is durable') && complete;
  if (complete) lifecycleCompleted.add(1);
}

export function booleanCycle(data) {
  // One writer per specimen. The stamped root sweep recovers a field interrupted before DELETE.
  const index = __VU - 1;
  const fixture = manifest.actors[index].boolean;
  const created = cedarText(data, index, 'POST', fixture.createPath, fixture.fieldYaml, 'application/yaml',
      'boolean field POST');
  if (!accepted(created, [201], 'create Boolean field')
      || !invariant(created, 'resolve Boolean binding and retain No',
          response => !!etag(response) && resolvedBoolean(response.json(), fixture.pin))) return;
  const fieldPath = '/template-fields/' + encodeURIComponent(created.json()['@id']);
  const removed = cedar(data, index, 'DELETE', fieldPath, undefined, 'boolean field DELETE',
      { 'If-Match': etag(created) });
  if (!accepted(removed, [200, 204], 'delete timed Boolean field')) return;

  const current = cedar(data, index, 'GET', fixture.path, undefined, 'boolean instance GET');
  const revision = requireEtag(current, 'read repeated Booleans');
  const cycle = [true, false, null];
  if (!revision || !invariant(current, 'previous answer persisted',
      response => matchesSpecimen(response.json(), fixture, cycle[__ITER % 3]))) return;
  const body = mutableResponseBody(current);
  const next = cycle[(__ITER + 1) % 3];
  body.Frozen[1]['@value'] = next;
  const updated = cedar(data, index, 'PUT', fixture.path, body, 'boolean instance PUT', { 'If-Match': revision });
  if (!accepted(updated, [200], 'replace middle Boolean')) return;
  const saved = cedar(data, index, 'GET', fixture.path, undefined, 'boolean readback GET');
  if (!accepted(saved, [200], 'read updated specimen')
      || !invariant(saved, 'middle answer changed and both No answers survived',
          response => matchesSpecimen(response.json(), fixture, next))) return;
  const matches = cedar(data, index, 'GET', fixture.searchPath, undefined, 'boolean search No GET');
  if (accepted(matches, [200], 'search for No')
      && invariant(matches, 'repeated No answers identify a single specimen',
          response => exactNoMatch(response.json(), fixture.id))) booleanCycles.add(1);
  sleep(0.2);
}

// Reads of one published value constraint and one text field bound to it, both owned by the first
// participant. The owner must see the definition's identifier, name, published status and exact
// version, and the field must pin that version and carry its rules materialized. The second
// participant, an authenticated user with no grant, must be refused both without the refusal
// naming either. Each VU pauses between reads, so the profile stays a bounded probe.
export function valueConstraints(data) {
  const fixture = manifest.valueConstraints;
  if (!fixture?.constraint?.path || !fixture.field?.path) {
    fail('value-constraints fixtures are missing from the manifest');
  }
  const { constraint, field, ownerIndex, outsiderIndex } = fixture;
  const operation = scheduledValue(valueConstraintOperations, scheduleSeed, __VU - 1, __ITER);
  switch (operation) {
    case 'definition': {
      const response = cedar(data, ownerIndex, 'GET', constraint.path, undefined, 'value-constraints definition GET');
      if (accepted(response, [200], 'value-constraints definition GET succeeds')
          && invariant(response, 'value-constraints definition GET returns the published version',
              result => isPublishedDefinition(result.json(), constraint))) {
        valueConstraintReadsCompleted.add(1, { kind: 'definition' });
      }
      break;
    }
    case 'definition-yaml': {
      const response = cedar(data, ownerIndex, 'GET', constraint.path, undefined,
          'value-constraints definition YAML GET', { Accept: 'application/yaml' });
      if (accepted(response, [200], 'value-constraints definition YAML GET succeeds')
          && invariant(response, 'value-constraints definition YAML GET returns the published version',
              result => isPublishedDefinitionYaml(result.body, constraint))) {
        valueConstraintReadsCompleted.add(1, { kind: 'definition-yaml' });
      }
      break;
    }
    case 'field': {
      const response = cedar(data, ownerIndex, 'GET', field.path, undefined, 'value-constraints field GET');
      if (accepted(response, [200], 'value-constraints field GET succeeds')
          && invariant(response, 'value-constraints field GET pins the version and carries its rules',
              result => isBoundField(result.json(), field, constraint))) {
        valueConstraintReadsCompleted.add(1, { kind: 'field' });
      }
      break;
    }
    case 'references': {
      const response = cedar(data, ownerIndex, 'GET', `${constraint.path}/references`, undefined,
          'value-constraints references GET');
      if (accepted(response, [200], 'value-constraints references GET succeeds')
          && invariant(response, 'value-constraints references GET lists the bound field',
              result => isReferencesListing(result.json(), field))) {
        valueConstraintReadsCompleted.add(1, { kind: 'references' });
      }
      break;
    }
    case 'denied-definition':
    case 'denied-field':
    case 'denied-references': {
      const kind = operation === 'denied-field' ? 'field'
          : operation === 'denied-references' ? 'references' : 'definition';
      const target = kind === 'field' ? field : constraint;
      const path = kind === 'references' ? `${constraint.path}/references` : target.path;
      const response = cedar(data, outsiderIndex, 'GET', path, undefined,
          `value-constraints denied ${kind} GET`, {}, resource, [403, 404]);
      if (invariant(response, `value-constraints unrelated user is refused the ${kind}`,
          result => result.status === 403 || result.status === 404)
          && invariant(response, `value-constraints refusal of the ${kind} discloses nothing`,
              result => !refusalDiscloses(result.body, target, [constraint, field]))) {
        valueConstraintRefusalsCompleted.add(1, { kind });
      }
      break;
    }
    default:
      fail(`unknown value-constraints operation ${operation}`);
  }
  sleep(0.5);
}

// Deterministic bounded contention on synthetic disposable draft value constraints. Each round
// reads its own disposable draft as the owner, fires `valueConstraintWriters` concurrent
// conditional PUTs with the same If-Match ETag and distinct synthetic markers, verifies exactly
// one 200 winner and N-1 412 stale refusals, verifies owner readback matches the winning write
// without loser bleed, and confirms the unrelated second identity remains denied on both GET and
// conditional PUT without disclosing draft details or winning markers.
export function valueConstraintsContention(data) {
  const fixture = manifest.valueConstraintContention;
  if (!fixture?.drafts?.length) {
    fail('value-constraints-contention fixtures are missing from the manifest');
  }
  const round = __ITER;
  const draft = fixture.drafts[round];
  if (!draft?.path) {
    fail(`value-constraints-contention draft is missing for round ${round + 1}`);
  }
  const { ownerIndex, outsiderIndex, drafts } = fixture;

  const current = cedar(data, ownerIndex, 'GET', draft.path, undefined,
      'value-constraints-contention draft GET');
  const revision = requireEtag(current, 'value-constraints-contention draft preflight');
  if (!revision) return;
  if (!invariant(current, 'value-constraints-contention preflight returns the disposable draft',
      result => isDraftDefinition(result.json(), draft))) {
    return;
  }

  const markers = Array.from({ length: valueConstraintWriters }, (_, writerIndex) =>
    valueConstraintContentionMarker(manifest.prefix, scheduleSeed, round + 1, writerIndex + 1));
  const operations = Array(valueConstraintWriters).fill('value-constraints-contention draft PUT');
  const requests = markers.map(marker => {
    const body = mutableResponseBody(current);
    body['schema:description'] = marker;
    return batchRequest(data, ownerIndex, 'PUT', resource, draft.path, body,
        'value-constraints-contention draft PUT', revision, { expected: [200, 412] });
  });
  const responses = executeBatch(requests, operations);
  const attempts = responses.map((response, writerIndex) => {
    let parsed = null;
    try { parsed = response.status === 200 ? response.json() : null; } catch { parsed = null; }
    return {
      writerIndex,
      marker: markers[writerIndex],
      status: response.status,
      etag: etag(response),
      body: parsed,
    };
  });
  const batchVerdict = evaluateContentionBatch(attempts, revision, draft);
  if (batchVerdict.winnerCount > 0) valueConstraintContentionWinners.add(batchVerdict.winnerCount);
  if (batchVerdict.staleCount > 0) valueConstraintContentionStaleRefusals.add(batchVerdict.staleCount);

  let roundOk = true;
  roundOk = invariant(responses, 'value-constraints-contention batch has exactly one winner',
      () => batchVerdict.exactlyOneWinner) && roundOk;
  roundOk = invariant(responses, 'value-constraints-contention batch refuses every stale write with 412',
      () => batchVerdict.allLosersStale && batchVerdict.noUnexpectedStatuses) && roundOk;
  roundOk = invariant(responses, 'value-constraints-contention winner advances revision by one',
      () => batchVerdict.winnerAdvancesOneRevision) && roundOk;
  roundOk = invariant(responses, 'value-constraints-contention winner returns its submitted draft state',
      () => batchVerdict.winnerMatchesSubmitted) && roundOk;
  unexpectedResponses.add(!batchVerdict.noUnexpectedStatuses, { operation: 'value-constraints-contention draft PUT' });
  if (!batchVerdict.winner) return;

  const readback = cedar(data, ownerIndex, 'GET', draft.path, undefined,
      'value-constraints-contention readback GET');
  const readbackAccepted = accepted(readback, [200], 'value-constraints-contention readback GET succeeds');
  let readbackBody = null;
  try { readbackBody = readback.status === 200 ? readback.json() : null; } catch { readbackBody = null; }
  const readbackVerdict = evaluateContentionReadback(
      { status: readback.status, etag: etag(readback), body: readbackBody },
      revision, batchVerdict.winner, draft, batchVerdict.losingMarkers);
  roundOk = readbackAccepted && roundOk;
  roundOk = invariant(readback, 'value-constraints-contention readback matches winner revision and advances once',
      () => readbackVerdict.etagMatchesWinner && readbackVerdict.advancesOneRevision) && roundOk;
  roundOk = invariant(readback, 'value-constraints-contention readback matches winning state without loser bleed',
      () => readbackVerdict.matchesWinnerBody && readbackVerdict.noLoserState) && roundOk;

  const deniedRead = cedar(data, outsiderIndex, 'GET', draft.path, undefined,
      'value-constraints-contention denied GET', {}, resource, [403, 404]);
  const deniedReadVerdict = evaluateDeniedIdentity(
      { status: deniedRead.status, text: deniedRead.body }, draft, drafts, markers);
  roundOk = invariant(deniedRead, 'value-constraints-contention second identity is still denied GET',
      () => deniedReadVerdict.refused) && roundOk;
  roundOk = invariant(deniedRead, 'value-constraints-contention denied GET discloses nothing',
      () => deniedReadVerdict.noDisclosure) && roundOk;
  if (deniedReadVerdict.ok) valueConstraintContentionDeniedReads.add(1);

  const outsiderBody = mutableResponseBody(current);
  const outsiderMarker = valueConstraintContentionMarker(manifest.prefix, scheduleSeed, round + 1, 'outsider');
  outsiderBody['schema:description'] = outsiderMarker;
  const deniedWrite = cedar(data, outsiderIndex, 'PUT', draft.path, outsiderBody,
      'value-constraints-contention denied PUT',
      { 'If-Match': batchVerdict.winner.etag || revision }, resource, [403, 404]);
  const deniedWriteVerdict = evaluateDeniedIdentity(
      { status: deniedWrite.status, text: deniedWrite.body }, draft, drafts, markers);
  roundOk = invariant(deniedWrite, 'value-constraints-contention second identity is still denied PUT',
      () => deniedWriteVerdict.refused) && roundOk;
  roundOk = invariant(deniedWrite, 'value-constraints-contention denied PUT discloses nothing',
      () => deniedWriteVerdict.noDisclosure) && roundOk;
  if (deniedWriteVerdict.ok) valueConstraintContentionDeniedWrites.add(1);

  if (roundOk && batchVerdict.ok && readbackVerdict.ok && deniedReadVerdict.ok && deniedWriteVerdict.ok) {
    valueConstraintContentionRoundsCompleted.add(1);
  }
}

export function handleSummary(data) {
  const output = __ENV.CEDAR_PERF_SUMMARY || 'k6-summary.json';
  const checks = data.metrics.checks?.values?.rate;
  const p95 = data.metrics.cedar_operation_duration?.values?.['p(95)'];
  const slowest = Object.entries(data.metrics)
      .filter(([name, metric]) => name.startsWith('cedar_route_') && metric.values?.['p(95)'] !== undefined)
      .map(([name, metric]) => ({
        name: name.replace(/^cedar_route_|_duration$/g, ''),
        p95: metric.values['p(95)'],
        max: metric.values.max,
      }))
      .sort((left, right) => right.p95 - left.p95)
      .slice(0, 8)
      .map(route => `  ${route.name}: p95 ${route.p95.toFixed(1)} ms, max ${route.max.toFixed(1)} ms`)
      .join('\n');
  const component = name => {
    const values = data.metrics[name]?.values;
    if (!values) return undefined;
    return `p95 ${values['p(95)'].toFixed(1)} ms, p99 ${values['p(99)'].toFixed(1)} ms, max ${values.max.toFixed(1)} ms`;
  };
  const waiting = component('cedar_operation_waiting');
  const blocked = component('cedar_operation_blocked');
  data.cedar = {
    profile,
    scheduleSeed,
    users: manifest.actors.length,
    vus: configuredVus,
  };
  return {
    [output]: JSON.stringify(data, null, 2),
    stdout: `\nCEDAR REST ${profile}: checks ${checks === undefined ? 'n/a' : (checks * 100).toFixed(2) + '%'}, HTTP p95 ${p95 === undefined ? 'n/a' : p95.toFixed(1) + ' ms'}, seed ${scheduleSeed}\n${waiting ? `Server wait: ${waiting}\n` : ''}${blocked ? `Client blocked: ${blocked}\n` : ''}${slowest ? `Slowest routes:\n${slowest}\n` : ''}`,
  };
}

import {PERMISSION_STAGES} from './recovery-definitions.mjs';
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {APPS, PROFILES, REGIONS, profile, requiredStates, unmatchedRegions} from './catalog.mjs';
import {collectorFor} from './run.mjs';
import {FixtureLedger} from './lifecycle.mjs';
import {collectRecoveryWorkflows} from './recovery-workflows.mjs';
import {collectPublicationFailures, collectPublicationWorkflows} from './publication-workflows.mjs';
import {collectResourceBoundaries} from './resource-boundaries.mjs';
import {recoveryFixture} from '../recovery-helpers.mjs';
import {diseaseRecord} from '../metadata-journey-fixtures.mjs';
import {CORPUS_TEMPLATES, corpusPath} from './fixtures.mjs';
import {mkdtemp, mkdir, writeFile, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {dirname, join} from 'node:path';

// A browser stand-in that absorbs every call and is never thenable, so a collector's top-level
// sequence runs without a stack. Each recorded operation is skipped: this checks which states a
// collector records, not whether the product behaves. An evaluation answers as an unobstructed,
// enabled control, which is what the displayed-position pointer asks.
const hitTarget = {x: 0, y: 0, belongs: true, disabled: false, label: 'stand-in', receiver: 'BUTTON'};
function inert() {
  return new Proxy(function () {}, {
    get: (_, key) => key === 'then' ? undefined : key === Symbol.toPrimitive ? () => ''
      : key === 'evaluate' ? async () => hitTarget : inert(),
    apply: () => inert(),
  });
}

// Keep the earlier capture's folders in the same home. A fresh ID alone cannot create a
// second folder with the same name under that parent.
function reviewStore({conflict = false} = {}) {
  const objects = new Map();
  let serial = 0;
  function session() {
    const persisted = new Set();
    const ledger = new FixtureLedger({
      mint: collection => `https://repo.test/${collection}/00000000-0000-4000-8000-${String(++serial).padStart(12, '0')}`,
      persist: async () => {for (const {id} of ledger.fixtures) persisted.add(id);},
      checkPreferences: false,
      request: async (method, path, body, options) => {
        const id = decodeURIComponent(path.split('?')[0].split('/').at(-1));
        if (method === 'GET') return objects.has(id) ? {status: 200, headers: new Headers({etag: id})} : {status: 404};
        assert(persisted.has(id), 'journal each identity before writing');
        if (method === 'DELETE') {
          assert.equal(options.headers['If-Match'], id);
          assert(objects.delete(id));
          return {status: 204};
        }
        assert.equal(method, 'PUT');
        assert.equal(body['@id'], id);
        if (path.startsWith('/folders/')) {
          if (conflict) objects.set('foreign', {...body, '@id': 'foreign'});
          if ([...objects.values()].some(other =>
            other.folderId === body.folderId && other['schema:name'] === body['schema:name']))
            return {status: 409, body: {duplicate: body['schema:name']}};
        }
        objects.set(id, body);
        return {status: 201};
      },
    });
    return {ledger, put: ledger.put.bind(ledger), page: inert(), user: {profile: {homeFolderId: 'home'}},
      otherUser: {profile: {}}, expectedNetworkFailures: new Set(), states: []};
  }
  return {objects, session};
}

for (const scenario of ['designer', 'metadata-editor', 'publication refusals', 'publication chain', 'resource boundaries']) {
  test(`${scenario} folder writes stay isolated across captures and widths`, async () => {
    const store = reviewStore(), first = store.session(), next = store.session();
    const record = async () => {}; // Skip UI actions, including authentication and ownership changes.
    for (const session of [first, next]) {
      if (scenario === 'publication chain') await collectPublicationWorkflows(session, record);
      else if (scenario === 'resource boundaries') await collectResourceBoundaries(session, record);
      else if (scenario === 'publication refusals') await collectPublicationFailures(session, record, async args => {
        assert.match(args.name, /^UI review version refusal (1440|375)$/);
        const template = args.name + ' published template';
        const result = await diseaseRecord(args, 'publication', {template});
        assert.equal(store.objects.get(result.templateId)['schema:name'], template);
      });
      else await collectRecoveryWorkflows(session, record, scenario, {
        dashboardTransition: async () => {},
        openingJourney: async args => {
          assert.match(args.name, new RegExp(`^UI review pilot ${scenario} recovery (1440|375)$`));
          const result = await recoveryFixture(args, args.kinds[0], 'opening permissions', {open: false});
          assert.equal(store.objects.get(result.id)['schema:name'], args.name + ' opening permissions');
        },
      });
      const folders = session.ledger.fixtures.filter(f => f.collection === 'folders').map(({id}) => store.objects.get(id));
      const roots = folders.filter(body => body.folderId === 'home').map(body => body['schema:name']);
      for (const child of folders.filter(body => body.folderId !== 'home'))
        assert.equal(child['schema:name'], 'UI review referenced templates');
      for (const width of [1440, 375]) {
        const names = roots.filter(name => name.split(' ').includes(String(width)));
        assert.equal(names.length, scenario === 'resource boundaries' ? 2 : 1);
        for (const name of names) assert.match(name, /^UI review /);
      }
    }
    for (const {ledger} of [next, first]) {
      await ledger.close();
      assert.deepEqual(ledger.cleanupErrors, []);
      assert.deepEqual(ledger.cleanup.map(row => [row.id, row.deleteStatus, row.getStatus]),
        ledger.fixtures.toReversed().map(({id}) => [id, 204, 404]));
      if (ledger === next.ledger) assert.deepEqual([...store.objects.keys()], first.ledger.fixtures.map(f => f.id));
    }
    assert.equal(store.objects.size, 0);
  });
}

test('a duplicate folder name still fails the journey without adopting or deleting the other folder', async () => {
  const store = reviewStore({conflict: true}), session = store.session();
  await assert.rejects(collectPublicationFailures(session, async () => {}, args => diseaseRecord(args, 'publication')),
    /Fixture folders create returned 409/);
  await session.ledger.close();
  assert.deepEqual(session.ledger.cleanupErrors, []);
  assert.equal(session.ledger.fixtures.length, 1);
  assert.equal(session.ledger.cleanup[0].getStatus, 404);
  assert.deepEqual([...store.objects.keys()], ['foreign']);
});

async function dryRun(app, profileName = 'chromium', capturedStates = [], failAt = null) {
  let minted = 0;
  const recorded = [];
  const recoveryNames=new Set();
  const checkFixtureName = (journey, name) => {
    assert.ok(name, journey + ': a folder name is required');
    const key = journey + '/' + name;
    assert(!recoveryNames.has(key), journey + ': desktop and phone fixtures must use different names');
    recoveryNames.add(key);
  };
  const session = {
    page: inert(), base: 'https://ui-review.test', user: {profile: {homeFolderId: 'https://repo.test/folders/home'}},
    otherUser: {profile: {firstName: 'Test', lastName: 'User 2'}},
    groups:{create:async()=>({id:'https://repo.test/groups/owned',name:'Temporary group'}),call:async()=>({status:200,body:{}})},
    keys:{create:async()=>({description:'Temporary key'})},
    categories:{create:async label=>({id:'https://repo.test/categories/owned',name:label})},
    ledger:{mint:collection=>`https://repo.test/${collection}/${++minted}`,register:async()=>{}},
    actions: [], expectedNetworkFailures: new Set(), states: capturedStates,
    flush: async () => {}, login: async () => {}, openNew: async () => {}, ready: async () => {},
    addField: async () => {}, action: async () => {}, capture: async () => {},
    put: async collection => `https://repo.test/${collection}/${++minted}`,
    defaultFontSize: profile(profileName).defaultFontSize, setDefaultFontSize: async () => {}, touch: !!profile(profileName).context.hasTouch,
    request: async () => ({status: 200, body: {}, headers: new Headers({etag: '"stand-in"'})}),
    anonymousRead: async () => ({status: 200}),
  };
  const record = async id => {
    if (id === failAt) throw new Error('Deliberate collector failure');
    recorded.push(id); capturedStates.push({id});
  };
  record.failure = () => {};
  await (await collectorFor(app))(session, record, {constraintFixtures: async () => ({}), dashboardTransition:action=>action(),openingJourney:async({checkpoint,page,kinds,name})=>{
    checkFixtureName('opening', name);
    for(const stage of PERMISSION_STAGES)await checkpoint(`permission-${kinds[0]}-${stage}`,page);
  },publicationJourney:async({checkpoint,name})=>{
    checkFixtureName('publication', name);
    // This dry run checks the capture/catalog contract; the live shared journey proves behavior.
    for(const state of ['publication-refused','publication-recovered','draft-creation-refused','draft-creation-recovered'])await checkpoint(state);
  }});
  return recorded;
}

test('every collector records exactly its catalog states, once each', async t => {
  // Fixtures read corpus templates from a sibling checkout; stand in for them with empty templates.
  const home = await mkdtemp(join(tmpdir(), 'ui-review-dry-run-')), previous = process.env.CEDAR_HOME;
  t.after(async () => {process.env.CEDAR_HOME = previous; await rm(home, {recursive: true, force: true});});
  process.env.CEDAR_HOME = home;
  for (const number of Object.values(CORPUS_TEMPLATES)) {
    await mkdir(dirname(corpusPath(number)), {recursive: true});
    await writeFile(corpusPath(number), JSON.stringify({properties: {}}));
  }
  for (const profileName of Object.keys(PROFILES)) for (const app of APPS) {
    const recorded = await dryRun(app, profileName);
    assert.equal(new Set(recorded).size, recorded.length, `${app} (${profileName}): a state is recorded twice`);
    assert.deepEqual([...recorded].sort(), [...requiredStates(app, profileName)].sort(), `${app} (${profileName}): collector and catalog differ`);
  }
  for (const failed of ['single', 'term-picker-open-1440', 'preferences-modal']) {
    const designer = await dryRun('designer', 'chromium', [], failed);
    assert(designer.includes('missing-template'), failed + ': independent error screen');
    if (failed !== 'preferences-modal') assert(designer.includes('preferences-modal'), failed + ': independent settings');
    if (failed === 'single') assert(designer.includes('type-text-preview'), 'fresh field-type fixture');
  }
  const rootElement = await dryRun('designer', 'chromium', [], 'root-element-saved-1440');
  assert(!rootElement.includes('root-element-reopened-1440'), 'a failed element save cannot establish reopen coverage');
  for (const id of ['root-element-empty-375', 'root-element-reopened-375', 'text-200-375']) assert(rootElement.includes(id), id);
  const workspace = await dryRun('workspace', 'chromium', [], 'rename-conflict-1440');
  for (const id of ['description-editing-1440', 'profile-1440', 'privacy-375', 'text-200-375']) assert(workspace.includes(id), id);
  for (const failed of ['group-member-added-1440', 'draft-created-1440']) {
    const states=await dryRun('workspace','chromium',[],failed);
    assert(!states.includes(failed.startsWith('group-')?'group-administrator-confirmation-1440':'draft-version-chain-1440'));
    for(const id of ['group-selected-375','draft-version-chain-375','text-200-375'])assert(states.includes(id),id);
  }
  const refused = await dryRun('workspace','chromium',[],'publication-refused-1440');
  assert(!refused.includes('publication-recovered-1440'), 'a failed shared checkpoint stops its dependent journey');
  for(const id of ['publication-refused-375','draft-creation-recovered-375','text-200-375'])assert(refused.includes(id),id);
  const permission=await dryRun('designer','chromium',[],'permission-template-read-only-1440');
  assert(!permission.includes('permission-template-granted-1440'));
  assert(permission.includes('permission-template-saved-375'));
  const metadata = await dryRun('metadata-editor', 'chromium', [], 'type-temporal-1440');
  for (const id of ['list-too-short-1440', 'readonly-link-1440', 'save-conflict-375', 'text-200-375']) assert(metadata.includes(id), id);
  const richStates=[];
  const rich=await dryRun('metadata-editor','chromium',richStates,'rich-multiselect-open-1440');
  assert(!rich.includes('rich-validation-1440'), 'dependent interaction steps remain unreached');
  for(const id of ['rich-term-selected-1440','rich-attribute-readonly-1440','rich-populated-text-375','rich-validation-corrected-375','text-200-375'])assert(rich.includes(id),id);
  assert(richStates.find(s=>s.id==='rich-populated-image-375').relatedStates.includes('rich-readonly-image-375'));
  assert(richStates.find(s=>s.id==='rich-term-selected-375').relatedStates.includes('rich-term-suggestions-375'));
  const openview = await dryRun('openview', 'chromium', [], 'template-1440');
  assert(!openview.includes('template-end-1440'), 'dependent states are skipped');
  for (const id of ['template-768', 'folder-preview-1440', 'loading-375']) assert(openview.includes(id), id);
});

test('every application declares the regions its capture must find', () => {
  assert.deepEqual(Object.keys(REGIONS).sort(), [...APPS].sort());
  for (const app of APPS) {
    assert.ok(REGIONS[app].length, `${app}: no regions`);
    assert.equal(new Set(REGIONS[app]).size, REGIONS[app].length, `${app}: duplicate region selector`);
  }
});

test('Designer retains overlapping follow-ups and links scrolled Configuration evidence', async () => {
  const states = [];
  await dryRun('designer', 'chromium', states);
  const related = id => states.find(state => state.id === id).relatedStates;
  assert.ok(related('keyboard').includes('nested-creation-keyboard-open'));
  assert.ok(related('keyboard').includes('disabled-move-checked'));
  assert.ok(related('nested').includes('nested-creation-idle'));
  assert.ok(related('nested').includes('nested-activation-checked'));
  assert.ok(related('width-375').includes('configuration-end-375'));
  assert.ok(related('both-panels-768').includes('configuration-end-768'));
  assert.ok(related('both-panels-multiple-1100').includes('multiple-1100-creation-keyboard-open'));
  assert.ok(related('type-pfas').includes('type-pfas-configuration-end'));
  assert.ok(related('type-doi').includes('type-doi-configuration-end'));
  assert.ok(related('type-page-break').includes('type-page-break-configuration-end'));
  assert.ok(related('both-panels-900').includes('configuration-end-900'));
  assert.ok(related('multiple-1100-creation-keyboard-open').includes('multiple-1100-creation-page-break-reached'));
  assert.ok(related('type-controlled-terms-preview').includes('overview-selection-header-reached'));
  assert.ok(related('term-picker-open-375').includes('term-picker-initial-feedback-375'));
  assert.ok(related('term-picker-ontologies-375').includes('term-picker-ontologies-release-last-375'));
  assert.ok(related('term-picker-ontologies-375').includes('term-picker-search-restored-375'));
  assert.ok(related('attribute-value-readonly-checked').includes('attribute-value-keyboard-focus'));
  for (const state of states) {
    assert.equal(new Set(state.relatedStates).size, state.relatedStates?.length ?? 0);
    assert.ok(!state.relatedStates?.includes(state.id));
  }
});

test('a region selector that matches in no state is reported', () => {
  const [first, ...rest] = REGIONS.workspace;
  assert.deepEqual(unmatchedRegions('workspace', [{regionsMatched: rest}, {regionsMatched: []}]), [first]);
  assert.deepEqual(unmatchedRegions('workspace', [{regionsMatched: [first]}, {regionsMatched: rest}]), []);
  assert.deepEqual(unmatchedRegions('workspace', []), REGIONS.workspace);
});

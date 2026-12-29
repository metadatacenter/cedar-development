import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {artifactBody, call, enc, poll} from '../rest/lib.mjs';
import {awaitPickerCandidate, bindingCard, draftSuccessor, pickerCandidate, publishSuccessor,
  seedBoundField, seedPublishedDefinition, shownBinding, VERSION, YAML} from '../value-constraint-fixtures.mjs';
import {branchDefinitionYaml, composedDefinitionYaml, controlledBindingYaml, TERMS} from '../value-constraint-composition.mjs';
import {PAIRED_WIDTHS} from './catalog.mjs';
import {makeOpen} from './fixtures.mjs';
import {folderPage, selectWorkspaceRow} from './interactions.mjs';
import {captureJourney} from './journeys.mjs';

const expect = (what, response, status) => {
  assert.equal(response.status, status, what + ' returned ' + response.status + ' ' + (response.body?.message ?? ''));
  return response;
};

// Give every write a cleanup identity before sending it, including the successor draft.
async function fixtures(session, app) {
  const {ledger, user, request} = session;
  const tag = randomUUID().slice(0, 8);
  const folderId = await session.put('folders', {folderId: user.profile.homeFolderId,
    'schema:name': 'UI review constraints ' + tag, 'schema:description': 'Temporary independent UI review'});
  const create = async (collection, path, body, contentType) => {
    const id = ledger.mint(collection);
    await ledger.register(collection, id);
    const response = path === '/command/create-draft-artifact'
      ? await request('POST', path, {...body, draftId: id})
      : await request('PUT', '/' + collection + '/' + enc(id) + '?folder_id=' + enc(folderId),
        body + 'id: ' + id + '\nmodelVersion: 1.7.0\nstatus: draft\nversion: 0.0.1\n', {contentType});
    expect('Create ' + collection, response, 201);
    assert.equal(response.body['@id'], id);
    return response;
  };
  const publishCoded = async (label, yaml) => {
    const draft = await create('value-constraints', null, yaml, YAML);
    const id = draft.body['@id'];
    expect('Publish ' + label, await request('PATCH', '/value-constraints/' + enc(id) + '/publication',
      {newVersion: VERSION}, {headers: {'If-Match': draft.headers.get('etag')}}), 200);
    return id;
  };
  const name = 'Sample code ' + tag;
  const options = {folderId, create, call, auth: user.auth, enc, ok: assert.ok, expect};
  if (app === 'workspace' || app === 'field-designer') {
    const names = {constraint: name, field: 'Specimen identifier'};
    const {constraintId, fieldId} = await seedBoundField({...options, names});
    const baseId = await publishCoded('base branch constraint', branchDefinitionYaml('Capillary base ' + tag, TERMS.capillary));
    const composedId = await publishCoded('composed coded constraint', composedDefinitionYaml('Composed anomalies ' + tag, baseId));
    if (app === 'workspace') return {folderId, constraintId, fieldId, baseId, composedId, names};
    const successorId = await draftSuccessor({...options, sourceId: constraintId});
    await publishSuccessor({...options, sourceId: constraintId, successorId});
    const emptyId = await session.put('template-fields', artifactBody('field', 'New identifier'), folderId);
    const composedField = await create('template-fields', null, controlledBindingYaml('Vascular anomaly', composedId), YAML);
    const search = 'Participant code ' + tag;
    const candidate = await seedPublishedDefinition({...options, name: search});
    await awaitPickerCandidate({...options, name: search, constraintId: candidate, poll});
    return {name, emptyId, fieldId, composedFieldId: composedField.body['@id'], search};
  }
  const constraintId = await seedPublishedDefinition({...options, name});
  if (app === 'openview') {
    await makeOpen(session, 'value-constraints', constraintId);
    return {constraintId};
  }
  const codedId = await publishCoded('coded constraint', branchDefinitionYaml('Vascular anomalies', TERMS.communication));
  const baseId = await publishCoded('base branch constraint', branchDefinitionYaml('Capillary base ' + tag, TERMS.capillary));
  const composedId = await publishCoded('composed coded constraint', composedDefinitionYaml('Composed anomalies ' + tag, baseId));
  return {folderId, constraintId, codedId, composedId};
}

async function designer({page, base}, record, {folderId, constraintId, codedId, composedId}) {
  const editor = page.locator('cedar-embeddable-value-constraint-designer');
  const name = editor.locator('textarea[name="vcName"]');
  const maximum = editor.getByLabel('Maximum length');
  await record('vc-empty', async () => {
    await page.goto(base + '/value-constraints/create?folderId=' + enc(folderId));
    await name.waitFor();
  });
  await record('vc-draft', async () => {
    await name.fill('Participant code');
    await editor.getByRole('button', {name: 'Text', exact: true}).click();
    await editor.getByLabel('Minimum length').fill('4');
    await maximum.fill('12');
    await maximum.blur();
  });
  await record('vc-invalid', async () => {
    await maximum.fill('2');
    await maximum.blur();
    await editor.locator('.vc-rule-grid [role=alert]').first().scrollIntoViewIfNeeded();
  });
  const published = async id => {
    await page.goto(base + '/value-constraints/edit/' + enc(id));
    await page.locator('#create-version').waitFor();
  };
  await record('vc-published', () => published(constraintId));
  await record('vc-expansion', async () => {
    await published(codedId);
    await editor.locator('#vc-tab-preview').click();
    const first = editor.locator('.vc-term-table td.vc-term-iri').first();
    await first.waitFor();
    // On a phone the first member is below the filter, outside the initial viewport.
    if (page.viewportSize()?.width === 375) await first.evaluate(cell => cell.scrollIntoView({block: 'center', inline: 'nearest'}));
  });
  await record('vc-composed', async () => {
    await published(composedId);
    await editor.locator('.vc-composition--readonly').waitFor();
  });
  await record('vc-composed-expansion', async () => {
    await editor.locator('#vc-tab-preview').click();
    const first = editor.locator('.vc-term-table td.vc-term-iri').first();
    await first.waitFor();
    if (page.viewportSize()?.width === 375) await first.evaluate(cell => cell.scrollIntoView({block: 'center', inline: 'nearest'}));
  });
}

async function fieldDesigner({page, base}, record, {name, fieldId, emptyId, composedFieldId, search}) {
  const open = async id => {
    await page.goto(base + '/fields/edit/' + enc(id));
    await page.locator('#state').filter({hasText: /^Unmodified$/}).waitFor();
    const expand = page.getByRole('button', {name: 'Expand field settings', exact: true});
    if (await expand.isVisible()) await expand.click();
    await page.getByRole('tab', {name: 'Constraint', exact: true}).click();
  };
  await record('vc-picker', async () => {
    await open(emptyId);
    await pickerCandidate(page, {name: search, ok: assert.ok});
  });
  await record('vc-bound', async () => {
    await page.keyboard.press('Escape');
    await open(fieldId);
    await shownBinding(page, {name, version: VERSION});
    await bindingCard(page).scrollIntoViewIfNeeded();
  });
  await record('vc-version', async () => {
    await bindingCard(page).getByRole('button', {name: 'Change version…', exact: true}).click();
    await page.getByRole('button', {name: 'Use version', exact: true}).waitFor();
  });
  await record('vc-detach', async () => {
    await page.keyboard.press('Escape');
    await bindingCard(page).getByRole('button', {name: 'Detach', exact: true}).click();
    await page.getByRole('button', {name: 'Detach binding', exact: true}).waitFor();
  });
  await page.keyboard.press('Escape');
  await record('vc-default-picker', async () => {
    await open(composedFieldId);
    await page.getByRole('button', {name: 'Select default term', exact: true}).click();
    await page.locator('cedar-embeddable-term-picker input[type=search]').waitFor();
  });
  await page.keyboard.press('Escape');
}

async function workspace(session, record, {folderId, constraintId, fieldId, baseId, composedId, names}) {
  const {page} = session;
  await record('vc-usage', async () => {
    await folderPage(session, folderId, [constraintId, fieldId, baseId, composedId]);
    await selectWorkspaceRow(session, page.locator('tr[data-resource-id="' + constraintId + '"]'));
    const toggle = page.locator('[aria-controls="workspace-information"]');
    if (await toggle.getAttribute('aria-expanded') !== 'true') await toggle.click();
    await page.locator('.information .vc-references').filter({hasText: names.field}).scrollIntoViewIfNeeded();
  });
  await record('vc-tryout', async () => {
    await page.locator('[data-preview-id="' + composedId + '"]').click();
    await page.locator('dialog.artifact-preview section[aria-busy="false"]').waitFor();
    await page.locator('dialog.artifact-preview .try-out').click();
    await page.locator('dialog.artifact-preview section[aria-busy="false"]').waitFor();
    await page.locator('dialog.artifact-preview cedar-embeddable-field').waitFor();
  });
  await page.keyboard.press('Escape');
  await page.locator('dialog.artifact-preview').waitFor({state: 'hidden'});
}

async function openview({page, base}, record, {constraintId}) {
  const item = page.getByRole('menuitem', {name: 'Download JSON', exact: true});
  await record('vc-download', async () => {
    await page.goto(base + '/value-constraints/' + enc(constraintId));
    await page.locator('.vc-download-trigger').focus();
    await page.keyboard.press('Enter');
    await item.waitFor();
  });
  await record('vc-keyboard', async () => {
    await page.keyboard.press('Escape');
    await item.waitFor({state: 'hidden'});
    await page.locator('.vc-download-trigger:focus-visible').waitFor();
  });
}

export async function collectValueConstraints(app, session, record, prepare = fixtures) {
  const collect = {designer, 'field-designer': fieldDesigner, workspace, openview}[app];
  if (!collect) return;
  const fixture = await prepare(session, app);
  for (const width of PAIRED_WIDTHS) {
    await captureJourney(session, record, 'value-constraints-' + width, async () => {
      await session.page.setViewportSize({width, height: width === 375 ? 667 : 1000});
      await collect(session, (id, operation) => record(id + '-' + width, operation), fixture);
    });
  }
}

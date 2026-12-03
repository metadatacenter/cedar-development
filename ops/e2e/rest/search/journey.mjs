import assert from 'node:assert/strict';
import { queries, expectedAliases } from './queries.mjs';
import { exactResults, scopedQuery, searchPath, converge, assertNoDisclosure } from './assertions.mjs';
import { dashboardAddress } from '../../journey-fixtures.mjs';

// The standard search tier and standalone search command share one runner and stack lock.
// That runner owns corpus creation, evidence and cleanup for both REST and browser checks.
export async function searchJourney({ page, base, fixtures, scope, check, actor = 'reader' }) {
  const queryCase = id => queries.find(test => test.id === id);
  const expected = id => expectedAliases(queryCase(id), actor).map(alias => fixtures.id(alias));
  const expression = id => scopedQuery(queryCase(id).query, scope);
  const responseFor = query => response => {
    const url = new URL(response.url());
    return response.request().method() === 'GET' && url.pathname.endsWith('/search') && url.searchParams.get('q') === query;
  };
  async function renderedResults(response, id) {
    exactResults({ status: response.status(), body: await response.json() }, expected(id));
    // The response event precedes the application's render; idle alone could observe the old rows.
    await page.waitForFunction(wanted => {
      const ids = [...document.querySelectorAll('[data-resource-id]')].map(row => row.getAttribute('data-resource-id')).sort();
      return document.querySelector('.table-scroll')?.getAttribute('aria-busy') === 'false'
        && JSON.stringify(ids) === JSON.stringify(wanted);
    }, [...expected(id)].sort());
    const ids = await page.locator('[data-resource-id]').evaluateAll(rows => rows.map(row => row.getAttribute('data-resource-id')));
    assert.deepEqual([...ids].sort(), [...expected(id)].sort(), 'Rendered rows differ from the permitted IDs');
    assert.equal(new URL(page.url()).searchParams.get('search'), expression(id));
    assert.equal(await page.getByRole('textbox', { name: 'Search workspace', exact: true }).inputValue(), expression(id));
  }
  async function submit(id) {
    const input = page.getByRole('textbox', { name: 'Search workspace', exact: true });
    await input.fill(expression(id));
    const [response] = await Promise.all([page.waitForResponse(responseFor(expression(id))), input.press('Enter')]);
    await renderedResults(response, id);
  }
  await page.goto(dashboardAddress(base));
  await page.getByRole('button', { name: 'New', exact: true }).waitFor();
  await page.getByRole('button', { name: 'List view', exact: true }).click();
  await check('journey/quoted-value', () => submit('field-phrase'));
  await check('journey/compound-query', () => submit('and-fields'));
  await check('journey/reload-back', async () => {
    const [reload] = await Promise.all([page.waitForResponse(responseFor(expression('and-fields'))), page.reload()]);
    await renderedResults(reload, 'and-fields');
    const [back] = await Promise.all([page.waitForResponse(responseFor(expression('field-phrase'))), page.goBack()]);
    await renderedResults(back, 'field-phrase');
  });
  await check('journey/type-filter', async () => {
    await page.getByRole('button', { name: 'Type', exact: true }).click();
    const popup = page.getByRole('dialog', { name: 'Filter by type' });
    for (const name of ['Folder', 'Template', 'Element', 'Field', 'Instance'])
      await popup.getByRole('checkbox', { name, exact: true }).setChecked(name === 'Instance');
    const [response] = await Promise.all([page.waitForResponse(responseFor(expression('field-phrase'))),
      popup.getByRole('button', { name: 'Apply', exact: true }).click()]);
    assert.equal(new URL(response.url()).searchParams.get('resource_types'), 'instance');
    await renderedResults(response, 'field-phrase');
  });
  await check('journey/open-identity', async () => {
    const id = fixtures.id('ny-stats');
    // The attribute is the identity; matching the visible name alone would select the private twin.
    await page.locator(`[data-resource-id="${id}"]`).getByRole('link', { name: 'Record 01', exact: true }).click();
    await page.getByRole('textbox', { name: 'Instance name', exact: true }).waitFor();
    await page.waitForFunction(() => document.querySelector('#instance-name')?.value === 'Record 01');
    assert.equal(await page.getByRole('textbox', { name: 'Instance name', exact: true }).inputValue(), 'Record 01');
    const route = decodeURIComponent(new URL(page.url()).pathname);
    assert.ok(route.includes(id) || route.endsWith('/' + id.split('/').at(-1)), 'Opened a different instance identity');
    assert.equal(await page.locator(`[data-resource-id="${fixtures.id('private-twin')}"]`).count(), 0);
  });
  async function sharingSearch(id, label) {
    await page.goto(dashboardAddress(base));
    await page.getByRole('link', { name: label, exact: true }).click();
    const sharing = queryCase(id).parameters.sharing;
    await page.waitForURL(url => url.searchParams.get('sharing') === sharing);
    await submit(id);
    assert.equal(new URL(page.url()).searchParams.get('sharing'), sharing);
    const [response] = await Promise.all([page.waitForResponse(responseFor(expression(id))), page.reload()]);
    assert.equal(new URL(response.url()).searchParams.get('sharing'), sharing);
    await renderedResults(response, id);
    assert.equal(new URL(page.url()).searchParams.get('sharing'), sharing);
  }
  await check('journey/public-sharing', () => sharingSearch('public-view-with-term', 'Shared with Everyone'));
  await check('journey/personal-sharing', () => sharingSearch('shared-view-with-term', 'Shared with Me'));

  // Exercise changing authority through the existing search UI, on a separate fixture.
  // Remove it and prove its projection gone before the fixed content matrix runs.
  const alias = `SearchBrowserPermissions${actor}`;
  await fixtures.mutable(alias);
  const id = fixtures.id(alias), test = { query: `Notes:${alias}`, types: ['instance'] };
  const query = scopedQuery(test.query, scope);
  const search = who => fixtures.request(who, 'GET', searchPath(test, scope));
  const render = async visible => {
    const input = page.getByRole('textbox', { name: 'Search workspace', exact: true });
    await input.fill(query);
    const sameSearch = new URL(page.url()).searchParams.get('search') === query;
    const [response] = await Promise.all([page.waitForResponse(responseFor(query)), sameSearch ? page.reload() : input.press('Enter')]);
    const expectedIds = actor === 'owner' || visible ? [id] : [];
    exactResults({ status: response.status(), body: await response.json() }, expectedIds);
    await page.waitForFunction(wanted => {
      const ids = [...document.querySelectorAll('[data-resource-id]')].map(row => row.getAttribute('data-resource-id')).sort();
      return document.querySelector('.table-scroll')?.getAttribute('aria-busy') === 'false'
        && JSON.stringify(ids) === JSON.stringify(wanted);
    }, expectedIds);
  };
  try {
    await converge(async () => exactResults(await search('owner'), [id]), { describe: 'browser permission fixture indexed' });
    await page.goto(dashboardAddress(base));
    await page.getByRole('button', { name: 'New', exact: true }).waitFor();
    await check('journey/permissions-private', () => render(false));
    await fixtures.permissions(alias, { direct: 'viewer' });
    await converge(async () => exactResults(await search('reader'), [id]), { describe: 'browser Viewer grant' });
    await check('journey/permissions-granted', () => render(true));
    await fixtures.permissions(alias, {});
    assertNoDisclosure(await search('reader'), [id]);
    // Authority is revoked immediately; indexed totals settle asynchronously. Keep
    // the immediate non-disclosure assertion, then inspect the settled UI result.
    await converge(async () => exactResults(await search('reader'), []), { describe: 'browser Viewer revocation projection' });
    await check('journey/permissions-revoked', () => render(false));
  } finally {
    await fixtures.remove(alias);
    await converge(async () => exactResults(await search('owner'), []), { describe: 'browser permission fixture removed' });
  }
}

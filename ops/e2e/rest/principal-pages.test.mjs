import test from 'node:test';
import assert from 'node:assert/strict';
import {principalCollection, GROUP_SERVER} from './lib.mjs';

const response = body => new Response(JSON.stringify(body), {headers: {'Content-Type': 'application/json'}});
test('principal discovery follows pages to find entries beyond the first window', async t => {
  const urls = [];
  t.mock.method(globalThis, 'fetch', async url => {
    urls.push(url);
    return urls.length === 1 ? response({groups: [{id: 'a'}], paging: {next: `${GROUP_SERVER}/groups?offset=1&limit=1`}})
      : response({groups: [{id: 'b'}], paging: {}});
  });
  const all = await principalCollection('offline', 'groups');
  assert.deepEqual(all.body.groups, [{id: 'a'}, {id: 'b'}]);
  assert.deepEqual(urls, [`${GROUP_SERVER}/groups`, `${GROUP_SERVER}/groups?offset=1&limit=1`]);
});
test('a later page failure never returns a partial directory as successful', async t => {
  let count = 0;
  t.mock.method(globalThis, 'fetch', async () => ++count === 1
    ? response({groups: [], paging: {next: '/groups?offset=1'}}) : new Response('{}', {status: 503}));
  assert.equal((await principalCollection('offline', 'groups')).status, 503);
});
test('principal pagination cannot forward credentials to another host', async t => {
  t.mock.method(globalThis, 'fetch', async () => response({groups: [], paging: {next: 'https://elsewhere.invalid/groups'}}));
  await assert.rejects(principalCollection('offline', 'groups'), /untrusted/);
});
test('principal pagination rejects downgraded HTTP paging links even on a single-page directory', async t => {
  const downgraded = GROUP_SERVER.replace(/^https:/, 'http:');
  t.mock.method(globalThis, 'fetch', async () => response({
    groups: [{id: 'a'}],
    paging: {first: `${downgraded}/groups?offset=0&limit=100`, last: `${downgraded}/groups?offset=0&limit=100`},
  }));
  await assert.rejects(principalCollection('offline', 'groups'), /untrusted/);
});

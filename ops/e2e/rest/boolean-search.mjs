import assert from 'node:assert/strict';
import { artifactBody, call, check, cleanup, enc, poll, RUN, suite } from './lib.mjs';
import { resources, wire } from '../duration-fixtures.mjs';
import { templateWith } from '../metadata-journey-fixtures.mjs';

// Run even when standalone definitions are disabled. Construct a real inline 1.6 field so
// this exercises the worker's extraction and the installed index mapping, as well as queries.
export async function booleanSearchCases({ user1, user2, folderId }) {
  suite('artifacts: Boolean search');
  const auth = user1.auth;
  const name = 'Frozen ' + RUN;
  const kinds = { 'template-fields': 'field', templates: 'template', 'template-instances': 'instance' };
  const { create } = resources({ auth, folderId, register(collection, id) {
    cleanup(kinds[collection], '/' + collection + '/' + enc(id), name, auth);
  } });
  const field = await create('template-fields', wire('boolean-field', name, 'datatype: xsd:boolean\ndefault: false'));
  const iris = { Frozen: 'https://example.org/boolean/Frozen' };
  const schema = await create('templates', templateWith(name, { Frozen: await field.json() }, iris));
  await schema.publish();
  async function record(value) {
    const body = artifactBody('instance', name + ' ' + value, {
      'schema:isBasedOn': schema.id, Frozen: { '@type': 'xsd:boolean', '@value': value },
    });
    Object.assign(body['@context'], iris, { 'pav:derivedFrom': { '@type': '@id' } });
    const instance = await create('template-instances', body);
    assert.equal((await instance.json()).Frozen['@value'], value);
    return instance;
  }
  const yes = await record(true);
  const no = await record(false);
  const blank = await record(null);
  const filter = '?is_based_on=' + enc(schema.id) + '&boolean_path=' + enc('/Frozen') + '&boolean_answer=';
  async function expectMatches(endpoint, answer, records, actor = auth) {
    const expected = records.map(r => r.id).sort();
    const result = await poll(async () => {
      const { status, body } = await call(actor, 'GET', endpoint + filter + answer);
      assert.equal(status, 200, endpoint + ' ' + answer);
      const ids = body.resources.map(r => r['@id']).sort();
      // Never retry a disclosure, even while waiting for asynchronous indexing.
      if (actor !== auth) assert.deepEqual([body.totalCount, ids], [0, []]);
      return { done: body.totalCount === expected.length, ids, count: body.totalCount };
    });
    assert.deepEqual([result.count, result.ids], [expected.length, expected], endpoint + ' ' + answer);
  }
  const endpoints = ['/search', '/search-deep'];
  for (const endpoint of endpoints) {
    for (const [answer, matches] of Object.entries({
      answered: [yes, no], unanswered: [blank], true: [yes], false: [no],
    })) {
      await expectMatches(endpoint, answer, matches);
      await expectMatches(endpoint, answer, [], user2.auth);
    }
  }
  check(true, 'both routes distinguish No from blank and hide private matches and totals');
  await no.change(body => {
    body.Frozen['@value'] = null;
    return body;
  });
  for (const endpoint of endpoints) {
    await expectMatches(endpoint, 'unanswered', [no, blank]);
    await expectMatches(endpoint, 'false', []);
    await expectMatches(endpoint, 'answered', [yes]);
  }
  check(true, 'clearing No removes the indexed answer even with a false default');
}

// The server mints the identities. The fixture table, never a search response, determines
// which ones each user should see, in name order, and how many answers each one has.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { call, check, cleanup, enc, mutate, permissions, poll, RUN } from './lib.mjs';
import { envelopeProblems } from './paging-envelope.mjs';
import { assertNoDisclosure, exactResults, resultAuthority, resultMetadata } from './search/assertions.mjs';
import { definitionPath, YAML } from './value-constraints.mjs';

const kind = 'value-constraint';
const ids = fixtures => fixtures.map(f => f.id);

async function verify(name, action) {
  try {
    await action();
    return check(true, name);
  } catch (error) {
    // Never print tool output, JVM stderr, credentials or an HTTP response body.
    return check(false, name, error instanceof assert.AssertionError ? error.message : 'request failed');
  }
}

async function seed(auth, folderId, fixture) {
  const yaml = ['type: value-constraint', `name: ${fixture.name}`, 'description: Synthetic MCP answers',
    'datatype: iri', 'values:', ...fixture.answers.flatMap(({ label, iri }) => [
      '  - type: class', '    sourceAcronym: LOCAL', '    termType: class',
      `    termLabel: "${label}"`, `    termIri: "${iri}"`]), ''].join('\n');
  const created = await call(auth, 'POST', `/value-constraints?folder_id=${enc(folderId)}`, yaml, { contentType: YAML });
  assert.equal(created.status, 201, `create value constraint returned ${created.status}`);
  const id = created.body?.['@id'];
  assert.ok(typeof id === 'string' && id.includes('/value-constraints/'), 'missing created definition identity');
  fixture.id = id;
  cleanup(kind, definitionPath(id), fixture.name, auth);
  const stored = await call(auth, 'GET', definitionPath(id));
  assert.equal(stored.status, 200, 'read back value constraint');
  assert.equal(stored.body?.['@id'], id, 'stored identity');
  assert.equal(stored.body?.['schema:name'], fixture.name, 'stored name');
  const values = stored.body?._valueConstraints?.values;
  assert.ok(values?.length === fixture.answers.length && fixture.answers.every(({ label, iri }) =>
    values.some(v => v.termIri === iri && v.termLabel === label)), 'stored answers differ from the fixture');
}

async function toolPage(server, args) {
  const result = await server.tool('search_resources', args);
  assert.ok(!result.isError, 'search_resources returned an MCP error');
  let body;
  try { body = JSON.parse(result.text); } catch { assert.fail('search_resources did not return JSON'); }
  return { status: 200, body };
}

export async function searchResources({ user1, user2, folderId, owner, reader }) {
  const scope = `McpSearch${randomUUID().replaceAll('-', '')}`;
  const answer = (label, code) => ({ label, iri: `https://example.org/${scope}/${code}` });
  const definition = (suffix, ...answers) => ({ name: `${scope} ${suffix} ${RUN}`, kind, answers });
  // Same fragment on two different IRIs. Matching only the code, or dropping the fragment,
  // must not pass the exact IRI check.
  const target = answer('Amber North Signal', 'second#A');
  const one = definition('Alpha', answer('Amber Signal', 'first#A'));
  const two = definition('Bravo', target, answer('Copper Bell', 'second#B'));
  const three = definition('Charlie', answer('Indigo Signal', 'third#C'),
    answer('Quartz Bell', 'third#D'), answer('Silver Kite', 'third#E'));
  const all = [one, two, three];
  const base = { q: scope, resource_types: kind, sort: 'name', limit: 10, offset: 0 };
  const signal = `${scope} AND [pv]signal`;
  const exact = `${scope} AND [pv]=${target.iri}`;
  const rest = (user, args) => call(user.auth, 'GET', `/search?${new URLSearchParams(args)}`);

  function withheld(page, hidden, q) {
    // Queries recur in the request and paging links. Exclude only an IRI the caller supplied.
    assertNoDisclosure(page, hidden.flatMap(f => [f.id, enc(f.id), f.name, enc(f.name),
      ...f.answers.flatMap(({ label, iri }) => q.includes(iri) ? [label] : [label, iri, enc(iri)])]));
  }

  // Wait only for a changed index projection. Even the first response after revocation
  // must withhold rows and metadata, though the indexed total may lag the graph.
  async function settle(user, visible) {
    const result = await poll(async () => {
      const page = await rest(user, base);
      assert.equal(page.status, 200, 'REST index probe');
      if (user === user2) withheld(page, all.filter(f => !visible.includes(f)), scope);
      const rows = page.body?.resources;
      assert.ok(Array.isArray(rows), 'missing resources in REST index probe');
      if (user === user2) assert.ok(rows.every(row => visible.some(f => row['@id'] === f.id)),
        'index probe returned an unauthorized row');
      return { done: page.body.totalCount === visible.length && rows.length === visible.length
        && visible.every(f => rows.some(row => row['@id'] === f.id)) };
    }, { tries: 41, delayMs: 500 });
    assert.ok(result.done, 'search index did not converge in 41 probes');
  }

  async function compare(server, args, expected, { hidden = [], highlight = false } = {}) {
    const request = { ...base, ...args };
    const { limit, offset, q } = request;
    const expectedPage = expected.slice(offset, offset + limit);
    const metadata = new Map(expectedPage.map(f => [f.id, f]));
    const mcp = await toolPage(server, request);
    const direct = await rest(server === owner ? user1 : user2, request);
    for (const page of [mcp, direct]) {
      assert.equal(page.status, 200, 'REST search');
      withheld(page, hidden, q);
      exactResults(page, ids(expectedPage), { ordered: true, total: false });
      assert.equal(page.body.totalCount, expected.length, 'permitted total before pagination');
      assert.equal(page.body.request?.q, q, 'search changed the query');
      assert.ok(!envelopeProblems(page.body, { limit, offset, links: true }).length, 'incorrect paging envelope');
      resultMetadata(page, metadata);
      for (const row of page.body.resources) {
        const fixture = metadata.get(row['@id']);
        resultAuthority(row, 'viewer', server === owner);
        assert.equal(row.valueCount, fixture.answers.length, 'indexed answer count');
        if (highlight) assert.deepEqual(row.matchedValues, [fixture.answers[0].label], 'matched answer label');
      }
    }
  }

  async function access(shared) {
    const grants = permissions(user1.profile['@id'], { users: shared ? [[user2.profile['@id'], 'viewer']] : [] });
    const changed = await mutate(user1.auth, 'PUT', definitionPath(two.id) + '/permissions', grants);
    assert.equal(changed.status, 200, 'change viewer grant');
  }

  async function readerSearches(visible) {
    const hidden = all.filter(f => !visible.includes(f));
    const read = await call(user2.auth, 'GET', definitionPath(two.id));
    if (visible.length) {
      assert.ok(read.status === 200 && read.body?.['@id'] === two.id, 'viewer cannot read the shared definition');
    } else {
      assert.ok([403, 404].includes(read.status) && !read.text.includes(two.name), 'private definition readable');
    }
    await compare(reader, { q: signal }, visible, { hidden });
    await compare(reader, { q: exact }, visible, { hidden });
  }

  try {
    if (!await verify('the owner stores three distinct local answer sets and sees them indexed', async () => {
      for (const fixture of [three, one, two]) await seed(user1.auth, folderId, fixture);
      assert.equal(new Set(ids(all)).size, all.length, 'duplicate fixture identity');
      await settle(user1, all);
    })) return;

    await verify('[pv] finds the two matching answer labels', () =>
      compare(owner, { q: `${scope} AND [pv]amber` }, [one, two], { highlight: true }));
    await verify('NOT [pv] excludes both matching labels', () =>
      compare(owner, { q: `${signal} AND NOT [pv]amber` }, [three]));
    await verify('[pv]= distinguishes the full IRI from the same code elsewhere', () =>
      compare(owner, { q: exact }, [two]));
    await verify('NOT [pv]= excludes only the exact IRI', () =>
      compare(owner, { q: `${signal} AND NOT [pv]=${target.iri}` }, [one, three]));
    await verify('[pv]= rejects a different fragment', () =>
      compare(owner, { q: `${exact}x` }, []));
    await verify('value_count selects exactly two answers', () =>
      compare(owner, { q: signal, value_count: 2 }, [two]));
    await verify('min_values includes two and three answers', () =>
      compare(owner, { q: signal, min_values: 2 }, [two, three]));
    await verify('max_values includes one and two answers', () =>
      compare(owner, { q: signal, max_values: 2 }, [one, two]));
    await verify('equal min_values and max_values include only the boundary', () =>
      compare(owner, { q: signal, min_values: 2, max_values: 2 }, [two]));
    await verify('limit and offset preserve name order and total across repeated pages and the end', async () => {
      for (const offset of [0, 2, 4, 0, 2]) await compare(owner, { q: signal, limit: 2, offset }, all);
    });

    await verify('private label and IRI searches disclose nothing to the second user', () => readerSearches([]));
    await verify('a viewer finds only the shared definition by label and IRI', async () => {
      await access(true);
      await settle(user2, [two]);
      await readerSearches([two]);
    });
    await verify('revocation immediately hides answers and clears the search total', async () => {
      await access(false);
      for (const q of [signal, exact]) {
        const immediate = await toolPage(reader, { ...base, q });
        withheld(immediate, all, q);
        exactResults(immediate, [], { total: false });
      }
      await settle(user2, []);
      await readerSearches([]);
    });
    await verify('the owner still finds all three definitions after revocation', () =>
      compare(owner, { q: signal }, all));
  } finally {
    // Attempt every deletion even after partial setup or a broken MCP session. The runner's
    // registered teardown remains a second line of defence if a conditional DELETE fails.
    await verify('the search fixtures are deleted, unreadable and absent from search', async () => {
      const removed = await Promise.allSettled(all.filter(f => f.id).map(async f => {
        const path = definitionPath(f.id);
        const deletion = await mutate(user1.auth, 'DELETE', path);
        assert.ok([200, 204].includes(deletion.status), 'delete failed');
        assert.equal((await call(user1.auth, 'GET', path)).status, 404, 'fixture still readable');
      }));
      assert.ok(removed.every(r => r.status === 'fulfilled'), 'could not confirm every fixture deletion');
      await settle(user1, []);
      await compare(owner, base, [], { hidden: all.filter(f => f.id) });
    });
  }
}

import {test} from 'node:test';
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {mkdtemp, readFile, readdir, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

// Interrupt a real browser in a child so the test runner never receives the signal.
// Only authentication and the fixture store are simulated. No live accounts are used.
for (const [signal, code] of [['SIGINT', 130], ['SIGTERM', 143]]) {
  test(`${signal} waits for capture cleanup and releases both account locks`, async t => {
    const home = await mkdtemp(join(tmpdir(), 'ui-review-interrupt-'));
    t.after(() => rm(home, {recursive: true, force: true}));
    const child = spawnSync(process.execPath, ['--input-type=module', '-e', `
      import {openBrowserSession} from './browser-session.mjs';
      import {setTimeout as delay} from 'node:timers/promises';
      const claims = Buffer.from(JSON.stringify({sub: 'test'})).toString('base64url');
      let closing = false;
      globalThis.fetch = async url => {
        if (url.endsWith('/token')) return Response.json({access_token: 'test.' + claims + '.test'});
        if (url.endsWith('/users/test')) return Response.json({'@id': 'users/test', uiPreferences: {}});
        if (url.endsWith('/templates/example')) {
          if (closing) await delay(150); // Cleanup must outlive browser shutdown.
          return new Response(null, {status: 404});
        }
        throw Error('Unexpected request ' + url);
      };
      const session = await openBrowserSession(process.env.CEDAR_HOME, 'designer');
      await session.ledger.register('templates', 'example');
      closing = true;
      process.kill(process.pid, '${signal}');
    `], {cwd: import.meta.dirname, env: {...process.env, CEDAR_HOME: home}, encoding: 'utf8', timeout: 30000, killSignal: 'SIGKILL'});
    assert.ifError(child.error);
    assert.equal(child.status, code, child.stderr);
    const session = JSON.parse(await readFile(join(home, 'session.json')));
    assert.deepEqual(session.cleanupErrors, ['Collection interrupted']);
    assert.equal(session.cleanup[0].getStatus, 404);
    assert.equal(session.preferencesRestored.ok, true);
    assert.deepEqual(await readdir(join(home, '.cedar', 'locks')), []);
  });
}

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { json } from '../../static/js/api.js';

const answer = (body, ok = true) => ({ ok, status: ok ? 200 : 502, headers: { get: () => null }, json: async () => body });

test('json: the same URL asked twice at once makes one request, a later call asks again', async () => {
  let calls = 0, release;
  globalThis.fetch = () => { calls++; return new Promise(r => { release = () => r(answer({ n: calls })); }); };
  const a = json('/api/bills'), b = json('/api/bills');
  release();
  assert.deepEqual(await a, { n: 1 }); assert.equal(await b, await a);
  assert.equal(calls, 1);
  globalThis.fetch = async () => { calls++; return answer({ n: calls }); };
  assert.deepEqual(await json('/api/bills'), { n: 2 });
});

test('json: an error answer throws its message and is not kept', async () => {
  globalThis.fetch = async () => answer({ error: 'Mois invalide' }, false);
  await assert.rejects(json('/api/flow?month=x'), /Mois invalide/);
  globalThis.fetch = async () => answer({ ok: 1 });
  assert.deepEqual(await json('/api/flow?month=x'), { ok: 1 });
});

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { makeHandler } from '../api/blob-token.mjs';

const request = (body = {}) => new Request('https://preview.example/api/blob-token', {
  method: 'POST', headers: { Origin: 'https://preview.example', Cookie: '_vercel_jwt=platform-session' }, body: JSON.stringify(body),
});

test('authorized token is limited to exact job path and size; never starts AI', async () => {
  let called = 0;
  const handler = makeHandler({
    env: { VERCEL: '1', VERCEL_URL: 'preview.example' },
    requestFetch: async (url, options) => {
      assert.equal(url.href, 'https://preview.example/api/blob/authorize');
      assert.equal(options.headers.Cookie, '_vercel_jwt=platform-session');
      assert.deepEqual(JSON.parse(options.body), { job_id: 'job', pathname: 'meetings/path.bin' });
      called++;
      return Response.json({ pathname: 'meetings/path.bin', maximumSizeInBytes: 400 * 1024**2 });
    },
    uploadHandler: async options => {
      const token = await options.onBeforeGenerateToken('meetings/path.bin', JSON.stringify({ jobId: 'job' }));
      assert.equal(token.allowOverwrite, false);
      assert.equal(token.maximumSizeInBytes, 400 * 1024**2);
      assert(token.validUntil < Date.now() + 601000);
      await options.onUploadCompleted({ blob: {} });
      return { type: 'blob.generate-client-token', clientToken: 'test-token' };
    },
  });
  const result = await handler(request());
  assert.equal(result.status, 200);
  assert.equal(called, 1);
});

test('unauthorized Python response prevents minting token', async () => {
  const handler = makeHandler({
    requestFetch: async () => new Response('', { status: 401 }),
    uploadHandler: async options => options.onBeforeGenerateToken('path', '{"jobId":"job"}'),
  });
  assert.equal((await handler(request())).status, 403);
});

test('foreign origin and host rejected before SDK', async () => {
  let called = false;
  const handler = makeHandler({ env: { VERCEL: '1', VERCEL_URL: 'other.example' }, uploadHandler: async () => { called = true; } });
  assert.equal((await handler(request())).status, 403);
  assert.equal(called, false);
});

test('invalid JSON never echoes private input', async () => {
  const handler = makeHandler();
  const response = await handler(new Request('https://preview.example/api/blob-token', { method: 'POST', body: 'private invalid payload' }));
  assert.equal(response.status, 403);
  assert(!(await response.text()).includes('private invalid payload'));
});

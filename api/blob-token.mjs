import { handleUpload } from '@vercel/blob/client';
import { metric } from '@vercel/functions';

// Uploaded bytes go browser -> private Blob; this function sees only small JSON.
export function makeHandler({ uploadHandler = handleUpload, requestFetch = fetch, env = process.env } = {}) {
  return async function handler(request) {
    const started = performance.now();
    let outcome = 'error';
    try {
      if (request.method !== 'POST') return Response.json({ error: 'Method not allowed' }, { status: 405 });
      const url = new URL(request.url);
      // Never derive an internal fetch destination from untrusted Host/forwarded headers.
      const allowedOrigins = [env.VERCEL_URL, env.VERCEL_BRANCH_URL, env.VERCEL_PROJECT_PRODUCTION_URL]
        .filter(Boolean).map(host => `https://${host}`);
      if (env.VERCEL && !allowedOrigins.includes(url.origin)) return Response.json({ error: 'Host rejected' }, { status: 403 });
      const trustedOrigin = url.origin;
      const origin = request.headers.get('origin');
      if (origin && origin !== trustedOrigin) return Response.json({ error: 'Origin rejected' }, { status: 403 });
      if (Number(request.headers.get('content-length') || 0) > 16384) return Response.json({ error: 'Too large' }, { status: 413 });
      const raw = await request.text();
      if (raw.length > 16384) return Response.json({ error: 'Too large' }, { status: 413 });
      const body = JSON.parse(raw);
      const result = await uploadHandler({
        request, body, token: env.BLOB_READ_WRITE_TOKEN,
        onBeforeGenerateToken: async (pathname, clientPayload) => {
          const { jobId } = JSON.parse(clientPayload || '{}');
          if (typeof jobId !== 'string' || typeof pathname !== 'string') throw new Error('Invalid upload');
          const auth = await requestFetch(new URL('/api/blob/authorize', trustedOrigin), {
            method: 'POST', headers: {
              'Content-Type': 'application/json',
              Cookie: request.headers.get('cookie') || '',
              // Deployment Protection bypass is only used server-side, when explicitly configured.
              ...(env.VERCEL_AUTOMATION_BYPASS_SECRET ? { 'x-vercel-protection-bypass': env.VERCEL_AUTOMATION_BYPASS_SECRET } : {}),
            },
            body: JSON.stringify({ job_id: jobId, pathname }), signal: AbortSignal.timeout(8000),
          });
          if (!auth.ok) throw new Error('Unauthorized upload');
          const allowed = await auth.json();
          if (allowed.pathname !== pathname) throw new Error('Invalid pathname');
          return {
            allowedContentTypes: ['video/mp4', 'video/webm', 'application/octet-stream'],
            maximumSizeInBytes: allowed.maximumSizeInBytes,
            validUntil: Date.now() + 10 * 60 * 1000,
            addRandomSuffix: false, allowOverwrite: false,
            tokenPayload: JSON.stringify({ jobId }),
          };
        },
        // Signed callback is verified by SDK. It never starts paid work.
        onUploadCompleted: async () => {},
      });
      outcome = 'success';
      return Response.json(result, { headers: { 'Cache-Control': 'no-store' } });
    } catch {
      return Response.json({ error: 'Не удалось разрешить загрузку. Войдите и выберите файл заново' }, { status: 403 });
    } finally {
      metric('meeting.blob_token', 1, { outcome });
      metric('meeting.blob_token_duration_ms', performance.now() - started);
    }
  };
}

export default { fetch: makeHandler() };

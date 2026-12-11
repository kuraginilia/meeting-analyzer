import { upload } from '@vercel/blob/client';

export async function uploadMeeting(pathname, file, jobId) {
  return upload(pathname, file, {
    access: 'private',
    handleUploadUrl: '/api/blob-token',
    contentType: file.type || 'application/octet-stream',
    clientPayload: JSON.stringify({ jobId }),
    multipart: false,
    abortSignal: AbortSignal.timeout(10 * 60 * 1000),
  });
}

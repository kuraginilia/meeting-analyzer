CREATE TABLE IF NOT EXISTS meeting_jobs (
    id uuid PRIMARY KEY,
    idempotency_key text NOT NULL UNIQUE,
    document jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS meeting_jobs_hash ON meeting_jobs ((document->>'content_hash'));
CREATE INDEX IF NOT EXISTS meeting_jobs_source ON meeting_jobs ((document->>'source_identity'));
CREATE TABLE IF NOT EXISTS meeting_rates (
    bucket text PRIMARY KEY,
    period bigint NOT NULL,
    count integer NOT NULL CHECK (count >= 0)
);

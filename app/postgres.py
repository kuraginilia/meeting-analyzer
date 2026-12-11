from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.errors import MeetingError, StorageError
from app.models import Job
from app.repository_base import RepositoryLogic
from app.storage import safe_id


class PostgresRepository(RepositoryLogic):
    """Short transactions; no DB connection is held across downloads or AI calls."""
    def __init__(self, url):
        self.url = url
        self.connection = ContextVar(f"repository-{id(self)}", default=None)

    @contextmanager
    def guard(self):
        if self.connection.get() is not None:
            yield
            return
        try:
            with psycopg.connect(self.url, connect_timeout=8) as connection:
                connection.execute("SET LOCAL statement_timeout = '8000ms'")
                connection.execute("SELECT pg_advisory_xact_lock(62102026)")
                token = self.connection.set(connection)
                try:
                    yield
                finally:
                    self.connection.reset(token)
        except (psycopg.Error, ValidationError):
            raise StorageError() from None

    def migrate(self):
        sql = (Path(__file__).parent.parent / "migrations" / "001_initial.sql").read_text(encoding="utf-8")
        with self.guard():
            self.connection.get().execute(sql)

    def get(self, job_id):
        job_id = safe_id(job_id)
        with self.guard():
            row = self.connection.get().execute("SELECT document FROM meeting_jobs WHERE id = %s", (job_id,)).fetchone()
            if not row:
                raise MeetingError("not_found", "Встреча не найдена", 404)
            return Job.model_validate(row[0])

    def list(self):
        with self.guard():
            rows = self.connection.get().execute("SELECT document FROM meeting_jobs ORDER BY document->>'created_at' DESC").fetchall()
            return [Job.model_validate(row[0]) for row in rows]

    def _write(self, job):
        self.connection.get().execute(
            "INSERT INTO meeting_jobs(id, idempotency_key, document) VALUES (%s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET document = EXCLUDED.document",
            (job.id, job.idempotency_key, Jsonb(job.model_dump(mode="json"))),
        )

    def _rate(self, key, period):
        row = self.connection.get().execute("SELECT count FROM meeting_rates WHERE bucket = %s AND period = %s", (key, period)).fetchone()
        return row[0] if row else 0

    def _set_rate(self, key, period, count):
        self.connection.get().execute(
            "INSERT INTO meeting_rates(bucket,period,count) VALUES (%s,%s,%s) "
            "ON CONFLICT(bucket) DO UPDATE SET period=EXCLUDED.period,count=EXCLUDED.count", (key, period, count))

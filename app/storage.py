import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import ValidationError

from app.errors import MeetingError, StorageError
from app.models import Job, Stage


class Repository(Protocol):
    def create(self, filename: str, key: str) -> Job: ...
    def get(self, job_id: str) -> Job: ...
    def list(self) -> list[Job]: ...
    def update(self, job_id: str, **changes) -> Job: ...
    def transition(self, job_id: str, expected: Stage, target: Stage) -> tuple[Job, bool]: ...
    def queue_upload(self, job_id: str, content_hash: str) -> tuple[Job, bool]: ...


class JsonRepository:
    """Single server process; RLock + atomic replacement protect concurrent threads."""

    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def _path(self, job_id: str) -> Path:
        try:
            safe_id = str(UUID(job_id))
        except ValueError:
            raise MeetingError("not_found", "Встреча не найдена", 404) from None
        return self.root / f"{safe_id}.json"

    def _write(self, job: Job):
        path = self._path(job.id)
        temp = path.with_suffix(".tmp")
        try:
            with temp.open("w", encoding="utf-8") as stream:
                stream.write(job.model_dump_json(indent=2))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        except OSError:
            raise StorageError() from None

    def get(self, job_id: str) -> Job:
        with self.lock:
            path = self._path(job_id)
            try:
                return Job.model_validate_json(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                raise MeetingError("not_found", "Встреча не найдена", 404) from None
            except (OSError, ValidationError, json.JSONDecodeError):
                raise StorageError() from None

    def list(self) -> list[Job]:
        with self.lock:
            try:
                jobs = [self.get(p.stem) for p in self.root.glob("*.json")]
                return sorted(jobs, key=lambda x: x.created_at, reverse=True)
            except OSError:
                raise StorageError() from None

    def create(self, filename: str, key: str) -> Job:
        with self.lock:
            for existing in self.list():
                if existing.idempotency_key == key:
                    if existing.filename != filename:
                        raise MeetingError("key_conflict", "Этот запрос уже связан с другим файлом", 409)
                    return existing
            job = Job(id=str(uuid4()), idempotency_key=key, filename=filename)
            self._write(job)
            return job

    def update(self, job_id: str, **changes) -> Job:
        with self.lock:
            job = self.get(job_id)
            changes["updated_at"] = datetime.now(timezone.utc)
            # Validate changes too; model_copy(update=...) alone bypasses validation.
            job = Job.model_validate({**job.model_dump(), **changes})
            self._write(job)
            return job

    def transition(self, job_id: str, expected: Stage, target: Stage) -> tuple[Job, bool]:
        with self.lock:
            job = self.get(job_id)
            if job.stage != expected or job.status != "processing":
                return job, False
            return self.update(job_id, stage=target), True

    def queue_upload(self, job_id: str, content_hash: str) -> tuple[Job, bool]:
        with self.lock:
            for existing in self.list():
                if existing.id != job_id and existing.status == "processing" and existing.content_hash == content_hash:
                    self.update(job_id, status="error", stage=Stage.ERROR,
                                duplicate_of=existing.id, error_code="duplicate_upload",
                                error_message="Эта запись уже обрабатывается. Откройте её в истории")
                    return existing, False
            return self.update(job_id, content_hash=content_hash, stage=Stage.QUEUED), True

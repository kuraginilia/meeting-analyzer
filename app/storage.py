import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError

from app.errors import MeetingError, StorageError
from app.models import Job
from app.repository_base import RepositoryLogic


def safe_id(value):
    try:
        return str(UUID(value))
    except ValueError:
        raise MeetingError("not_found", "Встреча не найдена", 404) from None


class JsonRepository(RepositoryLogic):
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    @contextmanager
    def guard(self):
        with self.lock:
            yield

    def _atomic(self, path, text):
        temp = path.with_suffix(".tmp")
        try:
            with temp.open("w", encoding="utf-8") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        except OSError:
            raise StorageError() from None

    def _write(self, job):
        self._atomic(self.root / f"{safe_id(job.id)}.json", job.model_dump_json(indent=2))

    def get(self, job_id):
        with self.guard():
            try:
                return Job.model_validate_json((self.root / f"{safe_id(job_id)}.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                raise MeetingError("not_found", "Встреча не найдена", 404) from None
            except (OSError, ValidationError):
                raise StorageError() from None

    def list(self):
        with self.guard():
            return sorted([self.get(p.stem) for p in self.root.glob("*.json")],
                          key=lambda j: j.created_at, reverse=True)

    def _rates(self):
        path = self.root / "state" / "rates.json"
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            raise StorageError() from None

    def _rate(self, key, period):
        entry = self._rates().get(key, {})
        return entry.get("count", 0) if entry.get("period") == period else 0

    def _set_rate(self, key, period, count):
        entries = self._rates()
        entries[key] = {"period": period, "count": count}
        state = self.root / "state"
        state.mkdir(exist_ok=True)
        self._atomic(state / "rates.json", json.dumps(entries))

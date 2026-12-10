import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from app.ai import AIClient
from app.config import Settings
from app.errors import MeetingError, StorageError
from app.models import Stage
from app.processing import process_meeting
from app.storage import Repository

log = logging.getLogger(__name__)


class LocalExecutor:
    def __init__(self, repository: Repository, settings: Settings,
                 ai_factory: Callable[[], AIClient] | None = None):
        self.repo = repository
        self.settings = settings
        self.ai_factory = ai_factory
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="meeting")
        self.unsaved_errors: dict[str, dict] = {}

    def submit(self, job_id: str, video: Path):
        self.pool.submit(self._run, job_id, video)

    def fail(self, job_id: str, error: MeetingError):
        changes = dict(status="error", stage=Stage.ERROR, error_code=error.code,
                       error_message=error.message)
        try:
            self.repo.update(job_id, **changes)
        except StorageError:
            # Keep polling honest even when the disk has become unwritable.
            self.unsaved_errors[job_id] = dict(status="error", stage=Stage.ERROR,
                                             error_code="storage_error",
                                             error_message=StorageError().message)

    def _run(self, job_id: str, video: Path):
        try:
            job = self.repo.get(job_id)
            result = process_meeting(
                video, {"filename": job.filename, "job_id": job.id},
                lambda stage: self.repo.update(job_id, stage=stage), settings=self.settings,
                ai=self.ai_factory() if self.ai_factory else None,
            )
            # DONE is published only once the result is durably saved.
            self.repo.update(job_id, result=result, status="done", stage=Stage.DONE)
        except MeetingError as exc:
            log.warning("Meeting %s failed: %s", job_id, exc.code)
            self.fail(job_id, exc)
        except Exception as exc:
            # Do not log exception text: third-party exceptions may contain credentials/content.
            log.error("Meeting %s failed: %s", job_id, type(exc).__name__)
            self.fail(job_id, MeetingError("processing_error", "Не удалось обработать запись. Попробуйте загрузить её заново"))
        finally:
            shutil.rmtree(video.parent, ignore_errors=True)

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=False)

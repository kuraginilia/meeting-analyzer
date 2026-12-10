import logging
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from app.budget import Budget
from app.dropbox import FALLBACK, DropboxSource
from app.errors import MeetingError
from app.models import Stage
from app.processing import process_meeting

log = logging.getLogger(__name__)


class RequestExecutor:
    def __init__(self, repository, settings, temp_root, ai_factory=None, cloud=None, blobs=None):
        self.repo = repository
        self.settings = settings
        self.temp_root = temp_root
        self.ai_factory = ai_factory
        self.cloud = cloud or DropboxSource()
        self.blobs = blobs

    def cleanup_blob(self, job):
        if job.blob_path and job.blob_cleanup_pending and self.blobs:
            try:
                self.blobs.delete(job.blob_path)
                self.repo.update(job.id, blob_cleanup_pending=False)
            except Exception:
                log.warning("Blob cleanup pending for %s", job.id)

    def run(self, job_id):
        job, claimed = self.repo.claim(job_id, self.settings.run_budget_seconds, self.settings.hosted)
        if not claimed:
            return self.repo.get(job.duplicate_of) if job.duplicate_of else job
        token = job.run_token
        budget = Budget(self.settings.run_budget_seconds)

        def stage_update(stage):
            budget.remaining()
            current = self.repo.get(job.id)
            if current.run_token != token or current.status != "processing":
                raise MeetingError("interrupted", "Обработка прервана")
            if stage == Stage.TRANSCRIBING:
                self.repo.charge(job.id, self.settings.daily_analysis_limit if self.settings.hosted else 0)
            self.repo.update(job.id, stage=stage)

        try:
            self.temp_root.mkdir(parents=True, exist_ok=True)
            if self.settings.hosted and shutil.disk_usage(self.temp_root).free < self.settings.max_upload_bytes + 12 * 1024**2:
                raise MeetingError("temp_space", "Недостаточно временного места. Попробуйте запись меньшего размера", 507)
            with TemporaryDirectory(prefix="run-", dir=self.temp_root) as folder:
                video = Path(folder) / "source.bin"
                if job.source == "dropbox":
                    digest = self.cloud.download(job.source_url, video, self.settings.max_upload_bytes, Budget(budget.remaining(90)))
                elif self.settings.hosted:
                    if not self.blobs or not job.blob_path:
                        raise MeetingError("blob_missing", "Сначала загрузите файл")
                    digest = self.blobs.download(job.blob_path, video, self.settings.max_upload_bytes, Budget(budget.remaining(90)))
                else:
                    original = self.temp_root / job.id / "source.bin"
                    if not original.exists():
                        raise MeetingError("upload_missing", "Файл больше недоступен. Загрузите его заново")
                    original.replace(video)
                    digest = job.content_hash
                existing, unique = self.repo.queue_upload(job.id, digest)
                if not unique:
                    return existing
                result = process_meeting(video, {"filename": job.filename, "job_id": job.id},
                                         stage_update, settings=self.settings,
                                         ai=self.ai_factory() if self.ai_factory else None,
                                         budget=budget)
                budget.remaining()
                current = self.repo.get(job.id)
                if current.run_token != token or current.status != "processing":
                    raise MeetingError("interrupted", "Обработка прервана")
                return self.repo.update(job.id, result=result, status="done", stage=Stage.DONE, run_token=None)
        except MeetingError as exc:
            message = exc.message
            if job.source == "dropbox" and FALLBACK.strip() not in message:
                message += FALLBACK
            log.warning("Meeting %s failed: %s", job.id, exc.code)
            return self.repo.update(job.id, status="error", stage=Stage.ERROR, run_token=None,
                                    error_code=exc.code, error_message=message)
        except Exception as exc:
            log.error("Meeting %s failed: %s", job.id, type(exc).__name__)
            return self.repo.update(job.id, status="error", stage=Stage.ERROR, run_token=None,
                                    error_code="processing_error", error_message="Не удалось обработать запись. Попробуйте заново")
        finally:
            shutil.rmtree(self.temp_root / job.id, ignore_errors=True)
            self.cleanup_blob(self.repo.get(job.id))

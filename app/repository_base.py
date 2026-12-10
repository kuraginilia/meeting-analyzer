from datetime import datetime, timedelta, timezone
from uuid import uuid4

from app.errors import MeetingError
from app.models import Job, Stage


class RepositoryLogic:
    """Mutations are atomic under a JSON lock or a Postgres transaction lock."""
    def by_key(self, key):
        with self.guard():
            return next((j for j in self.list() if j.idempotency_key == key), None)

    def create(self, filename, key, **metadata):
        with self.guard():
            existing = self.by_key(key)
            if existing:
                if existing.filename != filename or existing.source_url != metadata.get("source_url"):
                    raise MeetingError("key_conflict", "Этот запрос уже связан с другим файлом", 409)
                return existing
            job = Job(id=str(uuid4()), idempotency_key=key, filename=filename,
                      title=filename.rsplit(".", 1)[0], **metadata)
            self._write(job)
            return job

    def update(self, job_id, **changes):
        with self.guard():
            job = self.get(job_id)
            changes["updated_at"] = datetime.now(timezone.utc)
            job = Job.model_validate({**job.model_dump(), **changes})
            self._write(job)
            return job

    def transition(self, job_id, expected, target):
        with self.guard():
            job = self.get(job_id)
            if job.stage != expected or job.status != "processing":
                return job, False
            return self.update(job_id, stage=target), True

    def create_cloud(self, filename, key, url, recheck=False):
        with self.guard():
            existing = self.by_key(key)
            if existing:
                if existing.source_url != url:
                    raise MeetingError("key_conflict", "Запрос уже связан с другой ссылкой", 409)
                return existing, True
            for candidate in self.list():
                if candidate.source_identity != url:
                    continue
                existing = self.get(candidate.duplicate_of) if candidate.duplicate_of else candidate
                if existing.status == "processing" or (existing.status == "done" and not recheck):
                    return existing, True
            return self.create(filename, key, source="dropbox", source_url=url,
                               source_identity=url, stage=Stage.QUEUED), False

    def queue_upload(self, job_id, content_hash):
        with self.guard():
            for existing in self.list():
                if (existing.id != job_id and existing.status in {"processing", "done"}
                        and not existing.duplicate_of and existing.content_hash == content_hash):
                    self.update(job_id, status="error", stage=Stage.ERROR, duplicate_of=existing.id,
                                run_token=None, error_code="duplicate_upload",
                                error_message="Эта запись уже добавлена. Откройте существующий результат")
                    return existing, False
            current = self.get(job_id)
            return self.update(job_id, content_hash=content_hash,
                               stage=current.stage if current.run_token else Stage.QUEUED), True

    def expire(self):
        now = datetime.now(timezone.utc)
        with self.guard():
            for job in self.list():
                if job.status != "processing":
                    continue
                if ((job.run_deadline and job.run_deadline < now) or
                        (not job.run_token and job.updated_at < now - timedelta(minutes=30))):
                    self.update(job.id, status="error", stage=Stage.ERROR, run_token=None,
                                error_code="interrupted", error_message="Обработка прервана или не началась. Добавьте запись заново; автоматического повтора API не было")

    def claim(self, job_id, seconds, single=False):
        with self.guard():
            self.expire()
            job = self.get(job_id)
            if job.status != "processing" or job.run_token:
                return job, False
            if job.stage != Stage.QUEUED:
                raise MeetingError("not_ready", "Сначала завершите загрузку файла", 409)
            if single and any(j.run_token and j.status == "processing" for j in self.list()):
                raise MeetingError("busy", "Сейчас обрабатывается другая встреча. Нажмите «Продолжить» позже", 409)
            return self.update(job.id, run_token=str(uuid4()), stage=Stage.RECEIVING,
                               run_deadline=datetime.now(timezone.utc) + timedelta(seconds=seconds + 15)), True

    def charge(self, job_id, limit):
        with self.guard():
            job = self.get(job_id)
            if job.charged_day:
                return
            day = datetime.now(timezone.utc).date().isoformat()
            if limit > 0 and sum(j.charged_day == day for j in self.list()) >= limit:
                raise MeetingError("daily_limit", "Дневной лимит новых анализов исчерпан. Готовые встречи доступны; новый анализ возможен завтра (UTC)", 429)
            self.update(job_id, charged_day=day)

    def consume_rate(self, key, window, limit):
        with self.guard():
            period = int(datetime.now(timezone.utc).timestamp()) // window
            count = self._rate(key, period)
            if count >= limit:
                raise MeetingError("rate_limit", "Слишком много попыток. Подождите и попробуйте снова", 429)
            self._set_rate(key, period, count + 1)

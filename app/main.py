import asyncio
import hashlib
import hmac
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import gettempdir
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from filelock import FileLock, Timeout
from pydantic import Field, SecretStr

from app.auth import COOKIE, access_secret, authorized, new_session
from app.config import ROOT, Settings, key_available
from app.dropbox import normalize_link
from app.errors import MeetingError
from app.jobs import RequestExecutor
from app.models import Stage, StrictModel
from app.storage import JsonRepository


class NewJob(StrictModel):
    filename: str = Field(min_length=1, max_length=255)


class CloudJob(StrictModel):
    url: str = Field(min_length=1, max_length=2048)
    recheck: bool = False


class Login(StrictModel):
    code: SecretStr


class BlobAuthorization(StrictModel):
    job_id: str
    pathname: str


class UnconfiguredRepository:
    def __getattr__(self, name):
        raise MeetingError("database_not_configured", "Подключите базу данных и выполните миграции", 503)


def create_app(settings=None, ai_factory=None, repository=None, cloud=None, blobs=None):
    settings = settings or Settings()
    if repository is None:
        if settings.hosted:
            if settings.database_url.get_secret_value():
                from app.postgres import PostgresRepository
                repository = PostgresRepository(settings.database_url.get_secret_value())
            else:
                repository = UnconfiguredRepository()
        else:
            repository = JsonRepository(settings.data_dir / "jobs")
    temp_root = Path(gettempdir()) / "meeting-analyzer" if settings.hosted else settings.data_dir / "tmp"
    if settings.hosted and blobs is None and settings.blob_read_write_token.get_secret_value():
        from app.blob_store import BlobStore
        blobs = BlobStore()
    executor = RequestExecutor(repository, settings, temp_root, ai_factory, cloud, blobs)
    lock = None if settings.hosted else FileLock(settings.data_dir / ".server.lock")

    @asynccontextmanager
    async def lifespan(app):
        if lock:
            try:
                lock.acquire(timeout=0)
            except Timeout:
                raise RuntimeError("Приложение уже запущено с этой папкой data") from None
        try:
            if not settings.hosted:
                for job in repository.list():
                    if job.status == "processing":
                        repository.update(job.id, status="error", stage=Stage.ERROR, run_token=None,
                                          error_code="interrupted", error_message="Обработка прервана перезапуском сервера. Добавьте запись заново")
                if temp_root.exists():
                    shutil.rmtree(temp_root)
                temp_root.mkdir(parents=True, exist_ok=True)
            yield
        finally:
            if lock:
                lock.release()

    app = FastAPI(title="AI-анализатор видеовстреч", lifespan=lifespan,
                  docs_url=None if settings.hosted else "/docs", openapi_url=None if settings.hosted else "/openapi.json")
    app.state.repo, app.state.executor, app.state.settings = repository, executor, settings

    def error_response(exc):
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.http_status)

    @app.exception_handler(MeetingError)
    async def meeting_error(request, exc):
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return error_response(MeetingError("invalid_request", "Проверьте поля запроса", 422))

    @app.middleware("http")
    async def security(request: Request, call_next):
        try:
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                origin = request.headers.get("origin")
                expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
                if ((origin and origin != expected) or request.headers.get("sec-fetch-site") == "cross-site"):
                    raise MeetingError("origin", "Запрос с другого сайта отклонён", 403)
            public = {"/api/config", "/api/health", "/api/login", "/api/cleanup"}
            if request.url.path.startswith("/api/") and request.url.path not in public:
                if not authorized(settings, request.cookies.get(COOKIE)):
                    raise MeetingError("unauthorized", "Введите код доступа", 401)
            response = await call_next(request)
        except MeetingError as exc:
            response = error_response(exc)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self' https://*.blob.vercel-storage.com https://blob.vercel-storage.com https://vercel.com/api/blob https://vercel.com/api/blob/; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def public_job(job, details=True, reused=False):
        if job.duplicate_of:
            job = repository.get(job.duplicate_of)
            reused = True
        private = {"idempotency_key", "content_hash", "duplicate_of", "source_url", "source_identity",
                   "run_token", "run_deadline", "charged_day", "blob_path", "blob_cleanup_pending"}
        data = job.model_dump(mode="json", exclude=private)
        data["title"] = job.title or job.filename.rsplit(".", 1)[0]
        data["resume"] = " ".join(i.text for i in job.result.notes.summary[:2]) if job.result else ""
        data["reused"] = reused
        data["can_run"] = job.stage == Stage.QUEUED and not job.run_token and job.status == "processing"
        if settings.hosted and job.source == "manual" and job.stage == Stage.AWAITING_UPLOAD:
            data["upload_path"] = job.blob_path
        if not details:
            data.pop("result", None)
        return data

    def check_key(key):
        try:
            UUID(key)
        except ValueError:
            raise MeetingError("invalid_key", "Некорректный идентификатор запроса", 400) from None

    def creation_limit():
        if settings.hosted:
            repository.consume_rate("create", 3600, 40)

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/config")
    def config(request: Request):
        try:
            logged_in = authorized(settings, request.cookies.get(COOKIE))
        except MeetingError:
            logged_in = False
        return {"api_ready": key_available(settings), "hosted": settings.hosted,
                "authenticated": logged_in, "max_upload_bytes": settings.max_upload_bytes,
                "max_duration_seconds": settings.max_duration_seconds,
                "daily_analysis_limit": settings.daily_analysis_limit if settings.hosted else None}

    @app.post("/api/login")
    def login(body: Login, request: Request):
        if not settings.hosted:
            return {"authenticated": True}
        secret = access_secret(settings)
        # A site-wide bucket avoids trusting spoofable client IP headers and bounds brute force.
        repository.consume_rate("login", 600, 20)
        if not hmac.compare_digest(body.code.get_secret_value().encode(), secret.encode()):
            raise MeetingError("unauthorized", "Неверный код доступа", 401)
        response = JSONResponse({"authenticated": True})
        response.set_cookie(COOKIE, new_session(secret), max_age=43200, secure=True,
                            httponly=True, samesite="strict", path="/")
        return response

    @app.post("/api/logout")
    def logout():
        response = JSONResponse({"authenticated": False})
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.post("/api/jobs", status_code=201)
    def create_job(body: NewJob, idempotency_key: Annotated[str, Header(min_length=1, max_length=100)]):
        check_key(idempotency_key)
        filename = body.filename.replace("\\", "/").split("/")[-1].strip()
        if not filename or any(ord(char) < 32 for char in filename):
            raise MeetingError("invalid_filename", "Некорректное имя файла", 400)
        if not repository.by_key(idempotency_key):
            creation_limit()
        metadata = {"blob_path": f"meetings/{uuid4()}/{uuid4()}.bin", "blob_cleanup_pending": True} if settings.hosted else {}
        return public_job(repository.create(filename, idempotency_key, **metadata))

    @app.post("/api/cloud", status_code=201)
    def create_cloud(body: CloudJob, idempotency_key: Annotated[str, Header(min_length=1, max_length=100)]):
        check_key(idempotency_key)
        url, filename = normalize_link(body.url)
        creation_limit()
        job, reused = repository.create_cloud(filename, idempotency_key, url, body.recheck)
        return public_job(job, reused=reused)

    @app.put("/api/jobs/{job_id}/file", status_code=202)
    async def upload(job_id: str, request: Request):
        if settings.hosted:
            raise MeetingError("use_blob", "На сайте загрузите файл напрямую через Blob", 400)
        job, claimed = repository.transition(job_id, Stage.AWAITING_UPLOAD, Stage.RECEIVING)
        if not claimed:
            return public_job(job)
        folder = temp_root / job.id
        path = folder / "source.bin"
        try:
            folder.mkdir(parents=True, exist_ok=False)
            size, digest = 0, hashlib.sha256()
            with path.open("wb") as stream:
                async with asyncio.timeout(600):
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > settings.max_upload_bytes:
                            raise MeetingError("file_too_large", f"Файл больше {settings.max_upload_bytes // 1024**2} МБ", 413)
                        digest.update(chunk)
                        await asyncio.to_thread(stream.write, chunk)
            if not size:
                raise MeetingError("empty_file", "Файл пуст. Выберите другую запись")
            queued, unique = repository.queue_upload(job.id, digest.hexdigest())
            if not unique:
                shutil.rmtree(folder, ignore_errors=True)
            return public_job(queued, reused=not unique)
        except Exception as exc:
            error = exc if isinstance(exc, MeetingError) else MeetingError("upload_interrupted", "Загрузка прервана. Выберите файл заново", 408)
            repository.update(job.id, status="error", stage=Stage.ERROR, error_code=error.code, error_message=error.message)
            shutil.rmtree(folder, ignore_errors=True)
            raise error from None

    @app.post("/api/blob/authorize")
    def authorize_blob(body: BlobAuthorization):
        job = repository.get(body.job_id)
        if (not settings.hosted or job.blob_path != body.pathname or job.stage != Stage.AWAITING_UPLOAD
                or job.status != "processing"):
            raise MeetingError("blob_forbidden", "Недопустимая загрузка", 403)
        repository.consume_rate("blob:" + job.id, 600, 4)
        return {"maximumSizeInBytes": settings.max_upload_bytes, "pathname": job.blob_path}

    @app.post("/api/jobs/{job_id}/cancel-upload")
    def cancel_upload(job_id: str):
        with repository.guard():
            job = repository.get(job_id)
            if job.source != "manual" or job.stage != Stage.AWAITING_UPLOAD or job.status != "processing":
                raise MeetingError("already_started", "Загрузка уже завершена. Проверьте состояние встречи", 409)
            job = repository.update(job.id, status="error", stage=Stage.ERROR,
                                    error_code="upload_cancelled",
                                    error_message="Загрузка отменена. Выберите файл заново")
        # A previously issued token may still be uploading. The daily cleanup removes it later.
        return public_job(job)

    @app.post("/api/jobs/{job_id}/blob", status_code=202)
    def finalize_blob(job_id: str):
        job = repository.get(job_id)
        if not settings.hosted or job.source != "manual" or not job.blob_path or not blobs:
            raise MeetingError("blob_missing", "Хранилище загрузок не настроено", 503)
        if job.stage != Stage.AWAITING_UPLOAD:
            return public_job(job)
        size = blobs.size(job.blob_path)
        if not 0 < size <= settings.max_upload_bytes:
            repository.update(job.id, status="error", stage=Stage.ERROR, error_code="file_too_large", error_message="Файл пуст или превышает допустимый размер")
            executor.cleanup_blob(repository.get(job.id))
            raise MeetingError("file_too_large", "Файл пуст или превышает допустимый размер", 413)
        job, _ = repository.transition(job.id, Stage.AWAITING_UPLOAD, Stage.QUEUED)
        return public_job(job)

    @app.post("/api/jobs/{job_id}/run")
    def run_job(job_id: str):
        result = executor.run(job_id)
        return public_job(result, reused=result.id != job_id)

    @app.get("/api/jobs")
    def list_jobs():
        repository.expire()
        return [public_job(job, details=False) for job in repository.list() if not job.duplicate_of]

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        repository.expire()
        return public_job(repository.get(job_id))

    @app.get("/api/cleanup")
    def cleanup(request: Request):
        secret = settings.cron_secret.get_secret_value()
        if not secret or not hmac.compare_digest(request.headers.get("authorization", ""), "Bearer " + secret):
            raise MeetingError("unauthorized", "Доступ запрещён", 401)
        repository.expire()
        count = 0
        pending = [job for job in repository.list() if job.status != "processing" and job.blob_cleanup_pending]
        for job in pending[:20]:
            executor.cleanup_blob(job)
            count += 1
        return {"checked": count}

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app


app = create_app()

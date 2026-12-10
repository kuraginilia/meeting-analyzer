import asyncio
import hashlib
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from filelock import FileLock, Timeout
from pydantic import Field
from starlette.requests import ClientDisconnect

from app.config import ROOT, Settings, key_available
from app.errors import MeetingError, StorageError
from app.jobs import LocalExecutor
from app.models import Stage, StrictModel
from app.storage import JsonRepository


class NewJob(StrictModel):
    filename: str = Field(min_length=1, max_length=255)


def create_app(settings: Settings | None = None, ai_factory=None) -> FastAPI:
    settings = settings or Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    repository = JsonRepository(settings.data_dir / "jobs")
    temp_root = settings.data_dir / "tmp"
    executor = LocalExecutor(repository, settings, ai_factory)
    lock = FileLock(settings.data_dir / ".server.lock")

    @asynccontextmanager
    async def lifespan(app):
        try:
            lock.acquire(timeout=0)
        except Timeout:
            raise RuntimeError("Lite уже запущен с этой папкой data. Используйте один процесс сервера") from None
        try:
            for job in repository.list():
                if job.status == "processing":
                    executor.fail(job.id, MeetingError("interrupted", "Обработка прервана перезапуском сервера. Загрузите файл заново"))
            # temp_root is a fixed child of data_dir; never user supplied.
            if temp_root.exists():
                shutil.rmtree(temp_root)
            temp_root.mkdir(parents=True, exist_ok=True)
            yield
        finally:
            await asyncio.to_thread(executor.close)
            lock.release()

    app = FastAPI(title="AI-анализатор видеовстреч", lifespan=lifespan)
    app.state.repo = repository
    app.state.executor = executor
    app.state.settings = settings

    @app.exception_handler(MeetingError)
    async def meeting_error(request, exc):
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}},
                            status_code=exc.http_status)

    @app.middleware("http")
    async def local_security(request: Request, call_next):
        # Local app has no authentication; reject browser requests from foreign origins.
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
            if origin and origin != expected:
                return JSONResponse({"error": {"code": "origin", "message": "Запрос с другого сайта отклонён"}}, status_code=403)
            if request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"error": {"code": "origin", "message": "Запрос с другого сайта отклонён"}}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def public_job(job, details=True):
        data = job.model_dump(mode="json", exclude={"idempotency_key", "content_hash", "duplicate_of"})
        if not details:
            data.pop("result", None)
        data.update(executor.unsaved_errors.get(job.id, {}))
        return data

    @app.get("/api/config")
    def config():
        return {"api_ready": key_available(settings), "max_upload_bytes": settings.max_upload_bytes,
                "max_duration_seconds": settings.max_duration_seconds}

    @app.post("/api/jobs", status_code=201)
    def create_job(body: NewJob,
                   idempotency_key: Annotated[str, Header(min_length=1, max_length=100)]):
        try:
            UUID(idempotency_key)
        except ValueError:
            raise MeetingError("invalid_key", "Некорректный идентификатор запроса", 400) from None
        filename = body.filename.replace("\\", "/").split("/")[-1].strip()
        if not filename or any(ord(char) < 32 for char in filename):
            raise MeetingError("invalid_filename", "Некорректное имя файла", 400)
        return public_job(repository.create(filename, idempotency_key))

    @app.put("/api/jobs/{job_id}/file", status_code=202)
    async def upload(job_id: str, request: Request):
        job, claimed = repository.transition(job_id, Stage.AWAITING_UPLOAD, Stage.RECEIVING)
        if not claimed:
            return public_job(job)  # same task never executes twice
        folder = temp_root / job.id
        path = folder / "source.bin"
        try:
            length = request.headers.get("content-length")
            if length and int(length) > settings.max_upload_bytes:
                raise MeetingError("file_too_large", "Файл больше 500 МБ. Загрузите запись меньшего размера", 413)
            folder.mkdir(parents=True, exist_ok=False)
            size = 0
            content_hash = hashlib.sha256()
            # Raw File body avoids multipart spooling before our streaming size check.
            with path.open("wb") as stream:
                async with asyncio.timeout(600):
                    async for chunk in request.stream():
                        size += len(chunk)
                        content_hash.update(chunk)
                        if size > settings.max_upload_bytes:
                            raise MeetingError("file_too_large", "Файл больше 500 МБ. Загрузите запись меньшего размера", 413)
                        await asyncio.to_thread(stream.write, chunk)
            if not size:
                raise MeetingError("empty_file", "Файл пуст. Выберите другую запись")
            job, queued = repository.queue_upload(job.id, content_hash.hexdigest())
            if queued:
                executor.submit(job.id, path)
            else:
                shutil.rmtree(folder, ignore_errors=True)
            return public_job(job)
        except MeetingError as exc:
            executor.fail(job.id, exc)
            shutil.rmtree(folder, ignore_errors=True)
            raise
        except (ClientDisconnect, TimeoutError):
            executor.fail(job.id, MeetingError("upload_interrupted", "Загрузка прервана. Выберите файл заново"))
            shutil.rmtree(folder, ignore_errors=True)
            raise MeetingError("upload_interrupted", "Загрузка прервана. Выберите файл заново", 408) from None
        except (OSError, ValueError):
            executor.fail(job.id, StorageError())
            shutil.rmtree(folder, ignore_errors=True)
            raise StorageError() from None

    @app.get("/api/jobs")
    def list_jobs():
        jobs = repository.list()
        # Reservations that never received a file should not stay active indefinitely.
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
        for job in jobs:
            if job.stage == Stage.AWAITING_UPLOAD and job.updated_at < cutoff:
                executor.fail(job.id, MeetingError("upload_expired", "Загрузка не началась. Выберите файл заново"))
        return [public_job(job, details=False) for job in repository.list() if job.duplicate_of is None]

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        return public_job(repository.get(job_id))

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app


app = create_app()

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.errors import MeetingError
from app.main import create_app
from app.models import Stage
from app.storage import JsonRepository
from tests.conftest import FakeAI
from tests.test_api import reserve
from tests.test_dropbox import LINK


class FakeCloud:
    def __init__(self, path):
        self.content = path.read_bytes()
        self.calls = 0

    def download(self, canonical, target, limit, budget):
        self.calls += 1
        target.write_bytes(self.content)
        return hashlib.sha256(self.content).hexdigest()


def cloud_job(client, recheck=False, url=LINK):
    response = client.post("/api/cloud", json={"url": url, "recheck": recheck},
                           headers={"Idempotency-Key": str(uuid4())})
    assert response.status_code == 201, response.text
    return response.json()


def test_cloud_cached_changed_and_cross_source(settings, media_files):
    cloud, ai = FakeCloud(media_files["mp4"]), FakeAI()
    with TestClient(create_app(settings, lambda: ai, cloud=cloud)) as client:
        first = cloud_job(client)
        final = client.post(f"/api/jobs/{first['id']}/run").json()
        assert final["status"] == "done" and final["source"] == "dropbox"
        assert final["resume"] and final["title"] == "file"
        cached = cloud_job(client, url=LINK + "&dl=0&st=temporary")
        assert cached["id"] == first["id"] and cached["reused"]
        assert cloud.calls == ai.transcribe_calls == ai.summary_calls == 1
        same = cloud_job(client, recheck=True)
        assert client.post(f"/api/jobs/{same['id']}/run").json()["id"] == first["id"]
        assert cloud.calls == 2 and ai.transcribe_calls == 1
        different_link = cloud_job(client, url=LINK.replace("example", "another"))
        assert client.post(f"/api/jobs/{different_link['id']}/run").json()["id"] == first["id"]
        assert cloud_job(client, url=LINK.replace("example", "another"))["id"] == first["id"]
        assert cloud.calls == 3
        manual = reserve(client)
        duplicate = client.put(f"/api/jobs/{manual['id']}/file", content=cloud.content).json()
        assert duplicate["id"] == first["id"] and duplicate["reused"]
        assert ai.transcribe_calls == 1
        cloud.content = media_files["webm"].read_bytes()
        changed = cloud_job(client, recheck=True)
        updated = client.post(f"/api/jobs/{changed['id']}/run").json()
        assert updated["id"] != first["id"] and updated["status"] == "done"
        assert ai.transcribe_calls == 2


def test_run_is_explicit_and_idempotent(settings, media_files):
    ai = FakeAI()
    with TestClient(create_app(settings, lambda: ai)) as client:
        job = reserve(client)
        assert client.post(f"/api/jobs/{job['id']}/run").status_code == 409
        client.put(f"/api/jobs/{job['id']}/file", content=media_files["mp4"].read_bytes())
        assert ai.transcribe_calls == 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: client.post(f"/api/jobs/{job['id']}/run"), range(2)))
        assert ai.transcribe_calls == ai.summary_calls == 1


@pytest.mark.parametrize("access_code", ["test-access-code-long-enough", "demo"])
def test_access_and_fail_closed(settings, access_code):
    repo = JsonRepository(settings.data_dir / "jobs")
    hosted = Settings(_env_file=None, vercel="1", app_access_code=access_code,
                      openai_api_key="", data_dir=settings.data_dir)
    assert hosted.max_upload_bytes == 400 * 1024**2
    with TestClient(create_app(hosted, repository=repo), base_url="https://testserver") as client:
        assert client.get("/api/jobs").status_code == 401
        assert client.get("/api/config").json()["authenticated"] is False
        assert client.post("/api/login", json={"code": "wrong"}).status_code == 401
        logged = client.post("/api/login", json={"code": access_code})
        assert logged.status_code == 200 and "HttpOnly" in logged.headers["set-cookie"]
        assert "Secure" in logged.headers["set-cookie"] and "SameSite=strict" in logged.headers["set-cookie"]
        assert client.get("/api/jobs").status_code == 200
        assert "test-access" not in client.get("/api/config").text
        assert client.post("/api/logout").status_code == 200
        assert client.get("/api/jobs").status_code == 401
    hosted.app_access_code = Settings(_env_file=None).app_access_code
    with TestClient(create_app(hosted, repository=repo), base_url="https://testserver") as client:
        assert client.get("/api/jobs").status_code == 503


def test_daily_limit_is_atomic_and_utc(settings):
    repo = JsonRepository(settings.data_dir / "jobs")
    jobs = [repo.create("x.mp4", str(uuid4())) for _ in range(10)]

    def charge(job):
        try:
            repo.charge(job.id, 2)
            return True
        except MeetingError as exc:
            assert exc.code == "daily_limit"
            return False
    with ThreadPoolExecutor(max_workers=10) as pool:
        assert sum(pool.map(charge, jobs)) == 2
    assert sum(j.charged_day == datetime.now(timezone.utc).date().isoformat() for j in repo.list()) == 2
    repo.charge(next(j.id for j in repo.list() if j.charged_day), 2)


def test_expired_execution_no_automatic_restart(settings):
    repo = JsonRepository(settings.data_dir / "jobs")
    job = repo.create("x.mp4", "key", stage=Stage.QUEUED)
    claimed, won = repo.claim(job.id, 1)
    assert won
    repo.update(job.id, run_deadline=datetime.now(timezone.utc) - timedelta(seconds=1))
    repo.expire()
    assert repo.get(job.id).status == "error"
    assert repo.claim(job.id, 100)[1] is False


class FakeBlobs:
    def __init__(self, content):
        self.content = content
        self.deleted = []

    def size(self, path):
        return len(self.content)

    def download(self, path, target, limit, budget):
        target.write_bytes(self.content)
        return hashlib.sha256(self.content).hexdigest()

    def delete(self, path):
        self.deleted.append(path)


def test_hosted_blob_flow_limit_and_cleanup(settings, media_files, monkeypatch):
    import app.main
    monkeypatch.setattr("app.jobs.shutil.disk_usage", lambda p: type("Disk", (), {"free": 20 * 1024**2})())
    repo = JsonRepository(settings.data_dir / "jobs")
    hosted = Settings(_env_file=None, vercel="1", app_access_code="test-code-at-least-sixteen",
                      data_dir=settings.data_dir, openai_api_key="", daily_analysis_limit=1)
    blobs, ai = FakeBlobs(media_files["mp4"].read_bytes()), FakeAI()
    with TestClient(app.main.create_app(hosted, lambda: ai, repository=repo, blobs=blobs), base_url="https://testserver") as client:
        client.post("/api/login", json={"code": "test-code-at-least-sixteen"})
        interrupted = reserve(client, filename="interrupted.mp4")
        cancelled = client.post(f"/api/jobs/{interrupted['id']}/cancel-upload")
        assert cancelled.json()["error_code"] == "upload_cancelled"
        assert client.post("/api/blob/authorize", json={
            "job_id": interrupted["id"], "pathname": interrupted["upload_path"]}).status_code == 403
        assert client.post(f"/api/jobs/{interrupted['id']}/run").json()["status"] == "error"
        assert ai.transcribe_calls == 0
        job = reserve(client)
        allowed = client.post("/api/blob/authorize", json={"job_id": job["id"], "pathname": job["upload_path"]})
        assert allowed.status_code == 200
        assert client.post("/api/blob/authorize", json={"job_id": job["id"], "pathname": "other"}).status_code == 403
        assert client.post(f"/api/jobs/{job['id']}/blob").status_code == 202
        assert client.post(f"/api/jobs/{job['id']}/cancel-upload").status_code == 409
        assert client.post(f"/api/jobs/{job['id']}/run").json()["status"] == "done"
        assert len(blobs.deleted) == 1
        second = reserve(client, filename="other.mp4")
        blobs.content = media_files["webm"].read_bytes()
        client.post(f"/api/jobs/{second['id']}/blob")
        failed = client.post(f"/api/jobs/{second['id']}/run").json()
        assert failed["error_code"] == "daily_limit"
        assert ai.transcribe_calls == 1 and len(blobs.deleted) == 2

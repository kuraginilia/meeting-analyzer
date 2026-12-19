import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.errors import MeetingError
from app.main import create_app
from tests.conftest import FakeAI


def reserve(client, filename="встреча.mp4", key=None):
    response = client.post("/api/jobs", json={"filename": filename},
                           headers={"Idempotency-Key": key or str(uuid4())})
    assert response.status_code == 201
    return response.json()


def await_job(client, job_id):
    for _ in range(150):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] != "processing":
            return job
        time.sleep(.02)
    pytest.fail("Job timed out")


def test_upload_poll_history_restart_and_no_duplicate(settings, media_files):
    ai = FakeAI()
    app = create_app(settings, lambda: ai)
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        connect = page.headers["content-security-policy"].split("connect-src ")[1].split(";")[0].split()
        assert "https://vercel.com/api/blob" in connect
        assert "https://vercel.com/api/blob/" in connect
        assert "*" not in connect and "https://vercel.com" not in connect
        assert client.get("/static/app.js").status_code == 200
        key = str(uuid4())
        job = reserve(client, key=key)
        assert reserve(client, key=key)["id"] == job["id"]
        url = f"/api/jobs/{job['id']}/file"
        data = media_files["mp4"].read_bytes()
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: client.put(url, content=data), range(2)))
        assert all(response.status_code == 202 for response in responses)
        client.post(f"/api/jobs/{job['id']}/run")
        final = await_job(client, job["id"])
        assert final["status"] == "done", final
        assert final["stage"] == "done"
        assert ai.transcribe_calls == ai.summary_calls == 1
        assert "idempotency_key" not in final
        history = client.get("/api/jobs").json()
        assert "result" not in history[0]
        assert history[0]["filename"] == "встреча.mp4"
        assert not list((settings.data_dir / "tmp").iterdir())
    with TestClient(create_app(settings, lambda: ai)) as client:
        restored = client.get(f"/api/jobs/{job['id']}").json()
        assert restored["result"] == final["result"]


def test_interrupted_jobs_not_restarted(settings):
    app = create_app(settings)
    with TestClient(app) as client:
        job = reserve(client)
    with TestClient(create_app(settings)) as client:
        interrupted = client.get(f"/api/jobs/{job['id']}").json()
        assert interrupted["error_code"] == "interrupted"


def test_invalid_video_no_paid_calls(settings):
    ai = FakeAI()
    with TestClient(create_app(settings, lambda: ai)) as client:
        job = reserve(client)
        client.put(f"/api/jobs/{job['id']}/file", content=b"fake video")
        client.post(f"/api/jobs/{job['id']}/run")
        result = await_job(client, job["id"])
        assert result["error_code"] == "unsupported_format"
    assert ai.transcribe_calls == ai.summary_calls == 0


def test_streaming_limit(settings):
    settings.max_upload_bytes = 16
    with TestClient(create_app(settings)) as client:
        job = reserve(client)
        response = client.put(f"/api/jobs/{job['id']}/file", content=iter([b"x" * 10, b"y" * 10]))
        assert response.status_code == 413
        assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "error"
        assert not list((settings.data_dir / "tmp").iterdir())


def test_empty_upload(settings):
    with TestClient(create_app(settings)) as client:
        job = reserve(client)
        assert client.put(f"/api/jobs/{job['id']}/file", content=b"").status_code == 422


def test_network_failure_no_retries(settings, media_files):
    ai = FakeAI(error=MeetingError("api_timeout", "Сервис не ответил"))
    with TestClient(create_app(settings, lambda: ai)) as client:
        job = reserve(client)
        client.put(f"/api/jobs/{job['id']}/file", content=media_files["mp4"].read_bytes())
        client.post(f"/api/jobs/{job['id']}/run")
        result = await_job(client, job["id"])
        assert result["error_code"] == "api_timeout"
    assert ai.transcribe_calls == 1 and ai.summary_calls == 0


def test_local_origin_and_secret_is_not_exposed(settings):
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/jobs", json={"filename": "x.mp4"},
                               headers={"Origin": "https://evil.example", "Idempotency-Key": str(uuid4())})
        assert response.status_code == 403
        assert "openai_api_key" not in client.get("/api/config").text
        assert client.get("/.env").status_code == 404


def test_unsafe_filename_is_display_metadata_only(settings):
    with TestClient(create_app(settings)) as client:
        job = reserve(client, "../../<img src=x onerror=alert(1)>.mp4")
        assert job["filename"] == "<img src=x onerror=alert(1)>.mp4"
        assert client.get("/api/jobs/not-a-uuid").status_code == 404


def test_identical_video_different_requests_one_paid_call(settings, media_files):
    gate = threading.Event()
    entered = threading.Event()

    class SlowAI(FakeAI):
        def transcribe(self, audio):
            entered.set()
            assert gate.wait(10)
            return super().transcribe(audio)

    ai = SlowAI()
    with TestClient(create_app(settings, lambda: ai)) as client:
        first = reserve(client)
        second = reserve(client)
        data = media_files["mp4"].read_bytes()
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            client.put(f"/api/jobs/{first['id']}/file", content=data)
            future = pool.submit(client.post, f"/api/jobs/{first['id']}/run")
            assert entered.wait(5)
            duplicate = client.put(f"/api/jobs/{second['id']}/file", content=data).json()
            assert duplicate["id"] == first["id"]
            assert len(client.get("/api/jobs").json()) == 1
        finally:
            gate.set()
            pool.shutdown(wait=True)
        assert future.result().json()["status"] == "done"
        assert await_job(client, first["id"])["status"] == "done"
    assert ai.transcribe_calls == ai.summary_calls == 1

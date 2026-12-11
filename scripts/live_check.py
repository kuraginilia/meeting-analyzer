"""Explicit, paid end-to-end check against a running local server.

Cached job IDs prevent an accidental second paid run after a local interruption.
Results are private: reports/live-results.json. Semantic review is done separately.
"""
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import httpx

from app.config import ROOT, Settings, key_available


def write(path: Path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def main():
    if not key_available(Settings()):
        raise SystemExit("OPENAI_API_KEY отсутствует; реальный прогон остановлен")
    reports = ROOT / "reports"
    reports.mkdir(exist_ok=True)
    state_path = reports / "live-jobs.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    results = {}
    with httpx.Client(base_url="http://127.0.0.1:8765", timeout=60, trust_env=False) as client:
        for scenario, extension in [("planning", "mp4"), ("smalltalk", "webm")]:
            video = ROOT / "test_data" / scenario / f"meeting.{extension}"
            if not video.exists():
                raise SystemExit("Сначала сгенерируйте обе контрольные записи")
            reservation = state.setdefault(scenario, {"key": str(uuid4())})
            write(state_path, state)
            response = client.post("/api/jobs", json={"filename": f"{scenario}.{extension}"},
                                   headers={"Idempotency-Key": reservation["key"]})
            response.raise_for_status()
            job = response.json()
            reservation["job_id"] = job["id"]
            write(state_path, state)
            if job["stage"] == "awaiting_upload":
                with video.open("rb") as stream:
                    response = client.put(f"/api/jobs/{job['id']}/file", content=stream,
                                          headers={"Content-Type": "application/octet-stream"})
                response.raise_for_status()
            if client.get(f"/api/jobs/{job['id']}").json().get("can_run"):
                client.post(f"/api/jobs/{job['id']}/run", timeout=290).raise_for_status()
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                response = client.get(f"/api/jobs/{job['id']}")
                response.raise_for_status()
                job = response.json()
                if job["status"] != "processing":
                    break
                time.sleep(2)
            else:
                raise SystemExit("Ожидание задачи истекло; повторный запуск проверит тот же ID")
            results[scenario] = job
            write(reports / "live-results.json", {"checked_at": datetime.now(timezone.utc).isoformat(),
                                                   "results": results})
            if job["status"] != "done":
                print(f"{scenario}: ERROR {job['error_code']}: {job['error_message']}")
                raise SystemExit(1)
            notes = job["result"]["notes"]
            counts = {name: len(notes[name]) for name in ("decisions", "tasks", "open_questions")}
            expected = {"decisions": 2, "tasks": 3, "open_questions": 1} if scenario == "planning" else dict.fromkeys(counts, 0)
            assert counts == expected, f"Counts differ for {scenario}: {counts} != {expected}"
            if scenario == "planning":
                tasks = notes["tasks"]
                assert sum(t["assignee"] is not None and t["deadline"] is not None for t in tasks) == 1
                assert sum(t["assignee"] is not None and t["deadline"] is None for t in tasks) == 1
                assert sum(t["assignee"] is None and t["deadline"] is None for t in tasks) == 1
            print(f"{scenario}: PASS, counts={counts}, duration={job['result']['duration_seconds']:.1f}s", flush=True)
    print("See reports/live-results.json; semantic comparison with test_data/REFERENCE.md is still required.")


if __name__ == "__main__":
    main()

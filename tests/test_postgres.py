import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest

from app.errors import MeetingError
from app.models import Stage
from app.postgres import PostgresRepository

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="Test Postgres is provided in CI")


@pytest.fixture
def repo():
    url = os.environ["TEST_DATABASE_URL"]
    repository = PostgresRepository(url)
    repository.migrate()
    with psycopg.connect(url) as connection:
        connection.execute("TRUNCATE meeting_jobs, meeting_rates")
    return repository


def test_persistence_transactions_and_idempotency(repo):
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = list(pool.map(lambda _: repo.create("meeting.mp4", "same"), range(12)))
    assert len({j.id for j in jobs}) == 1
    new_instance = PostgresRepository(repo.url)
    assert new_instance.get(jobs[0].id).filename == "meeting.mp4"
    with pytest.raises(MeetingError):
        repo.create("different.mp4", "same")


def test_run_claim_and_completed_hash_reuse(repo):
    first = repo.create("first.mp4", "first")
    repo.queue_upload(first.id, "hash")
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda _: repo.claim(first.id, 100, True)[1], range(12)))
    assert sum(claims) == 1
    repo.update(first.id, status="done", stage=Stage.DONE, run_token=None)
    second = repo.create("second.mp4", "second")
    existing, unique = repo.queue_upload(second.id, "hash")
    assert existing.id == first.id and not unique


def test_daily_limit_cannot_race(repo):
    jobs = [repo.create("meeting.mp4", str(uuid4())) for _ in range(12)]

    def charge(job):
        try:
            repo.charge(job.id, 3)
            return True
        except MeetingError as exc:
            assert exc.code == "daily_limit"
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(charge, jobs)) == 3


def test_preview_instance_does_not_invalidate_active_job(repo):
    job = repo.create("meeting.mp4", "first", stage=Stage.QUEUED)
    repo.claim(job.id, 100)
    second = PostgresRepository(repo.url)
    second.expire()
    assert second.get(job.id).status == "processing"


def test_rate_counter_shared_between_connections(repo):
    repo.consume_rate("create", 600, 1)
    with pytest.raises(MeetingError) as error:
        PostgresRepository(repo.url).consume_rate("create", 600, 1)
    assert error.value.code == "rate_limit"

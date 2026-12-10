from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from app.ai import validate_evidence
from app.errors import MeetingError, StorageError
from app.media import extract_audio, validate_media
from app.models import EvidenceItem, MeetingSummary, Stage
from app.processing import process_meeting
from app.storage import JsonRepository
from tests.conftest import FakeAI


def test_repository_atomic_idempotency_and_persistence(tmp_path):
    repo = JsonRepository(tmp_path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = list(pool.map(lambda _: repo.create("встреча.mp4", "same-key"), range(20)))
    assert len({j.id for j in jobs}) == 1
    assert len(list(tmp_path.glob("*.json"))) == 1
    assert JsonRepository(tmp_path).get(jobs[0].id).filename == "встреча.mp4"
    with pytest.raises(MeetingError, match="другим файлом"):
        repo.create("другая.mp4", "same-key")


def test_claim_once(tmp_path):
    repo = JsonRepository(tmp_path)
    job = repo.create("x.mp4", "x")
    with ThreadPoolExecutor(max_workers=8) as pool:
        claimed = list(pool.map(lambda _: repo.transition(job.id, Stage.AWAITING_UPLOAD,
                                                         Stage.RECEIVING)[1], range(20)))
    assert sum(claimed) == 1


def test_corrupt_storage_is_not_silently_discarded(tmp_path):
    repo = JsonRepository(tmp_path)
    job = repo.create("x.mp4", "x")
    (tmp_path / f"{job.id}.json").write_text("broken", encoding="utf-8")
    with pytest.raises(StorageError):
        repo.list()


def test_path_traversal(tmp_path):
    with pytest.raises(MeetingError):
        JsonRepository(tmp_path).get("../../.env")


@pytest.mark.parametrize("container", ["mp4", "webm"])
def test_real_media_and_content_not_extension(media_files, tmp_path, container):
    path = tmp_path / "wrong.exe"
    path.write_bytes(media_files[container].read_bytes())
    info = validate_media(path, 500 * 1024**2, 600)
    assert info.container == container
    assert .9 <= info.duration <= 1.1
    audio = tmp_path / "audio.mp3"
    extract_audio(path, audio, 600)
    assert audio.exists() and audio.stat().st_size < 25_000_000


@pytest.mark.parametrize("contents,code", [(b"", "empty_file"), (b"hello", "unsupported_format"),
                                          (b"\0\0\0\x18ftypisom" + b"\0" * 40, "invalid_duration")])
def test_bad_files(tmp_path, contents, code):
    path = tmp_path / "fake.mp4"
    path.write_bytes(contents)
    with pytest.raises(MeetingError) as error:
        validate_media(path, 500 * 1024**2, 600)
    assert error.value.code == code


def test_missing_audio(media_files):
    with pytest.raises(MeetingError) as error:
        validate_media(media_files["no_audio"], 500 * 1024**2, 600)
    assert error.value.code == "no_audio"


def test_size_boundary(media_files):
    path = media_files["mp4"]
    validate_media(path, path.stat().st_size, 600)
    with pytest.raises(MeetingError) as error:
        validate_media(path, path.stat().st_size - 1, 600)
    assert error.value.code == "file_too_large"


@pytest.mark.parametrize("duration,accepted", [("00:10:00.00", True), ("00:10:00.01", False)])
def test_ten_minute_boundary(media_files, duration, accepted):
    from subprocess import CompletedProcess
    metadata = f"Duration: {duration}\n Stream #0:0 Video: h264\n Stream #0:1 Audio: aac"
    with patch("app.media.run_ffmpeg", return_value=CompletedProcess([], 1, b"", metadata.encode())):
        if accepted:
            assert validate_media(media_files["mp4"], 500 * 1024**2, 600).duration == 600
        else:
            with pytest.raises(MeetingError) as error:
                validate_media(media_files["mp4"], 500 * 1024**2, 600)
            assert error.value.code == "too_long"


def test_pipeline_stages_and_cleanup(settings, media_files, tmp_path):
    path = tmp_path / "source.bin"
    path.write_bytes(media_files["mp4"].read_bytes())
    stages = []
    ai = FakeAI()
    result = process_meeting(path, {}, stages.append, settings=settings, ai=ai)
    assert stages == [Stage.VALIDATING, Stage.EXTRACTING, Stage.TRANSCRIBING, Stage.ANALYZING]
    assert result.notes.tasks[0].assignee is None
    assert result.notes.tasks[0].deadline is None
    assert ai.transcribe_calls == ai.summary_calls == 1
    assert list(tmp_path.iterdir()) == [path]


def test_empty_transcript_no_summary(settings, media_files, tmp_path):
    path = tmp_path / "source.bin"
    path.write_bytes(media_files["mp4"].read_bytes())
    ai = FakeAI(transcript=" \n ")
    with pytest.raises(MeetingError) as error:
        process_meeting(path, {}, lambda _: None, settings=settings, ai=ai)
    assert error.value.code == "empty_transcript"
    assert ai.summary_calls == 0
    assert list(tmp_path.iterdir()) == [path]


def test_extraction_failure_does_not_call_ai(settings, media_files):
    ai = FakeAI()
    with patch("app.processing.extract_audio", side_effect=MeetingError("audio", "bad")):
        with pytest.raises(MeetingError):
            process_meeting(media_files["mp4"], {}, lambda _: None, settings=settings, ai=ai)
    assert ai.transcribe_calls == 0


def test_invalid_evidence_rejected():
    notes = MeetingSummary(summary=[], decisions=[EvidenceItem(text="Выдумка", evidence="Не сказано")],
                           tasks=[], open_questions=[])
    with pytest.raises(MeetingError) as error:
        validate_evidence(notes, "Погода хорошая")
    assert error.value.code == "invalid_evidence"


def test_quote_whitespace_and_case_normalization():
    notes = MeetingSummary(summary=[EvidenceItem(text="Погода", evidence="Погода хорошая")],
                           decisions=[], tasks=[], open_questions=[])
    validate_evidence(notes, "ПОГОДА\n хорошая")


@pytest.mark.parametrize("field,value", [("assignee", "Михаил"), ("deadline", "завтра"), ("assignee", "")])
def test_task_fields_must_be_grounded(field, value):
    from app.models import TaskItem
    task = dict(text="Проверить звук", evidence="Нужно проверить звук.", assignee=None, deadline=None)
    task[field] = value
    notes = MeetingSummary(summary=[], decisions=[], tasks=[TaskItem(**task)], open_questions=[])
    with pytest.raises(MeetingError) as error:
        validate_evidence(notes, "Нужно проверить звук.")
    assert error.value.code == "invalid_task"


import pytest

from app.config import Settings
from app.media import run_ffmpeg
from app.models import EvidenceItem, MeetingSummary, TaskItem

TRANSCRIPT = "Анна подготовит отчёт до пятницы. Борис отправит приглашения. Нужно проверить звук."


class FakeAI:
    def __init__(self, transcript=TRANSCRIPT, error=None):
        self.transcript = transcript
        self.error = error
        self.transcribe_calls = 0
        self.summary_calls = 0

    def transcribe(self, audio):
        assert audio.exists() and audio.stat().st_size < 25_000_000
        self.transcribe_calls += 1
        if self.error:
            raise self.error
        return self.transcript, {}

    def summarize(self, transcript):
        self.summary_calls += 1
        return MeetingSummary(
            summary=[EvidenceItem(text="Обсудили подготовку встречи", evidence="Нужно проверить звук.")],
            decisions=[],
            tasks=[TaskItem(text="Проверить звук", evidence="Нужно проверить звук.",
                            assignee=None, deadline=None)],
            open_questions=[],
        ), {}


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, openai_api_key="", data_dir=tmp_path / "data")


@pytest.fixture(scope="session")
def media_files(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    files = {}
    for extension, codecs in [("mp4", ["-c:v", "libx264", "-c:a", "aac"]),
                              ("webm", ["-c:v", "libvpx-vp9", "-c:a", "libopus"])]:
        path = root / f"sample.{extension}"
        result = run_ffmpeg(["-y", "-f", "lavfi", "-i", "color=c=gray:s=160x90:r=2",
                             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000",
                             "-t", "1", *codecs, str(path)])
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        files[extension] = path
    no_audio = root / "silent.mp4"
    result = run_ffmpeg(["-y", "-f", "lavfi", "-i", "color=s=160x90:r=2", "-t", "1",
                         "-c:v", "libx264", str(no_audio)])
    assert result.returncode == 0
    files["no_audio"] = no_audio
    return files

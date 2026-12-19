from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from app.ai import AIClient, OpenAIClient, validate_evidence
from app.config import Settings
from app.errors import MeetingError
from app.media import extract_audio, validate_media
from app.models import MeetingResult, Stage


def process_meeting(
    video_path: Path,
    metadata: dict,
    on_stage: Callable[[Stage], None],
    *,
    settings: Settings,
    ai: AIClient | None = None,
    budget=None,
) -> MeetingResult:
    """Shared local/cloud pipeline. Knows nothing about HTTP, queues or persistence.

    The caller owns and removes the video; this function owns its temporary audio.
    """
    on_stage(Stage.VALIDATING)
    if budget:
        budget.remaining()
    info = validate_media(video_path, settings.max_upload_bytes, settings.max_duration_seconds,
                          timeout=budget.remaining(15) if budget else 15)
    with TemporaryDirectory(prefix="audio-", dir=video_path.parent) as temp:
        audio = Path(temp) / "audio.mp3"
        on_stage(Stage.EXTRACTING)
        extract_audio(video_path, audio, settings.max_duration_seconds,
                      timeout=budget.remaining(80) if budget else 90)
        client = ai if ai is not None else OpenAIClient(settings, budget=budget)
        on_stage(Stage.TRANSCRIBING)
        transcript, transcription_usage = client.transcribe(audio)
        transcript = transcript.strip()
        if not transcript:
            raise MeetingError("empty_transcript", "Речь не распознана. Проверьте, что в записи слышен разговор")
        on_stage(Stage.ANALYZING)
        notes, summary_usage = client.summarize(transcript)
        validate_evidence(notes, transcript)
        return MeetingResult(
            transcript=transcript, notes=notes, duration_seconds=info.duration,
            container=info.container, transcription_model=settings.transcription_model,
            summary_model=settings.summary_model,
            usage={"transcription": transcription_usage, "summary": summary_usage},
        )

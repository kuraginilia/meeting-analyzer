from datetime import datetime, timezone
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceItem(StrictModel):
    text: str
    evidence: str = Field(description="Короткая дословная цитата из расшифровки")


class TaskItem(EvidenceItem):
    assignee: str | None = Field(description="Только явно названный исполнитель; иначе null")
    deadline: str | None = Field(description="Дословная формулировка срока из расшифровки; иначе null")


class MeetingSummary(StrictModel):
    summary: list[EvidenceItem]
    decisions: list[EvidenceItem]
    tasks: list[TaskItem]
    open_questions: list[EvidenceItem]


class Stage(StrEnum):
    AWAITING_UPLOAD = "awaiting_upload"
    RECEIVING = "receiving"
    QUEUED = "queued"
    VALIDATING = "validating"
    EXTRACTING = "extracting_audio"
    TRANSCRIBING = "transcribing"
    ANALYZING = "analyzing"
    DONE = "done"
    ERROR = "error"


class MeetingResult(StrictModel):
    transcript: str
    notes: MeetingSummary
    duration_seconds: float
    container: str
    transcription_model: str
    summary_model: str
    schema_version: int = 1
    prompt_version: str = "1"
    usage: dict = Field(default_factory=dict)


class Job(StrictModel):
    id: str
    idempotency_key: str
    filename: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    status: Literal["processing", "done", "error"] = "processing"
    stage: Stage = Stage.AWAITING_UPLOAD
    error_code: str | None = None
    error_message: str | None = None
    result: MeetingResult | None = None
    content_hash: str | None = None
    duplicate_of: str | None = None
    title: str = ""
    source: Literal["manual", "dropbox"] = "manual"
    source_url: str | None = None
    source_identity: str | None = None
    blob_path: str | None = None
    blob_cleanup_pending: bool = False
    run_token: str | None = None
    run_deadline: datetime | None = None
    charged_day: str | None = None

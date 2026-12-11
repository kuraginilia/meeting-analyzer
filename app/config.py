from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)
    openai_api_key: SecretStr = SecretStr("")
    transcription_model: str = "gpt-transcribe"
    summary_model: str = "gpt-6.2-sol"
    data_dir: Path = ROOT / "data"
    max_upload_bytes: int = 500 * 1024 * 1024
    max_duration_seconds: float = 600
    api_timeout_seconds: float = 180
    vercel: str = ""
    database_url: SecretStr = SecretStr("")
    database_url_unpooled: SecretStr = SecretStr("")
    app_access_code: SecretStr = SecretStr("")
    blob_read_write_token: SecretStr = SecretStr("")
    cron_secret: SecretStr = SecretStr("")
    daily_analysis_limit: int = Field(default=10, ge=1, le=100)
    run_budget_seconds: float = 270

    @property
    def hosted(self) -> bool:
        return bool(self.vercel)

    @model_validator(mode="after")
    def hosted_limits(self):
        if self.hosted:
            self.max_upload_bytes = min(self.max_upload_bytes, 400 * 1024 * 1024)
            self.api_timeout_seconds = min(self.api_timeout_seconds, 100)
        return self


def key_available(settings: Settings) -> bool:
    value = settings.openai_api_key.get_secret_value().strip()
    return bool(value) and value not in {"your-key", "sk-...", "YOUR_API_KEY"}

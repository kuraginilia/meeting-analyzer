from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")
    openai_api_key: SecretStr = SecretStr("")
    transcription_model: str = "gpt-transcribe"
    summary_model: str = "gpt-6.2-sol"
    data_dir: Path = ROOT / "data"
    max_upload_bytes: int = 500 * 1024 * 1024
    max_duration_seconds: float = 600
    api_timeout_seconds: float = 180


def key_available(settings: Settings) -> bool:
    value = settings.openai_api_key.get_secret_value().strip()
    return bool(value) and value not in {"your-key", "sk-...", "YOUR_API_KEY"}

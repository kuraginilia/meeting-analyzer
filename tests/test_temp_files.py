import pytest

from app.errors import MeetingError
from app.temp_files import ensure_space


def test_small_file_fits_below_max_upload_limit(tmp_path, monkeypatch):
    monkeypatch.setattr("app.temp_files.shutil.disk_usage", lambda p: type("Disk", (), {"free": 20 * 1024**2})())
    ensure_space(tmp_path / "source.bin", 2 * 1024**2)


def test_actual_file_and_audio_must_fit(tmp_path, monkeypatch):
    monkeypatch.setattr("app.temp_files.shutil.disk_usage", lambda p: type("Disk", (), {"free": 20 * 1024**2})())
    with pytest.raises(MeetingError) as error:
        ensure_space(tmp_path / "source.bin", 15 * 1024**2)
    assert error.value.code == "temp_space"

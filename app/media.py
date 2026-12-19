import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import imageio_ffmpeg

from app.errors import MeetingError


def ffmpeg() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def run_ffmpeg(args: list[str], timeout: float = 90) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [ffmpeg(), "-hide_banner", "-nostdin", *args],
            capture_output=True, timeout=timeout, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (subprocess.TimeoutExpired, OSError, RuntimeError):
        raise MeetingError("media_timeout", "Не удалось обработать видео за отведённое время") from None


@dataclass
class MediaInfo:
    duration: float
    container: str


def detect_container(path: Path) -> str:
    with path.open("rb") as stream:
        head = stream.read(4096)
    if not head:
        raise MeetingError("empty_file", "Файл пуст. Выберите другую запись")
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brands = [head[8:12], *[head[i:i + 4] for i in range(16, min(len(head), 80), 4)]]
        if any(b in {b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ", b"dash"} for b in brands):
            return "mp4"
    if head.startswith(b"\x1aE\xdf\xa3") and re.search(b"\x42\x82[\x80-\xff]webm", head):
        return "webm"
    raise MeetingError("unsupported_format", "Формат файла не поддерживается. Нужна видеозапись MP4 или WebM")


def validate_media(path: Path, max_bytes: int, max_duration: float, timeout=15) -> MediaInfo:
    if path.stat().st_size > max_bytes:
        raise MeetingError("file_too_large", f"Файл больше {max_bytes // 1024**2} МБ. Загрузите запись меньшего размера", 413)
    container = detect_container(path)
    # ffmpeg is bundled by imageio-ffmpeg; no separate ffprobe is required.
    probe = run_ffmpeg(["-protocol_whitelist", "file,pipe", "-i", str(path)], timeout=timeout)
    text = probe.stderr.decode("utf-8", errors="replace")
    match = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not match:
        raise MeetingError("invalid_duration", "Не удалось определить длительность записи. Файл может быть повреждён")
    duration = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
    if duration <= 0:
        raise MeetingError("invalid_duration", "Не удалось определить длительность записи")
    if duration > max_duration:
        raise MeetingError("too_long", "Запись длиннее 10 минут. Загрузите короткий фрагмент")
    if not re.search(r"Stream .*Video:", text):
        raise MeetingError("no_video", "В файле нет видеозаписи. Выберите MP4 или WebM с видео")
    if not re.search(r"Stream .*Audio:", text):
        raise MeetingError("no_audio", "В записи нет аудиодорожки")
    return MediaInfo(duration=duration, container=container)


def extract_audio(path: Path, target: Path, max_duration: float, timeout=90) -> None:
    process = run_ffmpeg([
        "-y", "-xerror", "-protocol_whitelist", "file,pipe", "-i", str(path),
        "-map", "0:a:0", "-vn", "-sn", "-dn", "-t", str(max_duration + 1),
        "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "64k", str(target),
    ], timeout=timeout / 2)
    if process.returncode != 0 or not target.exists() or target.stat().st_size < 100:
        raise MeetingError("audio_extraction", "Не удалось извлечь звук. Запись может быть повреждена")
    # Also validate decoded duration: container metadata can understate actual media length.
    progress = run_ffmpeg([
        "-v", "error", "-xerror", "-i", str(target), "-progress", "pipe:1", "-f", "null", "-",
    ], timeout=timeout / 2)
    times = re.findall(rb"out_time_us=(\d+)", progress.stdout)
    if progress.returncode or not times:
        raise MeetingError("audio_extraction", "Не удалось прочитать подготовленное аудио")
    if int(times[-1]) / 1_000_000 > max_duration + 0.1:
        raise MeetingError("too_long", "Запись длиннее 10 минут. Загрузите короткий фрагмент")
    if target.stat().st_size >= 25_000_000:
        raise MeetingError("audio_too_large", "Не удалось подготовить аудио допустимого размера")

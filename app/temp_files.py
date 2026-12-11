import shutil

from app.errors import MeetingError

AUDIO_RESERVE = 12 * 1024**2


def ensure_space(target, additional_bytes=0):
    # Reserve for this file, not the maximum accepted upload size. The function
    # instance can have substantially less free space than its nominal /tmp cap.
    if shutil.disk_usage(target.parent).free < additional_bytes + AUDIO_RESERVE:
        raise MeetingError("temp_space", "Недостаточно временного места для этой записи. Попробуйте позже или загрузите файл меньшего размера", 507)

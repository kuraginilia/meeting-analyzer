import time

from app.errors import MeetingError


class Budget:
    def __init__(self, seconds):
        self.deadline = time.monotonic() + seconds

    def remaining(self, maximum=270):
        left = self.deadline - time.monotonic()
        if left <= 1:
            raise MeetingError("run_timeout", "Время обработки истекло. Добавьте запись заново; платный запрос мог быть выполнен", 408)
        return min(left, maximum)

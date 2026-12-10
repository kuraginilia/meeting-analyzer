class MeetingError(Exception):
    def __init__(self, code: str, message: str, http_status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class StorageError(MeetingError):
    def __init__(self):
        super().__init__(
            "storage_error",
            "Не удалось прочитать или сохранить результат. Проверьте свободное место и права на папку data.",
            503,
        )

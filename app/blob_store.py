import hashlib
from contextlib import contextmanager

import httpx2
from vercel.api import session

from app.errors import MeetingError
from app.temp_files import ensure_space


class BlobStore:
    """Only server-generated pathnames; never fetch a user-supplied Blob URL."""
    def __init__(self):
        from vercel.blob import sync as blob
        self.sdk = blob

    @contextmanager
    def network(self, timeout=15):
        with session(httpx_client_factory=lambda: httpx2.Client(timeout=timeout)):
            yield

    def size(self, path):
        try:
            with self.network():
                return self.sdk.head_blob(path).size
        except Exception:
            raise MeetingError("blob_missing", "Не удалось проверить загрузку. Выберите файл заново", 422) from None

    def download(self, path, target, limit, budget):
        digest = hashlib.sha256()
        size = 0
        try:
            with self.network(budget.remaining(15)), self.sdk.stream_blob(path, access="private") as download, target.open("wb") as stream:
                if download.metadata.size is not None:
                    ensure_space(target, download.metadata.size)
                for chunk in download:
                    budget.remaining()
                    size += len(chunk)
                    if size > limit:
                        raise MeetingError("file_too_large", f"Файл больше {limit // 1024**2} МБ", 413)
                    ensure_space(target, len(chunk))
                    digest.update(chunk)
                    stream.write(chunk)
            if not size:
                raise MeetingError("empty_file", "Загружен пустой файл")
            return digest.hexdigest()
        except MeetingError:
            raise
        except Exception:
            raise MeetingError("blob_download", "Не удалось получить загруженный файл. Попробуйте заново", 502) from None

    def delete(self, path):
        with self.network(8):
            self.sdk.delete_blob(path)

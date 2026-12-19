import hashlib
import re
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from app.errors import MeetingError
from app.temp_files import ensure_space

FALLBACK = " Скачайте файл и загрузите вручную."


def cloud_error(code, message, status=422):
    return MeetingError(code, message + FALLBACK, status)


def normalize_link(value: str) -> tuple[str, str]:
    try:
        url = urlsplit(value.strip())
        if (url.scheme != "https" or url.hostname not in {"dropbox.com", "www.dropbox.com"}
                or url.username or url.password or url.port not in {None, 443}):
            raise ValueError()
        parts = url.path.strip("/").split("/")
        if parts[:2] == ["scl", "fo"]:
            raise cloud_error("cloud_folder", "Ссылка ведёт на папку. Нужна публичная ссылка на один файл")
        modern = len(parts) == 4 and parts[:2] == ["scl", "fi"]
        legacy = len(parts) == 3 and parts[0] == "s"
        if not (modern or legacy) or not re.fullmatch(r"[A-Za-z0-9_-]+", parts[-2]):
            raise ValueError()
        name = unquote(parts[-1])
        if not name or len(name) > 255 or any(c in name for c in "/\\\x00\r\n"):
            raise ValueError()
        query = parse_qs(url.query, keep_blank_values=True)
        keys = query.get("rlkey", [])
        if len(keys) > 1 or (modern and (not keys or not keys[0])):
            raise ValueError()
        if keys and not re.fullmatch(r"[A-Za-z0-9_-]+", keys[0]):
            raise ValueError()
        canonical = urlunsplit(("https", "www.dropbox.com", "/" + "/".join(
            [*parts[:-1], quote(name, safe="-._~")]), urlencode({"rlkey": keys[0]}) if keys else "", ""))
        return canonical, name
    except (ValueError, UnicodeError):
        raise cloud_error("cloud_link", "Вставьте публичную HTTPS-ссылку Dropbox на файл") from None


def download_url(canonical):
    url = urlsplit(canonical)
    query = parse_qs(url.query)
    query = {key: values[0] for key, values in query.items()}
    query["dl"] = "1"
    return urlunsplit(url._replace(query=urlencode(query)))


def check_download_host(value):
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        allowed = any(host == domain or host.endswith("." + domain)
                      for domain in ("dropbox.com", "dropboxusercontent.com"))
        if (url.scheme != "https" or not allowed or url.username or url.password
                or url.port not in {None, 443}):
            raise ValueError()
    except ValueError:
        raise cloud_error("cloud_redirect", "Dropbox вернул недопустимый адрес скачивания") from None


class DropboxSource:
    def __init__(self, transport=None):
        self.transport = transport

    def download(self, canonical: str, target: Path, limit: int, budget):
        url = download_url(canonical)
        digest = hashlib.sha256()
        size = 0
        try:
            with httpx.Client(transport=self.transport, follow_redirects=False, trust_env=False) as client:
                for _ in range(6):
                    check_download_host(url)
                    with client.stream("GET", url, timeout=budget.remaining(30),
                                       headers={"Accept-Encoding": "identity"}) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if not location:
                                break
                            url = urljoin(url, location)
                            continue
                        if response.status_code in {401, 403, 404, 410}:
                            raise cloud_error("cloud_access", "Файл удалён, доступ закрыт или Dropbox запретил скачивание")
                        if response.status_code == 429:
                            raise cloud_error("cloud_rate_limit", "Dropbox ограничил скачивание. Попробуйте позже", 429)
                        if response.status_code != 200:
                            raise cloud_error("cloud_unavailable", "Dropbox не отдал файл. Попробуйте позже", 502)
                        length = response.headers.get("content-length")
                        if length and int(length) > limit:
                            raise cloud_error("file_too_large", f"Запись больше {limit // 1024**2} МБ", 413)
                        ensure_space(target, int(length) if length else 0)
                        if "text/html" in response.headers.get("content-type", "").lower():
                            raise cloud_error("cloud_access", "Dropbox вернул страницу вместо видео. Проверьте публичный доступ")
                        with target.open("wb") as stream:
                            for chunk in response.iter_bytes(64 * 1024):
                                budget.remaining()
                                size += len(chunk)
                                if size > limit:
                                    raise cloud_error("file_too_large", f"Запись больше {limit // 1024**2} МБ", 413)
                                ensure_space(target, len(chunk))
                                digest.update(chunk)
                                stream.write(chunk)
                        if length and size != int(length):
                            raise cloud_error("cloud_incomplete", "Dropbox передал файл не полностью")
                        if not size:
                            raise cloud_error("empty_file", "Dropbox передал пустой файл")
                        return digest.hexdigest()
                raise cloud_error("cloud_redirect", "Не удалось получить файл после перенаправлений Dropbox")
        except httpx.TimeoutException:
            raise cloud_error("cloud_timeout", "Dropbox не передал файл вовремя", 408) from None
        except (httpx.HTTPError, ValueError):
            raise cloud_error("cloud_download", "Не удалось скачать запись из Dropbox", 502) from None

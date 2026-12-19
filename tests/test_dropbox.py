import hashlib

import httpx
import pytest

from app.budget import Budget
from app.dropbox import DropboxSource, check_download_host, normalize_link
from app.errors import MeetingError

LINK = "https://www.dropbox.com/scl/fi/example/file.mp4?rlkey=abc123"


def test_normalization():
    normalized, name = normalize_link(LINK + "&st=one-time&dl=0&utm_source=x#ignored")
    assert normalized == LINK and name == "file.mp4"
    assert normalize_link("https://dropbox.com/s/abc/file.webm?dl=1")[0] == "https://www.dropbox.com/s/abc/file.webm"
    assert normalize_link(LINK.replace("abc123", "different"))[0] != normalized


@pytest.mark.parametrize("url,code", [
    ("https://evil.test/s/abc/file.mp4", "cloud_link"),
    ("http://www.dropbox.com/s/abc/file.mp4", "cloud_link"),
    ("https://dropbox.com.evil.test/s/abc/file.mp4", "cloud_link"),
    ("https://user:pass@dropbox.com/s/abc/file.mp4", "cloud_link"),
    ("https://www.dropbox.com/scl/fo/abc/folder?rlkey=abc", "cloud_folder"),
    ("https://www.dropbox.com/scl/fi/abc/file.mp4", "cloud_link"),
    (LINK + "&rlkey=other", "cloud_link"),
])
def test_bad_links(url, code):
    with pytest.raises(MeetingError) as error:
        normalize_link(url)
    assert error.value.code == code
    assert "загрузите вручную" in error.value.message


@pytest.mark.parametrize("url", ["http://dl.dropboxusercontent.com/file", "https://127.0.0.1/file",
                                "https://dropbox.com.attacker.test/file", "https://dropbox.com:8080/file"])
def test_redirect_allowlist(url):
    with pytest.raises(MeetingError):
        check_download_host(url)


def test_stream_and_allowed_redirect(tmp_path):
    visited = []

    def handler(request):
        visited.append(str(request.url))
        if request.url.host == "www.dropbox.com":
            assert request.url.params["dl"] == "1"
            return httpx.Response(302, headers={"Location": "https://dl.dropboxusercontent.com/test"})
        return httpx.Response(200, content=b"content", headers={"Content-Type": "video/mp4"})

    target = tmp_path / "file"
    digest = DropboxSource(httpx.MockTransport(handler)).download(LINK, target, 100, Budget(5))
    assert digest == hashlib.sha256(b"content").hexdigest()
    assert target.read_bytes() == b"content" and len(visited) == 2


@pytest.mark.parametrize("status,headers,body,code", [
    (404, {}, b"", "cloud_access"), (403, {}, b"", "cloud_access"),
    (429, {}, b"", "cloud_rate_limit"),
    (200, {"Content-Type": "text/html"}, b"login", "cloud_access"),
    (200, {"Content-Length": "1000"}, b"x", "file_too_large"),
    (302, {"Location": "https://evil.test/file"}, b"", "cloud_redirect"),
])
def test_download_failures(tmp_path, status, headers, body, code):
    source = DropboxSource(httpx.MockTransport(lambda r: httpx.Response(status, headers=headers, content=body)))
    with pytest.raises(MeetingError) as error:
        source.download(LINK, tmp_path / "file", 10, Budget(5))
    assert error.value.code == code
    assert "загрузите вручную" in error.value.message


def test_timeout(tmp_path):
    def handler(request):
        raise httpx.ReadTimeout("private transport detail", request=request)
    with pytest.raises(MeetingError) as error:
        DropboxSource(httpx.MockTransport(handler)).download(LINK, tmp_path / "file", 100, Budget(5))
    assert error.value.code == "cloud_timeout"
    assert "private transport" not in error.value.message

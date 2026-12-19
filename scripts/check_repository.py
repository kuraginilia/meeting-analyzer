"""Check tracked publication contents without exposing any matched secret."""
import re
import subprocess
from pathlib import Path

from dotenv import dotenv_values

from app.config import ROOT


def main():
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).split(b"\0")
    local_values = [value.encode() for value in dotenv_values(ROOT / ".env").values() if value and len(value) >= 12]
    patterns = [rb"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}",
                rb"\b(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{25,})",
                rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"]
    forbidden = {".venv", "node_modules", ".cache", ".hallmark", "reports", "data", "test_data", ".vercel"}
    extensions = {".mp4", ".webm", ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".pdf", ".docx", ".pem", ".key"}
    failures = []
    for raw in names:
        if not raw:
            continue
        name = raw.decode("utf-8")
        path = Path(name)
        content = (ROOT / path).read_bytes()
        if forbidden.intersection(path.parts) or path.suffix.lower() in extensions or (path.name.startswith(".env") and path.name != ".env.example"):
            failures.append((name, "private file"))
        if any(value in content for value in local_values) or any(re.search(pattern, content) for pattern in patterns):
            failures.append((name, "possible credential"))
    if any(value for value in dotenv_values(ROOT / ".env.example").values()):
        failures.append((".env.example", "nonempty example"))
    for name, reason in failures:
        print(f"FAIL: {name}: {reason}")
    if failures:
        raise SystemExit(1)
    print("Tracked files and credential patterns: OK")


if __name__ == "__main__":
    main()

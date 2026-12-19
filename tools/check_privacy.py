"""Check staged and publishable source files, reporting categories without private values."""

from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys

# This repository distributes source, tests and documentation only.
_ALLOWED = {".gitignore", "requirements.txt", "requirements-ocr.txt", "requirements-context.txt"}
_PATTERNS = {
    "credential": rb"(?:[0-9]{6,}:[a-zA-Z0-9_-]{25,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|sk-[A-Za-z0-9_-]{24,})",
    "local path": rb"(?:/(?:home|Users)/[^/\s\"']+/|[A-Za-z]:\\Users\\[^\\]+\\)",
    "contact details": rb"(?:[\w.+-]+@[\w.-]+\.[a-z]{2,}|\buser[0-9]{7,}\b|\+[0-9]{10,15}\b)",
    "chat export": rb'"type"\s*:\s*"personal_chat".{0,500}"messages"\s*:\s*\[\s*\{\s*"id"\s*:\s*[0-9]{7,}',
}


def audit(root: Path) -> set[str]:
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)

    def scan(data):
        if b"\0" in data:
            findings.add("binary data")
        for label, pattern in _PATTERNS.items():
            if re.search(pattern, data, re.IGNORECASE | re.DOTALL):
                findings.add(label)

    findings = set()
    paths = {}
    for record in git("ls-files", "-s", "-z").split(b"\0"):
        if record:
            meta, name = record.split(b"\t", 1)
            mode, blob, stage = meta.split()
            if stage != b"0":
                findings.add("unresolved index")
            paths[name] = (mode, blob)
    for name in git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0"):
        if name:
            paths.setdefault(name, None)
    for raw, staged in paths.items():
        name = PurePosixPath(raw.decode("utf-8", "surrogateescape"))
        if (name.parts[0] in {"import", "imports", "private", "data", "secrets", "exports"}
                or (str(name) not in _ALLOWED and name.suffix not in {".py", ".md"})):
            findings.add("private file")
            continue
        scan(raw)
        if staged:
            mode, blob = staged
            if mode not in (b"100644", b"100755"):
                findings.add("non-regular file")
                continue
            if int(git("cat-file", "-s", blob)) > 2_000_000:
                findings.add("oversized source")
                continue
            scan(git("cat-file", "blob", blob))
        path = root / name
        if any(p.is_symlink() for p in path.parents if p != root):
            findings.add("non-regular file")
        elif path.exists() or path.is_symlink():
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                findings.add("non-regular file")
            elif info.st_size > 2_000_000:
                findings.add("oversized source")
            else:
                scan(path.read_bytes())
    return findings


if __name__ == "__main__":
    try:
        issues = audit(Path(__file__).resolve().parents[1])
    except (OSError, subprocess.SubprocessError, ValueError):
        sys.exit("Could not check the Git index and working files.")
    if issues:
        sys.exit("Review these categories before publishing — " + ", ".join(sorted(issues)))
    print("No flagged paths or patterns in the Git index or non-ignored working files.")

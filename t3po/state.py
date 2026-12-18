"""Single-process, owner-only pairing and delivery state outside the source tree."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import stat

from .mirror import SetupError


@contextmanager
def database(directory: Path):
    """Hold the lock across API calls too, when the SQLite transaction is closed."""
    if os.name != "posix":
        raise SetupError("Use Linux or macOS for the private pairing and delivery database.")
    import fcntl

    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid != os.getuid():
        raise SetupError("Use a private data directory owned by the current user.")
    directory.chmod(0o700)
    path = directory / "mirror.sqlite3"
    if path.is_symlink():
        raise SetupError("A symbolic link cannot be used for the pairing database.")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise SetupError("Use a regular, unshared pairing database.")
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError("Another T-3PO process is active. Stop it before continuing.") from None
        with closing(sqlite3.connect(path)) as db:
            yield db
    finally:
        os.close(fd)

"""Bounded context from verified live messages. RAM-only unless explicitly enabled."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from .forwarding import is_forwarded


def _system_key() -> bytes:
    import keyring
    from cryptography.fernet import Fernet

    # Select only known OS credential stores, never a file or chained backend.
    backend = keyring.get_keyring()
    kind = (type(backend).__module__, type(backend).__name__)
    if kind not in {("keyring.backends.SecretService", "Keyring"),
                    ("keyring.backends.macOS", "Keyring")}:
        raise RuntimeError("Secure system keyring unavailable")
    account = "context-v1"
    key = backend.get_password("T-3PO", account)
    if key is None:
        key = Fernet.generate_key().decode("ascii")
        backend.set_password("T-3PO", account, key)
    return key.encode("ascii")


def _private_path(directory: Path, *, create: bool) -> Path:
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("Private directory required")
    return directory / "context.sqlite3"


def _open_private(path: Path, *, create: bool):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Private regular file required")
        return sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True)
    finally:
        os.close(fd)


_TIMERS = ("self_destruct_period_seconds", "ttl_seconds", "message_auto_delete_timer",
           "auto_delete_time", "is_view_once", "is_paid_post")
_MEDIA = ("photo", "video", "animation", "document", "voice", "video_note", "audio", "sticker")
_EXCLUDED = ("external_reply", "sender_chat", "via_bot", "sender_business_bot",
             "is_automatic_forward", "paid_media", "story", "reply_to_story",
             "ephemeral_message_id", "checklist", "guest_bot_caller_user", "guest_bot_caller_chat")


def _parts(msg):
    yield msg
    for kind in _MEDIA:
        value = msg.get(kind)
        for item in value if isinstance(value, list) else (value,):
            if isinstance(item, dict):
                yield item


def disappearing(msg: dict) -> bool:
    """Detect per-item expiration on a message or its attached media."""
    for item in _parts(msg):
        if item.get("is_view_once") is True or "ephemeral_message_id" in item:
            return True
        for key in ("ttl_seconds", "self_destruct_period_seconds"):
            seconds = item.get(key)
            if type(seconds) is int and seconds > 0:
                return True
    return False


def restricted(msg):
    if (msg.get("has_protected_content") or any(k in msg for k in _EXCLUDED)
            or is_forwarded(msg) or any(k.startswith("forward_") for k in msg)):
        return True
    return any("ephemeral_message_id" in item or any(item.get(k) for k in _TIMERS)
               for item in _parts(msg))


class Context:
    """One bot/owner/contact scope. Callers verify connection and activation before use."""

    def __init__(self, directory: Path | None, scope: tuple[int, int, int], *, persist=False,
                 recent=10, reply_radius=3, retention_days=30, max_messages=2000,
                 clock=time.time, key_provider=None):
        if (type(recent) is not int or recent < 0 or type(reply_radius) is not int
                or reply_radius < 0 or type(retention_days) is not int or retention_days < 1
                or type(max_messages) is not int or max_messages < 1):
            raise ValueError("Invalid context limits")
        self.owner, self.contact = scope[1:]
        self._scope = json.dumps(scope)
        self._directory = directory
        self._clock = clock
        self._recent, self._radius = recent, reply_radius
        self._age, self._limit = retention_days * 86400, max_messages
        self.persistent = False
        self._cipher = None
        if persist and directory is not None:
            db = None
            try:
                from cryptography.fernet import Fernet
                path = _private_path(directory, create=True)
                self._cipher = Fernet((key_provider or _system_key)())
                db = _open_private(path, create=True)
                self._initialize(db)
                self.persistent = True
                self.purge()
                return
            except Exception:
                # Locked/unavailable keyrings and unusable stores must never cause a
                # plaintext disk fallback or leak provider diagnostics into logs.
                if db is not None:
                    db.close()
                self._cipher = None
                self.persistent = False
        self._initialize(sqlite3.connect(":memory:"))
        # A failed disk store must not block startup of the in-memory fallback.
        # The listener performs cross-store cleanup through its guarded cache path.

    def _initialize(self, db):
        self._db = db
        with db:
            if self._cipher:
                db.execute("CREATE TABLE IF NOT EXISTS key_check(id INTEGER PRIMARY KEY, token BLOB)")
                row = db.execute("SELECT token FROM key_check WHERE id=1").fetchone()
                if row is None:
                    token = self._cipher.encrypt(b"T-3PO context v1")
                    db.execute("INSERT INTO key_check VALUES(1,?)", (token,))
                elif self._cipher.decrypt(row[0]) != b"T-3PO context v1":
                    raise ValueError("Local context key unavailable")
            db.execute("""CREATE TABLE IF NOT EXISTS activation(
                scope TEXT PRIMARY KEY, started INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS turns(
                scope TEXT, connection TEXT, id INTEGER, date INTEGER, body BLOB NOT NULL,
                PRIMARY KEY(scope,connection,id))""")
            db.execute("INSERT OR IGNORE INTO activation VALUES (?,?)",
                       (self._scope, int(self._clock())))
            self.activated_at = db.execute("SELECT started FROM activation WHERE scope=?",
                                           (self._scope,)).fetchone()[0]

    def _cleanup_stores(self):
        """RAM mode can delete old ciphertext by metadata without unlocking it."""
        yield self._db
        if self.persistent or self._directory is None:
            return
        try:
            path = _private_path(self._directory, create=False)
            disk = _open_private(path, create=False)
        except FileNotFoundError:
            return
        with closing(disk):
            yield disk

    def purge(self):
        cutoff = self._clock() - self._age
        for db in self._cleanup_stores():
            with db:
                db.execute("DELETE FROM turns WHERE scope=? AND date<=?", (self._scope, cutoff))

    def _eligible(self, msg):
        if not isinstance(msg, dict):
            return False
        chat, sender = msg.get("chat"), msg.get("from")
        date, number = msg.get("date"), msg.get("message_id")
        connection = msg.get("business_connection_id")
        return (isinstance(chat, dict) and chat.get("type") == "private"
                and chat.get("id") == self.contact and not chat.get("has_protected_content")
                and isinstance(sender, dict) and sender.get("is_bot") is False
                and sender.get("id") in (self.owner, self.contact)
                and isinstance(connection, str) and bool(connection)
                and type(number) is int and 0 < number < 2**63
                and type(date) is int and self._clock() - self._age < date <= self._clock()
                and not restricted(msg))

    def remember(self, msg: dict):
        if not self._eligible(msg):
            return
        text = msg.get("text") or msg.get("caption")
        if not isinstance(text, str) or not text.strip():
            return
        speaker = "owner" if msg["from"]["id"] == self.owner else "contact"
        body = json.dumps([speaker, text[:8000]], ensure_ascii=False).encode()
        if self._cipher:
            body = self._cipher.encrypt(body)
        with self._db:
            self._db.execute("DELETE FROM turns WHERE scope=? AND date<=?",
                             (self._scope, self._clock() - self._age))
            self._db.execute("INSERT OR IGNORE INTO turns VALUES(?,?,?,?,?)",
                             (self._scope, msg["business_connection_id"], msg["message_id"],
                              msg["date"], body))
            self._db.execute("""DELETE FROM turns WHERE rowid IN (
                SELECT rowid FROM turns WHERE scope=? ORDER BY date DESC,id DESC,rowid DESC
                LIMIT -1 OFFSET ?)""", (self._scope, self._limit))

    def previous(self, msg: dict) -> list[dict]:
        if not self._eligible(msg):
            return []
        connection = msg["business_connection_id"]
        rows = self._db.execute("""SELECT id,body FROM turns WHERE scope=? AND connection=?
            AND date>? AND (date,id)<(?,?) AND id<>? ORDER BY date,id""",
            (self._scope, connection, self._clock() - self._age, msg["date"],
             msg["message_id"], msg["message_id"])).fetchall()
        parent = msg.get("reply_to_message")
        target = None
        if isinstance(parent, dict) and not restricted(parent):
            chat = parent.get("chat", msg["chat"])
            if (isinstance(chat, dict) and chat.get("id") == self.contact
                    and not chat.get("has_protected_content")
                    and parent.get("business_connection_id", connection) == connection
                    and type(parent.get("message_id")) is int):
                target = parent["message_id"]
        indices = set(range(max(0, len(rows) - self._recent), len(rows)))
        for index, (number, _) in enumerate(rows):
            if number == target:
                indices.update(range(max(0, index - self._radius),
                                     min(len(rows), index + self._radius + 1)))
                break

        remaining = 8000
        selected = {}
        for index in sorted(indices, key=lambda i: (rows[i][0] == target, i), reverse=True):
            number, body = rows[index]
            if self._cipher:
                body = self._cipher.decrypt(body)
            speaker, text = json.loads(body)
            selected[index] = {"speaker": speaker, "text": text[:remaining], "reply": number == target}
            remaining -= len(selected[index]["text"])
            if not remaining:
                break
        return [selected[i] for i in sorted(selected)]

    def since(self, epoch: int):
        """Remove turns in this scope from before the current consent boundary."""
        for db in self._cleanup_stores():
            with db:
                db.execute("DELETE FROM turns WHERE scope=? AND date<?", (self._scope, epoch))

    def discard(self, connection_id: str, ids: list[int]):
        for db in self._cleanup_stores():
            with db:
                db.executemany("DELETE FROM turns WHERE scope=? AND connection=? AND id=?",
                               ((self._scope, connection_id, n) for n in ids
                                if type(n) is int and 0 < n < 2**63))

    def clear(self):
        for db in self._cleanup_stores():
            with db:
                db.execute("DELETE FROM turns WHERE scope=?", (self._scope,))
                db.execute("DELETE FROM activation WHERE scope=?", (self._scope,))
        self.activated_at = int(self._clock())

    def close(self):
        self._db.close()

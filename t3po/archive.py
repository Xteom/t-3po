"""Read one Telegram Desktop export in place, without extracting ZIP members."""

import json
import os
from pathlib import Path
import stat
import struct
import unicodedata
import zipfile
import zlib


MAX_CHAT_BYTES = 128 * 1024 * 1024
INPUT_ERROR = "Expected one Telegram Desktop personal chat in JSON."
_READ_ERRORS = (OSError, ValueError, RuntimeError, EOFError, OverflowError,
                zipfile.BadZipFile, struct.error, zlib.error)


def reference_key(name: str) -> str:
    """Conservatively protect aliased filenames on case-insensitive filesystems."""
    return unicodedata.normalize("NFC", name.casefold())


def _safe(name: object) -> bool:
    # Telegram references use forward slashes. Reject URL schemes, Windows
    # drives/streams, aliases and absolute paths before doing any lookup.
    return (isinstance(name, str) and not any(c in name for c in ("\\", ":", "\0"))
            and not any("\ud800" <= c <= "\udfff" for c in name)
            and all(part not in ("", ".", "..") for part in name.split("/")))


def _linked(entry: os.stat_result) -> bool:
    return (stat.S_ISLNK(entry.st_mode)
            or bool(getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _local_file(root: Path, name: object) -> os.stat_result | None:
    if not _safe(name):
        return None
    current = root
    try:
        for part in name.split("/"):
            current = current / part
            entry = current.lstat()
            if _linked(entry):
                return None
        return entry if stat.S_ISREG(entry.st_mode) and entry.st_nlink == 1 else None
    except (OSError, ValueError):
        return None


def available(root: Path, name: object) -> bool:
    """Compatibility check for callers that only accept unpacked exports."""
    return _local_file(root, name) is not None


def self_destruct_notice(item: dict) -> str | None:
    if item.get("type") == "service":
        return None
    timer = item.get("self_destruct_period_seconds", 0)
    if type(timer) is not int or timer < 0:
        raise ValueError
    if timer == 0:
        return None

    if "photo" in item:
        return "View this self-destructing photo in the original chat."
    media_type = item.get("media_type")
    if media_type == "video_file":
        return "View this self-destructing video in the original chat."
    if media_type == "video_message":
        return "View this self-destructing video message in the original chat."
    if media_type == "voice_message":
        return "Listen to this self-destructing voice message in the original chat."
    return "Check the original chat for this self-destructing message."


def reject_constant(_constant: str) -> None:
    raise ValueError


def _unique_fields(pairs: list) -> dict:
    # A duplicate field could override an earlier protection marker.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def validated_chat(data: bytes) -> dict:
    chat = json.loads(data.decode("utf-8-sig"), parse_constant=reject_constant,
                      object_pairs_hook=_unique_fields)
    if (not isinstance(chat, dict) or chat.get("type") != "personal_chat"
            or not isinstance(chat.get("messages"), list) or "chats" in chat):
        raise ValueError
    for item in chat["messages"]:
        if not isinstance(item, dict) or item.get("type") not in ("message", "service"):
            raise ValueError
        self_destruct_notice(item)  # Validate every timer before any replay starts.
    return chat


class Archive:
    """Expose validated JSON and lazy, bounded attachments relative to it."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._zip: zipfile.ZipFile | None = None
        self._members: dict[str, zipfile.ZipInfo | None] = {}
        self._prefix = ""
        self._manifest = self.path.name

    def __enter__(self):
        try:
            entry = self.path.lstat()
            if _linked(entry) or not stat.S_ISREG(entry.st_mode):
                raise ValueError
            if self.path.suffix.lower() == ".zip":
                self._zip = zipfile.ZipFile(self.path)
                self._index_zip()
            data = self._read(self._manifest, MAX_CHAT_BYTES)
            if data is None:
                raise ValueError
            self.chat = validated_chat(data)
            return self
        except _READ_ERRORS:
            self._close()
            raise ValueError(INPUT_ERROR) from None

    def _close(self):
        if self._zip is not None:
            self._zip.close()

    def __exit__(self, *exc):
        self._close()

    def _index_zip(self):
        manifests = []
        self._members.clear()
        for info in self._zip.infolist():
            key = info.filename.removesuffix("/")
            if key.rsplit("/", 1)[-1].lower() == "result.json":
                manifests.append(key)
            # Never silently choose between duplicate files or file/dir aliases.
            self._members[key] = None if key in self._members else info
        if len(manifests) != 1 or not _safe(manifests[0]):
            raise ValueError
        folder, slash, self._manifest = manifests[0].rpartition("/")
        self._prefix = folder + slash

    def _member(self, name: str) -> zipfile.ZipInfo | None:
        path = self._prefix + name
        info = self._members.get(path)
        if (not info or info.is_dir() or info.orig_filename != info.filename
                or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
                or info.external_attr & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT)
                or info.flag_bits & 1
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            return None
        # ZIPs may omit directory records. Explicit ancestors must be directories.
        parent = path.rpartition("/")[0]
        while parent:
            if parent in self._members:
                folder = self._members[parent]
                if (not folder or not folder.is_dir() or folder.orig_filename != folder.filename
                        or folder.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        or stat.S_IFMT(folder.external_attr >> 16) not in (0, stat.S_IFDIR)):
                    return None
            parent = parent.rpartition("/")[0]
        return info

    def size(self, ref: object) -> int | None:
        """Inspect metadata only. Even an empty regular file has a known size."""
        if not _safe(ref) or reference_key(ref) == reference_key(self._manifest):
            return None
        if self._zip is not None:
            member = self._member(ref)
            return member.file_size if member else None
        entry = _local_file(self.path.parent, ref)
        return entry.st_size if entry else None

    def read(self, ref: object, limit: int) -> bytes | None:
        """Return a complete nonempty attachment or None, never partial bytes."""
        if not _safe(ref) or reference_key(ref) == reference_key(self._manifest):
            return None
        try:
            return self._read(ref, limit)
        except _READ_ERRORS:
            return None

    def _read(self, name: str, limit: int) -> bytes | None:
        if self._zip is not None:
            member = self._member(name)
            if not member or not 0 < member.file_size <= limit:
                return None
            size = member.file_size
            with self._zip.open(member) as stream:
                data = stream.read(size + 1)
        else:
            entry = _local_file(self.path.parent, name)
            if entry is None or not 0 < entry.st_size <= limit:
                return None
            size = entry.st_size
            with (self.path.parent / name).open("rb") as stream:
                if not os.path.samestat(entry, os.fstat(stream.fileno())):
                    return None
                data = stream.read(size + 1)
        return data if len(data) == size else None


def load_chat(path: Path) -> dict:
    """JSON-only compatibility API for callers that read media from disk."""
    if path.suffix.lower() == ".zip":
        raise ValueError(INPUT_ERROR)
    with Archive(path) as source:
        return source.chat

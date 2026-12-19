"""Build one checked timeline for both private preview and history delivery."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Callable

from tools.inspect_export import (
    export_media_kind, export_reply_id, export_text, self_destruct_notice,
    unprotected_messages,
)
from .archive import Archive
from .forwarding import FORWARDED, is_forwarded


class PreviewError(Exception):
    """A safe, user-facing preview error."""


@dataclass(frozen=True, slots=True)
class Entry:
    original: int
    date: datetime
    friend: bool
    is_reply: bool
    parent: int | None
    label: str
    text: str
    kind: str | None
    ref: str | None
    notice: bool
    forwarded: bool = False

    def heading(self, contact_name=None) -> str:
        sender = (contact_name or "Friend") if self.friend else "You"
        return f"{sender} · {self.date:%Y-%m-%d %H:%M} UTC"

    @property
    def needs_translation(self) -> bool:
        # This chat is Ukrainian/English. Cyrillic alone cannot distinguish languages.
        return self.friend and bool(re.search("[А-Яа-яІіЇїЄєҐґ]", self.text))


def _attachment(item: dict):
    if "photo" in item:
        return "photo", item["photo"], "[Photo]"
    kind = export_media_kind(item)
    if item.get("media_type") in ("sticker", "animation"):
        kind = item["media_type"]
    if kind:
        label = {"voice": "[Voice message]", "video_note": "[Video message]", "sticker": "[Sticker]",
                 "animation": "[Animation]", "video": "[Video]", "document": "[Video document]"}[kind]
        return kind, item.get("file"), label
    if "file" in item or "media_type" in item:
        return None, None, "[Unsupported attachment]"
    return None, None, ""


def timeline(chat: dict, *, owner=None, friend=None) -> list[Entry]:
    if type(chat.get("id")) is not int or not 0 < chat["id"] < 2**63:
        raise ValueError
    if friend is not None and (type(friend) is not int or friend != chat["id"]):
        raise ValueError
    friend_id = f"user{chat['id']}"
    participants = {friend_id}
    if owner is not None:
        if type(owner) is not int or owner <= 0 or owner == chat["id"]:
            raise ValueError
        participants.add(f"user{owner}")
    seen = set()
    entries = []
    for item in unprotected_messages(chat):
        sender, original = item.get("from_id"), item.get("id")
        if (not isinstance(sender, str) or not re.fullmatch(r"user[1-9][0-9]*", sender)
                or type(original) is not int or not 0 < original < 2**63 or original in seen):
            raise ValueError
        participants.add(sender)
        if len(participants) > 2:
            raise ValueError
        seen.add(original)
        stamp = item.get("date_unixtime")
        if type(stamp) is not int and not (isinstance(stamp, str) and stamp.isascii() and stamp.isdigit()):
            raise ValueError
        date = datetime.fromtimestamp(int(stamp), timezone.utc)
        notice = self_destruct_notice(item)
        # A disappearing item contributes only a fixed notice, never its caption or file.
        text = "" if notice else export_text(item)
        text.encode("utf-8")  # Reject malformed Unicode before translating or posting any records.
        kind, ref, label = (None, None, notice) if notice else _attachment(item)
        entries.append(Entry(original, date, sender == friend_id, "reply_to_message_id" in item,
                             export_reply_id(item, chat["id"]), label, text, kind,
                             ref if isinstance(ref, str) else None, bool(notice),
                             not notice and is_forwarded(item)))
    return sorted(entries, key=lambda entry: (entry.date, entry.original))


def _terminal(text: str) -> str:
    """Keep message lines indented and terminal/bidirectional controls inert."""
    return "\n".join("    " + "".join(c if c.isprintable() else " " for c in line)
                     for line in text.splitlines())


def preview_chat(path: Path, translate: Callable[[str], str], start: int, limit: int) -> str:
    try:
        with Archive(path) as source:
            entries = timeline(source.chat)
    except (OSError, RuntimeError, ValueError, OverflowError, TypeError):
        raise PreviewError("Choose a single Telegram Desktop personal chat in JSON or ZIP format.") from None
    return sample(entries, translate, start, limit)


def sample(entries, translate, start=1, limit=5):
    if start < 1 or not 1 <= limit <= 20:
        raise PreviewError("Use --start of 1 or higher and --limit between 1 and 20.")
    if start > max(1, len(entries)):
        raise PreviewError(f"Start is beyond the end of the chat. Eligible messages: {len(entries)}.")
    positions = {entry.original: n for n, entry in enumerate(entries, 1)}
    candidates = [entry for entry in entries if entry.needs_translation]
    characters = sum(len(entry.text) for entry in candidates)
    lines = [f"Eligible messages: {len(entries)}",
             f"Estimated local text translation: {len(candidates)} messages, {characters} characters",
             "Offline sample only. Attachments and audio are not opened."]
    for number, entry in enumerate(entries[start - 1:start - 1 + limit], start):
        header = f"#{number}  {entry.heading()}"
        if entry.is_reply:
            parent = positions.get(entry.parent)
            header += f" · reply to #{parent}" if parent and parent < number else " · reply unavailable"
        lines.append("\n" + header)
        if entry.forwarded:
            lines.append("    " + FORWARDED)
        if entry.label or not entry.text:
            lines.append("    " + (entry.label or "[Unsupported message]"))
        if entry.text:
            lines.append(_terminal(entry.text))
        if entry.needs_translation:
            try:
                english = translate(entry.text).strip()
                if not english:
                    raise ValueError
            except Exception:
                raise PreviewError("Unable to translate the sample. Check the local translation model.") from None
            lines.append(_terminal("English → " + english))
    return "\n".join(lines)

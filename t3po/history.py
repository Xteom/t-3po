"""Preview a single export in memory. Only the selected text goes to the local model."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Callable

from tools.inspect_export import (
    export_media_kind, export_reply_id, export_text, load_chat, self_destruct_notice,
    unprotected_messages,
)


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

    @property
    def needs_translation(self) -> bool:
        # This chat is Ukrainian/English. Cyrillic alone cannot distinguish languages.
        return self.friend and bool(re.search("[А-Яа-яІіЇїЄєҐґ]", self.text))


def _label(item: dict) -> str:
    if "photo" in item:
        return "[Photo]"
    kind = export_media_kind(item)
    if kind:
        return {"voice": "[Voice message]", "video_note": "[Video message]",
                "video": "[Video]", "document": "[Video document]"}[kind]
    if "file" in item or "media_type" in item:
        return "[Unsupported attachment]"
    return ""


def _entries(path: Path) -> list[Entry]:
    chat = load_chat(path)
    if type(chat.get("id")) is not int or chat["id"] <= 0:
        raise ValueError
    friend = f"user{chat['id']}"
    participants = {friend}
    seen = set()
    entries = []
    for item in unprotected_messages(chat):
        sender, original = item.get("from_id"), item.get("id")
        if (not isinstance(sender, str) or not re.fullmatch(r"user[1-9][0-9]*", sender)
                or type(original) is not int or original <= 0 or original in seen):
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
        entries.append(Entry(original, date, sender == friend, "reply_to_message_id" in item,
                             export_reply_id(item, chat["id"]), notice or _label(item), text))
    return sorted(entries, key=lambda entry: (entry.date, entry.original))


def _terminal(text: str) -> str:
    """Keep message lines indented and terminal/bidirectional controls inert."""
    return "\n".join("    " + "".join(c if c.isprintable() else " " for c in line)
                     for line in text.splitlines())


def preview_chat(path: Path, translate: Callable[[str], str], start: int, limit: int) -> str:
    if start < 1 or not 1 <= limit <= 20:
        raise PreviewError("Use --start of 1 or higher and --limit between 1 and 20.")
    try:
        entries = _entries(path)
    except (OSError, RuntimeError, ValueError, OverflowError, TypeError):
        raise PreviewError("Check the file and choose one valid Telegram Desktop personal chat export.") from None
    if start > max(1, len(entries)):
        raise PreviewError(f"Start is beyond the end of the chat. Eligible messages: {len(entries)}.")
    positions = {entry.original: n for n, entry in enumerate(entries, 1)}
    candidates = [entry for entry in entries if entry.needs_translation]
    characters = sum(len(entry.text) for entry in candidates)
    lines = [f"Eligible messages: {len(entries)}",
             f"Estimated local text translation: {len(candidates)} messages, {characters} characters",
             "Offline sample only. Attachments and audio are not opened."]
    for number, entry in enumerate(entries[start - 1:start - 1 + limit], start):
        sender = "Friend" if entry.friend else "You"
        header = f"#{number}  {sender} · {entry.date:%Y-%m-%d %H:%M} UTC"
        if entry.is_reply:
            parent = positions.get(entry.parent)
            header += f" · reply to #{parent}" if parent and parent < number else " · reply unavailable"
        lines.append("\n" + header)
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

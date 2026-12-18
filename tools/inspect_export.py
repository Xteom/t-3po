"""Summarize one Telegram Desktop export without transmitting its contents."""

import argparse
import json
from pathlib import Path, PureWindowsPath
import stat
import sys


INPUT_ERROR = "Expected one Telegram Desktop personal chat in JSON."


class ExportArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, INPUT_ERROR + "\n")


def available(root: Path, name: object) -> bool:
    if not isinstance(name, str) or not name or "://" in name or "\0" in name:
        return False
    relative = Path(name)
    windows = PureWindowsPath(name)
    if (not relative.parts or relative.anchor or ".." in relative.parts
            or windows.anchor or ".." in windows.parts
            or any(PureWindowsPath(part).anchor for part in windows.parts)):
        return False
    current = root
    try:
        for part in relative.parts:
            current = current / part
            entry = current.lstat()
            attributes = getattr(entry, "st_file_attributes", 0)
            if stat.S_ISLNK(entry.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return False
        return stat.S_ISREG(entry.st_mode)
    except OSError:
        return False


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


def export_media_kind(item: dict) -> str | None:
    media_type = item.get("media_type")
    if media_type == "voice_message":
        return "voice"
    if media_type == "video_message":
        return "video_note"
    mime = item.get("mime_type")
    if media_type == "video_file":
        return "video" if mime in (None, "video/mp4") else "document"
    if not media_type and isinstance(mime, str) and mime.startswith("video/"):
        return "document"
    return None


def load_chat(path: Path) -> dict:
    path = path.resolve(strict=True)
    with path.open(encoding="utf-8-sig") as stream:
        chat = json.load(stream, parse_constant=reject_constant)
    if (not isinstance(chat, dict) or chat.get("type") != "personal_chat"
            or not isinstance(chat.get("messages"), list) or "chats" in chat):
        raise ValueError
    for item in chat["messages"]:
        if not isinstance(item, dict) or item.get("type") not in ("message", "service"):
            raise ValueError
        self_destruct_notice(item)  # Validate every timer before any replay starts.
    return chat


def unprotected_messages(chat: dict):
    """Apply export protection changes in message ID order, even for shuffled files."""
    if chat.get("has_protected_content"):
        return
    items = chat["messages"]
    if any(m["type"] == "service" and m.get("action") == "no_forwards_toggle" for m in items):
        ids = [m.get("id") for m in items]
        if any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids):
            raise ValueError
        items = sorted(items, key=lambda m: m["id"])
    protected = False
    for item in items:
        if item["type"] == "service":
            if item.get("action") == "no_forwards_toggle":
                protected = item.get("new_value") is not False
        elif not protected and not item.get("has_protected_content"):
            yield item


def export_reply_id(item: dict, friend: int) -> int | None:
    """A message number is meaningful only inside its own chat."""
    if "reply_to_peer_id" in item and item["reply_to_peer_id"] != f"user{friend}":
        return None
    parent = item.get("reply_to_message_id")
    return parent if type(parent) is int and parent > 0 else None


def export_text(item: dict) -> str:
    """Flatten Telegram's plain and formatted text without following entity links."""
    text = item.get("text", "")
    if isinstance(text, str):
        return text
    if not isinstance(text, list):
        raise ValueError
    parts = []
    for part in text:
        value = part.get("text") if isinstance(part, dict) else part
        if not isinstance(value, str):
            raise ValueError
        parts.append(value)
    return "".join(parts)


def inspect_export(path: Path) -> dict[str, int]:
    path = path.resolve(strict=True)
    chat = load_chat(path)
    counts = dict(messages=0, service_events=0, replies=0, photos=0,
                  voice_notes=0, videos=0, video_notes=0,
                  unavailable_media=0, self_destructing=0)
    for item in chat["messages"]:
        if item["type"] == "service":
            counts["service_events"] += 1
            continue
        counts["messages"] += 1
        counts["replies"] += "reply_to_message_id" in item
        kind = export_media_kind(item)
        counts["voice_notes"] += kind == "voice"
        counts["videos"] += kind in ("video", "document")
        counts["video_notes"] += kind == "video_note"
        counts["photos"] += "photo" in item
        if self_destruct_notice(item) is not None:
            counts["self_destructing"] += 1
            continue
        for key in ("photo", "file"):
            if key in item or (key == "file" and kind is not None):
                counts["unavailable_media"] += not available(path.parent, item.get(key))
    return counts


def main() -> int:
    parser = ExportArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path, help="Path to a single chat's result.json")
    args = parser.parse_args()
    try:
        summary = inspect_export(args.export)
    except (OSError, RuntimeError, ValueError):
        print(INPUT_ERROR, file=sys.stderr)
        return 2
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

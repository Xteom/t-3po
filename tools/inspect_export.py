"""Summarize one Telegram Desktop export without transmitting its contents."""

import argparse
import json
from pathlib import Path
import sys

if not __package__:  # Keep direct invocation from any working directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from t3po.archive import Archive, INPUT_ERROR, available, load_chat, reference_key, self_destruct_notice


class ExportArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, INPUT_ERROR + "\n")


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
    blocked = set()
    selected = []
    for item in items:
        if item["type"] == "service":
            if item.get("action") == "no_forwards_toggle":
                protected = item.get("new_value") is not False
            continue
        hidden = protected or item.get("has_protected_content")
        if hidden or self_destruct_notice(item):
            blocked.update(reference_key(item[k]) for k in ("file", "photo", "thumbnail")
                           if isinstance(item.get(k), str))
        if not hidden:
            selected.append(item)
    # A later protected record may name a file also used by an earlier item.
    for item in selected:
        if blocked:
            for key in ("file", "photo"):
                if isinstance(item.get(key), str) and reference_key(item[key]) in blocked:
                    item = {**item, key: None}
        yield item


def export_reply_id(item: dict, friend: int) -> int | None:
    """A message number is meaningful only inside its own chat."""
    if "reply_to_peer_id" in item and item["reply_to_peer_id"] != f"user{friend}":
        return None
    parent = item.get("reply_to_message_id")
    return parent if type(parent) is int and 0 < parent < 2**63 else None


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
    with Archive(path) as source:
        return _counts(source)


def _counts(source: Archive) -> dict[str, int]:
    chat = source.chat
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
                counts["unavailable_media"] += source.size(item.get(key)) is None
    return counts


def main() -> int:
    parser = ExportArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path, help="Path to a single chat's result.json or ZIP")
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

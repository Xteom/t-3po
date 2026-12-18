# Offline export check implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Find out how much chat history is available and which media are missing before any upload or translation.

**Architecture:** A read-only Python command takes a single Telegram Desktop JSON file and reports counts. It checks relative file references inside the export directory without opening the media. It runs independently of all future Telegram, database and AI code.

**Tech stack:** Python 3.10 or later, standard library only, `unittest`.

## Global constraints

- No credentials, network calls or writes to the archive.
- Report aggregate counts and missing media without displaying message text, names or identifiers.
- Reject account-wide exports. Do not follow external URLs or media paths outside the export.
- Use only fictional data in tests. The full project sequence and owner actions are in the [setup guide](../../../README.md#who-does-what).

---

## Task 1 · Inspect one personal chat

**Files**

- Create `tests/test_inspect_export.py` for synthetic exports and command-line checks.
- Create `tools/inspect_export.py` for the standalone command.
- Update `README.md` with the tested command and the meaning of the totals.

**Interface** — `python3 -B tools/inspect_export.py /path/to/result.json` prints one JSON object with counts on success. A rejected export returns status 2 and a short private-data-free error on stderr. The counts overlap because a reply can also contain a photo. The command reads the JSON into memory. Readiness for import and the identity of the participants must be verified separately.

- [ ] **Step 1. Write the acceptance tests.** Put this code in `tests/test_inspect_export.py`.

```python
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / "tools" / "inspect_export.py"


class ExportCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "archive"
        self.root.mkdir()
        self.path = self.root / "result.json"

    def inspect(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-B", str(TOOL), str(self.path)],
            capture_output=True, text=True, check=False,
        )

    def test_counts_without_content(self):
        (self.root / "picture.jpg").touch()
        result = self.inspect({
            "type": "personal_chat", "id": 987654, "name": "Private name",
            "messages": [
                {"type": "message", "id": 1, "text": ["Привіт", {"type": "bold", "text": "!"}]},
                {"type": "message", "id": 2, "text": "Hi", "reply_to_message_id": 1},
                {"type": "message", "id": 3, "photo": "picture.jpg"},
                {"type": "message", "id": 4, "media_type": "voice_message", "file": "absent.ogg"},
                {"type": "service", "id": 5},
            ],
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {
            "messages": 4, "service_events": 1, "replies": 1,
            "photos": 1, "voice_notes": 1, "unavailable_media": 1,
        })

    def test_rejects_other_exports_and_malformed_records(self):
        for data in ({"chats": {"list": []}}, {"type": "bot_chat", "messages": []},
                     {"type": "personal_chat", "messages": ["private text"]}):
            with self.subTest(data=data):
                result = self.inspect(data)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "Expected one Telegram Desktop personal chat in JSON.\n")

    def test_external_paths_never_count_as_available(self):
        other = self.root.parent / "outside.jpg"
        other.touch()
        (self.root / "link").symlink_to(other)
        paths = ["../outside.jpg", str(other), "link", "https://example.org/pic", ""]
        result = self.inspect({
            "type": "personal_chat", "id": 123,
            "messages": [{"type": "message", "id": i, "photo": path}
                         for i, path in enumerate(paths, 1)],
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["unavailable_media"], len(paths))
```

- [ ] **Step 2. Run the tests before implementing.** Run `python3 -B -m unittest discover -s tests -v`. Confirm that the command does not yet exist and the expected summary is absent.

- [ ] **Step 3. Implement the checker.** Put this code in `tools/inspect_export.py`.

```python
"""Summarize one Telegram Desktop export without transmitting its contents."""

import argparse
import json
from pathlib import Path
import sys


def available(root: Path, name: object) -> bool:
    if not isinstance(name, str) or not name or "://" in name or "\0" in name:
        return False
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        return False
    current = root
    try:
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                return False
        return current.is_file()
    except OSError:
        return False


def inspect_export(path: Path) -> dict[str, int]:
    path = path.resolve(strict=True)
    with path.open(encoding="utf-8-sig") as stream:
        chat = json.load(stream)
    if (not isinstance(chat, dict) or chat.get("type") != "personal_chat"
            or not isinstance(chat.get("messages"), list) or "chats" in chat):
        raise ValueError
    counts = dict(messages=0, service_events=0, replies=0, photos=0,
                  voice_notes=0, unavailable_media=0)
    for item in chat["messages"]:
        if not isinstance(item, dict) or item.get("type") not in ("message", "service"):
            raise ValueError
        if item["type"] == "service":
            counts["service_events"] += 1
            continue
        counts["messages"] += 1
        counts["replies"] += "reply_to_message_id" in item
        voice = item.get("media_type") == "voice_message"
        counts["voice_notes"] += voice
        counts["photos"] += "photo" in item
        for key in ("photo", "file"):
            if key in item or (key == "file" and voice):
                counts["unavailable_media"] += not available(path.parent, item.get(key))
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path, help="Path to a single chat's result.json")
    args = parser.parse_args()
    try:
        summary = inspect_export(args.export)
    except (OSError, RuntimeError, ValueError):
        print("Expected one Telegram Desktop personal chat in JSON.", file=sys.stderr)
        return 2
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4. Verify and document.** Run `python3 -B -m unittest discover -s tests -v` and confirm all three cases pass. Check `python3 -B tools/inspect_export.py --help`. Add the following to the setup guide.

```markdown
## Check an export locally

From the project directory, run `python3 -B tools/inspect_export.py "/path/to/result.json"` with your actual file path. Only totals appear. Replies, photos and voice notes are subsets of messages. Unavailable media counts missing or unsafe file references. If this is higher than expected, check that the media folders stayed beside the JSON and review the export size limit. This check does not upload anything.
```

- [ ] **Step 5. Commit only the tool, tests and guide.** Run `git add -- tools/inspect_export.py tests/test_inspect_export.py README.md`, then `git diff --cached --check` and `git diff --cached --stat`. Confirm no private files are staged before running `git commit -m "Check Telegram export coverage offline"`.

## Handoff to private preview

The next milestone uses a fake destination first. Exercise two senders, a historical command, a missing reply parent, reconnection and a mid-import interruption. Inspect every outgoing request. Block real replay if any request carries a business connection or targets anyone except the verified owner. This milestone does not enable live sending.

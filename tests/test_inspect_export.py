import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


TOOL = Path(__file__).resolve().parents[1] / "tools" / "inspect_export.py"
INPUT_ERROR = "Expected one Telegram Desktop personal chat in JSON.\n"


class ExportCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "archive"
        self.root.mkdir()
        self.path = self.root / "result.json"

    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(TOOL), str(self.path), *args],
            capture_output=True, text=True, check=False,
        )

    def inspect(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        return self.run_tool()

    def assert_rejected(self, result):
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, INPUT_ERROR)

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
            "self_destructing": 0, "videos": 0, "video_notes": 0,
        })

    def test_video_files_and_round_notes_use_their_own_totals(self):
        (self.root / "clip.mp4").touch()
        result = self.inspect({
            "type": "personal_chat", "id": 78,
            "messages": [
                {"type": "message", "media_type": "video_file", "file": "clip.mp4"},
                {"type": "message", "media_type": "video_message"},
                {"type": "message", "media_type": "video_message",
                 "self_destruct_period_seconds": 12},
                {"type": "message", "mime_type": "video/webm", "file": "no.webm"},
                {"type": "message", "media_type": "animation", "mime_type": "video/mp4",
                 "file": "clip.mp4"},
            ],
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        counts = json.loads(result.stdout)
        self.assertEqual(counts["videos"], 2)
        self.assertEqual(counts["video_notes"], 2)
        self.assertEqual(counts["unavailable_media"], 2)
        self.assertEqual(counts["self_destructing"], 1)

    def test_rejects_other_exports_and_malformed_records(self):
        for data in ({"chats": {"list": []}}, {"type": "bot_chat", "messages": []},
                     {"type": "personal_chat", "messages": ["private text"]}):
            with self.subTest(data=data):
                self.assert_rejected(self.inspect(data))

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

    def test_safe_nested_paths_check_for_regular_files(self):
        from tools.inspect_export import available

        folder = self.root / "media"
        folder.mkdir()
        (folder / "picture.jpg").touch()
        self.assertTrue(available(self.root, "media/picture.jpg"))
        self.assertFalse(available(self.root, "media/absent.jpg"))
        self.assertFalse(available(self.root, "media"))

    def test_unsafe_paths_are_rejected_before_filesystem_lookup(self):
        from tools.inspect_export import available

        paths = (
            "../outside.jpg", "/outside.jpg", r"\outside.jpg",
            r"C:\outside.jpg", "C:outside.jpg", r"\\server\share\outside.jpg",
            r"folder\..\outside.jpg", "folder/../outside.jpg",
            "folder/Z:other/test.jpg", r"folder\Z:other\test.jpg",
            r"folder/Z:\other/test.jpg", "https://example.org/pic",
        )
        with patch.object(Path, "lstat", side_effect=AssertionError("unsafe path lookup")):
            with patch.object(Path, "stat", side_effect=AssertionError("unsafe path lookup")):
                for name in paths:
                    with self.subTest(name=name):
                        self.assertFalse(available(self.root, name))

    def test_directory_symlink_never_counts_as_available(self):
        from tools.inspect_export import available

        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "picture.jpg").touch()
        (self.root / "linked").symlink_to(outside, target_is_directory=True)
        self.assertFalse(available(self.root, "linked/picture.jpg"))

    def test_reparse_point_stops_lookup_at_the_first_component(self):
        from tools.inspect_export import available

        junction = self.root / "junction"

        def read_metadata(path):
            self.assertEqual(path, junction)
            return SimpleNamespace(st_mode=stat.S_IFDIR,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)

        with patch.object(Path, "lstat", autospec=True, side_effect=read_metadata):
            with patch.object(Path, "stat", side_effect=AssertionError("reparse target lookup")):
                self.assertFalse(available(self.root, "junction/picture.jpg"))

    def test_self_destructing_media_counts_without_missing_files(self):
        (self.root / "present.jpg").touch()
        result = self.inspect({
            "type": "personal_chat",
            "messages": [
                {"type": "message", "photo": "absent.jpg", "self_destruct_period_seconds": 30,
                 "reply_to_message_id": 1},
                {"type": "message", "photo": "present.jpg", "self_destruct_period_seconds": 1},
                {"type": "message", "media_type": "voice_message", "self_destruct_period_seconds": 10},
                {"type": "message", "media_type": "video_file", "file": "absent.mp4",
                 "self_destruct_period_seconds": 30},
                {"type": "message", "text": "private text", "self_destruct_period_seconds": 7},
                {"type": "message", "photo": "missing.jpg", "self_destruct_period_seconds": 0},
                {"type": "message", "media_type": "voice_message", "file": "missing.ogg"},
                {"type": "service", "self_destruct_period_seconds": 30},
            ],
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), {
            "messages": 7, "service_events": 1, "replies": 1,
            "photos": 3, "voice_notes": 2, "unavailable_media": 2,
            "self_destructing": 5, "videos": 1, "video_notes": 0,
        })

    def test_self_destructing_media_bypasses_file_checks(self):
        from tools import inspect_export

        (self.root / "present.jpg").touch()
        self.path.write_text(json.dumps({
            "type": "personal_chat",
            "messages": [
                {"type": "message", "photo": "present.jpg", "self_destruct_period_seconds": 30},
                {"type": "message", "file": "absent.mp4", "self_destruct_period_seconds": 30},
                {"type": "message", "media_type": "voice_message", "self_destruct_period_seconds": 30},
            ],
        }), encoding="utf-8")
        with patch.object(inspect_export, "available", side_effect=AssertionError("media lookup")):
            counts = inspect_export.inspect_export(self.path)
        self.assertEqual(counts["self_destructing"], 3)
        self.assertEqual(counts["unavailable_media"], 0)

    def test_notices_for_disappearing_media(self):
        from tools.inspect_export import self_destruct_notice

        cases = (
            ({"photo": "private.jpg", "media_type": "video_file"},
             "View this self-destructing photo in the original chat."),
            ({"media_type": "video_file"}, "View this self-destructing video in the original chat."),
            ({"media_type": "video_message"},
             "View this self-destructing video message in the original chat."),
            ({"media_type": "voice_message"},
             "Listen to this self-destructing voice message in the original chat."),
            ({"media_type": "unknown"}, "Check the original chat for this self-destructing message."),
        )
        for kind, notice in cases:
            with self.subTest(kind=kind):
                self.assertEqual(self_destruct_notice({
                    "type": "message", "self_destruct_period_seconds": 30,
                    "text": "private caption", "file": "private file", **kind,
                }), notice)

    def test_notices_for_ordinary_and_service_messages(self):
        from tools.inspect_export import self_destruct_notice

        self.assertIsNone(self_destruct_notice({"type": "message", "photo": "private.jpg"}))
        self.assertIsNone(self_destruct_notice({"type": "message", "self_destruct_period_seconds": 0}))
        self.assertIsNone(self_destruct_notice({"type": "service", "self_destruct_period_seconds": 30}))

    def test_rejects_malformed_timers(self):
        for timer in (-1, 1.5, 0.0, "30", True, False, None, [], {}):
            with self.subTest(timer=timer):
                self.assert_rejected(self.inspect({
                    "type": "personal_chat",
                    "messages": [{"type": "message", "self_destruct_period_seconds": timer}],
                }))

    def test_service_events_ignore_timers(self):
        result = self.inspect({
            "type": "personal_chat",
            "messages": [{"type": "service", "self_destruct_period_seconds": "invalid"}],
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["service_events"], 1)
        self.assertEqual(json.loads(result.stdout)["self_destructing"], 0)

    def test_rejects_bad_json_without_content(self):
        self.path.write_text('{"name": "private name", "messages": [', encoding="utf-8")
        self.assert_rejected(self.run_tool())

    def test_rejects_nonstandard_json_constants_in_ignored_fields(self):
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                self.path.write_text(
                    '{"type":"personal_chat", "messages":[{"type":"service", '
                    '"ignored": ' + constant + ' }]}', encoding="utf-8",
                )
                self.assert_rejected(self.run_tool())

    def test_accepts_ordinary_strings_matching_nonstandard_constants(self):
        result = self.inspect({
            "type": "personal_chat",
            "messages": [{"type": "message", "text": "NaN Infinity -Infinity"}],
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["messages"], 1)

    def test_rejects_missing_export_without_path(self):
        self.assert_rejected(self.run_tool())

    def test_rejects_extra_arguments_without_echoing_paths(self):
        self.path.write_text('{"type": "personal_chat", "messages": []}', encoding="utf-8")
        self.assert_rejected(self.run_tool(str(self.root / "private-file.json")))

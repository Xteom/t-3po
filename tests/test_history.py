"""The history preview runs on fictional chat exports, with no bot or media access."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from t3po import __main__ as cli


def message(number, text="", sender="user845931", **fields):
    return {"id": number, "type": "message", "from_id": sender, "text": text,
            "date_unixtime": str(1704067200 + number), **fields}


class HistoryPreview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "result.json"
        self.translate = Mock(return_value="Good morning!")
        self.output = io.StringIO()

    def export(self, *messages, **fields):
        chat = {"name": "Private Name", "id": 845931, "type": "personal_chat",
                "messages": messages, **fields}
        self.path.write_text(json.dumps(chat), encoding="utf8")

    def run_preview(self, *args, consent=True, status=0):
        argv = ["preview-chat", str(self.path), *args]
        if consent:
            argv.append("--consent")
        with patch.dict(os.environ, {}, clear=True), patch.object(cli, "PRIVATE", self.root), \
                patch.object(cli, "Telegram", side_effect=AssertionError), \
                patch.object(cli.sqlite3, "connect", side_effect=AssertionError), \
                patch.object(cli, "UkrainianSpeech", side_effect=AssertionError), \
                patch.object(cli, "UkrainianEnglish", return_value=self.translate), \
                patch("tools.inspect_export.available", side_effect=AssertionError), \
                patch("pathlib.Path.read_bytes", side_effect=AssertionError), \
                redirect_stdout(self.output), redirect_stderr(self.output):
            self.assertEqual(cli.main(argv), status)
        self.assertEqual(list(self.root.iterdir()), [self.path] if self.path.exists() else [])
        return self.output.getvalue()

    def test_requires_consent_before_reading_export(self):
        with patch("pathlib.Path.open", side_effect=AssertionError):
            self.assertIn("--consent", self.run_preview(consent=False, status=2))
        self.translate.assert_not_called()

    def test_argument_errors_never_echo_private_paths_or_allow_partial_consent(self):
        for args in (["export", "--c"], ["export", "--start", "/private/folder"],
                     ["export", "--consent", "/private/folder"]):
            with self.subTest(args=args), redirect_stderr(self.output), self.assertRaises(SystemExit):
                cli.options(["preview-chat", *args])
            self.assertNotIn("/private/folder", self.output.getvalue())

    def test_foreign_reply_never_links_to_a_coincidental_local_id(self):
        self.export(message(1, "Local message"),
                    message(2, "Elsewhere", reply_to_message_id=1, reply_to_peer_id="channel500"))
        out = self.run_preview()
        self.assertIn("reply unavailable", out)
        self.assertNotIn("reply to #1", out)
        self.assertNotIn("channel500", out)

    def test_forwarded_preview_shows_marker_below_sender_and_omits_source(self):
        self.export(message(1, "Доброго ранку!", forwarded_from="Example Source"),
                    message(2, "A caption", sender="user42", photo="test.jpg",
                            forwarded_from_id="channel400"),
                    message(3, "Reply", reply_to_message_id=1, via_bot="Example Bot"),
                    message(4, "Hidden", forwarded_from="Example Source", photo="gone.jpg",
                            self_destruct_period_seconds=1))
        out = self.run_preview()
        self.assertIn("Friend · 2024-01-01 00:00 UTC\n    ↪ Forwarded\n    Доброго ранку!", out)
        self.assertIn("You · 2024-01-01 00:00 UTC\n    ↪ Forwarded\n    [Photo]\n    A caption", out)
        self.assertIn("reply to #1\n    Reply", out)
        self.assertEqual(out.count("↪ Forwarded"), 2)
        for private in ("Example Source", "channel400", "Example Bot", "Hidden"):
            self.assertNotIn(private, out)
        self.translate.assert_called_once_with("Доброго ранку!")

    def test_two_sides_in_order_with_labels_rich_caption_and_reply(self):
        self.export(message(99, "See you!", sender="user567891", reply_to_message_id=77),
                    message(77, ["Доброго ", {"type": "bold", "text": "ранку!"}], photo="hide.jpg"),
                    message(78, "Yesterday", date_unixtime="1704067100"),
                    message(100, "/start https://example.org", reply_to_message_id=12345))
        out = self.run_preview()
        self.assertLess(out.index("Yesterday"), out.index("Доброго ранку!"))
        self.assertLess(out.index("Good morning!"), out.index("See you!"))
        self.assertIn("Friend · 2024-01-01 00:01 UTC", out)
        self.assertIn("You · 2024-01-01 00:01 UTC", out)
        self.assertIn("[Photo]", out)
        self.assertIn("reply to #2", out)
        self.assertIn("reply unavailable", out)
        self.assertIn("/start https://example.org", out)
        for private in ("Private Name", "845931", "567891", "hide.jpg", "12345"):
            self.assertNotIn(private, out)
        self.translate.assert_called_once_with("Доброго ранку!")

    def test_skip_protected_and_redact_disappearing_before_text_handling(self):
        self.export(message(1, "secret", has_protected_content=True),
                    message(2, type="service", action="no_forwards_toggle", new_value=True),
                    message(3, "Привіт secret"),
                    message(4, type="service", action="no_forwards_toggle", new_value=False),
                    message(5, [{"text": None}], self_destruct_period_seconds=2, photo="secret.jpg"),
                    message(6, "Visible", reply_to_message_id=3))
        out = self.run_preview()
        self.assertIn("View this self-destructing photo in the original chat.", out)
        self.assertIn("Visible", out)
        self.assertIn("reply unavailable", out)
        self.assertNotIn("secret", out)
        self.assertNotIn("[Photo]", out)
        self.translate.assert_not_called()

    def test_chat_protection_cannot_be_disabled_by_service_event(self):
        self.export(message(1, type="service", action="no_forwards_toggle", new_value=False),
                    message(2, "секрет"), has_protected_content=True)
        out = self.run_preview()
        self.assertIn("Eligible messages: 0", out)
        self.assertNotIn("секрет", out)
        self.translate.assert_not_called()

    def test_out_of_order_protection_changes_cannot_expose_a_message(self):
        self.export(message(2, "Секрет"),
                    message(1, type="service", action="no_forwards_toggle", new_value=True),
                    message(3, type="service", action="no_forwards_toggle", new_value=False),
                    message(4, "Visible"))
        out = self.run_preview()
        self.assertIn("Visible", out)
        self.assertNotIn("Секрет", out)
        self.translate.assert_not_called()

    def test_media_labels_only_and_cyrillic_owner_text_left_intact(self):
        self.export(message(1, "Привіт", media_type="video_file", file="secret.mp4"),
                    message(2, "From me Привіт", sender="user42", media_type="voice_message"),
                    message(3, media_type="video_message"),
                    message(4, mime_type="video/quicktime", file="secret.mov"),
                    message(5, file="secret.pdf"))
        out = self.run_preview()
        for label in ("[Video]", "[Voice message]", "[Video message]", "[Video document]",
                      "[Unsupported attachment]", "From me Привіт"):
            self.assertIn(label, out)
        self.assertNotIn("secret", out)
        self.translate.assert_called_once_with("Привіт")

    def test_volume_covers_full_export_but_only_translates_sample(self):
        self.export(*(message(n, f"Так {n}", reply_to_message_id=n - 1) for n in range(1, 8)))
        out = self.run_preview("--start", "3", "--limit", "2")
        self.assertIn("Eligible messages: 7", out)
        self.assertIn("7 messages, 35 characters", out)
        self.assertIn("reply to #2", out)
        self.assertNotIn("Так 5", out)
        self.assertEqual(self.translate.call_args_list, [call("Так 3"), call("Так 4")])

    def test_default_shows_five_and_terminal_controls_are_inert(self):
        self.export(message(1, "Hi\x1b]52;c;fake\x07\rspoof\u202e"), message(2), message(3),
                    message(4), message(5, "Last visible"), message(6, "Зайве"))
        out = self.run_preview()
        self.assertIn("Last visible", out)
        for unsafe in ("\x1b", "\x07", "\r", "\u202e", "Зайве"):
            self.assertNotIn(unsafe, out)
        self.translate.assert_not_called()

    def test_validate_entire_chat_before_preview_even_for_small_sample(self):
        for invalid in (message(3, sender="user789"), message(3, sender="channel4"),
                        message(3, sender="user0"), message(1), message(-1),
                        message(3, date_unixtime="nope"), message(3, [None])):
            with self.subTest(invalid=invalid):
                self.export(message(1, "Секрет"), message(2, sender="user42"), invalid)
                out = self.run_preview("--limit", "1", status=2)
                self.assertNotIn("Секрет", out)
                self.assertNotIn(str(self.root), out)
        self.translate.assert_not_called()

    def test_malformed_chat_and_invalid_sample_do_not_print_content(self):
        for fields, args in (({"id": True}, ()), ({"type": "private_group"}, ()),
                             ({}, ("--limit", "0")), ({}, ("--start", "0")),
                             ({}, ("--limit", "21"))):
            self.export(message(1, "Секрет"), **fields)
            self.assertNotIn("Секрет", self.run_preview(*args, status=2))
        self.translate.assert_not_called()

    def test_translation_failure_is_generic_and_no_partial_preview_escapes(self):
        self.export(message(1, "Private"), message(2, "Секрет"))
        self.translate.side_effect = RuntimeError("private model path and text")
        out = self.run_preview(status=2)
        self.assertIn("local translation", out)
        self.assertNotIn("private", out.lower())
        self.assertNotIn("Секрет", out)

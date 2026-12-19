"""Drive the private terminal wizard with a fictional export and a fake bot."""

from contextlib import redirect_stderr, redirect_stdout
import getpass
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import warnings

from t3po import setup
from t3po.mirror import SetupError, paired_owner
from t3po.state import database
from t3po.telegram import TelegramError, TelegramRateLimit, TelegramRejected


VERIFIED = ("yes", "yes", "yes", "yes")  # Permission, preview, friend, disconnected bot.
READY = (*VERIFIED, "")  # Accept the suggested contact label.


def message(n, text, sender=845931, **kw):
    return {"id": n, "type": "message", "date_unixtime": str(1704067200 + n),
            "from_id": f"user{sender}", "text": text, **kw}


class TerminalSetup(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.path = root / "result.json"
        self.models = root / "models"
        self.data = root / "state"
        self.out = io.StringIO()
        self.out.isatty = lambda: True
        self.enterContext(redirect_stdout(self.out))
        self.enterContext(redirect_stderr(self.out))
        self.enterContext(patch("sys.stdin", Mock(isatty=lambda: True)))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.password = self.enterContext(patch("getpass.getpass", return_value="9:fictional"))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network access")))
        self.enterContext(patch("secrets.token_urlsafe", return_value="one-time"))
        self.enterContext(patch("t3po.mirror.time.sleep"))
        self.bot = Mock()
        self.bot.bot_id.return_value = 9
        self.bot.updates.return_value = [{"update_id": 1, "message": {
            "text": "/start one-time", "chat": {"type": "private", "id": 567891},
            "from": {"id": 567891}}}]
        self.api = Mock(owner_id=567891)
        self.api.send_text.side_effect = range(100, 150)
        self.transport = self.enterContext(patch.object(
            setup, "Telegram", side_effect=lambda token, owner=None: self.api if owner == 567891 else self.bot))
        self.translate = Mock(return_value="Hello")
        self.enterContext(patch.object(setup, "UkrainianEnglish", return_value=self.translate))
        self.export(message(1, "Привіт"), message(2, "Hello back", sender=567891),
                    message(3, "Tomorrow"), message(4, "Later"))
        self.model_files(self.models / "uk-en", "source.spm", "target.spm", "model.bin", "config.json")

    def export(self, *messages):
        self.path.write_text(json.dumps({"type": "personal_chat", "id": 845931, "name": "Secret name",
                                         "messages": messages}), encoding="utf8")

    @staticmethod
    def model_files(directory, *files):
        directory.mkdir(parents=True)
        for name in files:
            (directory / name).write_bytes(b"test")

    def wizard(self, *answers):
        replies = iter(answers)

        def answer(prompt):
            self.out.write(prompt)
            return next(replies, "")

        with patch("builtins.input", side_effect=answer):
            setup.run_setup(self.path, self.models, self.data)
        return self.out.getvalue()

    def test_all_streams_must_be_terminals(self):
        for stream in ("stdin", "stdout", "stderr"):
            with self.subTest(stream=stream), patch("sys." + stream, io.StringIO()):
                with self.assertRaisesRegex(SetupError, "terminal"):
                    setup.run_setup(self.path, self.models, self.data)
        self.assertFalse(self.data.exists())

    def test_refuses_echo_fallback_and_empty_token(self):
        def fallback(prompt):
            warnings.warn("Terminal echo enabled", getpass.GetPassWarning)
            self.fail("unsafe fallback continued")

        self.password.side_effect = fallback
        with self.assertRaisesRegex(SetupError, "hidden"):
            setup._token()
        self.password.side_effect = None
        self.password.return_value = "   "
        with self.assertRaisesRegex(SetupError, "token"):
            setup._token()

    def test_environment_token_bypasses_secret_prompt(self):
        os.environ["T3PO_BOT_TOKEN"] = "9:from_env"
        self.assertEqual(setup._token(), "9:from_env")
        self.password.assert_not_called()
        self.assertNotIn("9:from_env", self.out.getvalue())

    def test_explicit_consent_and_local_preview_before_credentials(self):
        for replies in [("no",), ("yes", "")]:
            out = self.wizard(*replies)
            self.assertIn("Media unavailable", out)
            self.assertIn("audio", out)
            self.assertIn("photos", out)
            self.assertNotIn("Привіт", out)
            self.translate.assert_not_called()
        out = self.wizard("yes", "yes", "no")
        self.assertIn("Привіт", out)
        self.assertIn("Hello", out)
        self.assertIn("friend", out)
        out = self.wizard("yes", "yes", "yes", "")
        self.assertIn("Chat Automation", out)
        for private in ("845931", "567891", "Secret name", str(self.path)):
            self.assertNotIn(private, out)
        self.password.assert_not_called()
        self.transport.assert_not_called()
        self.assertFalse(self.data.exists())

    def test_malformed_or_empty_export_stops_offline(self):
        self.export(message(1, "Привіт"), message(2, "x", sender=567891), message(3, "y", sender=999))
        with self.assertRaises(SetupError):
            self.wizard(*READY, "yes")
        self.export()
        self.assertIn("No eligible", self.wizard(*READY, "yes"))
        self.assertNotIn("Привіт", self.out.getvalue())
        self.translate.assert_not_called()
        self.password.assert_not_called()
        self.transport.assert_not_called()

    def test_local_models_checked_before_credentials(self):
        (self.models / "uk-en" / "source.spm").unlink()
        with self.assertRaisesRegex(SetupError, "translation model"):
            self.wizard(*READY)
        (self.models / "uk-en" / "source.spm").write_bytes(b"test")
        self.export(message(1, "", media_type="voice_message", file="test.ogg"))
        (self.path.parent / "test.ogg").write_bytes(b"audio")
        with self.assertRaisesRegex(SetupError, "Whisper"):
            self.wizard(*READY)
        self.password.assert_not_called()
        self.transport.assert_not_called()
        custom = self.models / "custom"
        self.model_files(custom, "model.bin", "tokenizer.json", "config.json")
        os.environ["T3PO_MODEL"] = str(custom)
        self.assertIn("Voice message", self.wizard("yes", "yes", "no"))

    def test_photo_only_import_does_not_require_ocr_or_translation_models(self):
        self.export(message(1, "Caption", photo="a.jpg"))
        (self.path.parent / "a.jpg").write_bytes(b"fictional photo")
        for file in (self.models / "uk-en").iterdir():
            file.unlink()
        self.api.send_media.return_value = 101
        with patch.object(setup.PhotoText, "available", return_value=True) as available, \
                patch.object(setup.PhotoText, "translate", return_value="Read text") as scan:
            out = self.wizard(*READY, "yes")
        self.assertIn("Photo text", out)
        self.assertIn("on demand", out)
        self.assertIn("Caption", out)
        available.assert_not_called()
        scan.assert_not_called()
        self.translate.assert_not_called()
        self.api.send_media.assert_called_once()
        self.api.send_text.assert_not_called()

    def test_pair_trial_bulk_and_finished_resume(self):
        out = self.wizard(*READY, "")
        self.assertIn("/start one-time", out)
        self.assertIn("one pending item", out)
        self.api.send_text.assert_not_called()
        self.password.assert_called_once()
        self.bot.updates.assert_called_once()

        # Another "yes" must not accidentally start a bulk import.
        out = self.wizard(*READY, "yes", "yes")
        self.assertEqual(self.api.send_text.call_count, 1)
        self.assertIn("Привіт", self.api.send_text.call_args.args[0])
        self.assertIn("3 remaining", out)
        self.wizard(*READY, "yes", "all")
        self.assertEqual(self.api.send_text.call_count, 4)
        self.assertIn("Hello back", self.api.send_text.call_args_list[1].args[0])
        self.assertIn("Later", self.api.send_text.call_args.args[0])
        self.assertTrue(all(c.kwargs["silent"] for c in self.api.send_text.call_args_list))
        self.assertIn("4/4", self.out.getvalue())
        out = self.wizard(*READY, "yes", "all")
        self.assertIn("No pending", out)
        self.assertEqual(self.api.send_text.call_count, 4)
        self.assertEqual(out.count("/start one-time"), 1)
        self.assertNotIn("9:fictional", out)
        self.assertNotIn(b"9:fictional", (self.data / "mirror.sqlite3").read_bytes())
        self.assertTrue(self.path.is_file())
        self.bot.send_text.assert_not_called()
        self.bot.updates.assert_called_once()
        self.api.connection.assert_not_called()
        self.api.updates.assert_not_called()

    def test_wrong_account_cannot_authorize_even_a_trial(self):
        self.export(message(1, "Hello"), message(2, "Other owner", sender=987654))
        with self.assertRaisesRegex(SetupError, "account"):
            self.wizard(*READY, "yes", "all")
        self.bot.send_text.assert_not_called()
        self.api.send_text.assert_not_called()
        with database(self.data) as db:
            self.assertIsNone(paired_owner(db, 9))

    def test_existing_pairing_must_also_match_archive(self):
        self.wizard(*READY, "")
        self.export(message(1, "Hello"), message(2, "Other owner", sender=987654))
        with self.assertRaisesRegex(SetupError, "account"):
            self.wizard(*READY, "yes", "all")
        self.bot.updates.assert_called_once()
        self.api.send_text.assert_not_called()

    def test_token_error_does_not_echo_token_or_paths(self):
        self.bot.bot_id.side_effect = TelegramError(f"9:fictional {self.path}")
        with self.assertRaisesRegex(SetupError, "Telegram") as exc:
            self.wizard(*READY, "yes", "all")
        for private in ("9:fictional", str(self.path)):
            self.assertNotIn(private, str(exc.exception) + self.out.getvalue())
        self.assertTrue(exc.exception.__suppress_context__)
        self.api.send_text.assert_not_called()

    def test_explicit_rejections_reach_specialized_cli_handlers(self):
        self.api.send_text.side_effect = [TelegramRateLimit(1), TelegramRateLimit(2), TelegramRejected(403)]
        with self.assertRaises(TelegramRateLimit) as limit:
            self.wizard(*READY, "yes")
        self.assertEqual(limit.exception.retry_after, 2)
        with self.assertRaises(TelegramRejected) as error:
            self.wizard(*READY, "yes")
        self.assertEqual(error.exception.code, 403)

    def test_terminal_eof_stops_before_network_access(self):
        self.password.side_effect = EOFError
        with self.assertRaises(EOFError):
            self.wizard(*READY, "yes")
        self.transport.assert_not_called()

    def interrupted_post(self):
        self.api.send_text.side_effect = TelegramError("could have been delivered")
        with self.assertRaisesRegex(SetupError, "Telegram"):
            self.wizard(*READY, "yes", "all")
        self.api.send_text.assert_called_once()
        self.api.send_text.reset_mock()
        self.api.send_text.side_effect = range(101, 105)

    def test_unknown_requires_review_and_seen_preserves_remaining_parts(self):
        self.export(message(1, "First part " + "x" * 4500 + "last part"), message(2, "Next item"))
        self.interrupted_post()
        out = self.wizard(*READY, "yes", "all")
        self.assertIn("seen", out)
        self.assertIn("Timeline item 1", out)
        self.assertIn("main post", out)
        self.assertIn("reply link", out)
        self.assertIn("media-only", out)
        self.api.send_text.assert_not_called()
        self.wizard(*VERIFIED, "seen", "yes", "")
        self.api.send_text.assert_called_once()
        post = self.api.send_text.call_args
        self.assertIn("last part", post.args[0])
        self.assertNotIn("First part", post.args[0])
        self.assertIsNone(post.kwargs["reply_to"])

    def test_done_means_processed_and_archive_is_retained_for_review(self):
        self.export(message(1, "Missing photo", photo="absent.jpg"))
        with patch.object(setup.PhotoText, "available", return_value=False):
            out = self.wizard(*READY, "yes")
        self.assertIn("Keep the export", out)
        self.assertNotIn("Import finished", out)
        self.assertTrue(self.path.is_file())

    def test_verified_absent_does_not_send_until_trial_confirmed(self):
        self.interrupted_post()
        self.wizard(*VERIFIED, "absent", "")
        self.api.send_text.assert_not_called()
        self.wizard(*READY, "yes", "")
        self.api.send_text.assert_called_once()
        self.assertIn("Привіт", self.api.send_text.call_args.args[0])

    def test_short_confirmations_through_trial_cannot_authorize_bulk(self):
        out = self.wizard(" Y ", "y", "y", "YES", "Y", "y", "y")
        self.assertIn("y or yes", out)
        self.assertIn("Type all", out)
        self.api.send_text.assert_called_once()
        self.assertTrue(self.api.send_text.call_args.args[0].startswith("Secret name ·"))
        self.wizard(*READY, "Y", "ALL")
        self.assertEqual(self.api.send_text.call_count, 4)
        self.assertTrue(self.api.send_text.call_args_list[1].args[0].startswith("You ·"))

    def test_contact_override_is_saved_for_future_imports_and_never_renames_old_posts(self):
        self.wizard(*VERIFIED, "Оксана (Oksana)", "y", "")
        self.assertTrue(self.api.send_text.call_args.args[0].startswith("Оксана (Oksana) ·"))
        self.wizard(*READY, "y", "all")
        self.assertTrue(self.api.send_text.call_args_list[1].args[0].startswith("You ·"))
        self.assertTrue(self.api.send_text.call_args_list[2].args[0].startswith("Оксана (Oksana) ·"))
        self.assertEqual(self.api.send_text.call_count, 4)
        self.assertNotIn("Secret name", self.api.send_text.call_args_list[2].args[0])

    def test_verified_legacy_chat_can_set_name_offline_and_reuse_after_deleting_export(self):
        from t3po import __main__ as cli
        self.wizard(*READY, "yes", "all")
        with database(self.data) as db:
            db.execute("DROP TABLE IF EXISTS contact_labels")
        self.api.reset_mock()
        self.transport.reset_mock()
        with patch.object(cli, "PRIVATE", self.data), patch.object(cli, "Telegram", side_effect=AssertionError):
            with patch("builtins.input", return_value="") as prompt:
                self.assertEqual(cli.main(["contact", str(self.path)]), 0)
                self.assertIn("Secret name", prompt.call_args.args[0])
            self.path.unlink()
            with patch("builtins.input", return_value="Сонце") as prompt:
                self.assertEqual(cli.main(["contact"]), 0)
                self.assertIn("Secret name", prompt.call_args.args[0])
        self.transport.assert_not_called()
        self.api.send_text.assert_not_called()
        self.assertFalse(self.api.method_calls)
        with database(self.data) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM media WHERE done=1").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT name FROM contact_labels").fetchone()[0], "Сонце")

    def test_offline_contact_refuses_busy_database_and_mismatched_export(self):
        self.wizard(*READY, "yes", "all")
        with patch("builtins.input", side_effect=AssertionError), database(self.data):
            with self.assertRaisesRegex(SetupError, "active"):
                setup.run_contact(self.path, self.data)
        self.export(message(1, "Another owner", sender=4321))
        with patch("builtins.input", side_effect=AssertionError):
            with self.assertRaises(SetupError):
                setup.run_contact(self.path, self.data)

    def test_interrupted_legacy_message_keeps_the_old_heading_until_complete(self):
        self.export(message(1, "x" * 5000))
        self.api.send_text.side_effect = [321, TelegramRejected(403)]
        with self.assertRaises(TelegramRejected):
            self.wizard(*VERIFIED, "Friend", "yes")
        with database(self.data) as db:
            db.execute("DROP TABLE IF EXISTS contact_labels")
        with patch("builtins.input", side_effect=AssertionError), self.assertRaises(SetupError):
            setup.run_contact(self.path, self.data)
        self.api.send_text.side_effect = [322]
        self.wizard(*VERIFIED, "y")
        self.assertEqual(self.api.send_text.call_count, 3)
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 321)
        self.assertTrue(self.api.send_text.call_args.args[0].startswith("x"))

    def test_contact_name_fallback_skips_other_senders_and_hidden_messages(self):
        self.export(message(1, "", sender=567891, **{"from": "Me"}),
                    message(2, "", has_protected_content=True, **{"from": "Private"}),
                    message(3, "", self_destruct_period_seconds=4, **{"from": "Protected"}),
                    message(4, "Hi", **{"from": "Марія (Maria)"}))
        chat = json.loads(self.path.read_text())
        chat["name"] = "   "
        self.path.write_text(json.dumps(chat))
        self.wizard(*READY, "y", "all")
        self.assertIn("Марія (Maria) ·", self.api.send_text.call_args.args[0])
        self.assertNotIn("Protected", self.out.getvalue())

    def test_unsafe_labels_cannot_forge_sender_or_terminal_instructions(self):
        chat = json.loads(self.path.read_text())
        chat["name"] = "Fake\x1b[2J\r\nYou\u202e"
        self.path.write_text(json.dumps(chat))
        self.wizard(*READY, "y", "")
        self.assertNotIn("\x1b", self.out.getvalue())
        self.assertNotIn("\u202e", self.out.getvalue())
        self.assertTrue(self.api.send_text.call_args.args[0].startswith("Friend ·"))
        with self.assertRaises(SetupError):
            self.wizard(*VERIFIED, "You", "y")

    def test_sender_label_is_visible_and_cannot_impersonate_the_owner(self):
        from t3po.contacts import clean_name
        for invalid in ("Y\u200dou", "Yo\ufe0fu", "Ｙｏｕ", "\u200d", "\ufe0f", " " * 5):
            with self.subTest(invalid=invalid):
                self.assertIsNone(clean_name(invalid))
        self.assertEqual(clean_name("Олена 👩‍💻"), "Олена 👩‍💻")

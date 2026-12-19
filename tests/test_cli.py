from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from t3po import __main__ as cli
from t3po.telegram import TelegramError


class CommandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.settings = patch.object(cli, "PRIVATE", self.root)
        self.settings.start()
        self.addCleanup(self.settings.stop)
        env = patch.dict(os.environ, {"T3PO_BOT_TOKEN": "9:fictional"})
        env.start()
        self.addCleanup(env.stop)
        api = patch.object(cli, "Telegram")
        self.constructor = api.start()
        self.addCleanup(api.stop)
        self.bootstrap = Mock()
        self.bootstrap.bot_id.return_value = 9
        self.owner = Mock(owner_id=23)
        self.owner.send_media.return_value = 101
        self.owner.send_text.return_value = 102
        self.constructor.side_effect = lambda token, owner_id=None: self.owner if owner_id == 23 else self.bootstrap
        local = patch.object(cli, "UkrainianSpeech")
        self.speech = local.start().return_value
        self.addCleanup(local.stop)
        self.speech.translate.return_value = "Tomorrow is Monday."
        self.out = io.StringIO()

    def call(self, *args):
        with redirect_stdout(self.out), redirect_stderr(self.out):
            return cli.main(list(args))

    def pair(self):
        self.bootstrap.updates.return_value = [{
            "update_id": 12, "message": {"chat": {"id": 23, "type": "private"},
            "from": {"id": 23}, "text": "/start sample"},
        }]
        with patch.object(cli.secrets, "token_urlsafe", return_value="sample"):
            self.assertEqual(self.call("pair"), 0)
        self.assertIn("/start sample", self.out.getvalue())
        self.assertNotIn("9:fictional", self.out.getvalue())

    def test_preview_runs_without_telegram_or_database(self):
        voice = self.root / "voice.ogg"
        voice.write_bytes(b"voice")
        self.assertEqual(self.call("preview", str(voice)), 0)
        self.speech.translate.assert_called_once_with(b"voice")
        self.assertIn("Tomorrow is Monday.", self.out.getvalue())
        self.assertEqual(list(self.root.iterdir()), [voice])
        self.constructor.assert_not_called()

    def test_default_private_archive_check_has_no_messages_database_or_telegram(self):
        from zipfile import ZipFile
        folder = self.root / "import"
        folder.mkdir()
        with ZipFile(folder / "history.zip", "w") as archive:
            archive.writestr("chat/result.json", json.dumps({"type": "personal_chat", "id": 45,
                "messages": [{"type": "message", "id": 1, "date_unixtime": "1000",
                              "from_id": "user45", "text": "private words", "photo": "absent.jpg"}]}))
        self.assertEqual(self.call("check"), 0)
        self.assertIn("Eligible messages: 1", self.out.getvalue())
        self.assertIn("Media unavailable: 1", self.out.getvalue())
        self.assertNotIn("private words", self.out.getvalue())
        self.assertFalse((self.root / "mirror.sqlite3").exists())
        self.constructor.assert_not_called()
        self.assertEqual(self.call("preview-chat", "--consent"), 0)
        self.assertIn("private words", self.out.getvalue())
        self.constructor.assert_not_called()

    def test_setup_requires_private_terminal_even_with_environment_token(self):
        with patch.object(cli.sys.stdin, "isatty", return_value=False):
            self.assertEqual(self.call("setup"), 2)
        self.assertIn("private terminal", self.out.getvalue())
        self.constructor.assert_not_called()

    def test_default_state_and_archive_paths_are_outside_repo(self):
        self.settings.stop()
        self.assertFalse(cli.PRIVATE.is_relative_to(Path(cli.__file__).resolve().parents[1]))

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits")
    def test_pairing_database_is_owner_only_in_an_existing_models_folder(self):
        self.root.chmod(0o755)
        self.pair()
        self.assertEqual((self.root / "mirror.sqlite3").stat().st_mode & 0o777, 0o600)

    def test_consent_and_pairing_precede_processing(self):
        self.assertEqual(self.call("listen", "--friend-id", "45"), 2)
        self.constructor.assert_not_called()
        self.assertEqual(self.call("listen", "--friend-id", "45", "--consent"), 2)
        self.owner.updates.assert_not_called()
        self.speech.translate.assert_not_called()

    def test_first_replay_sends_one_to_paired_owner(self):
        self.pair()
        file = self.root / "video.mp4"
        file.write_bytes(b"video")
        path = self.root / "result.json"
        path.write_text(json.dumps({"type": "personal_chat", "id": 45, "messages": [
            {"id": n, "from_id": "user45", "type": "message", "date_unixtime": "123456789",
             "media_type": "video_file", "file": "video.mp4"} for n in (1, 2)
        ]}), encoding="utf8")
        self.assertEqual(self.call("replay-media", str(path), "--friend-id", "45", "--consent"), 0)
        self.owner.send_media.assert_called_once()
        self.owner.send_text.assert_called_once()
        self.assertEqual(self.owner.send_text.call_args.kwargs["reply_to"], 101)
        self.assertNotIn("Tomorrow is Monday.", self.out.getvalue())

    def test_listen_consumes_only_incoming_media_and_advances_offset(self):
        self.pair()
        self.owner.connection.return_value = {"id": "c", "user": {"id": 23},
                                              "is_enabled": True, "user_chat_id": 23}
        self.owner.updates.side_effect = [[{"update_id": 9, "message": {"text": "Never relay me"}},
            {"update_id": 10, "business_message": {"chat": {"type": "private", "id": 45},
             "message_id": 12, "from": {"id": 45}, "business_connection_id": "c",
             "video_note": {"file_id": "abc"}}}], KeyboardInterrupt]
        self.assertEqual(self.call("listen", "--friend-id", "45", "--consent"), 0)
        self.owner.updates.assert_called_with(11)
        self.assertEqual(self.owner.send_media.call_args.args, ("video_note", "abc"))
        self.owner.send_text.assert_called_once()
        self.assertNotIn("Never relay", str(self.owner.send_text.call_args))

    def test_no_secrets_in_errors(self):
        self.bootstrap.bot_id.side_effect = TelegramError("9:fictional")
        self.assertEqual(self.call("pair"), 2)
        self.assertNotIn("9:fictional", self.out.getvalue())

    def test_codex_first_use_and_queued_callbacks(self):
        self.pair()
        self.owner.connection.return_value = {"id": "c", "user": {"id": 23},
                                              "is_enabled": True, "user_chat_id": 23}
        batches = [
            [{"update_id": 10, "callback_query": {"id": "old", "data": "photo:read",
              "from": {"id": 23, "is_bot": False}, "message": {"message_id": 3, "date": 412,
              "chat": {"type": "private", "id": 23}, "from": {"id": 9, "is_bot": True}}}}],
            [{"update_id": 11, "business_message": {"chat": {"type": "private", "id": 45},
              "message_id": 12, "from": {"id": 45, "is_bot": False}, "business_connection_id": "c",
              "date": int(time.time()) + 1, "text": "Привіт"}}]]
        deadline = time.monotonic() + 2

        def poll(offset, timeout=25):
            if batches:
                return batches.pop(0)
            if self.owner.send_text.called:
                raise KeyboardInterrupt
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.001)
            return []

        self.owner.updates.side_effect = poll
        with patch("t3po.codex.Codex") as backend:
            backend.return_value.translation_request.return_value = lambda: "Hello"
            self.assertEqual(self.call("listen", "--friend-id", "45", "--consent", "--codex"), 0)
        self.owner.download.assert_not_called()
        self.owner.answer_callback.assert_called_once()
        backend.return_value.photo.assert_not_called()
        backend.return_value.translation_request.assert_called_once_with("Привіт", [])
        backend.assert_called_once_with(warm=True)
        backend.return_value.close.assert_called_once()
        self.assertIn("Hello", self.owner.send_text.call_args.args[0])
        self.assertNotIn("Привіт", self.out.getvalue())

    def test_termination_closes_warm_provider_and_restores_default_handler(self):
        import signal
        self.pair()
        old = signal.getsignal(signal.SIGTERM)
        def stop(controls, api):
            handler = signal.getsignal(signal.SIGTERM)
            self.assertTrue(callable(handler))
            handler(signal.SIGTERM, None)
        with patch("t3po.codex.Codex") as backend, patch.object(cli, "listen", side_effect=stop):
            self.assertEqual(self.call("listen", "--friend-id", "45", "--consent"), 0)
        backend.return_value.close.assert_called_once()
        self.assertEqual(signal.getsignal(signal.SIGTERM), old)

    def test_pending_work_shortens_poll_until_ordered_delivery(self):
        controls = Mock(pending=False, poll_limit=100)
        steps = []
        controls.handle.side_effect = lambda *a, **k: setattr(controls, "pending", True)
        def poll(offset, timeout=25):
            steps.append((offset, timeout))
            if len(steps) == 1:
                return []
            if len(steps) == 2:
                return [{"update_id": 15, "business_message": {}}]
            if len(steps) == 3:
                controls.pending = False
                return []
            raise KeyboardInterrupt
        self.owner.updates.side_effect = poll
        with self.assertRaises(KeyboardInterrupt), redirect_stdout(self.out):
            cli.listen(controls, self.owner)
        self.assertEqual(steps, [(None, 0), (None, 25), (16, 1), (16, 25)])
        self.assertGreaterEqual(controls.flush.call_count, 3)

    def test_listener_collects_split_album_and_returns_to_long_polling(self):
        self.pair()
        self.owner.connection.return_value = {"id": "c", "user": {"id": 23},
                                              "is_enabled": True, "user_chat_id": 23}
        self.owner.send_photo_album.return_value = [101, 102, 103, 104]
        photos = [{"update_id": n, "business_message": {
            "message_id": n, "media_group_id": "album", "business_connection_id": "c",
            "from": {"id": 45, "is_bot": False}, "chat": {"type": "private", "id": 45},
            "photo": [{"file_id": f"image_{n}", "width": 100, "height": 80}]}}
            for n in range(1, 5)]
        steps = []

        def poll(offset, timeout=25):
            steps.append((offset, timeout))
            if len(steps) == 1:
                return []
            if len(steps) == 2:
                return photos[:2]
            if len(steps) == 3:
                return photos[2:]
            if len(steps) == 4:
                self.owner.send_photo_album.assert_not_called()
                clock.return_value += 1.1
                return []
            raise KeyboardInterrupt

        self.owner.updates.side_effect = poll
        with patch.object(cli.time, "monotonic", return_value=1000) as clock:
            self.assertEqual(self.call("listen", "--friend-id", "45", "--consent"), 0)
        self.assertEqual(steps, [(None, 0), (None, 25), (3, 1), (5, 1), (5, 25)])
        self.owner.send_photo_album.assert_called_once_with(
            [(f"image_{n}", "") for n in range(1, 5)], reply_to=None)
        self.owner.send_media.assert_not_called()
        self.owner.download.assert_not_called()

    def test_poll_limit_controls_startup_boundary_and_failed_flush_before_next_poll(self):
        controls = Mock(pending=False, poll_limit=2)
        steps = []
        def poll(offset, timeout=25):
            steps.append((offset, timeout, self.owner.update_limit, controls.flush.call_count))
            if len(steps) == 1:
                return [{"update_id": 1}, {"update_id": 2}]
            if len(steps) == 2:
                return [{"update_id": 3}]
            raise KeyboardInterrupt
        self.owner.updates.side_effect = poll
        controls.flush.side_effect = [TelegramError("unconfirmed"), None, None]
        with self.assertRaises(KeyboardInterrupt), patch.object(cli.time, "sleep"), \
                redirect_stdout(self.out), redirect_stderr(self.out):
            cli.listen(controls, self.owner)
        self.assertEqual(steps, [(None, 0, 2, 0), (3, 0, 2, 2), (4, 25, 2, 3)])
        self.assertTrue(all(c.kwargs["queued"] for c in controls.handle.call_args_list))

    def test_uncertain_settings_response_does_not_replay_command(self):
        self.pair()
        self.owner.updates.side_effect = [[], [{"update_id": 15, "message": {
            "message_id": 45, "from": {"id": 23, "is_bot": False}, "date": 100,
            "chat": {"id": 23, "type": "private"}, "text": "/settings"}}], KeyboardInterrupt]
        self.owner.send_text.side_effect = TelegramError("uncertain")
        with patch("t3po.__main__.time.sleep"):
            self.assertEqual(self.call("listen", "--friend-id", "45", "--consent"), 0)
        self.owner.updates.assert_called_with(16)

    def test_listener_constructs_relay_for_selected_mirror(self):
        args = cli.options(["listen", "--consent", "--friend-id", "45"])
        from t3po.mirror import MediaMirror
        from t3po.state import database
        self.pair()
        with database(self.root) as db:
            mirror = MediaMirror(db, 9, 45, self.owner, self.speech)
            constructor = Mock()
            with patch.dict("sys.modules", {"t3po.relay": SimpleNamespace(Relay=constructor)}), \
                    patch.object(cli, "listen") as loop, redirect_stdout(self.out):
                cli._start_listener(args, mirror, self.owner, Mock())
            constructor.assert_called_once_with(mirror)
            controls, api = loop.call_args.args
            self.assertIs(controls.relay, constructor.return_value)
            self.assertIs(api, self.owner)

    def test_private_edits_keep_startup_boundary_and_advance_before_dispatch(self):
        old = [{"update_id": i, "edited_message": {}} for i in range(1, 102)]
        fresh = {"update_id": 102, "edited_message": {}}
        self.owner.updates.side_effect = [old[:100], old[100:], [fresh], KeyboardInterrupt]
        controls = Mock(pending=False, poll_limit=100)
        def handle(update, *, queued):
            self.assertEqual(queued, update["update_id"] <= 101)
            if not queued:
                raise TelegramError("uncertain")
        controls.handle.side_effect = handle
        with self.assertRaises(KeyboardInterrupt), patch.object(cli.time, "sleep"), \
                redirect_stdout(self.out), redirect_stderr(self.out):
            cli.listen(controls, self.owner)
        self.assertEqual(controls.handle.call_count, 102)
        self.owner.updates.assert_called_with(103)

    def test_offline_clear_scoped_context_no_credentials_or_network(self):
        self.pair()
        self.owner.reset_mock()
        from t3po.state import database
        with database(self.root) as db:
            db.execute("CREATE TABLE selected_chat (bot,owner,friend)")
            with db:
                db.execute("INSERT INTO selected_chat VALUES (9,23,45)")
        with patch("t3po.context.Context.clear") as clear:
            self.assertEqual(self.call("clear-context"), 0)
            clear.assert_called_once()
        self.owner.updates.assert_not_called()
        self.owner.send_text.assert_not_called()

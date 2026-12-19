import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from t3po.mirror import MediaMirror, pair, paired_owner, SetupError
from t3po.speech import SpeechError
from t3po.telegram import TelegramError, TelegramRateLimit


def live(kind="voice", message_id=11, **values):
    return {"business_message": {
        "message_id": message_id, "business_connection_id": "abc",
        "from": {"id": 45}, "chat": {"type": "private", "id": 45},
        kind: {"file_id": "original"}, **values,
    }}


class MirrorTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.api = Mock(owner_id=23)
        self.api.connection.return_value = {
            "id": "abc", "user": {"id": 23}, "user_chat_id": 23, "is_enabled": True,
        }
        self.api.send_media.return_value = 101
        self.api.send_text.return_value = 102
        self.api.download.return_value = b"audio"
        self.speech = Mock()
        self.speech.translate.return_value = "I will be there soon."
        self.api.updates.return_value = [{"update_id": 10, "message": {
            "from": {"id": 23}, "chat": {"type": "private", "id": 23},
            "text": "/start random",
        }}]
        self.assertEqual(pair(self.db, 9, self.api, "random"), 23)
        self.mirror = MediaMirror(self.db, 9, 45, self.api, self.speech)
        self.api.reset_mock()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "result.json"

    def archive(self, *messages, friend=45):
        self.path.write_text(json.dumps({"id": friend, "type": "personal_chat", "messages": [
            {"type": "message", "id": i, "from_id": "user45", "date_unixtime": "1000", **m}
            for i, m in enumerate(messages, 1)
        ]}), encoding="utf8")
        return self.path

    def test_pairing_requires_private_challenge_and_binds_bot(self):
        self.api.updates.side_effect = [
            [{"update_id": 1, "message": {"from": {"id": 77}, "chat": {"id": 77, "type": "private"},
                                           "text": "/start other"}},
             {"update_id": 2, "message": {"from": {"id": 88}, "chat": {"id": -3, "type": "group"},
                                           "text": "/start random"}}],
            [{"update_id": 3, "message": {"from": {"id": 23}, "chat": {"id": 23, "type": "private"},
                                           "text": "/start random"}}],
        ]
        self.assertEqual(pair(self.db, 66, self.api, "random"), 23)
        self.assertEqual(self.api.updates.call_args.args[0], 3)
        self.assertEqual(paired_owner(self.db, 66), 23)
        self.api.send_text.assert_not_called()
        for bot, friend, user in [(9, 23, 23), (9, 45, 77), (100, 45, 23), (9, -1, 23)]:
            with self.subTest(bot=bot, friend=friend), self.assertRaises(SetupError):
                MediaMirror(self.db, bot, friend, Mock(owner_id=user), self.speech)

    def test_wrong_export_owner_never_persists_a_pairing(self):
        reject = Mock(side_effect=SetupError("Wrong owner"))
        with self.assertRaises(SetupError):
            pair(self.db, 66, self.api, "random", verify_owner=reject)
        reject.assert_called_once_with(23)
        self.assertIsNone(paired_owner(self.db, 66))

    def test_live_media_goes_first_then_english_as_an_attached_reply(self):
        for index, kind in enumerate(("video", "video_note", "voice", "document"), 1):
            self.api.reset_mock()
            event = live(kind, index)
            event["business_message"][kind]["mime_type"] = "video/mp4"
            self.assertTrue(self.mirror.live(event))
            self.assertEqual(self.api.send_media.call_args.args, (kind, "original"))
            self.assertEqual(self.api.send_media.call_args.kwargs.get("silent"), False)
            self.assertEqual([c[0] for c in self.api.method_calls],
                             ["connection", "send_media", "download", "send_text"])
            self.speech.translate.assert_called_with(b"audio")
            self.assertIn("I will be there soon.", self.api.send_text.call_args.args[0])
            self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 101)

    def test_non_ukrainian_is_media_only_with_caption_and_duplicate_skipped(self):
        self.speech.translate.return_value = ""
        self.mirror.live(live("video", caption="A song"))
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "A song")
        again = MediaMirror(self.db, 9, 45, self.api, self.speech)
        self.assertFalse(again.live(live("video")))
        self.api.send_media.assert_called_once()
        self.api.send_text.assert_not_called()

    def test_direct_live_forwarded_media_labels_both_senders(self):
        self.speech.translate.return_value = ""
        event = live("video", caption="A song", forward_sender_name="Private source")
        self.assertTrue(self.mirror.live(event))
        self.assertFalse(self.mirror.live(event))
        self.api.send_media.assert_called_once()
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "Friend\n↪ Forwarded\nA song")
        self.assertTrue(self.mirror.live(live("video_note", 12, forward_origin={}, **{"from": {"id": 23}})))
        self.assertEqual(self.api.send_text.call_args.args[0], "You\n↪ Forwarded")
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 101)

    def test_media_replay_preserves_timestamp_and_labels_forwarded_clips_once(self):
        (self.root / "clip.mp4").write_bytes(b"clip")
        path = self.archive({"media_type": "video_file", "file": "clip.mp4", "text": "A clip",
                             "forwarded_from": "Private source"},
                            {"media_type": "video_message", "file": "clip.mp4", "from_id": "user23",
                             "forwarded_from_id": "user99"})
        self.speech.translate.return_value = ""
        self.assertEqual(self.mirror.replay(path), 2)
        self.assertEqual(self.mirror.replay(path), 0)
        self.assertEqual(self.api.send_media.call_args_list[0].kwargs["caption"],
                         "Friend · 1970-01-01 00:16 UTC\n↪ Forwarded\nA clip")
        self.assertEqual(self.api.send_text.call_args.args[0], "You · 1970-01-01 00:16 UTC\n↪ Forwarded")
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 101)
        self.assertTrue(self.api.send_text.call_args.kwargs["silent"])

    def test_unavailable_forwarded_media_keeps_the_sender_and_label(self):
        path = self.archive({"media_type": "video_file", "file": "missing.mp4",
                             "forwarded_from": "Private source"})
        self.assertEqual(self.mirror.replay(path), 1)
        self.assertEqual(self.api.send_text.call_args.args[0],
                         "Friend · 1970-01-01 00:16 UTC\n↪ Forwarded\nMedia unavailable. Check the original chat.")
        self.assertTrue(self.mirror.live(live("voice", voice={}, forward_origin={})))
        self.assertEqual(self.api.send_text.call_args.args[0],
                         "Friend\n↪ Forwarded\nMedia unavailable. Check the original chat.")
        self.api.send_media.assert_not_called()
        self.api.download.assert_not_called()

    def test_ignore_other_chats_protected_events_and_unverified_connections(self):
        for update in ({"message": live()["business_message"]}, live("photo"),
                       live("document"), live(has_protected_content=True),
                       live(chat={"id": 12, "type": "private"}), live(**{"from": {"id": 88}}),
                       live(chat={"id": 45, "type": "group"})):
            self.assertFalse(self.mirror.live(update))
        self.api.connection.assert_not_called()
        for change in ({"user": {"id": 45}}, {"user_chat_id": 78},
                       {"is_enabled": False}, {"id": "other"}):
            self.api.connection.return_value = {**self.api.connection.return_value, **change}
            self.assertFalse(self.mirror.live(live()))
        self.api.send_media.assert_not_called()
        self.api.send_text.assert_not_called()
        self.api.download.assert_not_called()
        self.speech.translate.assert_not_called()

    def test_disappearing_media_is_notice_only_on_both_routes(self):
        self.mirror.live(live("video_note", self_destruct_period_seconds=7))
        self.assertIn("self-destructing video message", self.api.send_text.call_args.args[0])
        path = self.archive({"media_type": "voice_message", "text": "secret",
                             "self_destruct_period_seconds": 2, "file": "secret.ogg"})
        with patch("t3po.archive.Archive.read", side_effect=AssertionError):
            self.assertEqual(self.mirror.replay(path), 1)
        notice = self.api.send_text.call_args.args[0]
        self.assertIn("self-destructing voice", notice)
        self.assertNotIn("secret", notice)
        self.api.send_media.assert_not_called()
        self.api.download.assert_not_called()
        self.speech.translate.assert_not_called()

    def test_chat_protection_cannot_be_undone_by_an_old_service_record(self):
        path = self.archive({"type": "service", "action": "no_forwards_toggle", "new_value": False},
                            {"media_type": "video_file", "file": "clip.mp4"})
        data = json.loads(path.read_text())
        path.write_text(json.dumps({**data, "has_protected_content": True}))
        with patch("t3po.archive.Archive.read", side_effect=AssertionError):
            self.assertEqual(self.mirror.replay(path), 0)
        self.api.send_media.assert_not_called()
        self.api.send_text.assert_not_called()
        self.speech.translate.assert_not_called()

    def test_timed_export_without_media_type_still_has_notice(self):
        path = self.archive({"self_destruct_period_seconds": 4, "file": "absent.mp4"})
        self.assertEqual(self.mirror.replay(path), 1)
        self.assertIn("self-destructing message", self.api.send_text.call_args.args[0])
        self.speech.translate.assert_not_called()

    def test_notice_does_not_depend_on_a_possibly_deleted_mirror_parent(self):
        self.mirror.live(live("video", 1))
        self.mirror.live(live("voice", 2, self_destruct_period_seconds=5,
                              reply_to_message={"message_id": 1}))
        self.assertIsNone(self.api.send_text.call_args.kwargs.get("reply_to"))
        self.assertIn("self-destructing voice", self.api.send_text.call_args.args[0])

    def test_animated_gif_uses_native_id_instead_of_legacy_video_document(self):
        event = live("animation", document={"file_id": "file", "mime_type": "video/mp4"})
        self.assertTrue(self.mirror.live(event))
        self.assertFalse(self.mirror.live(event))
        self.api.send_media.assert_called_once_with("animation", "original", caption="",
                                                    reply_to=None, silent=False)
        self.api.download.assert_not_called()
        self.speech.translate.assert_not_called()

    def test_sticker_parent_must_be_a_valid_message_in_this_private_connection(self):
        self.assertTrue(self.mirror.live(live("sticker", 1)))
        for mid, change in enumerate(({"chat": {"id": 45, "type": "group"}},
                                      {"chat": {"id": 90, "type": "private"}}, {"chat": None},
                                      {"business_connection_id": "another"},
                                      {"message_id": 2**64}), 2):
            with self.subTest(change=change):
                parent = {"message_id": 1, **change}
                self.assertTrue(self.mirror.live(live("sticker", mid, reply_to_message=parent)))
                self.assertIsNone(self.api.send_media.call_args.kwargs["reply_to"])

    def test_gif_sent_as_a_document_keeps_the_native_file_type_without_speech(self):
        event = live("document", document={"file_id": "gif", "mime_type": "image/gif"}, caption="Hi")
        self.assertTrue(self.mirror.live(event))
        self.api.send_media.assert_called_once_with("document", "gif", caption="Hi",
                                                    reply_to=None, silent=False)
        self.api.download.assert_not_called()
        self.speech.translate.assert_not_called()

    def test_live_sticker_and_animation_support_does_not_expand_media_replay(self):
        path = self.archive({"media_type": "sticker", "file": "sticker.webp"},
                            {"media_type": "animation", "mime_type": "video/mp4", "file": "gif.mp4"})
        self.assertEqual(self.mirror.replay(path), 0)
        self.api.send_media.assert_not_called()
        self.api.send_text.assert_not_called()

    def test_expired_connection_skipped_but_transient_errors_propagate(self):
        from t3po.telegram import ConnectionUnavailable
        self.api.connection.side_effect = [ConnectionUnavailable(), TelegramError()]
        self.assertFalse(self.mirror.live(live()))
        with self.assertRaises(TelegramError):
            self.mirror.live(live())
        self.api.send_media.assert_not_called()

    def test_download_or_translation_failure_keeps_media_and_explains(self):
        for i, error in enumerate((TelegramError("sensitive"), SpeechError("secret")), 1):
            self.api.download.side_effect = error if i == 1 else None
            self.speech.translate.side_effect = error if i == 2 else None
            self.assertTrue(self.mirror.live(live("video", i)))
            self.assertEqual(self.api.send_media.call_count, i)
            self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 101)
            self.assertIn("unavailable", self.api.send_text.call_args.args[0])
            self.assertNotIn(str(error), self.api.send_text.call_args.args[0])

    def test_long_translation_is_split_only_into_replies(self):
        self.speech.translate.return_value = "a " * 5200
        self.mirror.live(live())
        self.assertGreater(len(self.api.send_text.call_args_list), 1)
        for call in self.api.send_text.call_args_list:
            self.assertLessEqual(len(call.args[0]), 4096)
            self.assertEqual(call.kwargs["reply_to"], 101)

    def test_replay_validates_both_participants_before_posting_and_blocks_controlled_paths(self):
        msg = {"media_type": "voice_message", "file": "a.ogg"}
        with self.assertRaises(SetupError):
            self.mirror.replay(self.archive(msg, friend=78))
        with self.assertRaises(SetupError):
            self.mirror.replay(self.archive(msg, {**msg, "from_id": "user88"}))
        self.api.send_text.assert_not_called()
        self.assertEqual(self.mirror.replay(self.archive({**msg, "file": "../elsewhere"})), 1)
        self.api.send_media.assert_not_called()
        self.assertIn("unavailable", self.api.send_text.call_args.args[0])
        self.speech.translate.assert_not_called()

    def test_replay_is_silent_resumable_and_handles_both_senders_and_reply_targets(self):
        (self.root / "v.mp4").write_bytes(b"original bytes")
        path = self.archive({"media_type": "video_file", "file": "v.mp4", "text": ["Some ", {"text": "caption"}]},
                            {"media_type": "video_message", "from_id": "user23",
                             "reply_to_message_id": 1, "file": "v.mp4"}, {"text": "ordinary text"})
        self.assertEqual(self.mirror.replay(path, limit=1), 1)
        self.assertIn("Some caption", self.api.send_media.call_args.kwargs["caption"])
        self.assertEqual(self.mirror.replay(path), 1)
        self.assertEqual(self.mirror.replay(path), 0)
        self.assertEqual(self.api.send_media.call_args.args, ("video_note", b"original bytes"))
        self.assertEqual(self.api.send_media.call_args.kwargs["reply_to"], 101)
        for call in self.api.send_media.call_args_list + self.api.send_text.call_args_list:
            self.assertTrue(call.kwargs["silent"])
        self.speech.translate.assert_called_with(b"original bytes")
        self.api.download.assert_not_called()
        self.api.connection.assert_not_called()
        self.assertFalse(self.mirror.live(live("video", 1)))

    def test_replay_does_not_link_to_matching_id_from_a_different_chat(self):
        (self.root / "v.mp4").write_bytes(b"clip")
        video = {"media_type": "video_file", "file": "v.mp4"}
        path = self.archive(video, {**video, "reply_to_message_id": 1, "reply_to_peer_id": "channel500"})
        self.assertEqual(self.mirror.replay(path), 2)
        self.assertIsNone(self.api.send_media.call_args.kwargs["reply_to"])

    def test_export_manifest_cannot_be_sent_as_a_document(self):
        path = self.archive({"mime_type": "video/quicktime", "file": "result.json"})
        self.assertEqual(self.mirror.replay(path), 1)
        self.api.send_media.assert_not_called()
        self.assertIn("unavailable", self.api.send_text.call_args.args[0])

    def test_ambiguous_media_failure_never_auto_retries(self):
        self.api.send_media.side_effect = TelegramError("network")
        with self.assertRaises(TelegramError):
            self.mirror.live(live())
        self.assertFalse(self.mirror.live(live()))
        self.api.send_media.assert_called_once()
        self.api.send_text.assert_not_called()

    def test_rate_limit_waits_only_on_explicit_rejection(self):
        self.api.send_media.side_effect = [TelegramRateLimit(8), 101]
        with patch("t3po.mirror.time.sleep") as sleep:
            self.mirror.live(live())
        sleep.assert_called_with(8)
        self.assertEqual(self.api.send_media.call_count, 2)
        self.api.send_text.assert_called_once()

    def test_live_and_replayed_media_use_only_the_saved_name_for_this_pair(self):
        from t3po.contacts import save_label
        save_label(self.db, (9, 23, 45), "Олена")
        mirror = MediaMirror(self.db, 9, 45, self.api, self.speech)
        self.speech.translate.return_value = ""
        self.assertTrue(mirror.live(live("voice", 40, caption="From my friend")))
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "Олена\nFrom my friend")
        self.assertTrue(mirror.live(live("voice", 41, **{"from": {"id": 23}})))
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "You")
        self.assertTrue(mirror.live(live("video_note", 42)))
        self.assertEqual(self.api.send_text.call_args.args[0], "Олена")
        (self.root / "movie.mp4").write_bytes(b"clip")
        mirror.replay(self.archive({"media_type": "video_file", "file": "movie.mp4"}))
        self.assertTrue(self.api.send_media.call_args.kwargs["caption"].startswith("Олена ·"))
        self.db.execute("INSERT INTO pairing VALUES (10,23)")
        other = MediaMirror(self.db, 10, 45, self.api, self.speech)
        self.assertTrue(other.live(live("voice", 40, caption="Original")))
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "Original")

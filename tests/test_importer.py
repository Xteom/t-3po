"""End-to-end history tests with an entirely fictional source and destination."""

from hashlib import sha256
import sqlite3
import unittest
from unittest.mock import Mock, patch

from t3po.display import save_show_original
from t3po.history import timeline
from t3po.importer import HistoryImporter, summary
from t3po.mirror import SetupError, paired_owner
from t3po.speech import SpeechError
from t3po.telegram import TelegramError, TelegramRateLimit, TelegramRejected


def msg(n, text="", sender=45, **kw):
    return {"id": n, "type": "message", "date_unixtime": str(1704067200 + n),
            "from_id": f"user{sender}", "text": text, **kw}


def source(*messages):
    s = Mock()
    s.chat = {"id": 45, "type": "personal_chat", "messages": list(messages)}
    s.size.return_value = 25
    s.read.return_value = b"fictional clip"
    return s


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        paired_owner(self.db, 9)
        self.db.execute("INSERT INTO pairing VALUES (9,23)")
        self.db.commit()
        self.api = Mock(owner_id=23)
        self.posts = []
        self.api.send_media.side_effect = self.post
        self.api.send_text.side_effect = self.post
        self.translate = Mock(return_value="How are you?")
        self.speech = Mock()
        self.speech.translate.return_value = "Fine."
        self.vision = Mock()
        self.vision.translate.return_value = "Street sign."
        self.importer = self.new()

    def new(self, friend=45):
        return HistoryImporter(self.db, 9, friend, self.api, self.speech, self.translate, self.vision, interval=0)

    def post(self, *args, **kwargs):
        self.posts.append((args, kwargs))
        return 100 + len(self.posts)

    def test_forwards_mark_text_captions_and_sticker_label_replies_once(self):
        s = source(msg(1, "Як справи?", forwarded_from="Example Source"),
                   msg(2, "Caption", 23, forwarded_from_id="channel400", photo="visible.jpg"),
                   msg(3, file="s.webp", media_type="sticker", forward_origin={}),
                   msg(4, "Reply", reply_to_message_id=1))
        self.assertEqual(self.importer.run(s, limit=None), 4)
        self.assertEqual(self.new().run(s, limit=None), 0)
        friend = "Friend · 2024-01-01 00:00 UTC"
        self.assertEqual(self.posts[0][0][0], friend + "\n↪ Forwarded\nHow are you?\n➖➖➖➖➖\nЯк справи?")
        self.assertEqual(self.posts[1][1]["caption"], "You · 2024-01-01 00:00 UTC\n↪ Forwarded\nCaption")
        self.assertEqual(self.posts[2][1]["caption"], "")
        self.assertEqual(self.posts[3][0][0], friend + "\n↪ Forwarded")
        self.assertEqual(self.posts[3][1]["reply_to"], 103)
        self.assertEqual(self.posts[4][0][0], friend + "\nReply")
        self.assertEqual(self.posts[4][1]["reply_to"], 101)
        self.translate.assert_called_once_with("Як справи?")

    def test_legacy_forward_continuation_requires_exact_old_body(self):
        text = "як" * 2600
        s = source(msg(1, text, forwarded_from="Example Source"))
        old_body = "Friend · 2024-01-01 00:00 UTC\nHow are you?\n" + text
        key = (9, 23, 45, 1)
        with self.db:
            self.db.execute("INSERT INTO media VALUES(?,?,?,?,?,0)", (*key, 101))
            self.db.execute("INSERT INTO history_parts VALUES(?,?,?,?,?,?,?,?)",
                            (*key, "main", 101, "text", sha256(old_body.encode()).digest()))
        self.translate.return_value = "Changed"
        with self.assertRaisesRegex(SetupError, "changed"):
            self.new().run(s)
        self.api.send_text.assert_not_called()
        self.translate.reset_mock()
        self.translate.return_value = "How are you?"
        self.assertEqual(self.new().run(s), 1)
        self.assertEqual(self.posts, [((old_body[4096:],),
                                     {"silent": True, "reply_to": 101, "allow_sending_without_reply": True})])
        self.translate.assert_called_once_with(text)

    def test_resumes_forwarded_caption_with_pre_divider_layout(self):
        text = "   Підпис " * 180
        s = source(msg(1, text, photo="caption.jpg", forwarded_from_id="channel400"))
        old_body = "Friend · 2024-01-01 00:00 UTC\n↪ Forwarded\nHow are you?\n" + text
        key = (9, 23, 45, 1)
        with self.db:
            self.db.execute("INSERT INTO media VALUES(?,?,?,?,?,0)", (*key, 101))
            self.db.execute("INSERT INTO history_parts VALUES(?,?,?,?,?,?,?,?)",
                            (*key, "main", 101, "photo", sha256(old_body.encode()).digest()))
        self.assertEqual(self.new().run(s), 1)
        self.api.send_media.assert_not_called()
        self.api.send_text.assert_called_once_with(
            old_body[1024:], silent=True, reply_to=101, allow_sending_without_reply=True)
        self.translate.assert_called_once_with(text)

    def test_hidden_originals_apply_to_translated_text_and_captions_only(self):
        save_show_original(self.db, self.importer.scope, False)
        s = source(msg(1, "Як справи?"), msg(2, "Підпис", photo="test.jpg"),
                   msg(3, "  Привіт  "), msg(4, "Ранок"), msg(5, "Вечір"), msg(6, "Hello"))
        self.translate.side_effect = [" How are you? ", " Caption ", "Привіт", "   ", ValueError()]
        self.assertEqual(self.new().run(s, limit=None), 6)
        heading = "Friend · 2024-01-01 00:00 UTC\n"
        self.assertEqual(self.posts[0][0][0], heading + "How are you?")
        self.assertEqual(self.posts[1][1]["caption"], heading + "Caption")
        self.assertEqual(self.posts[2][0][0], heading + "  Привіт  ")
        self.assertEqual(self.posts[3][0][0], heading + "[Text translation unavailable]\nРанок")
        self.assertEqual(self.posts[4][0][0], heading + "[Text translation unavailable]\nВечір")
        self.assertEqual(self.posts[5][0][0], heading + "Hello")

    def check_resume_after_setting_change(self, show):
        save_show_original(self.db, self.importer.scope, show)
        text, english = "Підпис" * 100, "Translation " * 110
        self.translate.return_value = english
        s = source(msg(1, text, photo="test.jpg", forwarded_from="Example Source"))
        body = "Friend · 2024-01-01 00:00 UTC\n↪ Forwarded\n" + english.strip()
        if show:
            body += "\n➖➖➖➖➖\n" + text
        self.api.send_text.side_effect = TelegramRejected(403)
        with self.assertRaises(TelegramRejected):
            self.importer.run(s)
        self.assertEqual(self.posts[0][1]["caption"], body[:1024])
        save_show_original(self.db, self.importer.scope, not show)
        self.api.send_text.side_effect = self.post
        self.translate.return_value = "Different translation"
        with self.assertRaisesRegex(SetupError, "changed"):
            self.new().run(s)
        self.assertEqual(len(self.posts), 1)
        self.translate.return_value = english
        self.translate.reset_mock()
        self.assertEqual(self.new().run(s), 1)
        self.assertEqual(self.new().run(s), 0)
        self.translate.assert_called_once_with(text)
        self.api.send_media.assert_called_once()
        self.assertEqual(self.posts[1][0][0], body[1024:])
        self.assertEqual(self.posts[1][1]["reply_to"], 101)

    def test_divided_caption_resumes_after_hiding_originals(self):
        self.check_resume_after_setting_change(True)

    def test_translation_only_caption_resumes_after_showing_originals(self):
        self.check_resume_after_setting_change(False)

    def test_ordered_reply_mapping_preserves_owner_text_and_rich_ukrainian(self):
        s = source(msg(5, "I am good", 23, reply_to_message_id=2),
                   msg(2, ["Як ", {"text": "справи?"}]), msg(8, "early", date_unixtime="1704067199"),
                   msg(6, "/start https://example.org", reply_to_peer_id="channel9", reply_to_message_id=5))
        progress = Mock()
        self.assertEqual(self.importer.run(s, limit=1), 1)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.new().run(s, limit=None, progress=progress), 3)
        self.assertEqual(self.new().run(s, limit=None), 0)
        progress.assert_called_with(4, 4)
        first, second, third, last = self.posts
        self.assertIn("early", first[0][0])
        self.assertIn("Friend · 2024-01-01", second[0][0])
        self.assertIn("How are you?", second[0][0])
        self.assertIn("You · ", third[0][0])
        self.assertTrue(third[0][0].endswith("I am good"))
        self.assertEqual(third[1]["reply_to"], 102)
        self.assertIn("/start https://example.org", last[0][0])
        self.assertIsNone(last[1]["reply_to"])
        self.translate.assert_called_once_with("Як справи?")
        self.assertTrue(all(kw["silent"] for _, kw in self.posts))
        self.assertEqual(self.importer.remaining(timeline(s.chat)), 0)
        self.assertNotIn("How are you?", "\n".join(self.db.iterdump()))
        self.api.connection.assert_not_called()
        self.api.download.assert_not_called()

    def test_privacy_before_model_or_media_even_with_bad_caption(self):
        s = source(msg(1, "секрет", has_protected_content=True, photo="hidden.jpg"),
                   msg(2, [None], photo="secret.jpg", self_destruct_period_seconds=3),
                   msg(3, type="service", action="no_forwards_toggle", new_value=True),
                   msg(4, "секрет", file="hidden.mp4", media_type="video_file"))
        self.assertEqual(self.importer.run(s, limit=None), 1)
        self.assertIn("self-destructing photo", self.posts[0][0][0])
        self.assertNotIn("secret", str(self.posts))
        self.translate.assert_not_called()
        self.vision.translate.assert_not_called()
        self.speech.translate.assert_not_called()
        s.read.assert_not_called()
        s.size.assert_not_called()

    def test_media_first_with_caption_no_photo_ocr_speech_and_sticker_labels(self):
        s = source(msg(1, "фото", photo="photos/p.jpg"),
                   msg(2, "My note", 23, file="v.mp4", media_type="video_message", reply_to_message_id=1),
                   msg(3, file="s.webp", media_type="sticker"),
                   msg(4, file="v.ogg", media_type="voice_message"))
        def speech_after_send(data):
            self.assertIn(self.api.send_media.call_args.args[0], ("video_note", "voice"))
            return "Fine."
        self.speech.translate.side_effect = speech_after_send
        self.assertEqual(self.importer.run(s, limit=None), 4)
        self.assertEqual([c.args[0] for c in self.api.send_media.call_args_list],
                         ["photo", "video_note", "sticker", "voice"])
        self.assertIn("How are you?", self.posts[0][1]["caption"])
        self.assertIn("фото", self.posts[0][1]["caption"])
        self.assertEqual(len(self.posts), 8)
        self.assertNotIn("Street sign.", str(self.posts))
        self.assertEqual(self.posts[1][1]["reply_to"], 101)
        self.assertIn("My note", self.posts[2][0][0])
        self.assertIn("Fine.", self.posts[3][0][0])
        self.assertEqual(self.posts[3][1]["reply_to"], 102)
        self.assertIn("Friend ·", self.posts[5][0][0])
        self.assertEqual(self.speech.translate.call_count, 2)
        self.vision.translate.assert_not_called()
        self.assertTrue(all(kw["silent"] for _, kw in self.posts))

    def test_resuming_new_photo_continuation_never_calls_reader(self):
        s = source(msg(1, "x" * 2000, photo="a.jpg"))
        self.api.send_text.side_effect = TelegramError("uncertain caption")
        with self.assertRaises(TelegramError):
            self.importer.run(s)
        self.vision.translate.assert_not_called()
        self.new().reconcile("absent")
        self.api.send_text.side_effect = self.post
        self.assertEqual(self.new().run(s), 1)
        self.api.send_media.assert_called_once()
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.posts[1][1]["reply_to"], 101)
        self.assertEqual(self.posts[0][1]["caption"].count("x") + self.posts[1][0][0].count("x"), 2000)
        self.vision.translate.assert_not_called()
        self.assertEqual(self.new().run(s), 0)

    def seed_partial_legacy_photo(self, s, photo_text, first_ocr_mirror):
        heading = timeline(s.chat)[0].heading(None)
        key = (9, 23, 45, 1)
        with self.db:
            self.db.execute("INSERT INTO media VALUES(?,?,?,?,?,0)", (*key, 101))
            self.db.execute("INSERT INTO history_parts VALUES(?,?,?,?,?,?,?,?)",
                            (*key, "main", 101, "photo", sha256(heading.encode()).digest()))
            self.db.execute("INSERT INTO history_parts VALUES(?,?,?,?,?,?,?,?)",
                            (*key, "photo:0", first_ocr_mirror, "text", sha256(photo_text.encode()).digest()))
        self.vision.translate.return_value = photo_text.removeprefix("Image text → English\n")
        self.api.send_text.side_effect = lambda *args, **kwargs: 103

    def test_resumes_already_started_legacy_ocr_after_restart(self):
        s = source(msg(1, photo="a.jpg"))
        photo_text = "Image text → English\n" + "x" * 4500
        self.seed_partial_legacy_photo(s, photo_text, 102)
        self.assertEqual(self.new().run(s), 1)
        self.api.send_media.assert_not_called()
        self.vision.translate.assert_called_once_with(b"fictional clip")
        self.api.send_text.assert_called_once_with(
            photo_text[4096:], silent=True, reply_to=101, allow_sending_without_reply=True)
        self.assertEqual(self.new().run(s), 0)

    def test_resumes_uncertain_legacy_ocr_after_verified_absence_and_rejection(self):
        s = source(msg(1, photo="a.jpg"))
        photo_text = "Image text → English\nStreet sign."
        self.seed_partial_legacy_photo(s, photo_text, None)
        self.assertTrue(self.new().uncertain())
        self.new().reconcile("absent")
        self.assertFalse(self.new().uncertain())
        self.api.send_text.side_effect = TelegramRejected(403)
        with self.assertRaises(TelegramRejected):
            self.new().run(s)
        self.api.send_text.side_effect = lambda *args, **kwargs: 103
        self.assertEqual(self.new().run(s), 1)
        self.api.send_media.assert_not_called()
        self.assertEqual(self.vision.translate.call_count, 2)
        self.assertEqual(self.api.send_text.call_count, 2)
        self.api.send_text.assert_called_with(
            photo_text, silent=True, reply_to=101, allow_sending_without_reply=True)

    def test_resuming_legacy_ocr_without_a_reader_does_not_lose_its_layout(self):
        s = source(msg(1, photo="a.jpg"))
        photo_text = "Image text → English\n" + "x" * 4500
        self.seed_partial_legacy_photo(s, photo_text, None)
        self.new().reconcile("absent")
        importer = HistoryImporter(self.db, 9, 45, self.api, self.speech, self.translate, interval=0)
        with self.assertRaises(SetupError):
            importer.run(s)
        self.api.send_media.assert_not_called()
        self.api.send_text.assert_not_called()
        self.assertEqual(importer.remaining(timeline(s.chat)), 1)

    def test_missing_and_unsupported_media_and_translation_failure_keep_text(self):
        s = source(msg(1, "Photo caption", photo="missing.jpg"), msg(2, "Unsupported", file="a.pdf"),
                   msg(3, "Привіт"))
        s.read.return_value = None
        self.translate.side_effect = RuntimeError("private model failure")
        self.importer.run(s, limit=None)
        self.assertIn("unavailable", self.posts[0][0][0].lower())
        self.assertIn("Photo caption", self.posts[0][0][0])
        self.assertIn("unsupported", self.posts[1][0][0].lower())
        self.assertIn("Привіт", self.posts[2][0][0])
        self.assertNotIn("private model failure", str(self.posts))
        self.api.send_media.assert_not_called()
        self.speech.translate.assert_not_called()

    def test_preflight_rejects_late_wrong_sender_duplicate_and_wrong_chat(self):
        for bad in [msg(2, sender=99), msg(1), msg(2, date_unixtime="invalid"), msg(2, [None])]:
            with self.assertRaises((SetupError, ValueError)):
                self.importer.run(source(msg(1, "Привіт"), bad))
        with self.assertRaises((SetupError, ValueError)):
            self.new(16).run(source(msg(1)))
        self.translate.assert_not_called()
        self.assertFalse(self.posts)

    def test_mirror_cannot_silently_switch_chats(self):
        self.importer.run(source(msg(1, "hey")))
        s = source(msg(2, "other", sender=69))
        s.chat["id"] = 69
        with self.assertRaises(SetupError):
            self.new(69).run(s)
        self.assertEqual(len(self.posts), 1)

    def test_chunking_and_unknown_secondary_delivery_does_not_resend_primary(self):
        s = source(msg(1, "x" * 5000), msg(2, "next"))
        def uncertain(text, **kwargs):
            if self.posts:
                raise TelegramError("unknown")
            return self.post(text, **kwargs)
        self.api.send_text.side_effect = uncertain
        with self.assertRaises(TelegramError):
            self.importer.run(s, limit=None)
        self.assertTrue(self.new().uncertain())
        self.api.send_text.side_effect = self.post
        with self.assertRaises(SetupError):
            self.new().run(s, limit=None)
        self.assertEqual(len(self.posts), 1)
        self.new().reconcile("absent")
        self.assertEqual(self.new().run(s, limit=None), 2)
        self.assertEqual(len(self.posts), 3)
        self.assertEqual(self.posts[1][1]["reply_to"], 101)
        self.assertTrue(all(len(args[0]) <= 4096 for args, _ in self.posts))
        self.assertEqual(sum(args[0].count("x") for args, _ in self.posts[:2]), 5000)

    def test_unknown_first_post_may_be_marked_seen_never_sent_twice(self):
        s = source(msg(1, "sent?"), msg(2, "next", reply_to_message_id=1))
        self.api.send_text.side_effect = TelegramError("maybe")
        with self.assertRaises(TelegramError):
            self.importer.run(s, limit=None)
        self.api.send_text.side_effect = self.post
        self.new().reconcile("seen")
        self.new().run(s, limit=None)
        self.assertEqual(len(self.posts), 1)
        self.assertIn("next", self.posts[0][0][0])
        self.assertIsNone(self.posts[0][1]["reply_to"])

    def test_marking_middle_part_seen_preserves_every_following_part(self):
        s = source(msg(1, "x" * 9000))
        def maybe_delivered(text, **kwargs):
            posted = self.post(text, **kwargs)
            if len(self.posts) == 2:
                raise TelegramError("unknown")
            return posted
        self.api.send_text.side_effect = maybe_delivered
        with self.assertRaises(TelegramError):
            self.importer.run(s)
        self.new().reconcile("seen")
        self.new().run(s)
        self.assertEqual(len(self.posts), 3)
        self.assertEqual(sum(args[0].count("x") for args, _ in self.posts), 9000)

    def test_seen_main_keeps_following_text_without_inventing_reply_id(self):
        s = source(msg(1, "x" * 5000))
        self.api.send_text.side_effect = TelegramError("maybe")
        with self.assertRaises(TelegramError):
            self.importer.run(s)
        self.new().reconcile("seen")
        self.api.send_text.side_effect = self.post
        self.new().run(s)
        self.assertEqual(len(self.posts), 1)
        self.assertTrue(self.posts[0][0][0].startswith("x"))
        self.assertIsNone(self.posts[0][1]["reply_to"])

    def test_rejected_media_fallback_remains_text_on_resume(self):
        s = source(msg(1, "x" * 6000, media_type="voice_message", file="a.ogg"))
        self.api.send_media.side_effect = TelegramRejected(400)
        def first_only(text, **kwargs):
            if self.posts:
                raise TelegramRejected(403)
            return self.post(text, **kwargs)
        self.api.send_text.side_effect = first_only
        with self.assertRaises(TelegramRejected):
            self.importer.run(s)
        self.api.send_text.side_effect = self.post
        self.new().run(s)
        self.assertEqual(sum(args[0].count("x") for args, _ in self.posts), 6000)
        self.api.send_media.assert_called_once()
        self.speech.translate.assert_not_called()

    def test_partial_text_cannot_silently_shrink_when_translation_changes(self):
        s = source(msg(1, "я" * 3500))
        self.translate.return_value = "a" * 2700
        def first_only(text, **kwargs):
            if self.posts:
                raise TelegramRejected(403)
            return self.post(text, **kwargs)
        self.api.send_text.side_effect = first_only
        with self.assertRaises(TelegramRejected):
            self.importer.run(s)
        self.translate.side_effect = RuntimeError("model offline")
        self.api.send_text.side_effect = self.post
        with self.assertRaisesRegex(SetupError, "changed"):
            self.new().run(s)
        self.assertEqual(self.new().remaining(timeline(s.chat)), 1)
        self.translate.side_effect = None
        self.assertEqual(self.new().run(s), 1)
        self.assertEqual(sum(args[0].count("я") for args, _ in self.posts), 3500)
        self.assertEqual(self.db.execute("SELECT count(*) FROM history_parts WHERE layout IS NOT NULL").fetchone()[0], 0)

    def test_a_partly_delivered_audio_translation_cannot_disappear_on_resume(self):
        s = source(msg(1, media_type="voice_message", file="a.ogg"))
        self.speech.translate.return_value = "x" * 5000
        self.api.send_text.side_effect = [102, TelegramRejected(403)]
        with self.assertRaises(TelegramRejected):
            self.importer.run(s)
        self.speech.translate.return_value = ""
        with self.assertRaisesRegex(SetupError, "changed"):
            self.new().run(s)
        self.assertEqual(self.new().remaining(timeline(s.chat)), 1)

    def test_suppressed_file_cannot_reappear_under_an_ordinary_record(self):
        s = source(msg(1, photo="same.jpg", self_destruct_period_seconds=3),
                   msg(2, photo="same.jpg"), msg(3, photo="hidden.jpg"),
                   msg(4, photo="hidden.jpg", has_protected_content=True))
        summary(s, timeline(s.chat))
        self.importer.run(s, limit=None)
        s.read.assert_not_called()
        s.size.assert_not_called()
        self.api.send_media.assert_not_called()

    def test_oversize_reply_id_is_unavailable(self):
        self.importer.run(source(msg(1, "Earlier"), msg(2, "Now", reply_to_message_id=2**63)),
                          limit=None)
        self.assertIsNone(self.posts[1][1]["reply_to"])

    def test_hidden_attachment_references_are_normalized_before_comparison(self):
        s = source(msg(1, photo="Photos/É.jpg", has_protected_content=True),
                   msg(2, photo="photos/e\u0301.jpg"))
        self.importer.run(s)
        s.read.assert_not_called()
        self.api.send_media.assert_not_called()

    def test_legacy_media_delivery_also_pins_the_conversation(self):
        from t3po.mirror import MediaMirror
        prior = MediaMirror(self.db, 9, 45, self.api, self.speech)
        prior._deliver({"id": 10, "file_id": "test", "type": "message"}, "voice")
        with self.assertRaises(SetupError):
            self.new(66)

    def test_rate_limit_and_explicit_rejection_are_not_unknown(self):
        s = source(msg(1, "Hello"))
        self.api.send_text.side_effect = [TelegramRateLimit(2), TelegramRejected(403)]
        with patch("t3po.mirror.time.sleep") as sleep, self.assertRaises(TelegramRejected):
            self.importer.run(s)
        sleep.assert_called_once_with(2)
        self.assertFalse(self.new().uncertain())
        self.api.send_text.side_effect = self.post
        self.assertEqual(self.new().run(s), 1)

    def test_failed_speech_keeps_playable_copy_and_reports_failure_as_reply(self):
        self.speech.translate.side_effect = SpeechError("raw details")
        self.importer.run(source(msg(1, media_type="video_file", file="v.mp4")))
        self.assertEqual(self.posts[0][0][0], "video")
        self.assertIn("unavailable", self.posts[1][0][0])
        self.assertNotIn("raw details", str(self.posts))
        self.assertEqual(self.posts[1][1]["reply_to"], 101)

    def test_summary_never_opens_attachments_or_prints_content(self):
        s = source(msg(1, "secret", photo="hidden.jpg"), msg(2, "secret", photo="gone.jpg",
                                                               self_destruct_period_seconds=3))
        s.size.return_value = None
        result = summary(s, timeline(s.chat))
        self.assertIn("2", result)
        self.assertIn("unavailable", result.lower())
        self.assertNotIn("secret", result)
        self.assertNotIn("hidden", result)
        s.size.assert_called_once_with("hidden.jpg")
        s.read.assert_not_called()

    def test_summary_estimates_initial_pacing_for_stickers_and_round_video_labels(self):
        s = source(msg(1, media_type="sticker", file="s.webp"),
                   msg(2, media_type="video_message", file="v.mp4"), msg(3, "Hello"))
        result = summary(s, timeline(s.chat))
        self.assertIn("5 posts", result)

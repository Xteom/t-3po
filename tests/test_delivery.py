"""Ordered live copies, with synthetic messages and no network or disk state."""

from itertools import count
import sqlite3
from threading import Event, get_ident
import time
import unittest
from unittest.mock import Mock, patch

from t3po.context import Context
from t3po.controls import Controls
from t3po.mirror import MediaMirror, paired_owner
from t3po.relay import Relay
from t3po.telegram import TelegramError, TelegramRejected


def live(mid, text=None, who=45, **fields):
    msg = {"business_connection_id": "abc", "message_id": mid, "date": int(time.time()),
           "from": {"id": who, "is_bot": False}, "chat": {"id": 45, "type": "private"}, **fields}
    if text:
        msg["text"] = text
    return {"business_message": msg}


def private(text):
    return {"message": {"message_id": 900, "chat": {"id": 23, "type": "private"},
                        "from": {"id": 23, "is_bot": False}, "date": 10, "text": text}}


def tap(mid, data):
    msg = private("")["message"]
    return {"callback_query": {"id": "key", "from": msg["from"], "data": data,
                               "message": dict(msg, message_id=mid, **{"from": {"id": 9, "is_bot": True}})}}


PHOTO = [{"file_id": "sample", "width": 100, "height": 80}]


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        paired_owner(self.db, 9)
        self.db.execute("INSERT INTO pairing VALUES(9,23)")
        self.api = Mock(owner_id=23)
        self.api.connection.return_value = {"id": "abc", "user": {"id": 23},
                                            "user_chat_id": 23, "is_enabled": True}
        self.posts = []
        main = get_ident()
        ids = count(201)

        def post(*args, **kwargs):
            self.assertEqual(get_ident(), main)
            self.posts.append((args[0], kwargs))
            return next(ids)

        self.api.send_text.side_effect = self.api.send_media.side_effect = post
        self.mirror = MediaMirror(self.db, 9, 45, self.api, Mock())
        self.context = Context(None, self.mirror.scope)
        self.addCleanup(self.context.close)
        self.relay = Mock(enabled=False)
        self.relay.status.return_value = "Off"
        self.cloud = Mock()
        self.started, self.release, self.second = Event(), Event(), Event()
        self.calls = []

        def request(source, previous):
            self.assertEqual(get_ident(), main)

            def translate():
                self.calls.append((source, previous, get_ident()))
                if source == "Раз":
                    self.started.set()
                    self.release.wait(3)
                elif source == "Інше":
                    self.second.set()
                    self.release.wait(3)
                elif source == "Два":
                    self.second.set()
                elif source == "Помилка":
                    raise TimeoutError("private")
                return "English " + str(len(previous))

            return translate

        self.cloud.translation_request.side_effect = request
        self.local = Mock(return_value="Local")
        self.ctrl = Controls(self.mirror, codex=self.cloud, local_photo=Mock(), local_text=self.local,
                             context=self.context, text=True, relay=self.relay, background=True)
        self.addCleanup(self.ctrl.close)
        self.addCleanup(self.release.set)

    def drain(self):
        deadline = time.monotonic() + 2
        while self.ctrl.pending and time.monotonic() < deadline:
            self.ctrl.flush()
            time.sleep(.001)
        self.assertFalse(self.ctrl.pending)

    def slow(self):
        self.assertTrue(self.ctrl.handle(live(1, "Раз")))
        self.assertTrue(self.started.wait(1))
        self.assertTrue(self.ctrl.pending)
        self.assertEqual(self.mirror.incomplete(), 1)

    def album(self, mid, group="album", **extra):
        photo = [dict(PHOTO[0], file_id=f"photo_{mid}")]
        return live(mid, photo=photo, media_group_id=group, **extra)

    def test_ten_album_members_flush_immediately_without_waiting_for_more(self):
        self.api.send_photo_album.return_value = list(range(400, 410))
        for mid in range(10):
            self.ctrl.handle(self.album(mid + 1))
        self.ctrl.flush()
        self.assertFalse(self.ctrl.pending)
        self.api.send_photo_album.assert_called_once()
        self.assertEqual(len(self.api.send_photo_album.call_args.args[0]), 10)
        self.api.send_media.assert_not_called()
        self.assertEqual(self.mirror.incomplete(), 0)

    def test_album_waits_for_all_captions_and_replies_link_in_both_directions(self):
        self.ctrl.handle(live(1, "Parent"))
        self.ctrl.handle(self.album(2, reply_to_message={"message_id": 1}))
        self.ctrl.handle(self.album(3, caption="Раз"))
        self.assertTrue(self.started.wait(1))
        self.ctrl.handle(self.album(4, caption="x" * 1026))
        self.ctrl.handle(self.album(5))
        self.ctrl.handle(live(6, "Later", reply_to_message={"message_id": 3}))
        self.api.send_photo_album.return_value = [300, 304, 307, 311]
        self.ctrl.flush()
        self.assertEqual(len(self.posts), 1)
        self.api.send_photo_album.assert_not_called()
        self.release.set()
        self.drain()
        self.api.send_photo_album.assert_called_once_with([
            ("photo_2", ""), ("photo_3", "English 1\n➖➖➖➖➖\nРаз"),
            ("photo_4", "x" * 1024), ("photo_5", "")], reply_to=201)
        self.assertEqual(self.posts[1], ("xx", {"reply_to": 307, "silent": False}))
        self.assertEqual(self.posts[2][1]["reply_to"], 304)
        self.assertEqual(self.mirror.incomplete(), 0)

    def test_distinct_albums_senders_and_standalone_photos_never_combine(self):
        for mid in range(1, 5):
            self.ctrl.handle(self.album(mid, "first" if mid < 3 else "second"))
        for mid in (5, 6):
            self.ctrl.handle(self.album(mid, "second", who=23))
        for mid in range(7, 11):
            self.ctrl.handle(live(mid, photo=PHOTO))
        self.ctrl.flush()
        self.api.send_photo_album.assert_not_called()
        self.assertEqual(self.api.send_media.call_count, 10)

    def test_album_overflow_failure_keeps_routes_and_delivers_other_long_captions(self):
        self.api.send_photo_album.return_value = [301, 302, 305, 306]
        self.mirror.on_live_copy = Mock()
        self.api.send_text.side_effect = [TelegramRejected(400), 307, 308]
        for mid, caption in enumerate(("A" * 1025, "", "B" * 1026, ""), 1):
            self.ctrl.handle(self.album(mid, caption=caption))
        self.ctrl.handle(live(5, "Later"))
        with self.assertRaises(TelegramRejected):
            self.ctrl.flush()
        self.assertEqual([c.args for c in self.mirror.on_live_copy.call_args_list],
                         [(1, 301), (2, 302), (3, 305), (4, 306)])
        self.assertEqual(self.db.execute("SELECT mirror,done FROM media WHERE original<5 ORDER BY original").fetchall(),
                         [(301, 0), (302, 1), (305, 1), (306, 1)])
        self.api.send_text.assert_called_with("BB", reply_to=305, silent=False)
        self.ctrl.flush()
        self.api.send_photo_album.assert_called_once()
        self.api.send_media.assert_not_called()
        self.assertEqual(self.mirror.incomplete(), 1)

    def test_album_deletion_and_protected_photo_do_not_count_toward_grid(self):
        for mid in range(1, 5):
            self.ctrl.handle(self.album(mid))
        self.assertFalse(self.ctrl.handle(self.album(5, has_protected_content=True)))
        self.ctrl.handle({"deleted_business_messages": {"business_connection_id": "abc",
                          "chat": {"id": 45, "type": "private"}, "message_ids": [2]}})
        self.ctrl.handle(live(6, "Next"))
        self.ctrl.flush()
        self.api.send_photo_album.assert_not_called()
        self.assertEqual([call.args[1] for call in self.api.send_media.call_args_list],
                         ["photo_1", "photo_3", "photo_4"])
        self.assertEqual(self.mirror.incomplete(), 0)

    def test_uncertain_album_is_not_replayed_or_retried_as_singles(self):
        self.api.send_photo_album.side_effect = TelegramError()
        for mid in range(1, 5):
            self.ctrl.handle(self.album(mid))
        self.ctrl.handle(live(5, "Next"))
        with self.assertRaises(TelegramError):
            self.ctrl.flush()
        self.ctrl.flush()
        for mid in range(1, 5):
            self.assertFalse(self.ctrl.handle(self.album(mid)))
        self.api.send_photo_album.assert_called_once()
        self.api.send_media.assert_not_called()
        self.assertEqual(self.posts[0][0], "Friend\nNext")
        self.assertEqual(self.mirror.incomplete(), 4)

    def test_definitely_rejected_album_falls_back_to_buttonless_copies_in_order(self):
        self.api.send_photo_album.side_effect = TelegramRejected(400)
        for mid in range(1, 5):
            self.ctrl.handle(self.album(mid))
        self.ctrl.handle(live(5, "Next"))
        self.ctrl.flush()
        self.api.send_photo_album.assert_called_once()
        self.assertEqual([c.args[1] for c in self.api.send_media.call_args_list],
                         ["photo_1", "photo_2", "photo_3", "photo_4"])
        self.assertTrue(all(c.kwargs["photo_button"] is False for c in self.api.send_media.call_args_list))
        self.assertEqual(self.posts[-1][0], "Friend\nNext")
        self.assertEqual(self.mirror.incomplete(), 0)

    def test_concurrent_caption_sees_first_message_and_replies_after_parent_posts(self):
        self.slow()
        self.assertFalse(self.ctrl.handle(live(1, "Раз")))
        self.ctrl.handle(live(2, photo=PHOTO, caption="Два", reply_to_message={"message_id": 1}))
        self.assertTrue(self.second.wait(1))
        self.ctrl.handle(live(3, who=23, photo=PHOTO))
        self.ctrl.handle(live(4, "Later"))
        self.ctrl.flush()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.calls[1][1], [{"speaker": "contact", "text": "Раз", "reply": True}])
        self.assertTrue(all(thread != get_ident() for _, _, thread in self.calls))
        self.release.set()
        self.drain()
        self.assertEqual([p[0].splitlines()[0] for p in self.posts], ["Friend", "photo", "photo", "Friend"])
        self.assertIn("English 0", self.posts[0][0])
        self.assertIn("English 1", self.posts[1][1]["caption"])
        self.assertEqual(self.posts[1][1]["reply_to"], 201)
        self.assertEqual(self.posts[2][1]["caption"], "You")
        self.assertEqual(self.mirror.incomplete(), 0)
        self.api.download.assert_not_called()

    def test_sticker_and_animation_stay_between_translations_and_preserve_parent_links(self):
        self.mirror.contact_name = "Friend"
        self.slow()
        sticker = live(2, sticker={"file_id": "sticker"}, reply_to_message={"message_id": 1})
        self.assertTrue(self.ctrl.handle(sticker))
        self.assertFalse(self.ctrl.handle(sticker))
        self.assertTrue(self.ctrl.handle(live(3, animation={"file_id": "gif"},
                                              reply_to_message={"message_id": 2})))
        self.ctrl.handle(live(4, "Два", reply_to_message={"message_id": 3}))
        self.assertTrue(self.second.wait(1))
        self.ctrl.flush()
        self.assertEqual(self.posts, [])
        self.release.set()
        self.drain()
        self.assertEqual([text.splitlines()[0] for text, _ in self.posts],
                         ["Friend", "sticker", "animation", "Friend"])
        self.assertEqual([kwargs["reply_to"] for _, kwargs in self.posts], [None, 201, 202, 203])
        self.assertEqual(self.posts[1][1]["caption"], "")
        self.assertEqual(self.calls[1][1], [{"speaker": "contact", "text": "Раз", "reply": False}])
        self.api.download.assert_not_called()
        self.mirror.speech.translate.assert_not_called()
        self.cloud.photo.assert_not_called()

    def test_owner_can_reply_to_live_sticker_and_animation_and_echo_is_skipped(self):
        sender = Mock()
        self.api.connection.return_value["rights"] = {"can_reply": True}
        now = 100
        relay = Relay(self.mirror, sender=sender, clock=lambda: now)
        self.ctrl.relay = relay
        for i, kind in enumerate(("sticker", "animation")):
            media = {kind: {"file_id": "media"}}
            self.assertTrue(self.ctrl.handle(live(i + 1, **media)))
            self.drain()
            if not relay.enabled:
                self.assertTrue(relay.set_enabled(True))
                now += 1
            parent = {"message_id": 201 + i, "chat": {"id": 23, "type": "private"},
                      "from": {"id": 9, "is_bot": True}, **media}
            reply = private("reply")
            reply["message"].update(message_id=800 + i, date=now, reply_to_message=parent)
            sender.send.return_value = (400 + i, True)
            self.assertTrue(self.ctrl.handle(reply))
            self.assertEqual(sender.send.call_args.kwargs["reply_to"], i + 1)
            self.assertFalse(self.ctrl.handle(live(400 + i, who=23, **media)))
            self.assertFalse(self.ctrl.handle(live(500 + i, sender_business_bot={}, **media)))
        self.assertEqual(len(self.posts), 2)
        self.cloud.translation_request.assert_not_called()
        self.api.download.assert_not_called()

    def test_forwarded_sticker_label_is_linked_and_animation_caption_stays_local(self):
        origin = {"sender_user_name": "hidden"}
        self.ctrl.handle(live(1, sticker={"file_id": "sticker"}, forward_origin=origin))
        self.ctrl.handle(live(2, animation={"file_id": "gif"}, caption="Раз", forward_origin=origin))
        self.drain()
        self.assertEqual(self.posts[0][0], "sticker")
        self.assertEqual(self.posts[1], ("Friend\n↪ Forwarded", {"reply_to": 201, "silent": False}))
        self.assertEqual(self.posts[2][0], "animation")
        self.assertIn("Friend\n↪ Forwarded\nLocal", self.posts[2][1]["caption"])
        self.assertNotIn("hidden", str(self.posts))
        self.cloud.translation_request.assert_not_called()
        self.api.download.assert_not_called()

    def test_protected_and_disappearing_stickers_and_animations_never_copy_bytes(self):
        for i, kind in enumerate(("sticker", "animation")):
            self.assertFalse(self.ctrl.handle(live(i + 1, has_protected_content=True,
                                                   **{kind: {"file_id": "protected"}})))
            self.ctrl.handle(live(10 + i, **{kind: {"file_id": "temporary", "ttl_seconds": 4}}))
        self.drain()
        self.assertEqual(len(self.posts), 2)
        self.assertTrue(all("self-destructing" in text for text, _ in self.posts))
        self.api.send_media.assert_not_called()
        self.api.download.assert_not_called()
        self.cloud.translation_request.assert_not_called()

    def test_owner_controls_and_relay_bypass_pending_work_and_display_is_current(self):
        self.slow()
        self.ctrl.handle(private("hi"))
        self.relay.handle.assert_called_once_with(private("hi")["message"], queued=False)
        self.ctrl.handle(private("/settings"))
        self.assertTrue(self.ctrl.handle(tap(201, "original:hide")))
        self.assertEqual(len(self.posts), 2)
        self.release.set()
        self.drain()
        self.assertEqual(self.posts[-1][0], "Friend\nEnglish 0")

    @patch("t3po.controls._MAX_PENDING", 3)
    def test_full_queue_limits_workers_and_keeps_private_actions_immediate(self):
        self.slow()
        self.ctrl.handle(live(2, "Інше"))
        self.assertTrue(self.second.wait(1))
        self.ctrl.handle(live(3, "Три"))
        self.assertEqual(self.mirror.incomplete(), 3)
        self.assertEqual(self.ctrl.poll_limit, 1)
        self.ctrl.handle(private("hi"))
        self.relay.handle.assert_called_once()
        self.ctrl.handle(private("/offline"))
        self.release.set()
        self.drain()
        self.ctrl.close()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.posts), 4)
        self.assertTrue(all("Local" in text for text, _ in self.posts[1:]))

    @patch("t3po.controls._MAX_PENDING", 2)
    def test_backpressure_preserves_all_posts_in_order(self):
        for mid in range(1, 5):
            self.ctrl.handle(live(mid, str(mid)))
            if mid > 2:
                self.ctrl.flush()
            self.assertLessEqual(self.mirror.incomplete(), 2)
        self.drain()
        self.assertEqual([post[0] for post in self.posts], [f"Friend\n{i}" for i in range(1, 5)])

    @patch("t3po.controls._MAX_PENDING", 1)
    def test_burst_can_still_drop_a_slow_deleted_message_and_opt_out_before_post(self):
        self.slow()
        self.assertFalse(self.ctrl.handle({"business_message": {}}))
        self.assertTrue(self.ctrl.handle(live(2, "Два")))
        self.assertEqual(self.posts, [])
        self.ctrl.handle({"deleted_business_messages": {"business_connection_id": "abc",
                         "chat": {"id": 45, "type": "private"}, "message_ids": [1]}})
        self.ctrl.handle(private("/offline"))
        self.release.set()
        self.drain()
        self.assertEqual([text for text, _ in self.posts[1:]], ["Friend\nLocal\n➖➖➖➖➖\nДва"])
        self.assertEqual(self.mirror.incomplete(), 0)

    def test_opt_out_and_erasure_survive_a_provider_reset_error(self):
        self.slow()
        self.cloud.reset.side_effect = TimeoutError("no private diagnostics")
        with patch("sys.stderr") as error:
            self.ctrl.handle(private("/offline"))
        self.assertNotIn("no private diagnostics", str(error.mock_calls))
        self.release.set()
        self.drain()
        self.assertFalse(self.ctrl.text)
        self.assertEqual(self.db.execute("SELECT text_since,photos FROM preferences").fetchone(), (0,0))
        self.assertEqual(self.context.previous(live(5, "Два")["business_message"]), [])
        self.assertIn("Local", self.posts[-1][0])

    def test_shutdown_drops_results_but_preserves_claim(self):
        self.slow()
        self.release.set()
        self.ctrl.close()
        self.assertFalse(self.ctrl.pending)
        self.assertFalse(self.mirror.live(live(1, "Раз"), render=lambda msg: msg["text"]))
        self.ctrl.flush()
        self.assertEqual(self.posts, [])

    def test_disabled_connection_suppresses_its_pending_copies(self):
        self.slow()
        event = dict(self.api.connection.return_value, is_enabled=False)
        self.ctrl.handle({"business_connection": dict(event, id="other")})
        self.assertTrue(self.ctrl.pending)
        self.ctrl.handle({"business_connection": event})
        self.assertFalse(self.ctrl.pending)
        self.cloud.reset.assert_called_once()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.mirror.incomplete(), 0)

    def test_flush_yields_between_rate_limited_posts(self):
        self.mirror.interval = 1
        self.ctrl.handle(live(1, "One"))
        self.ctrl.handle(live(2, "Two"))
        with patch("t3po.mirror.time.sleep") as sleep:
            self.ctrl.flush()
            sleep.assert_not_called()
        self.assertTrue(self.ctrl.pending)
        self.assertEqual(len(self.posts), 1)

    def test_offline_replaces_even_completed_results(self):
        self.slow()
        self.ctrl.handle(live(2, "Два"))
        self.assertTrue(self.second.wait(1))
        self.ctrl.handle(private("/offline"))
        self.cloud.reset.assert_called_once()
        self.drain()
        self.assertTrue(all("Local" in text for text, _ in self.posts[1:]))
        self.assertEqual(len(self.posts), 3)
        self.assertEqual(self.context.previous(live(3, "Три")["business_message"]), [])

    def test_callback_timeout_does_not_undo_verified_text_opt_out(self):
        self.slow()
        self.ctrl.handle(private("/settings"))
        self.api.answer_callback.side_effect = TelegramError()
        with self.assertRaises(TelegramError):
            self.ctrl.handle(tap(201, "text:offline"))
        self.assertFalse(self.ctrl.text)
        self.assertEqual(self.db.execute("SELECT text_since FROM preferences").fetchone(), (0,))
        self.cloud.reset.assert_called_once()
        self.drain()
        self.assertIn("Local", self.posts[-1][0])

    def test_failed_ack_never_enables_context_or_reuses_old_callback(self):
        self.slow()
        self.ctrl.handle(private("/settings"))
        self.api.answer_callback.side_effect = TelegramError()
        with self.assertRaises(TelegramError):
            self.ctrl.handle(tap(201, "context:toggle"))
        self.assertFalse(self.ctrl.use_context)
        self.api.answer_callback.side_effect = None
        self.assertFalse(self.ctrl.handle(tap(201, "context:toggle")))
        self.ctrl.handle(private("/settings"))
        self.api.answer_callback.side_effect = TelegramError()
        with self.assertRaises(TelegramError):
            self.ctrl.handle(tap(202, "context:toggle"))
        self.assertFalse(self.ctrl.use_context)
        self.drain()
        self.assertIn("Local", self.posts[-1][0])

    def test_confirmed_forget_invalidates_pending_context_without_dropping_copy(self):
        self.slow()
        self.ctrl.handle(private("/forget"))
        self.assertTrue(self.ctrl.handle(tap(201, "context:clear")))
        self.cloud.reset.assert_called_once()
        self.drain()
        self.assertIn("Local", self.posts[-1][0])
        self.ctrl.handle(live(2, "Два"))
        self.drain()
        self.assertEqual(self.calls[-1][1], [])

    def test_deletion_removes_pending_post_and_invalidates_later_context(self):
        self.slow()
        self.ctrl.handle(live(2, "Два"))
        self.assertTrue(self.second.wait(1))
        self.ctrl.handle({"deleted_business_messages": {"business_connection_id": "abc",
                          "chat": {"id": 45, "type": "private"}, "message_ids": [1]}})
        self.drain()
        self.assertEqual(len(self.posts), 1)
        self.assertIn("Local", self.posts[0][0])
        self.assertNotIn("Раз", self.posts[0][0])
        self.assertFalse(self.ctrl.handle(live(1, "Раз")))
        self.assertEqual(self.mirror.incomplete(), 0)
        self.relay.deleted.assert_called_once_with([1])

    def test_edit_removes_pending_copy_and_unverified_event_does_nothing(self):
        self.slow()
        edit = live(1, "Changed")["business_message"]
        self.ctrl.handle({"edited_business_message": dict(edit, chat={"id": 89, "type": "private"})})
        self.assertTrue(self.ctrl.pending)
        self.ctrl.handle({"edited_business_message": edit})
        self.drain()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.mirror.incomplete(), 0)

    def test_history_forwarded_and_disappearing_messages_skip_cloud_and_context(self):
        self.ctrl.handle(live(1, "Раз"), queued=True)
        self.ctrl.handle(live(2, "Два", forward_origin={}))
        self.ctrl.handle(live(3, caption="Три", photo=PHOTO, ttl_seconds=3))
        self.assertFalse(self.ctrl.handle(live(4, "Чотири", has_protected_content=True)))
        self.drain()
        self.cloud.translation_request.assert_not_called()
        self.assertEqual(self.context.previous(live(5, "Ще")["business_message"]), [])
        self.assertEqual(len(self.posts), 3)
        self.assertIn("self-destructing", self.posts[2][0])
        self.assertNotIn("Три", self.posts[2][0])

    def test_timeout_falls_back_and_uncertain_send_never_replays(self):
        self.api.send_text.side_effect = TelegramError()
        with self.assertRaises(TelegramError):
            self.ctrl.handle(live(1, "Помилка"))
            self.drain()
        self.ctrl.flush()
        self.assertFalse(self.ctrl.handle(live(1, "Помилка")))
        self.api.send_text.assert_called_once()
        self.assertIn("Local", self.api.send_text.call_args.args[0])
        self.assertEqual(self.mirror.incomplete(), 1)

    def test_cache_error_invalidates_other_pending_translations(self):
        self.slow()
        with patch.object(self.context, "remember", side_effect=ValueError), patch("sys.stderr"):
            self.ctrl.handle(live(2, "Два"))
        self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.posts), 2)
        self.assertTrue(all("Local" in text for text, _ in self.posts))

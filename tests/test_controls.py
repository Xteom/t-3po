"""End-to-end owner controls with fictitious ids, readers and in-memory state."""

from itertools import count
import sqlite3
import time
import unittest
from unittest.mock import Mock, patch

from t3po.controls import Controls
from t3po.mirror import MediaMirror, paired_owner
from t3po.telegram import TelegramError

PHOTO = [{"file_id": "small", "width": 60, "height": 60},
         {"file_id": "large", "width": 300, "height": 320}]
CHAT = {"id": 23, "type": "private"}
OWNER = {"id": 23, "is_bot": False}
BOT = {"id": 9, "is_bot": True}


def message(mid=100, **extra):
    return {"message_id": mid, "chat": CHAT, "from": BOT, "date": 999, **extra}


def tap(data="photo:read", msg=None, who=OWNER, query="q1"):
    return {"callback_query": {"id": query, "from": who, "data": data,
                               "message": message(photo=PHOTO) if msg is None else msg}}


def command(name, **extra):
    return {"message": message(321, text=name, **{"from": OWNER, **extra})}


def live(mid=11, who=45, **values):
    return {"business_message": {"business_connection_id": "abc", "message_id": mid,
            "from": {"id": who, "is_bot": False}, "date": int(time.time()) + 2,
            "chat": {"type": "private", "id": 45}, **values}}


class ButtonTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        paired_owner(self.db, 9)
        self.db.execute("INSERT INTO pairing VALUES(9,23)")
        self.api = Mock(owner_id=23)
        self.api.connection.return_value = {"id": "abc", "user": {"id": 23},
                                            "is_enabled": True, "user_chat_id": 23}
        self.api.send_text.side_effect = count(201)
        self.api.send_media.return_value = 100
        self.api.download.return_value = b"fictional"
        self.mirror = MediaMirror(self.db, 9, 45, self.api, Mock())
        self.cloud, self.local, self.context = Mock(), Mock(), Mock(persistent=False)
        self.context.previous.return_value = []
        self.cloud.photo.return_value = ("Кіт", "Cat")
        self.cloud.translate.return_value = "Good day!"
        self.local.photo.return_value = ("Кіт", "Offline cat")
        self.offline = Mock(return_value="Local")
        self.start(photos=True, text=True)

    def start(self, **opts):
        self.ctrl = Controls(self.mirror, codex=self.cloud, local_photo=self.local,
                             local_text=self.offline, context=self.context, **opts)

    def test_photo_delivery_does_no_work_until_verified_tap(self):
        self.assertTrue(self.ctrl.handle(live(photo=PHOTO, caption="First")))
        self.api.send_media.assert_called_once()
        self.assertEqual(self.api.send_media.call_args.args, ("photo", "large"))
        self.api.download.assert_not_called()
        self.cloud.photo.assert_not_called()
        self.local.photo.assert_not_called()
        self.api.send_text.assert_not_called()
        self.ctrl.handle(tap())
        self.api.answer_callback.assert_called_once()
        self.api.download.assert_called_once_with("large")
        self.cloud.photo.assert_called_once_with(b"fictional")
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 100)
        self.assertEqual(self.api.send_text.call_args.args[0], "Cat\n➖➖➖➖➖\nКіт")
        for part in ("Кіт", "Cat"):
            self.assertIn(part, self.api.send_text.call_args.args[0])
            self.assertNotIn(part, "\n".join(self.db.iterdump()))
        self.ctrl.handle(tap(query="q2"))
        self.start()
        self.ctrl.handle(tap())
        self.cloud.photo.assert_called_once()
        self.api.send_text.assert_called_once()

    def test_ocr_immediately_reads_an_old_photo_once_and_never_relays(self):
        self.db.execute("INSERT INTO media VALUES (9,23,45,31,100,1)")
        relay = Mock(enabled=True)
        self.start(relay=relay)
        request = command("/ocr", date=int(time.time()), reply_to_message=message(photo=PHOTO))
        self.assertTrue(self.ctrl.handle(request))
        self.start(relay=relay)
        self.assertTrue(self.ctrl.handle(request))
        self.api.download.assert_called_once_with("large")
        self.cloud.photo.assert_called_once_with(b"fictional")
        self.api.send_text.assert_called_once_with("Cat\n➖➖➖➖➖\nКіт", reply_to=100, silent=False)
        self.api.answer_callback.assert_not_called()
        relay.handle.assert_not_called()

    def test_rapid_ocr_replies_do_not_repeat_a_slow_scan(self):
        self.ctrl.handle(live(photo=PHOTO))
        target = message(photo=PHOTO)
        with patch("t3po.controls.time.time", return_value=1000) as clock:
            self.ctrl.handle(command("/ocr", date=1000, reply_to_message=target))
            # The listener only receives the second command after the first scan finishes.
            clock.return_value = 1030
            self.ctrl.handle(command("/ocr", message_id=322, date=1001, reply_to_message=target))
            self.api.download.assert_called_once_with("large")
            self.cloud.photo.assert_called_once()
            self.ctrl.handle(command("/ocr", message_id=323, date=1030, reply_to_message=target))
            self.assertEqual(self.cloud.photo.call_count, 2)
        self.api.answer_callback.assert_not_called()

    def test_emoji_still_offers_a_button_for_old_photos(self):
        self.db.execute("INSERT INTO media VALUES (9,23,45,31,100,1)")
        self.ctrl.handle(command("🔍", reply_to_message=message(photo=PHOTO)))
        self.api.download.assert_not_called()
        self.cloud.photo.assert_not_called()
        data = self.api.send_text.call_args.kwargs["buttons"][0][0][1]
        self.ctrl.handle(tap(data, message(201)))
        self.cloud.photo.assert_called_once_with(b"fictional")
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 100)

    def test_ocr_requires_a_fresh_owner_reply_to_a_confirmed_private_photo(self):
        self.db.execute("INSERT INTO media VALUES (9,23,45,31,100,1)")
        self.db.execute("INSERT INTO media VALUES (9,23,45,32,101,0)")
        now = int(time.time())
        target = message(photo=PHOTO)
        request = command("/ocr", date=now, reply_to_message=target)
        self.ctrl.handle(request, queued=True)
        for extra in ({"date": now - 301}, {"date": now + 60}, {"edit_date": now},
                      {"is_from_offline": True}, {"from": {"id": 98, "is_bot": False}},
                      {"forward_origin": {}}, {"chat": {"id": 23, "type": "group"}}):
            self.ctrl.handle({"message": {**request["message"], **extra}})
        for extra in ({"message_id": 101}, {"message_id": 999}, {"from": OWNER},
                      {"from": {"id": 77, "is_bot": True}}, {"forward_origin": {}},
                      {"has_protected_content": True}, {"self_destruct_period_seconds": 2},
                      {"chat": {"id": 98, "type": "private"}}, {"photo": []}):
            self.ctrl.handle(command("/ocr", date=now, reply_to_message={**target, **extra}))
        self.api.download.assert_not_called()
        self.local.photo.assert_not_called()
        self.cloud.photo.assert_not_called()

    def test_ocr_uses_the_current_offline_reader(self):
        self.ctrl.handle(live(photo=PHOTO, media_group_id="album"))
        self.finish_album()
        self.ctrl.handle(command("/offline"))
        self.ctrl.handle(command("/ocr", date=int(time.time()), reply_to_message=message(photo=PHOTO)))
        self.local.photo.assert_called_once_with(b"fictional")
        self.cloud.photo.assert_not_called()
        self.api.answer_callback.assert_not_called()
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 100)

    def test_ocr_cloud_failure_offers_an_explicit_offline_retry(self):
        self.ctrl.handle(live(photo=PHOTO))
        self.cloud.photo.side_effect = RuntimeError("sensitive")
        self.assertTrue(self.ctrl.handle(command("/ocr", date=int(time.time()),
                                                 reply_to_message=message(photo=PHOTO))))
        self.cloud.photo.assert_called_once()
        self.local.photo.assert_not_called()
        self.api.answer_callback.assert_not_called()
        self.assertNotIn("sensitive", str(self.api.send_text.call_args))
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 100)
        data = self.api.send_text.call_args.kwargs["buttons"][0][0][1]
        self.assertEqual(data, "photo:local")
        self.ctrl.handle(tap(data, message(201)))
        self.local.photo.assert_called_once()

    def test_unauthorized_and_stale_callbacks_never_download(self):
        self.ctrl.handle(tap())
        self.ctrl.handle(live(photo=PHOTO))
        self.ctrl.handle(tap(), queued=True)
        for kwargs in ({"who": {"id": 33}}, {"who": BOT}, {"data": "other"},
                       {"msg": message(photo=PHOTO, chat={"id": 91, "type": "private"})},
                       {"msg": message(photo=PHOTO, chat={"id": 23, "type": "group"})},
                       {"msg": message(photo=PHOTO, date=0)},
                       {"msg": message(photo=PHOTO, has_protected_content=True)},
                       {"msg": message(photo=PHOTO, self_destruct_period_seconds=5)},
                       {"msg": message(photo=PHOTO, forward_origin={})},
                       {"msg": message(photo=PHOTO, business_connection_id="other")},
                       {"msg": message(photo=PHOTO, **{"from": OWNER})},
                       {"msg": message(101, photo=PHOTO)}):
            self.ctrl.handle(tap(**kwargs))
        self.api.download.assert_not_called()
        self.cloud.photo.assert_not_called()

    def test_unacknowledged_callback_never_starts_reader(self):
        self.ctrl.handle(live(photo=PHOTO))
        self.api.answer_callback.side_effect = TelegramError("expired")
        with self.assertRaises(TelegramError):
            self.ctrl.handle(tap())
        self.api.download.assert_not_called()

    def test_disappearing_protected_and_unverified_photos(self):
        self.ctrl.handle(live(photo=PHOTO, self_destruct_period_seconds=10, caption="hidden"))
        self.assertIn("self-destructing photo", self.api.send_text.call_args.args[0])
        self.ctrl.handle(live(12, photo=PHOTO, has_protected_content=True))
        self.ctrl.handle(live(13, photo=PHOTO, who=99))
        self.api.connection.return_value["is_enabled"] = False
        self.ctrl.handle(live(14, photo=PHOTO))
        self.api.send_media.assert_not_called()
        self.context.remember.assert_not_called()
        self.api.download.assert_not_called()

    def test_no_text_and_reader_failure_are_distinct(self):
        self.ctrl.handle(live(photo=PHOTO))
        self.cloud.photo.return_value = ("", "")
        self.ctrl.handle(tap())
        self.assertIn("readable text", self.api.send_text.call_args.args[0])
        self.api.send_media.return_value = 105
        self.ctrl.handle(live(12, photo=PHOTO))
        self.cloud.photo.side_effect = RuntimeError("sensitive")
        self.ctrl.handle(tap(msg=message(105, photo=PHOTO), query="q2"))
        self.assertIn("unavailable", self.api.send_text.call_args.args[0])
        self.assertNotIn("sensitive", str(self.api.send_text.call_args))
        self.local.photo.assert_not_called()
        button = self.api.send_text.call_args.kwargs["buttons"][0][0][1]
        self.ctrl.handle(tap(button, message(202), query="q3"))
        self.local.photo.assert_called_once()

    def test_preferences_require_owner_confirmation_and_survive_restart(self):
        self.ctrl.handle(command("/offline"))
        self.start(photos=True, text=True)
        self.ctrl.handle(live(photo=PHOTO))
        self.ctrl.handle(tap())
        self.local.photo.assert_called_once()
        self.cloud.photo.assert_not_called()
        self.ctrl.handle(command("/settings"))
        panel = self.api.send_text.call_args
        self.assertIn("Offline", panel.args[0])
        self.assertIn("photo:codex", str(panel.kwargs["buttons"]))
        self.ctrl.handle(tap("photo:codex", message(203)))
        self.assertIn("OpenAI", self.api.send_text.call_args.args[0])
        confirm = self.api.send_text.call_args.kwargs["buttons"][0][0][1]
        self.ctrl.handle(tap(confirm, message(204), who={"id": 88}))
        self.assertFalse(self.ctrl.photos)
        self.ctrl.handle(tap(confirm, message(204)))
        self.start()
        self.assertTrue(self.ctrl.photos)
        self.assertFalse(self.ctrl.text)
        self.cloud.photo.assert_not_called()

    def test_text_uses_context_for_contact_only_and_falls_back(self):
        self.ctrl.handle(live(who=23, text="Hi there"))
        self.assertIn("Hi there", self.api.send_text.call_args.args[0])
        self.cloud.translate.assert_not_called()
        self.context.previous.return_value = [{"speaker": "owner", "text": "Hi there", "reply": True}]
        event = live(12, text="Добрий день!", reply_to_message={"message_id": 11})
        self.ctrl.handle(event)
        self.assertEqual(self.api.send_text.call_args.args[0], "Friend\nGood day!\n➖➖➖➖➖\nДобрий день!")
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 201)
        self.ctrl.handle(event)
        self.cloud.translate.assert_called_once_with("Добрий день!", self.context.previous.return_value)
        self.assertEqual(self.context.remember.call_count, 2)
        self.cloud.translate.side_effect = RuntimeError("sensitive")
        self.ctrl.handle(live(13, text="Кіт"))
        self.assertIn("Local", self.api.send_text.call_args.args[0])
        self.assertNotIn("sensitive", str(self.api.send_text.call_args))

    def test_cloud_preference_excludes_queued_old_and_forwarded_text(self):
        self.ctrl.handle(live(text="Перший"), queued=True)
        self.ctrl.handle(live(12, text="Другий", date=12))
        self.ctrl.handle(live(13, text="Третій", forward_origin={}))
        self.ctrl.handle(live(14, text="Тест", has_protected_content=True))
        self.cloud.translate.assert_not_called()
        self.context.remember.assert_not_called()

    def test_forwarded_text_labels_exclude_origin_from_posts_cloud_and_context(self):
        self.mirror.contact_name = "Олена"
        event = live(text="Привіт", forward_origin={"type": "hidden_user",
                                                    "sender_user_name": "Private source"})
        self.assertTrue(self.ctrl.handle(event))
        self.assertFalse(self.ctrl.handle(event))
        self.assertEqual(self.api.send_text.call_args.args[0], "Олена\n↪ Forwarded\nLocal\n➖➖➖➖➖\nПривіт")
        self.offline.assert_called_once_with("Привіт")
        self.assertTrue(self.ctrl.handle(live(12, who=23, text="Hello", forwarded_from_id="user99")))
        self.assertEqual(self.api.send_text.call_args.args[0], "You\n↪ Forwarded\nHello")
        self.assertEqual(self.api.send_text.call_count, 2)
        self.cloud.translate.assert_not_called()
        self.context.remember.assert_not_called()
        self.context.previous.assert_not_called()

    def test_reply_and_bot_attribution_do_not_inherit_forwarded_label(self):
        parent = {"message_id": 300, "forward_origin": {"type": "user"}}
        for mid, attribution in enumerate(({"reply_to_message": parent}, {"via_bot": {}}), 11):
            self.assertTrue(self.ctrl.handle(live(mid, text="Hello", **attribution)))
            self.assertEqual(self.api.send_text.call_args.args[0], "Friend\nHello")

    def test_forwarded_live_media_without_saved_name_or_caption(self):
        self.mirror.speech.translate.return_value = ""
        self.assertTrue(self.ctrl.handle(live(video_note={"file_id": "clip"}, forward_origin={})))
        self.api.send_text.assert_called_once()
        self.assertEqual(self.api.send_text.call_args.args[0], "Friend\n↪ Forwarded")
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 100)

    def test_forwarded_photos_and_their_captions_are_skipped(self):
        for mid, markers in enumerate(({"forward_sender_name": "Anonymous"},
                                       {"forwarded_from_id": "user99"}), 11):
            self.assertFalse(self.ctrl.handle(live(mid, photo=PHOTO, caption="Привіт", **markers)))
        self.api.send_media.assert_not_called()
        self.api.send_text.assert_not_called()
        self.api.download.assert_not_called()
        self.offline.assert_not_called()
        self.cloud.translate.assert_not_called()
        self.cloud.photo.assert_not_called()
        self.local.photo.assert_not_called()
        self.context.remember.assert_not_called()

    def test_expiring_forwarded_photo_keeps_only_the_existing_notice(self):
        self.ctrl.handle(live(photo=PHOTO, ttl_seconds=5, caption="Private", forward_origin={}))
        self.assertIn("self-destructing photo", self.api.send_text.call_args.args[0])
        self.assertNotIn("Forwarded", self.api.send_text.call_args.args[0])
        self.assertNotIn("Private", self.api.send_text.call_args.args[0])
        self.api.send_media.assert_not_called()
        self.api.download.assert_not_called()
        self.offline.assert_not_called()
        self.cloud.translate.assert_not_called()

    def test_private_commands_cannot_be_used_by_other_senders(self):
        for event in (command("/offline", **{"from": {"id": 99}}),
                      command("/settings", forward_origin={}),
                      command("/offline", business_connection_id="abc"),
                      command("/offline", chat={"type": "group", "id": 23})):
            self.ctrl.handle(event)
        self.api.send_text.assert_not_called()
        self.assertTrue(self.ctrl.photos)
        self.assertTrue(self.ctrl.text)

    def test_edits_and_deletions_only_evict_scope(self):
        self.ctrl.handle({"edited_business_message": live(text="Зміна")["business_message"]})
        self.context.discard.assert_called_once_with("abc", [11])
        self.ctrl.handle({"deleted_business_messages": {"chat": {"type":"private","id":45},
                          "business_connection_id":"abc","message_ids":[21,22]}})
        self.context.discard.assert_called_with("abc", [21,22])
        self.api.send_text.assert_not_called()
        self.cloud.translate.assert_not_called()

    def test_outbound_settings_require_fresh_owner_confirmation_and_preserve_preferences(self):
        relay = Mock(enabled=False)
        relay.status.return_value = "Reply permission unavailable"
        relay.set_enabled.side_effect = lambda value: setattr(relay, "enabled", value)
        self.start(relay=relay)
        self.mirror.contact_name = "Example friend"
        self.ctrl.handle(command("/settings"))
        panel = self.api.send_text.call_args
        self.assertIn("Example friend", panel.args[0])
        self.assertIn(relay.status.return_value, panel.args[0])
        self.assertIn("relay:enable", str(panel.kwargs["buttons"]))
        self.assertFalse(self.ctrl.handle(tap("relay:agree", message(201))))
        self.ctrl.handle(tap("relay:enable", message(201)))
        prompt = self.api.send_text.call_args
        self.assertIn("Example friend", prompt.args[0])
        self.assertIn("as written", prompt.args[0])
        self.assertIn("relay:agree", str(prompt.kwargs["buttons"]))
        self.ctrl.handle(command("/settings"))
        self.assertFalse(self.ctrl.handle(tap("relay:agree", message(202))))
        self.ctrl.handle(tap("relay:enable", message(203)))
        self.assertFalse(self.ctrl.handle(tap("relay:agree", message(204)), queued=True))
        self.assertFalse(self.ctrl.handle(tap("relay:agree", message(204), who=BOT)))
        relay.set_enabled.assert_not_called()
        self.assertTrue(self.ctrl.handle(tap("relay:agree", message(204))))
        relay.set_enabled.assert_called_once_with(True)
        self.assertIn("relay:off", str(self.api.send_text.call_args.kwargs["buttons"]))
        self.assertTrue(self.ctrl.handle(tap("relay:off", message(205))))
        relay.set_enabled.assert_called_with(False)
        self.assertTrue(self.ctrl.text)
        self.assertTrue(self.ctrl.photos)
        self.context.clear.assert_not_called()
        relay.handle.assert_not_called()

    def test_stop_wins_during_startup_and_invalidates_pending_confirmation(self):
        relay = Mock(enabled=False)
        self.start(relay=relay)
        self.ctrl.handle(command("/settings"))
        self.assertIn("selected contact", self.api.send_text.call_args.args[0])
        self.ctrl.handle(tap("relay:enable", message(201)))
        self.ctrl.handle(command("/stop", **{"from": BOT}), queued=True)
        relay.set_enabled.assert_not_called()
        self.assertTrue(self.ctrl.handle(command("/stop"), queued=True))
        relay.set_enabled.assert_called_once_with(False)
        self.assertFalse(self.ctrl.handle(tap("relay:agree", message(202))))
        self.assertTrue(self.ctrl.text)
        self.assertTrue(self.ctrl.photos)

    def test_old_enable_confirmation_expires_even_without_a_new_panel(self):
        relay = Mock(enabled=False)
        self.start(relay=relay)
        with patch("t3po.controls.time.monotonic", return_value=100):
            self.ctrl.handle(command("/settings"))
            self.ctrl.handle(tap("relay:enable", message(201)))
        with patch("t3po.controls.time.monotonic", return_value=1000):
            self.assertFalse(self.ctrl.handle(tap("relay:agree", message(202))))
        relay.set_enabled.assert_not_called()

    def test_turn_off_survives_expired_telegram_callback(self):
        relay = Mock(enabled=True)
        self.start(relay=relay)
        self.ctrl.handle(command("/settings"))
        self.api.answer_callback.side_effect = TelegramError("expired")
        with self.assertRaises(TelegramError):
            self.ctrl.handle(tap("relay:off", message(201)))
        relay.set_enabled.assert_called_once_with(False)

    def test_new_private_messages_and_edits_use_distinct_relay_paths(self):
        relay = Mock()
        self.start(relay=relay)
        msg = command("  As written!  ")["message"]
        self.ctrl.handle({"message": msg}, queued=True)
        relay.handle.assert_called_once_with(msg, queued=True)
        self.ctrl.handle({"edited_message": msg})
        relay.handle.assert_called_with(msg, queued=False, edited=True)
        restricted = dict(msg, has_protected_content=True)
        self.ctrl.handle({"message": restricted})
        relay.handle.assert_called_with(restricted, queued=False)
        relay.handle.reset_mock()
        for name in ("/settings", "/status", "/codex", "/forget", "/ocr", "🔍", "/offline"):
            self.assertTrue(self.ctrl.handle(command(name)))
        relay.handle.assert_not_called()
        self.cloud.translate.assert_not_called()
        self.offline.assert_not_called()

    def test_only_verified_business_deletions_reach_relay(self):
        relay = Mock()
        self.start(relay=relay)
        event = {"id": "abc", "is_enabled": False}
        self.ctrl.handle({"business_connection": event}, queued=True)
        relay.connection_update.assert_called_once_with(event)
        gone = {"business_connection_id": "abc", "chat": {"type": "private", "id": 45},
                "message_ids": [52]}
        self.ctrl.handle({"edited_business_message": live()["business_message"]})
        self.ctrl.handle({"deleted_business_messages": dict(gone, chat=CHAT)})
        relay.deleted.assert_not_called()
        self.ctrl.handle({"deleted_business_messages": gone})
        relay.deleted.assert_called_once_with([52])

    def test_confirmed_outgoing_context_observes_text_consent_without_translation(self):
        relay = Mock()
        self.start(relay=relay)
        msg = live(who=23, text="Example")["business_message"]
        relay.remember(msg)
        self.context.remember.assert_called_once_with(msg)
        self.context.remember.reset_mock()
        for changes in ({"date": 1}, {"date": int(time.time()) + 90}, {"forward_origin": {}},
                        {"text": ""}):
            relay.remember(dict(msg, **changes))
        self.ctrl.handle(command("/settings"))
        self.ctrl.handle(tap("context:toggle", message(201)))
        relay.remember(msg)
        self.ctrl.handle(command("/offline"))
        relay.remember(msg)
        self.context.remember.assert_not_called()
        self.cloud.translate.assert_not_called()
        self.offline.assert_not_called()

    def test_disappearing_markers_and_forwarded_original_cannot_be_laundered_into_buttons(self):
        for i, properties in enumerate(({"ttl_seconds": 6}, {"is_view_once": True},
                                        {"ephemeral_message_id": 8}, {"forward_origin": {}},
                                        {"external_reply": {}}, {"via_bot": {}})):
            self.ctrl.handle(live(30+i, photo=PHOTO, **properties))
        self.ctrl.handle(live(40, photo=[dict(PHOTO[0], ttl_seconds=10)]))
        self.api.send_media.assert_not_called()
        self.assertIn("self-destructing photo", self.api.send_text.call_args.args[0])
        self.ctrl.handle(tap())
        self.api.download.assert_not_called()

    def test_cache_failure_does_not_lose_claimed_message_or_leak_details(self):
        self.context.remember.side_effect = sqlite3.OperationalError("sensitive")
        with patch("sys.stderr") as error:
            self.ctrl.handle(live(text="Перший"))
            self.assertNotIn("sensitive", str(error.write.call_args_list))
        self.assertIn("Перший", self.api.send_text.call_args.args[0])
        self.ctrl.handle(live(12, text="Другий"))
        self.assertIn("Другий", self.api.send_text.call_args.args[0])
        self.assertIn("Local", self.api.send_text.call_args.args[0])
        self.assertNotIn("sensitive", str(self.api.send_text.call_args))
        self.cloud.translate.assert_called_once()

    def test_scoped_settings_confirmation_cannot_be_replayed(self):
        self.ctrl.handle(command("/offline"))
        self.ctrl.handle(tap("photo:codex", message(201)))
        self.ctrl.handle(command("/offline"))
        self.ctrl.handle(tap("photo:agree", message(202)))
        self.assertFalse(self.ctrl.photos)

    def test_original_text_setting_is_scoped_to_owner_panel_and_survives_restart(self):
        self.ctrl.handle(command("/settings"))
        self.ctrl.handle(tap("context:toggle", message(201)))
        self.ctrl.handle(command("/settings"))
        panel = self.api.send_text.call_args
        self.assertIn("Original text — shown", panel.args[0])
        self.assertIn([("Hide original text", "original:hide")], panel.kwargs["buttons"])
        preferences = self.db.execute("SELECT * FROM preferences").fetchall()
        self.context.reset_mock()
        for event in (tap("original:hide", message(203), who={"id": 42}),
                      tap("original:show", message(203)), tap("original:hide", message(999))):
            self.assertFalse(self.ctrl.handle(event))
        self.assertFalse(self.ctrl.handle(tap("original:hide", message(203)), queued=True))
        self.assertTrue(self.ctrl.handle(tap("original:hide", message(203))))
        panel = self.api.send_text.call_args
        self.assertIn("Original text — hidden", panel.args[0])
        self.assertIn([("Show original text", "original:show")], panel.kwargs["buttons"])
        self.assertFalse(self.ctrl.handle(tap("original:hide", message(202))))
        self.assertEqual(self.db.execute("SELECT * FROM preferences").fetchall(), preferences)
        self.assertFalse(self.context.mock_calls)
        self.assertFalse(self.cloud.mock_calls)
        self.assertFalse(self.local.mock_calls)
        self.offline.assert_not_called()
        self.api.download.assert_not_called()
        self.start()
        self.assertFalse(self.ctrl.handle(tap("original:show", message(204))))
        self.ctrl.handle(live(photo=PHOTO, caption="Привіт"))
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "Friend\nGood day!")
        self.ctrl.handle(tap())
        self.assertEqual(self.api.send_text.call_args.args[0], "Cat")
        self.ctrl.handle(command("/settings"))
        self.assertTrue(self.ctrl.handle(tap("original:show", message(206))))
        self.ctrl.handle(live(12, caption="Привіт", document={}))
        self.assertEqual(self.api.send_text.call_args.args[0], "Friend\nGood day!\n➖➖➖➖➖\nПривіт")

    def test_hidden_original_keeps_only_available_text_and_warning_on_failure(self):
        self.ctrl.handle(command("/settings"))
        self.ctrl.handle(tap("original:hide", message(201)))
        self.cloud.translate.return_value = "Кіт"
        self.ctrl.handle(live(text=" Кіт "))
        self.assertEqual(self.api.send_text.call_args.args[0], "Friend\n Кіт ")
        self.cloud.translate.side_effect = RuntimeError()
        self.offline.return_value = ""
        self.ctrl.handle(live(12, text="Привіт"))
        self.assertEqual(self.api.send_text.call_args.args[0],
                         "Friend\n[Text translation unavailable]\nПривіт")
        self.cloud.photo.return_value = ("Кіт", " ")
        self.ctrl.handle(live(13, photo=PHOTO))
        self.ctrl.handle(tap())
        self.assertEqual(self.api.send_text.call_args.args[0], "Кіт")

    def test_translation_only_keeps_dates_from_mixed_offline_photos(self):
        from t3po.vision import PhotoText
        self.ctrl.local_photo = PhotoText("unused", lambda line: "Delivery")
        self.ctrl.handle(command("/offline"))
        self.ctrl.handle(tap("original:hide", message(201)))
        self.ctrl.handle(live(photo=PHOTO))
        with patch("t3po.vision._read_text", return_value="Доставка\nMonday 14:30"):
            self.assertTrue(self.ctrl.handle(tap()))
        self.assertEqual(self.api.send_text.call_args.args[0], "Delivery\nMonday 14:30")
        self.cloud.photo.assert_not_called()

    def test_unavailable_cached_history_never_reaches_translator(self):
        self.context.previous.side_effect = ValueError("bad encrypted row")
        with patch("sys.stderr"):
            self.ctrl.handle(live(text="Тест"))
        self.assertIn("Local", self.api.send_text.call_args.args[0])
        self.cloud.translate.assert_not_called()

    def test_animation_keeps_translated_caption_and_display_preference(self):
        self.ctrl.handle(command("/settings"))
        self.ctrl.handle(tap("original:hide", message(201)))
        self.ctrl.handle(live(animation={"file_id": "gif"}, caption="Привіт"))
        self.api.send_media.assert_called_once_with("animation", "gif", caption="Friend\nGood day!",
                                                    reply_to=None, silent=False)
        self.cloud.translate.assert_called_once_with("Привіт", [])
        self.cloud.photo.assert_not_called()
        self.api.download.assert_not_called()

    def test_other_eligible_captions_are_text_only(self):
        for n, kind in enumerate(("document", "audio"), 15):
            self.ctrl.handle(live(n, caption="Привіт", **{kind: {"file_id": "not_read"}}))
        self.assertEqual(self.cloud.translate.call_count, 2)
        self.assertEqual(self.api.send_text.call_count, 2)
        self.api.send_media.assert_not_called()
        self.api.download.assert_not_called()
        self.cloud.photo.assert_not_called()

    def telegram_controls(self, *, background=False):
        from types import SimpleNamespace
        from t3po.telegram import Telegram
        from t3po.context import Context
        requests = []
        ids = count(100)
        def post(url, *, json, **options):
            method = url.rsplit("/", 1)[-1]
            requests.append((method, json))
            if method == "getBusinessConnection":
                result = self.api.connection.return_value
            elif method == "answerCallbackQuery":
                result = True
            elif method == "getFile":
                result = {"file_path": "photos/image.jpg", "file_size": 4}
            elif method == "sendMediaGroup":
                self.assertEqual(json["chat_id"], 23)
                self.assertNotIn("business_connection_id", json)
                result = [message(next(ids), media_group_id="copy") for _ in json["media"]]
            else:
                self.assertIn(method, ("sendPhoto", "sendMessage"))
                self.assertEqual(json["chat_id"], 23)
                self.assertNotIn("business_connection_id", json)
                result = message(next(ids))
            return SimpleNamespace(status_code=200, json=lambda: {"ok": True, "result": result})
        session = Mock()
        session.post.side_effect = post
        session.get.return_value = Mock(status_code=200, headers={})
        session.get.return_value.iter_content.return_value = [b"data"]
        api = Telegram("9:fictional", 23, session=session)
        mirror = MediaMirror(self.db, 9, 45, api, Mock())
        context = Context(None, mirror.scope)
        self.addCleanup(context.close)
        controls = Controls(mirror, codex=self.cloud, local_photo=self.local,
                            local_text=self.offline, context=context, background=background)
        self.addCleanup(controls.close)
        return controls, requests, session

    def finish_album(self):
        with patch("t3po.controls.time.monotonic", return_value=time.monotonic() + 2):
            self.ctrl.flush()

    def test_four_album_photos_across_polls_form_one_private_grid_with_selective_ocr(self):
        from t3po.relay import Relay
        controls, requests, session = self.telegram_controls(background=True)
        controls.relay = Relay(controls.mirror, sender=Mock())
        controls.mirror.contact_name = "Example contact"
        with patch("t3po.controls.time.monotonic", return_value=1000) as clock:
            for mid in range(11, 15):
                clock.return_value += 0.4
                photo = [dict(PHOTO[1], file_id=f"file_{mid}")]
                controls.handle(live(mid, photo=photo, media_group_id="source",
                                     caption="First" if mid == 11 else ""))
                controls.flush()
                self.assertTrue(controls.pending)
                self.assertFalse(any(method.startswith("send") for method, _ in requests))
            clock.return_value += 1.1
            controls.flush()
        self.assertFalse(controls.pending)
        posts = [(method, data) for method, data in requests if method.startswith("send")]
        self.assertEqual([method for method, _ in posts], ["sendMediaGroup"])
        self.assertEqual(posts[0][1]["media"], [
            {"type": "photo", "media": "file_11", "caption": "First"},
            {"type": "photo", "media": "file_12"}, {"type": "photo", "media": "file_13"},
            {"type": "photo", "media": "file_14"}])
        self.assertNotIn("reply_markup", posts[0][1])
        self.assertEqual(self.db.execute("SELECT original,private FROM relay_routes ORDER BY original").fetchall(),
                         [(11, 100), (12, 101), (13, 102), (14, 103)])
        self.assertNotIn("source", "\n".join(self.db.iterdump()))
        session.get.assert_not_called()
        self.cloud.photo.assert_not_called()
        requests.clear()
        target = message(102, photo=[dict(PHOTO[1], file_id="file_13")], media_group_id="copy")
        controls.handle(command("/ocr", date=int(time.time()), reply_to_message=target))
        self.assertEqual([name for name, _ in requests], ["getFile", "sendMessage"])
        self.assertEqual(requests[0][1]["file_id"], "file_13")
        self.assertEqual(requests[1][1]["reply_parameters"]["message_id"], 102)
        self.cloud.photo.assert_called_once_with(b"data")
        controls.relay.sender.send.assert_not_called()

    def test_three_album_photos_stay_separate_after_quiet_period(self):
        controls, requests, _ = self.telegram_controls(background=True)
        with patch("t3po.controls.time.monotonic", return_value=100) as clock:
            for mid in range(1, 4):
                controls.handle(live(mid, photo=PHOTO, media_group_id="small"))
            controls.flush()
            self.assertTrue(controls.pending)
            clock.return_value += 1.1
            controls.flush()
        self.assertFalse(controls.pending)
        posts = [(method, data) for method, data in requests if method.startswith("send")]
        self.assertEqual([method for method, _ in posts], ["sendPhoto"] * 3)
        for _, data in posts:
            self.assertNotIn("reply_markup", data)
            self.assertNotIn("caption", data)

    def test_album_photos_across_polls_have_no_buttons_and_only_selected_photo_is_read(self):
        controls, requests, session = self.telegram_controls(background=True)
        controls.mirror.contact_name = "Example contact"
        for mid, file_id in enumerate(("first", "second", "single"), 11):
            extra = {"media_group_id": "album"} if mid < 13 else {}
            if file_id != "second":
                extra["caption"] = file_id
            photo = [PHOTO[0], dict(PHOTO[1], file_id=file_id)]
            controls.handle(live(mid, photo=photo, **extra))
            controls.flush()
        posts = [payload for method, payload in requests if method == "sendPhoto"]
        self.assertEqual([p["photo"] for p in posts], ["first", "second", "single"])
        self.assertEqual(posts[0]["caption"], "first")
        self.assertNotIn("caption", posts[1])
        self.assertEqual(posts[2]["caption"], "Example contact\nsingle")
        self.assertEqual(["reply_markup" in p for p in posts], [False, False, True])
        self.assertFalse(any(method in ("sendMessage", "getFile") for method, _ in requests))
        self.cloud.photo.assert_not_called()
        self.local.photo.assert_not_called()
        session.get.assert_not_called()
        requests.clear()
        target = message(101, photo=[PHOTO[0], dict(PHOTO[1], file_id="second")])
        controls.handle(command("/ocr", date=int(time.time()), reply_to_message=target))
        self.assertEqual([method for method, _ in requests], ["getFile", "sendMessage"])
        self.assertEqual(requests[0][1]["file_id"], "second")
        self.cloud.photo.assert_called_once_with(b"data")
        self.assertEqual(requests[1][1]["reply_parameters"]["message_id"], 101)
        self.assertNotIn("reply_markup", requests[1][1])

    def test_album_captions_keep_translation_and_failure_notice_without_a_sender_line(self):
        self.ctrl.handle(live(photo=PHOTO, media_group_id="album", caption="Добрий день!"))
        self.finish_album()
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "Good day!\n➖➖➖➖➖\nДобрий день!")
        self.cloud.translate.side_effect = RuntimeError()
        self.offline.return_value = ""
        self.ctrl.handle(live(12, photo=PHOTO, media_group_id="album", caption="Привіт"))
        self.finish_album()
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "[Text translation unavailable]\nПривіт")
        self.ctrl.handle(live(13, who=23, photo=PHOTO, media_group_id="other", caption="You\nHello"))
        self.finish_album()
        self.assertEqual(self.api.send_media.call_args.kwargs["caption"], "You\nHello")
        self.api.download.assert_not_called()

    def test_telegram_button_round_trip_and_caption_separation(self):
        controls, requests, session = self.telegram_controls()
        controls.handle(live(photo=PHOTO, caption="Кіт"))
        self.assertEqual([r[0] for r in requests], ["getBusinessConnection", "sendPhoto"])
        self.cloud.translate.assert_called_once_with("Кіт", [])
        self.cloud.photo.assert_not_called()
        session.get.assert_not_called()
        button = requests[-1][1]["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(button["text"], "🔍 Read & translate")
        controls.handle(tap(button["callback_data"]))
        self.assertEqual([r[0] for r in requests[2:]], ["answerCallbackQuery", "getFile", "sendMessage"])
        self.cloud.photo.assert_called_once_with(b"data")
        self.assertEqual(requests[-1][1]["reply_parameters"]["message_id"], 100)
        self.assertIn("Cat", requests[-1][1]["text"])

    def test_unusable_context_file_keeps_listener_offline_and_delivers(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from t3po.context import Context
        with TemporaryDirectory() as directory, patch("sys.stderr") as errors:
            root = Path(directory)
            (root / "context.sqlite3").write_bytes(b"unreadable database")
            (root / "context.sqlite3").chmod(0o600)
            cache = Context(root, self.mirror.scope)
            self.addCleanup(cache.close)
            controls = Controls(self.mirror, codex=self.cloud, local_photo=self.local,
                                local_text=self.offline, context=cache)
            controls.handle(live(text="Привіт"))
            self.assertTrue(controls.cache_failed)
            self.assertNotIn("Привіт", str(errors.write.call_args_list))
            self.assertIn("Local", self.api.send_text.call_args.args[0])
            self.cloud.translate.assert_not_called()

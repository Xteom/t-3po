"""Synthetic private chats only. No real bot, connection, credentials or network."""

import sqlite3
import unittest
from unittest.mock import Mock, call

from t3po.mirror import MediaMirror, paired_owner
from t3po.relay import Relay
from t3po.business import Outgoing, WindowExpired
from t3po.telegram import ConnectionUnavailable, TelegramError, TelegramRateLimit, TelegramRejected


def message(number=77, **values):
    return {"chat": {"id": 23, "type": "private"}, "from": {"id": 23, "is_bot": False},
            "message_id": number, "date": 1001, **values}


def connection(**values):
    return {"id": "slot", "is_enabled": True, "user": {"id": 23, "is_bot": False},
            "user_chat_id": 23, "rights": {"can_reply": True}, **values}


def incoming(number=301, **values):
    return {"chat": {"id": 45, "type": "private"}, "from": {"id": 45, "is_bot": False},
            "business_connection_id": "slot", "message_id": number, "date": 1001, **values}


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        paired_owner(self.db, 9)
        self.db.execute("INSERT INTO pairing VALUES (9,23)")
        self.api = Mock(owner_id=23)
        self.api.connection.return_value = connection()
        self.api.send_text.return_value = 81
        self.mirror = MediaMirror(self.db, 9, 45, self.api, Mock())
        self.mirror._bind_selection()
        self.sender = Mock()
        self.sender.send.return_value = (300, True)
        self.now = 1000
        self.start()

    def start(self):
        self.relay = Relay(self.mirror, sender=self.sender, clock=lambda: self.now)
        self.relay.remember = Mock()

    def activate(self):
        self.relay.set_enabled(True)
        self.now += 2
        self.relay.connection_update(connection())

    def notices(self):
        return " ".join(c.args[0] for c in self.api.send_text.call_args_list)

    def test_disabled_until_enabled_and_confirmed(self):
        self.assertFalse(self.relay.enabled)
        self.assertFalse(self.relay.handle(message(70, text="note")))
        self.relay.set_enabled(True)
        self.now += 2
        self.assertFalse(self.relay.handle(message(71, text="private")))
        self.assertIn("Chat Automation", self.notices())
        self.relay.connection_update(connection())
        self.assertFalse(self.relay.handle(message(71, text="private")))
        self.sender.send.assert_not_called()
        self.assertTrue(self.relay.handle(message(72, text="  hello 🐥  ")))
        self.sender.send.assert_called_once_with("slot", Outgoing("text", "  hello 🐥  "), reply_to=None)
        self.assertNotIn("hello", "\n".join(self.db.iterdump()))
        turn = self.relay.remember.call_args.args[0]
        self.assertEqual((turn["message_id"], turn["chat"]["id"], turn["text"]), (300, 45, "  hello 🐥  "))
        self.start()
        self.assertTrue(self.relay.enabled)
        self.assertFalse(self.relay.handle(message(72, text="  hello 🐥  ")))
        self.relay.set_enabled(False)
        self.start()
        self.assertFalse(self.relay.enabled)
        self.assertFalse(self.relay.handle(message(73, text="closed")))
        self.sender.send.assert_called_once()

    def test_only_paired_owner_fresh_direct_messages(self):
        self.activate()
        for i, patch in enumerate((
                {"from": {"id": 22, "is_bot": False}}, {"from": {"id": 23, "is_bot": True}},
                {"chat": {"type": "group", "id": 23}}, {"chat": {"type": "private", "id": 1}},
                {"date": 999}, {"date": 1000}, {"date": 2000}, {"message_id": True},
                {"business_connection_id": "slot"}, {"sender_chat": {}}, {"via_bot": {}},
                {"sender_business_bot": {}}, {"guest_bot_caller_user": {}}, {"forward_origin": {}},
                {"has_protected_content": True}, {"self_destruct_period_seconds": 5},
                {"external_reply": {}}, {"media_group_id": "album"}, {"is_view_once": True},
                {"text": "q" * 27}, {"text": "private", "entities": [{"type": "spoiler"}]},
                {"text": " /unknown"}, {"text": "🔍"}, {"text": "/start nonce"},
                {"text": "access " + "6"*9 + ":" + "A"*35}, {"text": "/settings"},
                {"text": "status", "entities": [{"type": "bot_command", "offset": 0}]},
                {"text": "example", "edit_date": 1001}, {"reply_to_story": {}},
                {"chat": {"id": 23, "type": "private", "has_protected_content": True}})):
            with self.subTest(i=i):
                self.assertFalse(self.relay.handle({**message(i+1, text="note"), **patch}))
        self.assertFalse(self.relay.handle(message(50, text="queued"), queued=True))
        self.assertFalse(self.relay.handle(message(50, text="queued")))
        self.now += 600
        self.assertFalse(self.relay.handle(message(51, text="stale")))
        self.sender.send.assert_not_called()

    def test_fresh_connection_and_scope_required_even_if_last_seen_valid(self):
        self.activate()
        for i, bad in enumerate(({"rights": {}}, {"rights": {"can_reply": 1}}, {"rights": None},
                                 {"id": "other"}, {"user": {"id": 46}}, {"is_enabled": False},
                                 {"user_chat_id": 24}, {"user": {"id": 23, "is_bot": True}})):
            self.api.connection.return_value = connection(**bad)
            self.assertFalse(self.relay.handle(message(i+1, text="check")))
            self.api.connection.return_value = connection()
            self.relay.connection_update(connection())
        self.api.connection.side_effect = ConnectionUnavailable()
        self.assertFalse(self.relay.handle(message(30, text="lost")))
        self.api.connection.side_effect = None
        self.relay.connection_update(connection())
        self.api.connection.side_effect = TelegramError("sensitive")
        self.assertFalse(self.relay.handle(message(31, text="unavailable")))
        self.assertNotIn("sensitive", self.notices())
        self.assertIn("Reply", self.notices())
        self.api.connection.side_effect = None
        self.relay.connection_update(connection(is_enabled=False))
        self.assertFalse(self.relay.handle(message(32, text="revoked")))
        self.sender.send.assert_not_called()

    def test_connection_update_cannot_bind_another_owner(self):
        self.relay.set_enabled(True)
        self.now += 2
        self.relay.connection_update(connection(user={"id": 999}))
        self.relay.connection_update(connection(user_chat_id=999))
        self.assertFalse(self.relay.handle(message(text="hello")))
        self.sender.send.assert_not_called()

    def test_verified_live_copy_learns_connection_and_links_both_ways(self):
        self.relay.set_enabled(True)
        self.now += 2
        self.assertTrue(self.mirror.live({"business_message": incoming(text="hello")}, render=lambda _: "hello"))
        self.start()
        parent = message(81, **{"from": {"id": 9, "is_bot": True}})
        self.assertTrue(self.relay.handle(message(text="reply", reply_to_message=parent)))
        self.sender.send.assert_called_once_with("slot", Outgoing("text", "reply"), reply_to=301)
        self.assertEqual(self.mirror._lookup(300), 77)
        self.assertFalse(self.mirror.live({"business_message": incoming(300, text="reply",
                         **{"from": {"id": 23, "is_bot": False}})}, render=lambda _: "copy"))
        self.api.send_text.return_value = 82
        self.mirror.live({"business_message": incoming(302, text="again", reply_to_message=incoming(300))},
                         render=lambda _: "again")
        self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 77)
        self.sender.send.return_value = (303, True)
        self.assertTrue(self.relay.handle(message(78, text="also", reply_to_message=message(77))))
        self.assertEqual(self.sender.send.call_args.kwargs["reply_to"], 300)

    def test_replies_to_missing_legacy_wrong_or_deleted_messages_never_become_new_posts(self):
        self.activate()
        self.db.execute("INSERT INTO media VALUES (9,23,45,130,90,1)")
        bot = {"from": {"id": 9, "is_bot": True}}
        self.mirror.live({"business_message": incoming(text="hi")}, render=lambda _: "hi")
        parents = [message(90, **bot), message(99), message(81), None, {},
                   message(81, chat={"id": 12, "type": "private"}, **bot)]
        for i, parent in enumerate(parents):
            self.assertFalse(self.relay.handle(message(i+1, text="response", reply_to_message=parent)))
        self.relay.deleted([301])
        self.start()
        self.assertFalse(self.relay.handle(message(10, text="response", reply_to_message=message(81, **bot))))
        self.assertIn("reply", self.notices().lower())
        self.sender.send.assert_not_called()

    def test_lost_reply_link_reports_delivery_without_repeating(self):
        self.activate()
        self.relay.handle(message(65, text="first"))
        self.sender.send.return_value = (304, False)
        reply = message(66, text="second", reply_to_message=message(65))
        self.assertTrue(self.relay.handle(reply))
        self.assertIn("without", self.notices())
        self.assertFalse(self.relay.handle(reply))
        self.assertEqual(self.sender.send.call_count, 2)

    def test_confirmed_and_uncertain_failures_never_retry_when_permission_returns(self):
        self.activate()
        for i, (error, notice) in enumerate(((TelegramError("secret"), "unconfirmed"),
                                             (TelegramRateLimit(2), "rate limit"),
                                             (TelegramRejected(403), "rejected"),
                                             (WindowExpired(400), "24 hours"))):
            self.sender.send.side_effect = error
            msg = message(50+i, text="do not retry")
            self.assertFalse(self.relay.handle(msg))
            self.assertIn(notice, self.api.send_text.call_args.args[0])
            self.assertEqual(self.api.send_text.call_args.kwargs["reply_to"], 50+i)
            self.sender.send.side_effect = None
            self.start()
            self.relay.connection_update(connection())
            self.assertFalse(self.relay.handle(msg))
        self.assertNotIn("secret", self.notices())
        self.assertEqual(self.sender.send.call_count, 4)

    def test_edit_only_confirmed_matching_kind_once_never_new_or_after_reactivation(self):
        self.activate()
        msg = message(text="hello")
        edit = message(text="corrected", edit_date=1002)
        self.assertFalse(self.relay.handle(edit, edited=True))
        self.assertTrue(self.relay.handle(msg))
        self.assertFalse(self.relay.handle(edit, edited=True, queued=True))
        self.assertFalse(self.relay.handle(edit, edited=True))
        self.now += 1
        edit["edit_date"] = self.now
        self.assertTrue(self.relay.handle(edit, edited=True))
        self.assertFalse(self.relay.handle(edit, edited=True))
        self.sender.edit.assert_called_once_with("slot", 300, Outgoing("text", "corrected"))
        self.now += 1
        self.assertFalse(self.relay.handle(message(voice={"file_id": "A"}, edit_date=self.now), edited=True))
        self.relay.set_enabled(False)
        self.relay.set_enabled(True)
        self.now += 1
        self.assertFalse(self.relay.handle({**edit, "edit_date": self.now}, edited=True))
        self.sender.edit.assert_called_once()
        self.sender.send.assert_called_once()

    def test_single_media_uses_only_the_file_id_and_caption(self):
        self.activate()
        for i, kind in enumerate(("photo", "audio", "voice", "video", "video_note", "document",
                                  "animation", "sticker")):
            media = {"file_id": "abc_file"}
            if kind == "photo":
                media = [dict(media, width=20, height=30), {"file_id": "small", "width": 2, "height": 3}]
            fields = {kind: media}
            if kind == "animation":
                fields["document"] = media
            caption = "" if kind in ("video_note", "sticker") else "raw caption"
            self.sender.send.return_value = (300+i, True)
            self.assertTrue(self.relay.handle(message(i+1, **fields, caption=caption)))
            self.assertEqual(self.sender.send.call_args, call("slot", Outgoing(kind, caption, "abc_file"),
                                                              reply_to=None))
        self.api.download.assert_not_called()
        self.assertNotIn("abc_file", "\n".join(self.db.iterdump()))
        self.assertTrue(self.relay.handle(message(3, voice={"file_id": "abc_file"},
                                                  caption="updated", edit_date=1002), edited=True))
        self.sender.edit.assert_called_once_with("slot", 302, Outgoing("voice", "updated", "abc_file"))

    def test_malformed_or_grouped_media_and_unsupported_actions_stay_private(self):
        self.activate()
        for i, values in enumerate(({"photo": []}, {"has_media_spoiler": True, "video": {"file_id": "X"}}, {"voice": {"file_id": "x", "ttl_seconds": 3}},
                                    {"document": {"file_id": "https://example.org/file"}},
                                    {"video": {"file_id": "v"}, "media_group_id": "album"},
                                    {"contact": {}}, {"location": {}}, {"poll": {}},
                                    {"video": {"file_id": "V"}, "voice": {"file_id": "A"}},
                                    {"voice": {"file_id": "F"}, "caption": "/start secret"})):
            self.assertFalse(self.relay.handle(message(i+1, **values)))
        self.assertIn("not sent", self.notices())
        self.sender.send.assert_not_called()

    def test_status_refreshes_permission_even_after_a_missed_update(self):
        self.activate()
        self.assertIn("permission granted", self.relay.status())
        self.api.connection.return_value = connection(rights={})
        self.assertIn("Reply to Messages", self.relay.status())
        self.api.connection.side_effect = TelegramError("private details")
        self.assertIn("unavailable", self.relay.status())
        self.sender.send.assert_not_called()

    def test_stop_before_first_live_message_does_not_require_binding(self):
        self.db.execute("DELETE FROM selected_chat")
        self.relay.set_enabled(False)
        self.assertFalse(self.relay.enabled)
        self.assertFalse(self.relay.set_enabled(True))
        self.assertFalse(self.relay.enabled)
        self.assertEqual(self.db.execute("SELECT count(*) FROM selected_chat").fetchone()[0], 0)

    def test_edit_failure_is_private_and_never_sends_again(self):
        self.activate()
        self.relay.handle(message(text="draft"))
        self.sender.edit.side_effect = TelegramRejected(403)
        update = message(text="changed", edit_date=1002)
        self.assertFalse(self.relay.handle(update, edited=True))
        self.assertIn("Edit not sent", self.notices())
        self.assertFalse(self.relay.handle(update, edited=True))
        self.sender.edit.assert_called_once()
        self.sender.send.assert_called_once()

    def test_listener_to_http_end_to_end_and_private_stop(self):
        from types import SimpleNamespace
        from t3po.controls import Controls
        from t3po.telegram import Telegram

        session = Mock()
        requests = []
        def post(url, *, json, **kwargs):
            method = url.rsplit("/", 1)[-1]
            requests.append((method, json))
            if method == "getBusinessConnection":
                result = connection()
            elif json.get("business_connection_id"):
                self.assertEqual(json["business_connection_id"], "slot")
                self.assertEqual(json["chat_id"], 45)
                self.assertNotIn("reply_markup", json)
                result = incoming(309, reply_to_message=incoming(301))
            else:
                self.assertEqual(json["chat_id"], 23)
                result = message(120 + len(requests))
            return SimpleNamespace(status_code=200, json=lambda: {"ok": True, "result": result})

        session.post.side_effect = post
        api = Telegram("9:example", 23, session=session)
        mirror = MediaMirror(self.db, 9, 45, api, Mock())
        relay = Relay(mirror, clock=lambda: self.now)
        relay.set_enabled(True)
        self.now += 2
        controls = Controls(mirror, relay=relay, codex=Mock(), local_photo=Mock(),
                            local_text=Mock(), context=Mock(persistent=False))
        controls.handle({"business_connection": connection()}, queued=True)
        controls.handle({"message": message(50, text="before startup")}, queued=True)
        controls.handle({"message": message(51, text="/settings")})
        controls.handle({"business_message": incoming(text="new")})
        parent = message(120 + len(requests), **{"from": {"id": 9, "is_bot": True}})
        controls.handle({"message": message(52, text="exact", reply_to_message=parent)})
        controls.handle({"message": message(53, text="/stop")})
        controls.handle({"message": message(54, text="after stop")})
        outgoing = [(method, data) for method, data in requests if data.get("chat_id") == 45]
        self.assertEqual(outgoing, [("sendMessage", {
            "business_connection_id": "slot", "chat_id": 45, "text": "exact",
            "reply_parameters": {"message_id": 301}, "link_preview_options": {"is_disabled": True}})])
        self.assertFalse(relay.enabled)
        self.assertIn("permission granted", next(data["text"] for _, data in requests
                                                if "reply_markup" in data))
        session.get.assert_not_called()

    def test_automated_and_unresolved_replies_cannot_be_sent_as_ordinary_text(self):
        self.activate()
        for i, fields in enumerate(({"is_from_offline": True}, {"quote": {"text": "elsewhere"}},
                                    {"reply_to_checklist_task_id": 7}, {"reply_to_poll_option_id": "A"})):
            self.assertFalse(self.relay.handle(message(100+i, text="previously scheduled", **fields)))
        self.assertFalse(self.relay.handle(message(200, live_photo={"file_id": "X"},
                         photo=[{"width": 100, "height": 100, "file_id": "Y"}])))
        self.sender.send.assert_not_called()

    def test_slow_check_or_deactivation_during_lookup_cannot_release_a_send(self):
        self.activate()
        def slow(key):
            self.now += 310
            return connection()
        self.api.connection.side_effect = slow
        self.assertFalse(self.relay.handle(message(text="stale")))
        def stop(key):
            self.relay.set_enabled(False)
            return connection()
        self.api.connection.side_effect = stop
        self.assertFalse(self.relay.handle(message(98, date=self.now, text="stopped")))
        self.sender.send.assert_not_called()

    def test_confirmed_edit_discards_previous_context_even_without_an_echo(self):
        self.activate()
        self.relay.discard = Mock()
        self.relay.handle(message(text="before"))
        self.relay.handle(message(text="after", edit_date=1002), edited=True)
        self.relay.discard.assert_called_once_with("slot", [300])

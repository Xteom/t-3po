"""Exercise the business sender with a fictional paired bot and a simulated HTTP session."""

import unittest
from unittest.mock import Mock

from t3po import business
from t3po.telegram import Telegram, TelegramError, TelegramRateLimit, TelegramRejected


TOKEN = "9:fictional"
OWNER, FRIEND, MESSAGE, PARENT = 23, 45, 91, 67
CONNECTION = "connection-id="
DEST = {"business_connection_id": CONNECTION, "chat_id": FRIEND}
CHAT = {"type": "private", "id": FRIEND}
SENT = {"business_connection_id": CONNECTION, "chat": CHAT, "message_id": MESSAGE}
PREVIEW = {"link_preview_options": {"is_disabled": True}}


class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock(spec=["post", "get"])
        self.api = Telegram(TOKEN, OWNER, session=self.session)
        self.sender = business.BusinessSender(self.api, FRIEND)
        self.reply(SENT)

    def reply(self, result):
        self.session.post.return_value.status_code = 200
        self.session.post.return_value.json.return_value = {"ok": True, "result": result}

    def check_request(self, method, payload):
        self.session.post.assert_called_once_with(
            f"https://api.telegram.org/bot{TOKEN}/{method}", json={**DEST, **payload},
            allow_redirects=False, timeout=(10, 60))
        self.session.get.assert_not_called()
        self.session.post.reset_mock()

    def test_send_preserves_exact_text(self):
        text = "Hello 👋\n<b>https://example.org</b>"
        self.assertEqual(self.sender.send(CONNECTION, business.Outgoing("text", text)),
                         (MESSAGE, True))
        self.check_request("sendMessage", {"text": text, **PREVIEW})

    def test_send_reuses_file_ids(self):
        for kind, method in [("photo", "sendPhoto"), ("voice", "sendVoice"),
                             ("audio", "sendAudio"), ("video", "sendVideo"),
                             ("video_note", "sendVideoNote"), ("document", "sendDocument"),
                             ("animation", "sendAnimation"), ("sticker", "sendSticker")]:
            with self.subTest(kind=kind):
                caption = "" if kind in ("sticker", "video_note") else "Original 📝\ncaption"
                content = business.Outgoing(kind, caption, "telegram-file_id")
                self.assertEqual(self.sender.send(CONNECTION, content), (MESSAGE, True))
                self.check_request(method, {kind: "telegram-file_id",
                                            **({"caption": caption} if caption else {})})

    def test_reply_confirmation_is_scoped_to_the_target(self):
        parent = {"chat": CHAT, "message_id": PARENT}
        for fields, attached in [
            ({"reply_to_message": parent}, True),
            ({"reply_to_message": {**parent, "business_connection_id": CONNECTION}}, True),
            ({}, False), ({"external_reply": parent}, False),
            ({"reply_to_message": {**parent, "message_id": PARENT + 1}}, False),
            ({"reply_to_message": {**parent, "chat": {"type": "private", "id": OWNER}}}, False),
            ({"reply_to_message": {**parent, "business_connection_id": "old"}}, False),
        ]:
            with self.subTest(fields=fields):
                self.reply({**SENT, **fields})
                self.assertEqual(self.sender.send(CONNECTION, business.Outgoing("photo", "", "id"),
                                                  reply_to=PARENT), (MESSAGE, attached))
                self.check_request("sendPhoto", {"photo": "id", "reply_parameters": {"message_id": PARENT}})

    def test_edit_changes_only_text_or_caption(self):
        for content, method, fields in [
            (business.Outgoing("text", "new text"), "editMessageText", {"text": "new text", **PREVIEW}),
            (business.Outgoing("photo", "new caption", "id"), "editMessageCaption", {"caption": "new caption"}),
            (business.Outgoing("audio", ""), "editMessageCaption", {"caption": ""}),
        ]:
            with self.subTest(content=content):
                self.assertIsNone(self.sender.edit(CONNECTION, MESSAGE, content))
                self.check_request(method, {"message_id": MESSAGE, **fields})

    def test_rejects_unconfirmed_delivery_and_edits(self):
        content = business.Outgoing("text", "hello")
        for result in [
            None, True, {}, {**SENT, "business_connection_id": "wrong"}, {**SENT, "message_id": True},
            {**SENT, "message_id": 0}, {**SENT, "chat": {**CHAT, "type": "group"}},
            {**SENT, "chat": {**CHAT, "id": OWNER}}, {"chat": CHAT, "message_id": MESSAGE},
        ]:
            with self.subTest(result=result):
                self.reply(result)
                with self.assertRaises(TelegramError):
                    self.sender.send(CONNECTION, content)
                with self.assertRaises(TelegramError):
                    self.sender.edit(CONNECTION, MESSAGE, content)
                self.assertEqual(self.session.post.call_count, 2)
                self.session.post.reset_mock()
        self.reply({**SENT, "message_id": MESSAGE + 1})
        with self.assertRaises(TelegramError):
            self.sender.edit(CONNECTION, MESSAGE, content)
        self.session.post.assert_called_once()

    def test_rejects_unsafe_requests_before_http(self):
        for friend in (True, OWNER, -2, 0, None, "@other"):
            with self.subTest(friend=friend), self.assertRaises(TelegramError):
                business.BusinessSender(self.api, friend)
        with self.assertRaises(TelegramError):
            business.BusinessSender(Telegram(TOKEN, session=self.session), FRIEND)
        for content in [
            {}, business.Outgoing("sendPoll"), business.Outgoing("text", ""),
            business.Outgoing("text", "text", "file"), business.Outgoing("text", "x" * 4097),
            business.Outgoing("text", "\ud800"), business.Outgoing("text", {"chat_id": OWNER}),
            business.Outgoing("photo", "x" * 1025, "file"), business.Outgoing("photo"),
            business.Outgoing("voice", "", "https://example.org/voice"),
            business.Outgoing("audio", "", "attach://file"), business.Outgoing("document", "", b"file"),
            business.Outgoing("video_note", "caption", "id"), business.Outgoing("sticker", "caption", "id"),
        ]:
            with self.subTest(content=content), self.assertRaises(TelegramError):
                self.sender.send(CONNECTION, content)
        for value in (True, -2, 0, "45"):
            with self.subTest(value=value), self.assertRaises(TelegramError):
                self.sender.send(CONNECTION, business.Outgoing("text", "hello"), reply_to=value)
            with self.subTest(value=value), self.assertRaises(TelegramError):
                self.sender.edit(CONNECTION, value, business.Outgoing("text", "hello"))
        for value in (None, "", "id\n", {"chat_id": OWNER}):
            with self.subTest(value=value), self.assertRaises(TelegramError):
                self.sender.send(value, business.Outgoing("text", "hello"))
        for kind in ("video_note", "sticker", "poll"):
            with self.subTest(kind=kind), self.assertRaises(TelegramError):
                self.sender.edit(CONNECTION, MESSAGE, business.Outgoing(kind, "", "id"))
        self.session.post.assert_not_called()

    def test_only_confirmed_specific_business_rejections_mean_expiry(self):
        error = {"ok": False, "error_code": 400, "description": "Bad Request: BUSINESS_PEER_USAGE_MISSING"}
        for status, body, expected in [
            (400, error, business.WindowExpired),
            (400, {**error, "description": "BUSINESS_PEER_USAGE_MISSING"}, business.WindowExpired),
            (400, {**error, "description": "Bad Request: BUSINESS_PEER_INVALID"}, TelegramRejected),
            (400, {**error, "description": "BUSINESS_PEER_USAGE_MISSING?"}, TelegramRejected),
            (400, {**error, "description": TOKEN}, TelegramRejected),
            (403, {**error, "error_code": 403}, TelegramRejected),
            (400, {**error, "result": SENT}, TelegramError),
            (500, error, TelegramError),
            (429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 1}}, TelegramRateLimit),
        ]:
            with self.subTest(status=status, body=body):
                response = self.session.post.return_value
                response.status_code = status
                response.json.return_value = body
                with self.assertRaises(TelegramError) as failure:
                    self.sender.send(CONNECTION, business.Outgoing("text", "hello"))
                self.assertIs(type(failure.exception), expected)
                self.assertNotIn(TOKEN, repr(failure.exception))
                self.session.post.assert_called_once()
                self.session.post.reset_mock()

    def test_uncertain_send_is_sanitized_and_never_retried(self):
        self.session.post.side_effect = OSError(TOKEN)
        with self.assertRaises(TelegramError) as failure:
            self.sender.send(CONNECTION, business.Outgoing("text", "hello"))
        self.assertIs(type(failure.exception), TelegramError)
        self.assertNotIn(TOKEN, repr(failure.exception))
        self.session.post.assert_called_once()

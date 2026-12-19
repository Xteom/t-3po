import json
import traceback
import unittest
from unittest.mock import Mock, patch

from t3po.telegram import Telegram, TelegramError, TelegramRateLimit, TelegramRejected


TOKEN = "123:fake_token"
API = f"https://api.telegram.org/bot{TOKEN}/"
FILE_API = f"https://api.telegram.org/file/bot{TOKEN}/"
OWNER = 1234
SENT = {"chat": {"id": OWNER, "type": "private"}, "message_id": 37}
PHOTO_KEYBOARD = {"inline_keyboard": [[{"text": "🔍 Read & translate", "callback_data": "photo:read"}]]}


def response(result=None, *, status=200, body=None):
    reply = Mock(status_code=status, headers={})
    reply.json.return_value = body if body is not None else {"ok": True, "result": result}
    return reply


class TelegramTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock(spec=["post", "get"])
        self.bot = Telegram(TOKEN, OWNER, session=self.session)

    def check_post(self, method):
        args, kwargs = self.session.post.call_args
        self.assertEqual(args, (API + method,))
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertTrue(all(0 < t <= 120 for t in kwargs["timeout"]))
        return kwargs

    def test_default_session_ignores_proxy_and_netrc_settings(self):
        requests = Mock()
        with patch.dict("sys.modules", {"requests": requests}):
            Telegram(TOKEN, OWNER)
        self.assertIs(requests.Session.return_value.trust_env, False)

    def test_supplied_http_session_also_ignores_environment_credentials(self):
        session = Mock(trust_env=True)
        Telegram(TOKEN, OWNER, session=session)
        self.assertIs(session.trust_env, False)

    def test_rejects_bad_inputs_before_http(self):
        calls = [
            lambda: self.bot.updates(True),
            lambda: self.bot.connection(None),
            lambda: self.bot.connection(""),
            lambda: self.bot.send_text({"chat_id": 2345}),
            lambda: self.bot.send_text("text", reply_to=2, allow_sending_without_reply=1),
            lambda: self.bot.send_media([], "id"),
            lambda: self.bot.send_media("voice", "id", caption=[]),
            lambda: self.bot.send_media("video", "id", silent="false"),
            lambda: self.bot.send_media("photo", "id", photo_button="false"),
        ]
        for call in calls:
            with self.subTest(call=call), self.assertRaises(TelegramError):
                call()
        self.session.post.assert_not_called()

    def test_transport_rejects_foreign_destinations_and_unlisted_methods(self):
        for method, payload in [
            ("sendMessage", {"chat_id": 444}),
            ("sendMessage", {"chat_id": OWNER, "business_connection_id": "other"}),
            ("sendPhoto", {"ephemeral_message_parameters": {"receiver_user_id": 444}}),
            ("sendMediaGroup", {"business_connection_id": "other"}),
            ("sendMediaGroup", {"chat_id": 444}),
            ("forwardMessage", {"chat_id": OWNER}),
            ("sendAudio", {"business_connection_id": "other"}),
            ("editMessageText", {"message_id": 3}),
            ("editMessageCaption", {"message_id": 3}),
            ("../other", {}),
        ]:
            with self.subTest(method=method), self.assertRaises(TelegramError):
                self.bot._post(method, payload)
        for field in ("chat_id", "business_connection_id"):
            with self.subTest(field=field), self.assertRaises(TelegramError):
                self.bot._post("sendPhoto", {}, files={field: (None, "444")})
        self.session.post.assert_not_called()

    def test_pairing_can_only_identify_bot_and_poll(self):
        bot = Telegram(TOKEN, session=self.session)
        self.session.post.return_value = response({"id": 123, "is_bot": True})
        self.assertEqual(bot.bot_id(), 123)
        self.check_post("getMe")
        self.session.post.return_value = response([])
        self.assertEqual(bot.updates(None), [])
        self.assertEqual(self.check_post("getUpdates")["json"], {
            "timeout": 25,
            "allowed_updates": ["message", "edited_message", "business_message", "business_connection",
                                "callback_query", "edited_business_message", "deleted_business_messages"],
        })
        for method, args in [(bot.send_text, ("test",)), (bot.send_media, ("voice", "id")),
                             (bot.download, ("id",)), (bot.connection, ("connection",)),
                             (bot.answer_callback, ("id", "Reading…"))]:
            with self.subTest(method=method.__name__), self.assertRaises(TelegramError):
                method(*args)
        self.assertEqual(self.session.post.call_count, 2)
        self.session.get.assert_not_called()

    def test_rejects_unsafe_tokens_and_non_user_destinations(self):
        self.assertEqual(self.bot.owner_id, OWNER)
        with self.assertRaises(AttributeError):
            self.bot.owner_id = 444
        for token in ("", None, "123:secret/path", "123:secret?x", "123:secret#x", "123:a\n"):
            with self.subTest(token=token), self.assertRaises(TelegramError):
                Telegram(token, OWNER, session=self.session)
        for owner in (0, -100123, True, "@target", 2.5):
            with self.subTest(owner=owner), self.assertRaises(TelegramError):
                Telegram(TOKEN, owner, session=self.session)

    def test_limited_poll_respects_available_capacity(self):
        self.bot.update_limit = 1
        self.session.post.return_value = response([{"update_id": 1}])
        self.assertEqual(self.bot.updates(None), [{"update_id": 1}])
        self.assertEqual(self.check_post("getUpdates")["json"]["limit"], 1)
        self.session.post.return_value = response([{"update_id": 1}, {"update_id": 2}])
        with self.assertRaises(TelegramError):
            self.bot.updates(None)

    def test_polls_with_offset_and_longer_read_timeout(self):
        updates = [{"update_id": 324, "business_message": {}},
                   {"update_id": 325, "callback_query": {}},
                   {"update_id": 326, "edited_business_message": {}},
                   {"update_id": 327, "deleted_business_messages": {}}]
        self.session.post.return_value = response(updates)
        self.assertEqual(self.bot.updates(323, timeout=40), updates)
        request = self.check_post("getUpdates")
        self.assertEqual(request["json"]["offset"], 323)
        self.assertEqual(request["json"]["timeout"], 40)
        self.assertEqual(set(request["json"]["allowed_updates"]), {
            "message", "edited_message", "business_message", "business_connection", "callback_query",
            "edited_business_message", "deleted_business_messages",
        })
        self.assertGreater(request["timeout"][1], 40)
        for timeout in (-1, 86400, True):
            with self.subTest(timeout=timeout), self.assertRaises(TelegramError):
                self.bot.updates(None, timeout=timeout)
        self.assertEqual(self.session.post.call_count, 1)

    def test_looks_up_only_the_requested_connection(self):
        result = {"id": "requested", "user": {"id": OWNER}, "is_enabled": True}
        self.session.post.return_value = response(result)
        self.assertEqual(self.bot.connection("requested"), result)
        self.assertEqual(self.check_post("getBusinessConnection")["json"],
                         {"business_connection_id": "requested"})
        with self.assertRaises(TelegramError):
            self.bot.connection("other")

    def test_only_permanent_connection_rejections_are_skippable(self):
        from t3po.telegram import ConnectionUnavailable
        for code in (400, 403, 404, 500):
            self.session.post.return_value = response(
                status=code, body={"ok": False, "error_code": code})
            with self.assertRaises(TelegramError) as error:
                self.bot.connection("old")
            self.assertEqual(isinstance(error.exception, ConnectionUnavailable), code != 500)

    def test_rejects_unexpected_response_shapes(self):
        for method, args, result in [
            (self.bot.bot_id, (), {"id": 123, "is_bot": False}),
            (self.bot.bot_id, (), {"id": True, "is_bot": True}),
            (self.bot.bot_id, (), []),
            (self.bot.connection, ("id",), None),
            (self.bot.updates, (None,), {}),
            (self.bot.updates, (None,), [1]),
            (self.bot.updates, (None,), [{"update_id": True}]),
        ]:
            self.session.post.return_value = response(result)
            with self.subTest(result=result), self.assertRaises(TelegramError):
                method(*args)

    def test_transport_errors_do_not_disclose_content_or_retry(self):
        message = "private-data"
        self.session.post.side_effect = OSError(API + "sendMessage?text=" + message)
        try:
            self.bot.send_text(message)
        except TelegramError:
            failure = traceback.format_exc()
            self.assertNotIn(TOKEN, failure)
            self.assertNotIn(message, failure)
        else:
            self.fail("Uncertain send accepted")
        self.session.post.assert_called_once()

    def test_only_explicit_telegram_throttling_supplies_retry_delay(self):
        body = {"ok": False, "error_code": 429, "description": TOKEN,
                "parameters": {"retry_after": 8}}
        self.session.post.return_value = response(status=429, body=body)
        with self.assertRaises(TelegramRateLimit) as failure:
            self.bot.send_text("test")
        self.assertEqual(failure.exception.retry_after, 8)
        self.assertNotIn(TOKEN, str(failure.exception))
        self.session.post.assert_called_once()
        for status, data in [
            (500, body), (429, {**body, "ok": True}), (429, {**body, "error_code": 400}),
            (429, {**body, "parameters": None}),
            (429, {**body, "parameters": {"retry_after": True}}),
            (429, {**body, "parameters": {"retry_after": 0}}),
            (302, {"ok": True, "result": SENT}), (200, {"ok": False, "description": TOKEN}),
            (200, {"ok": 1, "result": SENT}), (200, {"ok": True}), (200, []),
        ]:
            self.session.post.return_value = response(status=status, body=data)
            with self.subTest(status=status, data=data), self.assertRaises(TelegramError) as error:
                self.bot.send_text("test")
            self.assertNotIsInstance(error.exception, TelegramRateLimit)
            self.assertNotIn(TOKEN, str(error.exception))
        self.session.post.return_value.json.side_effect = ValueError(TOKEN)
        with self.assertRaises(TelegramError) as error:
            self.bot.bot_id()
        self.assertNotIn(TOKEN, str(error.exception))

    def test_confirmed_send_rejection_exposes_only_numeric_code(self):
        for status in (400, 401, 403, 404, 413):
            self.session.post.return_value = response(
                status=status, body={"ok": False, "error_code": status, "description": TOKEN})
            with self.subTest(status=status):
                with self.assertRaises(TelegramRejected) as failure:
                    self.bot.send_media("photo", b"private", silent=True)
                self.assertEqual(vars(failure.exception), {"code": status})
                self.assertNotIn(TOKEN, repr(failure.exception))
        self.assertEqual(self.session.post.call_count, 5)

    def test_malformed_errors_redirects_and_transient_failures_stay_unconfirmed(self):
        rejected = {"ok": False, "error_code": 400}
        for status, body in [
            (400, {}), (400, {**rejected, "ok": 0}), (400, {**rejected, "error_code": 400.0}),
            (400, {**rejected, "description": {}}), (400, {**rejected, "result": SENT}),
            (400, {**rejected, "parameters": {"retry_after": 2}}),
            (403, rejected), (307, {"ok": True, "result": SENT}),
            (200, {"ok": True, "result": SENT, "error_code": 400}),
            (200, {"ok": True, "result": SENT, "parameters": {"retry_after": 8}}),
            (408, {"ok": False, "error_code": 408}), (500, {"ok": False, "error_code": 500}),
            (429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 2},
                   "result": SENT}),
        ]:
            self.session.post.return_value = response(status=status, body=body)
            with self.subTest(status=status, body=body):
                with self.assertRaises(TelegramError) as failure:
                    self.bot.send_text("test")
                self.assertIs(type(failure.exception), TelegramError)
        self.session.post.return_value = response(status=400, body=rejected)
        with self.assertRaises(TelegramError) as failure:
            self.bot.bot_id()
        self.assertIs(type(failure.exception), TelegramError)

    def test_text_is_plain_private_and_without_previews(self):
        self.session.post.return_value = response(SENT)
        text = "/start <b>https://example.org</b>"
        self.assertEqual(self.bot.send_text(text, reply_to=21, silent=True), 37)
        self.assertEqual(self.check_post("sendMessage")["json"], {
            "chat_id": OWNER, "text": text, "disable_notification": True,
            "link_preview_options": {"is_disabled": True},
            "reply_parameters": {"message_id": 21},
        })

    def test_text_accepts_callback_buttons_only(self):
        self.session.post.return_value = response(SENT)
        self.assertEqual(self.bot.send_text(
            "Choose", buttons=[[("Offline", "text:offline")], [("Codex", "text:codex")]]), 37)
        self.assertEqual(self.check_post("sendMessage")["json"], {
            "chat_id": OWNER, "text": "Choose", "disable_notification": False,
            "link_preview_options": {"is_disabled": True},
            "reply_markup": {"inline_keyboard": [
                [{"text": "Offline", "callback_data": "text:offline"}],
                [{"text": "Codex", "callback_data": "text:codex"}],
            ]},
        })

    def test_rejects_invalid_callback_buttons_before_sending(self):
        for buttons in (
            {"inline_keyboard": [[{"text": "URL", "url": "https://example.org"}]]},
            [[{"text": "URL", "url": "https://example.org"}]], [["ab"]],
            [[("Text", "")]], [[("", "id")]], [[("Text", 123)]],
            [[("Text", "😺" * 17)]], [[("Text", "\ud800")]],
        ):
            with self.subTest(buttons=buttons), self.assertRaises(TelegramError):
                self.bot.send_text("Choose", buttons=buttons)
        self.session.post.assert_not_called()

    def test_acknowledges_callback_without_a_destination(self):
        self.session.post.return_value = response(True)
        self.assertIsNone(self.bot.answer_callback("id", "Reading…"))
        self.assertEqual(self.check_post("answerCallbackQuery")["json"], {
            "callback_query_id": "id", "text": "Reading…",
        })
        for result in (False, 1, None):
            self.session.post.return_value = response(result)
            with self.subTest(result=result), self.assertRaises(TelegramError):
                self.bot.answer_callback("id", "Reading…")
        self.assertEqual(self.session.post.call_count, 4)

    def test_rejects_invalid_callback_answers_and_destination_overrides(self):
        for query, text in (("", "Text"), (None, "Text"), ("id", {}), ("id", "x" * 201)):
            with self.subTest(query=query, text=text), self.assertRaises(TelegramError):
                self.bot.answer_callback(query, text)
        with self.assertRaises(TelegramError):
            self.bot._post("answerCallbackQuery", {"callback_query_id": "id", "text": "Reading…", "chat_id": OWNER})
        self.session.post.assert_not_called()

    def test_history_text_can_survive_a_deleted_parent_without_resending(self):
        self.session.post.return_value = response(SENT)
        text = "/start https://example.org"
        self.assertEqual(self.bot.send_text(
            text, reply_to=21, silent=True, allow_sending_without_reply=True), 37)
        self.assertEqual(self.check_post("sendMessage")["json"], {
            "chat_id": OWNER, "text": text, "disable_notification": True,
            "link_preview_options": {"is_disabled": True},
            "reply_parameters": {"message_id": 21, "allow_sending_without_reply": True},
        })
        self.session.post.assert_called_once()

    def test_refuses_unverified_send_results(self):
        for result in [
            None, {}, {**SENT, "chat": None}, {**SENT, "message_id": 0},
            {**SENT, "message_id": True}, {**SENT, "business_connection_id": "unexpected"},
            {**SENT, "chat": {"id": OWNER, "type": "group"}},
            {**SENT, "chat": {"id": 999, "type": "private"}},
        ]:
            self.session.post.return_value = response(result)
            with self.subTest(result=result), self.assertRaises(TelegramError):
                self.bot.send_text("test")

    def test_rejects_invalid_or_cross_chat_replies_before_sending(self):
        for value in (True, 0, -1, "1", {"message_id": 1, "chat_id": 987}):
            with self.subTest(value=value), self.assertRaises(TelegramError):
                self.bot.send_text("test", reply_to=value)
        self.session.post.assert_not_called()

    def test_album_sends_file_ids_in_order_to_owner_with_one_reply(self):
        ids = [37, 41, 42, 43]
        self.session.post.return_value = response([dict(SENT, message_id=n, media_group_id="grid") for n in ids])
        photos = [("one", "Caption"), ("two", ""), ("three", ""), ("four", "Last")]
        self.assertEqual(self.bot.send_photo_album(photos, reply_to=18), ids)
        self.session.post.assert_called_once()
        self.assertEqual(self.check_post("sendMediaGroup")["json"], {
            "chat_id": OWNER, "disable_notification": False,
            "reply_parameters": {"message_id": 18, "allow_sending_without_reply": True},
            "media": [{"type": "photo", "media": "one", "caption": "Caption"},
                      {"type": "photo", "media": "two"},
                      {"type": "photo", "media": "three"},
                      {"type": "photo", "media": "four", "caption": "Last"}]})
        self.session.get.assert_not_called()

    def test_album_rejects_bad_requests_before_http(self):
        photos = [("one", "")] * 4
        for bad in ([], photos[:1], photos * 3, photos + [("https://invalid", "")],
                    photos + [("two", "x" * 1025)], photos + [("three", None)], photos + [{}]):
            with self.subTest(bad=bad), self.assertRaises(TelegramError):
                self.bot.send_photo_album(bad)
        with self.assertRaises(TelegramError):
            self.bot.send_photo_album(photos, reply_to=True)
        with self.assertRaises(TelegramError):
            Telegram(TOKEN, session=self.session).send_photo_album(photos)
        self.session.post.assert_not_called()

    def test_album_rejects_partial_duplicate_or_foreign_confirmation(self):
        good = [dict(SENT, message_id=n, media_group_id="grid") for n in range(37, 41)]
        for result in (None, SENT, good[:3], good + good[:1], good[:3] + [good[0]],
                       good[:3] + [dict(good[-1], chat={"id": 45, "type": "private"})],
                       good[:3] + [dict(good[-1], business_connection_id="other")],
                       good[:3] + [dict(good[-1], message_id=0)],
                       good[:3] + [dict(good[-1], media_group_id="different")]):
            self.session.post.return_value = response(result)
            with self.subTest(result=result), self.assertRaises(TelegramError):
                self.bot.send_photo_album([("one", "")] * 4)

    def test_photo_button_can_be_omitted_without_affecting_later_photos(self):
        self.session.post.return_value = response(SENT)
        self.bot.send_media("photo", "album_file", photo_button=False)
        self.assertNotIn("reply_markup", self.check_post("sendPhoto")["json"])
        self.bot.send_media("photo", "standalone_file")
        self.assertEqual(self.check_post("sendPhoto")["json"]["reply_markup"], PHOTO_KEYBOARD)

    def test_sends_file_ids_or_named_uploads_only_to_owner(self):
        self.session.post.return_value = response(SENT)
        for kind, method, ext in [
            ("photo", "sendPhoto", ".jpg"), ("animation", "sendAnimation", ".mp4"),
            ("sticker", "sendSticker", ".webp"),
            ("video", "sendVideo", ".mp4"), ("video_note", "sendVideoNote", ".mp4"),
            ("voice", "sendVoice", ".ogg"), ("document", "sendDocument", ".bin"),
        ]:
            with self.subTest(kind=kind):
                self.assertEqual(self.bot.send_media(kind, "id_123-A", caption="abc"), 37)
                expected = {"chat_id": OWNER, "disable_notification": False}
                if kind not in ("video_note", "sticker"):
                    expected["caption"] = "abc"
                if kind == "photo":
                    expected["reply_markup"] = PHOTO_KEYBOARD
                self.assertEqual(self.check_post(method)["json"], {**expected, kind: "id_123-A"})
                self.assertEqual(self.bot.send_media(kind, b"bytes", caption="abc",
                                                     silent=True, reply_to=21), 37)
                request = self.check_post(method)
                if kind == "photo":
                    expected["reply_markup"] = json.dumps(PHOTO_KEYBOARD)
                self.assertEqual(request["data"], {
                    **expected, "disable_notification": "true",
                    "reply_parameters": json.dumps({"message_id": 21, "allow_sending_without_reply": True}),
                })
                self.assertEqual(list(request["files"]), [kind])
                filename, data, mime = request["files"][kind]
                self.assertTrue(filename.endswith(ext))
                self.assertEqual(data, b"bytes")
                self.assertTrue(mime)

    def test_recognizes_alternate_upload_formats_without_export_filenames(self):
        self.session.post.return_value = response(SENT)
        for kind, method, source, name, mime in [
            ("photo", "sendPhoto", b"\x89PNG\r\n\x1a\n...", "photo.png", "image/png"),
            ("animation", "sendAnimation", b"GIF89a...", "animation.gif", "image/gif"),
            ("sticker", "sendSticker", b"\x1f\x8b\x08...", "sticker.tgs", "application/x-tgsticker"),
            ("sticker", "sendSticker", b"\x1aE\xdf\xa3...", "sticker.webm", "video/webm"),
        ]:
            with self.subTest(kind=kind, name=name):
                self.assertEqual(self.bot.send_media(kind, source, silent=True), 37)
                request = self.check_post(method)
                expected = {"chat_id": OWNER, "disable_notification": "true"}
                if kind == "photo":
                    expected["reply_markup"] = json.dumps(PHOTO_KEYBOARD)
                self.assertEqual(request["data"], expected)
                self.assertEqual(request["files"], {kind: (name, source, mime)})

    def test_never_passes_urls_paths_or_unknown_types(self):
        for source in ["https://example.com/file", "file:///tmp/file", "attach://video",
                       "../escape", "private.ogg", "", None, {}]:
            with self.subTest(source=source):
                with self.assertRaises(TelegramError):
                    self.bot.send_media("voice", source)
                with self.assertRaises(TelegramError):
                    self.bot.download(source)
        with self.assertRaises(TelegramError):
            self.bot.send_media("forwardMessage", "id")
        self.session.post.assert_not_called()
        self.session.get.assert_not_called()

    def test_downloads_only_streamed_telegram_files(self):
        self.session.post.return_value = response({"file_path": "voice/file_12.oga", "file_size": 4})
        stream = self.session.get.return_value = response()
        stream.iter_content.return_value = [b"ab", b"", b"cd"]
        self.assertEqual(self.bot.download("file_12"), b"abcd")
        self.assertEqual(self.check_post("getFile")["json"], {"file_id": "file_12"})
        args, kwargs = self.session.get.call_args
        self.assertEqual(args, (FILE_API + "voice/file_12.oga",))
        self.assertIs(kwargs["stream"], True)
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertTrue(all(0 < t <= 120 for t in kwargs["timeout"]))
        stream.close.assert_called_once()

    def test_does_not_pass_truncated_media_on_to_translation(self):
        self.session.post.return_value = response({"file_path": "voice.oga", "file_size": 5})
        stream = self.session.get.return_value = response()
        stream.iter_content.return_value = [b"ab"]
        with self.assertRaises(TelegramError):
            self.bot.download("id")
        stream.close.assert_called_once()

    def test_rejects_missing_or_unsafe_paths_before_download(self):
        for path in [None, "", 77, "//host", "/absolute", "a/../b", "a/./b", "a//b",
                     "a\\b", "a/%2e%2e", "a?token", "a#b", "https://other/file"]:
            self.session.post.return_value = response({"file_path": path})
            with self.subTest(path=path), self.assertRaises(TelegramError):
                self.bot.download("id")
        for size in (-1, True, "5", 20 * 1024 * 1024 + 1):
            self.session.post.return_value = response({"file_path": "video.mp4", "file_size": size})
            with self.subTest(size=size), self.assertRaises(TelegramError):
                self.bot.download("id")
        self.session.get.assert_not_called()

    def test_never_buffers_more_than_twenty_megabytes_even_without_metadata(self):
        self.session.post.return_value = response({"file_path": "video.mp4"})
        stream = self.session.get.return_value = response()
        chunk = b"x" * 65536

        def chunks():
            for _ in range(320):
                yield chunk
            yield b"x"
            self.fail("Read beyond the cap")

        stream.iter_content.return_value = chunks()
        with self.assertRaises(TelegramError):
            self.bot.download("id")
        stream.close.assert_called_once()

    def test_download_rejects_redirects_oversize_headers_and_failed_streams(self):
        self.session.post.return_value = response({"file_path": "file.ogg"})
        for status, headers in [(302, {}), (500, {}), (200, {"Content-Length": "99999999"})]:
            stream = self.session.get.return_value = response(status=status)
            stream.headers = headers
            with self.subTest(status=status), self.assertRaises(TelegramError):
                self.bot.download("id")
            stream.iter_content.assert_not_called()
            stream.close.assert_called_once()
        stream = self.session.get.return_value = response()
        stream.iter_content.side_effect = OSError(TOKEN)
        with self.assertRaises(TelegramError) as error:
            self.bot.download("id")
        self.assertNotIn(TOKEN, str(error.exception))
        stream.close.assert_called_once()

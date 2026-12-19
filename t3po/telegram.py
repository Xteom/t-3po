"""Telegram Bot API client with a single private destination and no send retries."""

from contextlib import closing
import io
import json
import re


_API = "https://api.telegram.org"
_MAX_DOWNLOAD = 20 * 1024 * 1024
_MEDIA = {
    "photo": ("sendPhoto", "photo.jpg", "image/jpeg"),
    "animation": ("sendAnimation", "animation.mp4", "video/mp4"),
    "sticker": ("sendSticker", "sticker.webp", "image/webp"),
    "video": ("sendVideo", "video.mp4", "video/mp4"),
    "video_note": ("sendVideoNote", "video_note.mp4", "video/mp4"),
    "voice": ("sendVoice", "voice.ogg", "audio/ogg"),
    "document": ("sendDocument", "document.bin", "application/octet-stream"),
}
_SEND_METHODS = {"sendMessage", "sendMediaGroup", *(entry[0] for entry in _MEDIA.values())}
MAX_ALBUM_SIZE = 10
_DESTINATION_FIELDS = {"chat_id", "business_connection_id", "ephemeral_message_parameters"}


class TelegramError(Exception):
    """An invalid request, rejected operation or unconfirmed outcome."""


class TelegramRejected(TelegramError):
    """Telegram explicitly rejected a send without a retry delay."""

    def __init__(self, code: int):
        self.code = code
        super().__init__("Telegram rejected the send.")


class WindowExpired(TelegramRejected):
    """Telegram explicitly rejected this business send because the peer has not written recently."""


class ConnectionUnavailable(TelegramError):
    """Telegram has explicitly rejected access to this business connection."""


class TelegramRateLimit(TelegramError):
    """Telegram explicitly rejected the request and provided a retry delay."""

    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__("Telegram rate limit reached.")


def _positive(value):
    return type(value) is int and value > 0


def _callback_markup(buttons):
    if not isinstance(buttons, (list, tuple)) or not buttons:
        raise TelegramError("Invalid callback keyboard.")
    keyboard = []
    for row in buttons:
        if not isinstance(row, (list, tuple)) or not row:
            raise TelegramError("Invalid callback keyboard.")
        converted = []
        for button in row:
            if not isinstance(button, (tuple, list)) or len(button) != 2:
                raise TelegramError("Invalid callback button.")
            label, data = button
            if not isinstance(label, str) or not label or not isinstance(data, str):
                raise TelegramError("Invalid callback button.")
            try:
                label.encode("utf-8")
                if not 1 <= len(data.encode("utf-8")) <= 64:
                    raise TelegramError("Invalid callback button.")
            except UnicodeError:
                raise TelegramError("Invalid callback button.") from None
            converted.append({"text": label, "callback_data": data})
        keyboard.append(converted)
    return {"inline_keyboard": keyboard}


def _file_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise TelegramError("Invalid Telegram file ID.")
    return value


def _exchange(api, method, data, *, files=None, wait=0):
    """Execute one canonical request after its transport has fixed the operation and destination."""
    if files:
        fields = {k: json.dumps(v) if isinstance(v, (bool, dict)) else v
                  for k, v in data.items()}
        payload = {"data": fields, "files": files}
    else:
        payload = {"json": data}
    try:
        response = api._session.post(
            f"{_API}/bot{api._token}/{method}", **payload,
            allow_redirects=False, timeout=(10, max(60, wait + 10)),
        )
        body = response.json()
    except (OSError, ValueError, RecursionError):
        # HTTP exceptions can include the complete URL, including the bot token.
        raise TelegramError("Telegram request failed.") from None
    status = response.status_code
    if (not isinstance(body, dict) or type(status) is not int
            or not isinstance(body.get("description", ""), str)):
        raise TelegramError("Invalid Telegram response.")
    if (status == 200 and body.get("ok") is True and "result" in body
            and "error_code" not in body and "parameters" not in body):
        return body["result"]
    # A contradictory or malformed rejection must never permit an automatic resend.
    code = body.get("error_code")
    params = body.get("parameters", {})
    if (body.get("ok") is False and "result" not in body
            and type(code) is int and code == status and isinstance(params, dict)):
        if code == 429 and _positive(params.get("retry_after")):
            raise TelegramRateLimit(params["retry_after"])
        if method == "getBusinessConnection" and code in (400, 403, 404):
            raise ConnectionUnavailable("Business connection unavailable.")
        if (method in (_SEND_METHODS | {"sendAudio", "editMessageText", "editMessageCaption"})
                and code in (400, 401, 403, 404, 413)
                and "retry_after" not in params):
            if (code == 400 and "business_connection_id" in data
                    and body.get("description") in ("BUSINESS_PEER_USAGE_MISSING",
                                                    "Bad Request: BUSINESS_PEER_USAGE_MISSING")):
                raise WindowExpired(code)
            raise TelegramRejected(code)
    raise TelegramError("Telegram did not confirm the request.")


class Telegram:
    def __init__(self, token: str, owner_id: int | None = None, *, session=None):
        if not isinstance(token, str) or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise TelegramError("Invalid bot token.")
        if owner_id is not None and not _positive(owner_id):
            raise TelegramError("Invalid owner ID.")
        if session is None:
            import requests

            session = requests.Session()
        session.trust_env = False
        self._session = session
        self._token = token
        self._owner_id = owner_id
        self.update_limit = 100

    @property
    def owner_id(self) -> int | None:
        return self._owner_id

    def _post(self, method, data, *, files=None, wait=0):
        if self.owner_id is None and method not in ("getMe", "getUpdates"):
            raise TelegramError("Pair the owner first.")
        if method in _SEND_METHODS:
            if any(key in data or key in (files or {}) for key in _DESTINATION_FIELDS):
                raise TelegramError("Destination overrides are forbidden.")
            data = {**data, "chat_id": self.owner_id}
        elif method == "answerCallbackQuery":
            if set(data) != {"callback_query_id", "text"} or files:
                raise TelegramError("Invalid callback answer.")
        elif method not in ("getMe", "getUpdates", "getFile", "getBusinessConnection"):
            raise TelegramError("Unsupported Telegram operation.")
        return _exchange(self, method, data, files=files, wait=wait)

    def bot_id(self) -> int:
        bot = self._post("getMe", {})
        if not isinstance(bot, dict) or bot.get("is_bot") is not True or not _positive(bot.get("id")):
            raise TelegramError("Invalid bot identity.")
        return bot["id"]

    def connection(self, connection_id: str) -> dict:
        if not isinstance(connection_id, str) or not connection_id:
            raise TelegramError("Invalid connection ID.")
        result = self._post("getBusinessConnection", {"business_connection_id": connection_id})
        if not isinstance(result, dict) or result.get("id") != connection_id:
            raise TelegramError("Unexpected business connection.")
        return result

    def updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        if offset is not None and type(offset) is not int:
            raise TelegramError("Invalid poll offset.")
        if type(timeout) is not int or not 0 <= timeout <= 60:
            raise TelegramError("Invalid poll timeout.")
        if type(self.update_limit) is not int or not 1 <= self.update_limit <= 100:
            raise TelegramError("Invalid poll limit.")
        data = {
            "timeout": timeout,
            "allowed_updates": ["message", "edited_message", "business_message", "business_connection",
                                "callback_query", "edited_business_message", "deleted_business_messages"],
        }
        if offset is not None:
            data["offset"] = offset
        if self.update_limit < 100:
            data["limit"] = self.update_limit
        updates = self._post("getUpdates", data, wait=timeout)
        if not isinstance(updates, list) or len(updates) > self.update_limit or not all(
            isinstance(item, dict) and type(item.get("update_id")) is int for item in updates
        ):
            raise TelegramError("Invalid updates.")
        return updates

    def answer_callback(self, query_id: str, text: str) -> None:
        if not isinstance(query_id, str) or not query_id or not isinstance(text, str) or len(text) > 200:
            raise TelegramError("Invalid callback answer.")
        result = self._post("answerCallbackQuery", {"callback_query_id": query_id, "text": text})
        if result is not True:
            raise TelegramError("Telegram did not confirm the callback answer.")

    def download(self, file_id: str) -> bytes:
        item = self._post("getFile", {"file_id": _file_id(file_id)})
        path = item.get("file_path") if isinstance(item, dict) else None
        if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:[./][A-Za-z0-9_-]+)*", path):
            raise TelegramError("Invalid Telegram file path.")
        size = item.get("file_size")
        if size is not None and (type(size) is not int or not 0 <= size <= _MAX_DOWNLOAD):
            raise TelegramError("Invalid Telegram file size.")
        output = io.BytesIO()
        try:
            with closing(self._session.get(
                f"{_API}/file/bot{self._token}/{path}",
                stream=True, allow_redirects=False, timeout=(10, 60),
            )) as stream:
                length = int(stream.headers.get("Content-Length", 0))
                if stream.status_code != 200 or not 0 <= length <= _MAX_DOWNLOAD:
                    raise TelegramError("Telegram download rejected.")
                for chunk in stream.iter_content(chunk_size=65536):
                    if output.tell() + len(chunk) > _MAX_DOWNLOAD:
                        raise TelegramError("Telegram download exceeds 20 MB.")
                    output.write(chunk)
        except (OSError, ValueError):
            raise TelegramError("Telegram download failed.") from None
        if size is not None and output.tell() != size:
            raise TelegramError("Incomplete Telegram download.")
        return output.getvalue()

    def _send(self, method, data, reply_to, silent, *, allow_sending_without_reply, files=None):
        if type(silent) is not bool:
            raise TelegramError("Invalid notification setting.")
        if type(allow_sending_without_reply) is not bool:
            raise TelegramError("Invalid reply setting.")
        data["disable_notification"] = silent
        if reply_to is not None:
            if not _positive(reply_to):
                raise TelegramError("Invalid reply ID.")
            data["reply_parameters"] = {"message_id": reply_to}
            if allow_sending_without_reply:
                data["reply_parameters"]["allow_sending_without_reply"] = True
        result = self._post(method, data, files=files)
        if method == "sendMediaGroup":
            if not isinstance(result, list) or len(result) != len(data["media"]):
                raise TelegramError("Telegram did not confirm the entire album.")
            ids = [self._owner_message_id(part) for part in result]
            group = result[0].get("media_group_id")
            if (len(set(ids)) != len(ids) or not isinstance(group, str) or not group
                    or any(part.get("media_group_id") != group for part in result)):
                raise TelegramError("Inconsistent Telegram album confirmation.")
            return ids
        return self._owner_message_id(result)

    def _owner_message_id(self, result):
        chat = result.get("chat") if isinstance(result, dict) else None
        if not (isinstance(chat, dict) and chat.get("type") == "private"
                and type(chat.get("id")) is int and chat["id"] == self.owner_id
                and "business_connection_id" not in result and _positive(result.get("message_id"))
                and result["message_id"] < 2**63):
            raise TelegramError("Telegram did not confirm delivery to the owner.")
        return result["message_id"]

    def send_text(self, text: str, *, reply_to: int | None = None, silent: bool = False,
                  allow_sending_without_reply: bool = False, buttons=None) -> int:
        if not isinstance(text, str):
            raise TelegramError("Invalid message text.")
        data = {"text": text, "link_preview_options": {"is_disabled": True}}
        if buttons is not None:
            data["reply_markup"] = _callback_markup(buttons)
        return self._send("sendMessage", data, reply_to, silent,
                          allow_sending_without_reply=allow_sending_without_reply)

    def send_photo_album(self, photos: list[tuple[str, str]], *, reply_to: int | None = None) -> list[int]:
        """Copy Telegram photos into the owner's chat, returning one ID per photo in order."""
        if not isinstance(photos, list) or not 2 <= len(photos) <= MAX_ALBUM_SIZE:
            raise TelegramError("Invalid Telegram album size.")
        media = []
        for part in photos:
            if not isinstance(part, tuple) or len(part) != 2:
                raise TelegramError("Invalid album photo.")
            source, caption = part
            if not isinstance(caption, str) or len(caption) > 1024:
                raise TelegramError("Invalid album caption.")
            item = {"type": "photo", "media": _file_id(source)}
            if caption:
                item["caption"] = caption
            media.append(item)
        return self._send("sendMediaGroup", {"media": media}, reply_to, False,
                          allow_sending_without_reply=True)

    def send_media(self, kind: str, source: str | bytes, *, caption: str = "",
                   reply_to: int | None = None, silent: bool = False, photo_button: bool = True) -> int:
        if not isinstance(kind, str) or kind not in _MEDIA or not isinstance(caption, str):
            raise TelegramError("Unsupported Telegram media type.")
        if type(photo_button) is not bool:
            raise TelegramError("Invalid photo button option.")
        method, name, mime = _MEDIA[kind]
        data = {"caption": caption} if caption and kind not in ("video_note", "sticker") else {}
        if kind == "photo" and photo_button:
            data["reply_markup"] = _callback_markup([[("🔍 Read & translate", "photo:read")]])
        files = None
        if isinstance(source, bytes):
            # Select fixed upload names from the payload, never an archive path.
            if kind == "photo" and source.startswith(b"\x89PNG\r\n\x1a\n"):
                name, mime = "photo.png", "image/png"
            elif kind == "animation" and source.startswith((b"GIF87a", b"GIF89a")):
                name, mime = "animation.gif", "image/gif"
            elif kind == "sticker" and source.startswith(b"\x1f\x8b\x08"):
                name, mime = "sticker.tgs", "application/x-tgsticker"
            elif kind == "sticker" and source.startswith(b"\x1aE\xdf\xa3"):
                name, mime = "sticker.webm", "video/webm"
            files = {kind: (name, source, mime)}
        else:
            data[kind] = _file_id(source)
        return self._send(method, data, reply_to, silent, allow_sending_without_reply=True,
                          files=files)

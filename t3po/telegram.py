"""Telegram Bot API client with a single private destination and no send retries."""

from contextlib import closing
import io
import json
import re


_API = "https://api.telegram.org"
_MAX_DOWNLOAD = 20 * 1024 * 1024
_MEDIA = {
    "video": ("sendVideo", "video.mp4", "video/mp4"),
    "video_note": ("sendVideoNote", "video_note.mp4", "video/mp4"),
    "voice": ("sendVoice", "voice.ogg", "audio/ogg"),
    "document": ("sendDocument", "document.bin", "application/octet-stream"),
}
_SEND_METHODS = {"sendMessage", *(entry[0] for entry in _MEDIA.values())}


class TelegramError(Exception):
    """An invalid request, rejected operation or unconfirmed outcome."""


class ConnectionUnavailable(TelegramError):
    """Telegram has explicitly rejected access to this business connection."""


class TelegramRateLimit(TelegramError):
    """Telegram explicitly rejected the request and provided a retry delay."""

    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__("Telegram rate limit reached.")


def _positive(value):
    return type(value) is int and value > 0


def _file_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise TelegramError("Invalid Telegram file ID.")
    return value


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

    @property
    def owner_id(self) -> int | None:
        return self._owner_id

    def _post(self, method, data, *, files=None, wait=0):
        if self.owner_id is None and method not in ("getMe", "getUpdates"):
            raise TelegramError("Pair the owner first.")
        if method in _SEND_METHODS:
            if "chat_id" in data or "business_connection_id" in data:
                raise TelegramError("Destination overrides are forbidden.")
            data = {**data, "chat_id": self.owner_id}
        elif method not in ("getMe", "getUpdates", "getFile", "getBusinessConnection"):
            raise TelegramError("Unsupported Telegram operation.")
        if files:
            fields = {k: json.dumps(v) if isinstance(v, (bool, dict)) else v
                      for k, v in data.items()}
            payload = {"data": fields, "files": files}
        else:
            payload = {"json": data}
        try:
            response = self._session.post(
                f"{_API}/bot{self._token}/{method}", **payload,
                allow_redirects=False, timeout=(10, max(60, wait + 10)),
            )
            body = response.json()
        except (OSError, ValueError, RecursionError):
            # HTTP exceptions can include the complete URL, including the bot token.
            raise TelegramError("Telegram request failed.") from None
        if isinstance(body, dict):
            if response.status_code == 200 and body.get("ok") is True and "result" in body:
                return body["result"]
            if (method == "getBusinessConnection" and response.status_code in (400, 403, 404)
                    and body.get("ok") is False and body.get("error_code") == response.status_code):
                raise ConnectionUnavailable("Business connection unavailable.")
            if response.status_code == 429 and body.get("ok") is False and body.get("error_code") == 429:
                params = body.get("parameters")
                if isinstance(params, dict) and _positive(params.get("retry_after")):
                    raise TelegramRateLimit(params["retry_after"])
        raise TelegramError("Telegram did not confirm the request.")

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
        data = {
            "timeout": timeout,
            "allowed_updates": ["message", "business_message", "business_connection"],
        }
        if offset is not None:
            data["offset"] = offset
        updates = self._post("getUpdates", data, wait=timeout)
        if not isinstance(updates, list) or not all(
            isinstance(item, dict) and type(item.get("update_id")) is int for item in updates
        ):
            raise TelegramError("Invalid updates.")
        return updates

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

    def _send(self, method, data, reply_to, silent, files=None):
        if type(silent) is not bool:
            raise TelegramError("Invalid notification setting.")
        data["disable_notification"] = silent
        if reply_to is not None:
            if not _positive(reply_to):
                raise TelegramError("Invalid reply ID.")
            data["reply_parameters"] = {"message_id": reply_to}
            if method != "sendMessage":
                # A deleted mirror parent must not suppress an unrelated new clip.
                data["reply_parameters"]["allow_sending_without_reply"] = True
        result = self._post(method, data, files=files)
        chat = result.get("chat") if isinstance(result, dict) else None
        if not (isinstance(chat, dict) and chat.get("type") == "private"
                and type(chat.get("id")) is int and chat["id"] == self.owner_id
                and "business_connection_id" not in result and _positive(result.get("message_id"))):
            raise TelegramError("Telegram did not confirm delivery to the owner.")
        return result["message_id"]

    def send_text(self, text: str, *, reply_to: int | None = None, silent: bool = False) -> int:
        if not isinstance(text, str):
            raise TelegramError("Invalid message text.")
        data = {"text": text, "link_preview_options": {"is_disabled": True}}
        return self._send("sendMessage", data, reply_to, silent)

    def send_media(self, kind: str, source: str | bytes, *, caption: str = "",
                   reply_to: int | None = None, silent: bool = False) -> int:
        if not isinstance(kind, str) or kind not in _MEDIA or not isinstance(caption, str):
            raise TelegramError("Unsupported Telegram media type.")
        method, name, mime = _MEDIA[kind]
        data = {"caption": caption} if caption and kind != "video_note" else {}
        files = None
        if isinstance(source, bytes):
            files = {kind: (name, source, mime)}
        else:
            data[kind] = _file_id(source)
        return self._send(method, data, reply_to, silent, files)

"""Send owner-authored content through a verified connection to one selected private chat."""

from dataclasses import dataclass

from .telegram import Telegram, TelegramError, WindowExpired, _exchange, _file_id, _positive


_MEDIA_METHODS = {
    "photo": "sendPhoto", "voice": "sendVoice", "audio": "sendAudio", "video": "sendVideo",
    "video_note": "sendVideoNote", "document": "sendDocument", "animation": "sendAnimation",
    "sticker": "sendSticker",
}
_NO_CAPTION = {"video_note", "sticker"}


@dataclass(frozen=True)
class Outgoing:
    kind: str
    text: str = ""
    file_id: str | None = None


def _validate(content):
    if (not isinstance(content, Outgoing) or not isinstance(content.kind, str)
            or not isinstance(content.text, str)):
        raise TelegramError("Invalid outgoing content.")
    try:
        content.text.encode("utf-8")
    except UnicodeError:
        raise TelegramError("Invalid outgoing text.") from None
    if content.kind == "text":
        if content.file_id is not None or not 1 <= len(content.text) <= 4096:
            raise TelegramError("Invalid outgoing text.")
    elif (content.kind not in _MEDIA_METHODS or len(content.text) > 1024
          or (content.kind in _NO_CAPTION and content.text)):
        raise TelegramError("Invalid outgoing media.")
    elif content.file_id is not None:
        _file_id(content.file_id)


def _private_chat(message, friend):
    chat = message.get("chat") if isinstance(message, dict) else None
    return (isinstance(chat, dict) and chat.get("type") == "private"
            and type(chat.get("id")) is int and chat["id"] == friend)


@dataclass(frozen=True)
class BusinessSender:
    api: Telegram
    friend: int

    def __post_init__(self):
        if not _positive(self.api.owner_id) or not _positive(self.friend) or self.friend == self.api.owner_id:
            raise TelegramError("Invalid paired business destination.")

    def _destination(self, connection_id):
        if (not isinstance(connection_id, str) or not connection_id
                or not connection_id.isprintable() or not connection_id.strip()):
            raise TelegramError("Invalid business connection.")
        return {"business_connection_id": connection_id, "chat_id": self.friend}

    def _confirm(self, result, connection_id):
        if (not _private_chat(result, self.friend) or result.get("business_connection_id") != connection_id
                or not _positive(result.get("message_id"))):
            raise TelegramError("Telegram did not confirm the business message.")
        return result["message_id"]

    def send(self, connection_id: str, content: Outgoing, *, reply_to: int | None = None) -> tuple[int, bool]:
        data = self._destination(connection_id)
        _validate(content)
        if reply_to is not None:
            if not _positive(reply_to):
                raise TelegramError("Invalid reply target.")
            data["reply_parameters"] = {"message_id": reply_to}
        if content.kind == "text":
            method = "sendMessage"
            data.update(text=content.text, link_preview_options={"is_disabled": True})
        else:
            method = _MEDIA_METHODS[content.kind]
            data[content.kind] = _file_id(content.file_id)
            if content.text:
                data["caption"] = content.text
        result = _exchange(self.api, method, data)
        message_id = self._confirm(result, connection_id)
        if reply_to is None:
            return message_id, True
        parent = result.get("reply_to_message")
        attached = (_private_chat(parent, self.friend)
                    and parent.get("business_connection_id", connection_id) == connection_id
                    and _positive(parent.get("message_id")) and parent["message_id"] == reply_to)
        return message_id, attached

    def edit(self, connection_id: str, original: int, content: Outgoing) -> None:
        data = self._destination(connection_id)
        _validate(content)
        if not _positive(original) or content.kind in _NO_CAPTION:
            raise TelegramError("Invalid business edit.")
        data["message_id"] = original
        if content.kind == "text":
            method = "editMessageText"
            data.update(text=content.text, link_preview_options={"is_disabled": True})
        else:
            method = "editMessageCaption"
            data["caption"] = content.text
        result = _exchange(self.api, method, data)
        if self._confirm(result, connection_id) != original:
            raise TelegramError("Telegram did not confirm the business edit.")

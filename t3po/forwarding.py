"""Recognize forwarded messages without retaining their source."""

FORWARDED = "↪ Forwarded"

_FORWARD_FIELDS = frozenset({
    "forwarded_from", "forwarded_from_id", "forward_origin", "forward_from",
    "forward_from_chat", "forward_sender_name", "forward_signature",
    "forward_from_message_id", "forward_date",
})


def is_forwarded(message: dict) -> bool:
    return message.get("is_automatic_forward") is True or not _FORWARD_FIELDS.isdisjoint(message)

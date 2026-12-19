"""Deliver fresh owner messages to one verified Telegram business chat, at most once."""

import re
import time

from .business import BusinessSender, Outgoing, WindowExpired
from .context import restricted
from .mirror import largest_photo, SetupError
from .telegram import ConnectionUnavailable, TelegramError, TelegramRateLimit, TelegramRejected


_SCOPE = "(bot,owner,friend)=(?,?,?)"
_MEDIA = ("photo", "video", "voice", "audio", "document", "animation", "video_note", "sticker")
_PRIVATE = re.compile(r"\d{5,}:[A-Za-z0-9_-]{20,}|\bsk-[A-Za-z0-9_-]{20,}")
_PERMISSION = ("Check Chat Automation for this bot. Allow Reply to Messages for the selected "
               "chat only, then check /settings. Nothing will be sent later.")


def _number(value):
    return type(value) is int and 0 < value < 2**63


def _schema(db):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS relay_settings(
            bot INTEGER, owner INTEGER, friend INTEGER, since INTEGER DEFAULT 0,
            connection TEXT, can_reply INTEGER DEFAULT 0, PRIMARY KEY(bot,owner,friend))""")
        # A NULL original is a permanent claim, including on a crash during delivery.
        db.execute("""CREATE TABLE IF NOT EXISTS relay_routes(
            bot INTEGER, owner INTEGER, friend INTEGER, private INTEGER, original INTEGER,
            kind TEXT, created INTEGER, edited INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0,
            PRIMARY KEY(bot,owner,friend,private))""")


def set_enabled(db, scope, enabled, *, now=None):
    """Set the switch only for an existing, unambiguous pairing. Keep routing metadata."""
    if (type(enabled) is not bool or len(scope) != 3 or len(set(scope)) != 3
            or not all(_number(v) for v in scope) or not db.execute(
                f"SELECT 1 FROM selected_chat JOIN pairing USING(bot,owner) WHERE {_SCOPE}",
                scope).fetchone()):
        raise SetupError("Verify the selected conversation before enabling sending.")
    _schema(db)
    since = int(time.time() if now is None else now) if enabled else 0
    with db:
        db.execute("""INSERT INTO relay_settings(bot,owner,friend,since) VALUES(?,?,?,?)
            ON CONFLICT(bot,owner,friend) DO UPDATE SET since=excluded.since""", (*scope, since))


def _owner(event, owner):
    user = event.get("user")
    return (isinstance(user, dict) and user.get("is_bot", False) is False
            and _number(user.get("id")) and user["id"] == owner
            and _number(event.get("user_chat_id")) and event["user_chat_id"] == owner)


def _private_command(msg):
    for field in ("text", "caption"):
        text = msg.get(field)
        if isinstance(text, str) and (text.lstrip().startswith("/") or text.strip() == "🔍"
                                      or _PRIVATE.search(text)
                                      or re.fullmatch(r"[A-Za-z0-9_-]{27}", text.strip())):
            return True
    for name in ("entities", "caption_entities"):
        entities = msg.get(name, [])
        if not isinstance(entities, list) or any(
                not isinstance(e, dict) or e.get("type") == "bot_command" for e in entities):
            return True
    return False


def _content(msg):
    if (restricted(msg) or "media_group_id" in msg or msg["chat"].get("has_protected_content")
            or msg.get("is_from_offline") or msg.get("has_media_spoiler")
            or any(e.get("type") == "spoiler" for field in ("entities", "caption_entities")
                   for e in msg.get(field, ()))
            or any(k in msg for k in ("paid_media", "contact", "location", "venue", "poll",
                                       "live_photo", "dice", "game", "invoice", "passport_data", "giveaway"))):
        return None
    kinds = [k for k in _MEDIA if k in msg]
    if not kinds:
        text = msg.get("text")
        if isinstance(text, str) and text.strip() and len(text) <= 4096 and "caption" not in msg:
            return Outgoing("text", text)
        return None
    # Telegram also supplies a document for animations for backward compatibility.
    if kinds == ["document", "animation"]:
        kinds = ["animation"]
    caption = msg.get("caption", "")
    if (len(kinds) != 1 or "text" in msg or not isinstance(caption, str) or len(caption) > 1024
            or (caption and kinds[0] in ("sticker", "video_note"))):
        return None
    kind = kinds[0]
    media = largest_photo(msg) if kind == "photo" else msg[kind]
    if not isinstance(media, dict) or restricted(media):
        return None
    file_id = media.get("file_id")
    if isinstance(file_id, str) and re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        return Outgoing(kind, caption, file_id)
    return None


class Relay:
    """Only the live listener installs this. Import and pairing never construct a relay."""

    def __init__(self, mirror, *, sender=None, clock=time.time):
        self.mirror, self.api, self.db = mirror, mirror.api, mirror.db
        self.scope = mirror.scope
        self.bot, self.owner, self.friend = self.scope
        self.clock = clock
        self.sender = sender if sender is not None else BusinessSender(self.api, self.friend)
        self.remember = self.discard = None
        _schema(self.db)
        mirror.on_connection = self._observed
        mirror.on_live_copy = self._mirrored

    def _settings(self):
        return self.db.execute(f"SELECT since,connection,can_reply FROM relay_settings WHERE {_SCOPE}",
                               self.scope).fetchone() or (0, None, 0)

    @property
    def enabled(self):
        return bool(self._settings()[0])

    def set_enabled(self, enabled):
        if not enabled and not self.enabled:
            return True
        try:
            set_enabled(self.db, self.scope, enabled, now=self.clock())
        except SetupError:
            if not enabled:
                raise
            return False
        return True

    def status(self):
        since, key, _ = self._settings()
        if not since:
            return "Messages you type here stay private."
        try:
            if self._check(key):
                return "Telegram reply permission granted. Use /stop to turn sending off."
        except TelegramError:
            return "Telegram permission check unavailable. Check again before sending."
        if not self._settings()[1]:
            return "Waiting for a connection. Check Reply to Messages in Chat Automation."
        return "Allow Reply to Messages in Chat Automation."

    def _observed(self, connection):
        if not _owner(connection, self.owner) or connection.get("is_enabled") is not True:
            return False
        rights = connection.get("rights")
        allowed = isinstance(rights, dict) and rights.get("can_reply") is True
        with self.db:
            self.db.execute("""INSERT INTO relay_settings(bot,owner,friend,connection,can_reply)
                VALUES(?,?,?,?,?) ON CONFLICT(bot,owner,friend) DO UPDATE SET
                connection=excluded.connection,can_reply=excluded.can_reply""",
                (*self.scope, connection["id"], int(allowed)))
        return allowed

    def _forget(self, key):
        with self.db:
            self.db.execute(f"""UPDATE relay_settings SET connection=NULL,can_reply=0
                WHERE {_SCOPE} AND connection=?""", (*self.scope, key))

    def _check(self, key):
        if not key:
            return False
        try:
            current = self.api.connection(key)
        except ConnectionUnavailable:
            self._forget(key)
            return False
        if (not isinstance(current, dict) or current.get("id") != key
                or current.get("is_enabled") is not True or not _owner(current, self.owner)):
            self._forget(key)
            return False
        return self._observed(current)

    def connection_update(self, event):
        key = event.get("id")
        if not isinstance(key, str) or not key or not _owner(event, self.owner):
            return
        if event.get("is_enabled") is not True:
            self._forget(key)
        else:
            self._check(key)

    def _mirrored(self, original, private):
        # Only an actual live copy can establish this route. Imported and legacy
        # rows in media lack verified live provenance and are never inferred.
        with self.db:
            self.db.execute("""INSERT OR IGNORE INTO relay_routes
                (bot,owner,friend,private,original,kind) VALUES(?,?,?,?,?,'mirror')""",
                (*self.scope, private, original))

    def deleted(self, ids):
        if isinstance(ids, list):
            with self.db:
                self.db.executemany(f"UPDATE relay_routes SET deleted=1 WHERE {_SCOPE} AND original=?",
                                    ((*self.scope, n) for n in ids if _number(n)))

    def _target(self, parent):
        if not isinstance(parent, dict) or not _number(parent.get("message_id")):
            return None
        user, chat = parent.get("from"), parent.get("chat")
        if (not isinstance(chat, dict) or chat.get("type") != "private" or chat.get("id") != self.owner
                or not isinstance(user, dict) or "business_connection_id" in parent
                or not _number(user.get("id"))):
            return None
        route = self.db.execute(f"""SELECT original,kind FROM relay_routes
            WHERE {_SCOPE} AND private=? AND deleted=0""", (*self.scope, parent["message_id"])).fetchone()
        if not route or not _number(route[0]):
            return None
        bot_post = route[1] == "mirror"
        if user["id"] == (self.bot if bot_post else self.owner) and user.get("is_bot") is bot_post:
            return route[0]
        return None

    def _notice(self, number, text):
        self.mirror._post(self.api.send_text, text, reply_to=number, allow_sending_without_reply=True)
        return False

    def _claim(self, msg, edited, since):
        key = (*self.scope, msg["message_id"])
        with self.db:
            if not edited:
                result = self.db.execute("""INSERT OR IGNORE INTO relay_routes
                    (bot,owner,friend,private,created) VALUES(?,?,?,?,?)""", (*key, msg["date"]))
                return (None, None) if result.rowcount else None
            # The original message must itself have been sent during this activation.
            row = self.db.execute(f"""SELECT original,kind FROM relay_routes WHERE {_SCOPE}
                AND private=? AND deleted=0 AND original IS NOT NULL AND kind<>'mirror'
                AND created=? AND created>? AND edited<?""",
                (*key, msg["date"], since, msg["edit_date"])).fetchone()
            if row:
                self.db.execute(f"UPDATE relay_routes SET edited=? WHERE {_SCOPE} AND private=?",
                                (msg["edit_date"], *key))
            return row

    def handle(self, msg, *, queued=False, edited=False):
        if not isinstance(msg, dict) or "business_connection_id" in msg:
            return False
        chat, user = msg.get("chat"), msg.get("from")
        number, date = msg.get("message_id"), msg.get("date")
        stamp = msg.get("edit_date") if edited else date
        if (not isinstance(chat, dict) or chat.get("type") != "private" or not _number(chat.get("id"))
                or chat["id"] != self.owner or not isinstance(user, dict) or user.get("is_bot") is not False
                or not _number(user.get("id")) or user["id"] != self.owner or not _number(number)
                or not _number(date) or not _number(stamp) or stamp < date
                or (not edited and "edit_date" in msg) or _private_command(msg)):
            return False
        since, key, _ = self._settings()
        if not since:
            return False
        claim = self._claim(msg, edited, since)
        if not claim or queued:
            return False
        original, kind = claim
        prefix = "Edit not sent. " if edited else "Message not sent. "
        now = self.clock()
        if stamp <= since or not now - 300 <= stamp <= now + 30:
            return self._notice(number, prefix + "This message is too old or predates activation.")
        content = _content(msg)
        if not content or (edited and (content.kind != kind or kind in ("video_note", "sticker"))):
            return self._notice(number, prefix + "Only ordinary text and single supported attachments "
                                "can be sent. Send this directly in the original chat.")
        target = None
        if not edited and any(field in msg for field in (
                "reply_to_message", "quote", "reply_to_checklist_task_id", "reply_to_poll_option_id")):
            target = self._target(msg.get("reply_to_message"))
            if not target:
                return self._notice(number, prefix + "I can’t verify that reply target. Reply to a new "
                                    "live message or send directly in the original chat.")
        try:
            allowed = self._check(key)
        except TelegramError:
            return self._notice(number, prefix + "I couldn’t verify Telegram permissions. Check /settings.")
        if not allowed:
            return self._notice(number, prefix + _PERMISSION)
        if self._settings()[:2] != (since, key) or stamp < self.clock() - 300:
            return self._notice(number, prefix + "The message expired or sending settings changed.")
        try:
            if edited:
                self.sender.edit(key, original, content)
                if self.discard:
                    self.discard(key, [original])
                return True
            original, linked = self.sender.send(key, content, reply_to=target)
        except WindowExpired:
            return self._notice(number, prefix + "It’s been more than 24 hours since her last message. "
                                "Send it in the original chat or wait for her to message you again.")
        except TelegramRateLimit:
            return self._notice(number, prefix + "Telegram rate limit reached. No automatic retry.")
        except TelegramRejected:
            return self._notice(number, prefix + "Telegram rejected the request. Check Chat Automation "
                                "and whether your contact messaged you within the last 24 hours.")
        except TelegramError:
            return self._notice(number, ("Edit" if edited else "Delivery") +
                                " unconfirmed. Check the original chat before trying again.")
        with self.db:
            self.db.execute(f"UPDATE relay_routes SET original=?,kind=? WHERE {_SCOPE} AND private=?",
                            (original, content.kind, *self.scope, number))
            self.db.execute("INSERT OR IGNORE INTO media VALUES(?,?,?,?,?,1)",
                            (*self.scope, original, number))
        if content.text and self.remember:
            self.remember({"business_connection_id": key, "message_id": original, "date": date,
                           "from": {"id": self.owner, "is_bot": False}, "text": content.text,
                           "chat": {"id": self.friend, "type": "private"}})
        if target and not linked:
            self._notice(number, "Sent without a confirmed reply link. Check the original chat.")
        return True

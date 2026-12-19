"""Route one chat's messages to its paired owner. Never send as a business account."""

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import time

from tools.inspect_export import (
    export_media_kind, export_reply_id, export_text, self_destruct_notice,
    unprotected_messages,
)
from .archive import Archive
from .contacts import saved_label
from .context import disappearing, restricted
from .forwarding import FORWARDED, is_forwarded
from .speech import SpeechError, UkrainianSpeech
from .telegram import ConnectionUnavailable, Telegram, TelegramError, TelegramRateLimit


class SetupError(Exception):
    """The local destination or source cannot be verified."""


def paired_owner(db: sqlite3.Connection, bot: int) -> int | None:
    db.execute("CREATE TABLE IF NOT EXISTS pairing (bot INTEGER PRIMARY KEY, owner INTEGER NOT NULL)")
    row = db.execute("SELECT owner FROM pairing WHERE bot = ?", (bot,)).fetchone()
    return row[0] if row else None


def pair(db: sqlite3.Connection, bot: int, api: Telegram, challenge: str, *, verify_owner=None) -> int:
    """Accept the fresh one-time challenge only in a human's direct bot chat."""
    if paired_owner(db, bot) is not None:
        raise SetupError("This bot is already paired.")
    offset = None
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        for update in api.updates(offset, timeout=10):
            offset = update["update_id"] + 1
            msg = update.get("message", {})
            sender = msg.get("from", {})
            owner = sender.get("id")
            chat = msg.get("chat", {})
            if (msg.get("text") == "/start " + challenge and not sender.get("is_bot")
                    and type(owner) is int and owner > 0 and owner == chat.get("id")
                    and chat.get("type") == "private" and "forward_origin" not in msg
                    and "business_connection_id" not in msg):
                if verify_owner is not None:
                    verify_owner(owner)
                with db:
                    db.execute("INSERT INTO pairing VALUES (?, ?)", (bot, owner))
                return owner
    raise SetupError("Pairing expired. Start pairing again for a new code.")


def _live_kind(msg):
    if "animation" in msg:
        return None
    for kind in ("voice", "video", "video_note"):
        if isinstance(msg.get(kind), dict):
            return kind
    document = msg.get("document")
    if isinstance(document, dict) and str(document.get("mime_type", "")).startswith("video/"):
        return "document"
    return None


def largest_photo(msg):
    """Select one Telegram size. Do not fetch any image bytes."""
    sizes = msg.get("photo")
    if not isinstance(sizes, list):
        return None
    valid = [p for p in sizes if isinstance(p, dict) and isinstance(p.get("file_id"), str)
             and p["file_id"] and all(type(p.get(k)) is int and 0 < p[k] <= 10000
                                     for k in ("width", "height"))
             and p["width"] * p["height"] <= 20_000_000
             and type(p.get("file_size", 0)) is int and 0 <= p.get("file_size", 0) <= 10 * 1024 * 1024]
    return max(valid, key=lambda p: p["width"] * p["height"], default=None)


def _export_title(item, owner, contact_name):
    sender = "You" if item["from_id"] == f"user{owner}" else (contact_name or "Friend")
    timestamp = datetime.fromtimestamp(int(item["date_unixtime"]), timezone.utc)
    label = f"{sender} · {timestamp:%Y-%m-%d %H:%M} UTC"
    if is_forwarded(item):
        label += "\n" + FORWARDED
    return label


def _caption(item, owner, contact_name):
    label = _export_title(item, owner, contact_name)
    return (label + "\n" + export_text(item)).strip()


class MediaMirror:
    def __init__(self, db: sqlite3.Connection, bot: int, friend: int, api: Telegram,
                 speech: UkrainianSpeech, *, interval: float = 0):
        owner = paired_owner(db, bot)
        if (not owner or owner != api.owner_id or type(friend) is not int
                or friend <= 0 or friend == owner):
            raise SetupError("Verify the paired owner and the separate friend's numeric ID.")
        self.db, self.api, self.speech = db, api, speech
        self.owner, self.friend = owner, friend
        self.scope = (bot, owner, friend)
        self.on_connection = self.on_live_copy = None
        self.interval, self.next_post = interval, 0.0
        db.execute("""CREATE TABLE IF NOT EXISTS selected_chat (
            bot INTEGER, owner INTEGER, friend INTEGER, PRIMARY KEY(bot, owner))""")
        db.execute("""CREATE TABLE IF NOT EXISTS media (
            bot INTEGER, owner INTEGER, friend INTEGER, original INTEGER,
            mirror INTEGER, done INTEGER DEFAULT 0,
            PRIMARY KEY (bot, owner, friend, original))""")
        self._check_selection()
        self.contact_name = saved_label(db, self.scope)

    def _check_selection(self):
        selected = self.db.execute("SELECT friend FROM selected_chat WHERE bot=? AND owner=?",
                                   self.scope[:2]).fetchone()
        legacy_other = self.db.execute(
            "SELECT 1 FROM media WHERE bot=? AND owner=? AND friend<>? LIMIT 1", self.scope).fetchone()
        if legacy_other or (selected and selected[0] != self.friend):
            raise SetupError("This bot is already assigned to another conversation.")

    def _bind_selection(self):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO selected_chat VALUES(?,?,?)", self.scope)
            self._check_selection()

    def _post(self, send, *args, **kwargs):
        delay = self.next_post - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        try:
            posted = send(*args, **kwargs)
        except TelegramRateLimit as rejected:
            # Only a confirmed rejection can be retried safely.
            time.sleep(rejected.retry_after)
            posted = send(*args, **kwargs)
        self.next_post = time.monotonic() + self.interval
        return posted

    def _lookup(self, original):
        row = self.db.execute(
            "SELECT mirror FROM media WHERE (bot, owner, friend, original) = (?, ?, ?, ?)",
            (*self.scope, original),
        ).fetchone()
        return row[0] if row else None

    def _deliver(self, item, kind, parent=None, archive=None, *, render=None, unavailable_title=""):
        silent = archive is not None
        original = item["id"]
        key = (*self.scope, original)
        if item.get("has_protected_content"):
            return False
        notice = self_destruct_notice(item)
        if silent and not notice:
            caption = _caption(item, self.owner, self.contact_name)
        else:
            caption = item.get("caption", "") if not notice else ""
        self._bind_selection()
        # Commit before contacting Telegram. A timeout must never trigger a duplicate post.
        with self.db:
            claimed = self.db.execute(
                "INSERT OR IGNORE INTO media(bot, owner, friend, original) VALUES (?,?,?,?)", key)
        if not claimed.rowcount:
            return False
        if render is not None and not notice:
            caption = render()
        if not notice and kind != "text":
            source = archive.read(item.get("file"), 50 * 1024 * 1024) if silent else item.get("file_id")
            if not source:
                notice = "Media unavailable. Check the original chat."
                if silent and is_forwarded(item):
                    unavailable_title = _export_title(item, self.owner, self.contact_name)
                if unavailable_title:
                    notice = unavailable_title + "\n" + notice
        if notice:
            posted = self._post(self.api.send_text, notice, silent=silent)
        else:
            reply = self._lookup(parent) if type(parent) is int else None
            if kind == "text":
                posted = self._post(self.api.send_text, caption[:4096], reply_to=reply, silent=silent,
                                    allow_sending_without_reply=True)
            else:
                posted = self._post(self.api.send_media, kind, source, caption=caption[:1024],
                                    reply_to=reply, silent=silent)
        with self.db:
            self.db.execute("UPDATE media SET mirror=? WHERE (bot,owner,friend,original)=(?,?,?,?)",
                            (posted, *key))
        if not notice:
            extra = caption if kind == "video_note" else caption[4096 if kind == "text" else 1024:]
            if extra:
                self._reply(extra, posted, silent)
        if not notice and kind not in ("photo", "text"):
            try:
                audio = source if silent else self.api.download(source)
                translation = self.speech.translate(audio)
            except (SpeechError, TelegramError):
                self._reply("Audio translation unavailable. You can still play the original above.",
                            posted, silent)
            else:
                if translation.strip():
                    self._reply("Ukrainian → English\n" + translation.strip(), posted, silent)
        with self.db:
            self.db.execute("UPDATE media SET done=1 WHERE (bot,owner,friend,original)=(?,?,?,?)", key)
        if self.on_live_copy and not silent and not notice:
            self.on_live_copy(original, posted)
        return True

    def _reply(self, text, posted, silent):
        for start in range(0, len(text), 4096):
            self._post(self.api.send_text, text[start:start + 4096], reply_to=posted, silent=silent)

    def verified_connection(self, msg):
        chat = msg.get("chat")
        connection_id = msg.get("business_connection_id")
        if (not isinstance(connection_id, str) or not connection_id or not isinstance(chat, dict)
                or chat.get("type") != "private" or type(chat.get("id")) is not int
                or chat["id"] != self.friend or chat.get("has_protected_content")):
            return False
        try:
            connection = self.api.connection(connection_id)
        except ConnectionUnavailable:
            return False
        verified = (connection.get("id") == connection_id and connection.get("is_enabled") is True
                and isinstance(connection.get("user"), dict)
                and type(connection["user"].get("id")) is int and connection["user"]["id"] == self.owner
                and type(connection.get("user_chat_id")) is int and connection["user_chat_id"] == self.owner)
        if verified and self.on_connection:
            self.on_connection(connection)
        return verified

    def live_title(self, msg, *, include_sender=False):
        """Build the visible sender lines without including any origin details."""
        sender = (self.contact_name or "Friend") if msg["from"]["id"] == self.friend else "You"
        if is_forwarded(msg):
            return sender + "\n" + FORWARDED
        return sender if self.contact_name or include_sender else ""

    def live(self, update: dict, *, render=None) -> bool:
        """Verify the connection and claim a delivery before rendering any content."""
        msg = update.get("business_message")
        if not isinstance(msg, dict) or msg.get("has_protected_content"):
            return False
        kind = _live_kind(msg)
        if render is not None and not kind:
            if isinstance(msg.get("photo"), list):
                kind = "photo"
            elif any(isinstance(msg.get(k), str) and msg[k].strip() for k in ("text", "caption")):
                kind = "text"
        sender = msg.get("from")
        timer = msg.get("self_destruct_period_seconds", 0)
        if (not kind or not isinstance(sender, dict) or sender.get("is_bot")
                or type(sender.get("id")) is not int or sender["id"] not in (self.friend, self.owner)
                or type(msg.get("message_id")) is not int or not 0 < msg["message_id"] < 2**63
                or type(timer) is not int or timer < 0 or "sender_business_bot" in msg
                or not self.verified_connection(msg)):
            return False
        expires = disappearing(msg)
        # A mirrored photo loses source forwarding and timer metadata. Apply those
        # restrictions before a copy with an interactive button can ever exist.
        if kind == "photo" and not expires and restricted(msg):
            return False
        item = {"id": msg["message_id"], "type": "message",
                "self_destruct_period_seconds": 1 if expires else timer,
                "media_type": {"voice": "voice_message", "video_note": "video_message",
                               "text": None, "photo": None}.get(kind, "video_file")}
        if kind == "photo":
            item["photo"] = True
        if not self_destruct_notice(item):
            if kind == "photo":
                media = largest_photo(msg) or {}
            else:
                media = msg.get(kind) if kind != "text" else {}
            item["file_id"] = media.get("file_id")
            if render is None:
                item["caption"] = msg.get("caption", "")
                label = self.live_title(msg)
                if label:
                    item["caption"] = label + ("\n" + item["caption"] if item["caption"] else "")
        parent = msg.get("reply_to_message")
        reply = None
        if (isinstance(parent, dict) and "external_reply" not in msg
                and parent.get("chat", {}).get("id", self.friend) == self.friend
                and parent.get("business_connection_id", msg["business_connection_id"])
                    == msg["business_connection_id"]):
            reply = parent.get("message_id")
        return self._deliver(item, kind, reply, render=(lambda: render(msg)) if render else None,
                             unavailable_title=self.live_title(msg) if is_forwarded(msg) else "")

    def replay(self, path: Path, limit: int | None = None) -> int:
        """Replay only exported videos and voice notes, never text commands."""
        with Archive(path) as archive:
            return self._replay_media(archive, limit)

    def _replay_media(self, archive, limit):
        chat = archive.chat
        if type(chat.get("id")) is not int or chat["id"] != self.friend:
            raise SetupError("The export does not match the selected friend.")
        participants = {f"user{self.owner}", f"user{self.friend}"}
        selected = []
        for item in unprotected_messages(chat):
            kind = export_media_kind(item)
            if not kind and not self_destruct_notice(item):
                continue
            if (item.get("from_id") not in participants or type(item.get("id")) is not int
                    or not 0 < item["id"] < 2**63):
                raise SetupError("Cannot verify a media record in this export.")
            if not self_destruct_notice(item):
                _caption(item, self.owner, self.contact_name)  # Validate before posting any part of the batch.
            selected.append((item, kind))
        sent = 0
        for item, kind in sorted(selected, key=lambda pair: pair[0]["id"]):
            if limit is not None and sent >= limit:
                break
            sent += self._deliver(item, kind, export_reply_id(item, self.friend), archive)
        return sent

    def incomplete(self) -> int:
        return self.db.execute(
            "SELECT COUNT(*) FROM media WHERE (bot,owner,friend)=(?,?,?) AND done=0",
            self.scope,
        ).fetchone()[0]

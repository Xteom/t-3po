"""Chronological history delivery to the paired owner's private chat only."""

from collections import Counter
from hashlib import sha256
from math import ceil

from .display import show_original, translated_text
from .forwarding import FORWARDED
from .history import timeline
from .mirror import MediaMirror, SetupError
from .speech import SpeechError
from .telegram import TelegramRateLimit, TelegramRejected


_UPLOAD = 50 * 1024 * 1024
_AUDIO = ("video", "document", "video_note", "voice")
_NO_CAPTION = ("video_note", "sticker")
_INTERVAL = 1.05
_SCOPE = "(bot, owner, friend) = (?, ?, ?)"


def summary(source, entries) -> str:
    """Inspect metadata only. No names, contents, attachment paths or identifiers."""
    counts = Counter(e.kind for e in entries)
    unavailable = 0
    posts = len(entries)
    for entry in entries:
        if entry.kind:
            size = source.size(entry.ref) if entry.ref else None
            unavailable += not size or size > _UPLOAD
            if size and size <= _UPLOAD and entry.kind in _NO_CAPTION:
                posts += 1
    minutes = ceil(max(posts - 1, 0) * _INTERVAL / 60)
    return (f"Eligible messages: {len(entries)} · Replies: {sum(e.is_reply for e in entries)}\n"
            f"Photos: {counts['photo']} · Videos and voice: {sum(counts[k] for k in _AUDIO)} · "
            f"Stickers: {counts['sticker']} · Media unavailable: {unavailable}\n"
            f"Disappearing notices: {sum(e.notice for e in entries)} · "
            f"Text translation candidates: {sum(e.needs_translation for e in entries)}\n"
            f"Initial estimate: {posts} posts, about {minutes} min of pacing plus uploads, "
            "translation and extra replies.")


def _body(entry, translate, contact_name, previous_layout=None, *, include_original=True):
    if entry.notice:
        return entry.label

    text = entry.text
    english = None
    if entry.needs_translation:
        try:
            english = translate(text).strip()
        except Exception:
            english = None
        if not english:
            text = "[Text translation unavailable]\n" + text
    elif not text and not entry.kind and not entry.label:
        text = "[Unsupported message]"

    def render(content, forwarded):
        lines = [entry.heading(contact_name)]
        if forwarded:
            lines.append(FORWARDED)
        if entry.kind is None and entry.label:
            lines.append(entry.label)
        if content:
            lines.append(content)
        return "\n".join(lines)

    def layouts():
        yield render(translated_text(text, english, show_original=include_original), entry.forwarded)
        # On resume the main post pins the offsets, even if the setting changed.
        if english:
            yield render(translated_text(text, english, show_original=not include_original), entry.forwarded)
        legacy = english + "\n" + text if english else text
        yield render(legacy, entry.forwarded)
        if entry.forwarded:
            yield render(legacy, False)

    for body in layouts():
        if previous_layout is None or sha256(body.encode()).digest() == previous_layout:
            return body
    raise SetupError("The partial item changed. Restore the same export and models before resuming.")


class HistoryImporter(MediaMirror):
    """A main post and its extra replies share one original message mapping."""

    def __init__(self, db, bot, friend, api, speech, translate, vision=None, *, interval=_INTERVAL):
        super().__init__(db, bot, friend, api, speech, interval=interval)
        self.translate, self.vision = translate, vision
        db.execute("""CREATE TABLE IF NOT EXISTS history_parts (
            bot INTEGER, owner INTEGER, friend INTEGER, original INTEGER, part TEXT,
            mirror INTEGER, route TEXT NOT NULL, layout BLOB,
            PRIMARY KEY(bot, owner, friend, original, part))""")

    def _done(self):
        return {row[0] for row in self.db.execute(
            f"SELECT original FROM media WHERE {_SCOPE} AND done=1", self.scope)}

    def remaining(self, entries):
        done = self._done()
        return sum(e.original not in done for e in entries)

    def _pending(self):
        # Include interrupted legacy media sends, which have no history_parts rows.
        return self.db.execute(f"""
            SELECT m.original, p.part FROM media AS m
            LEFT JOIN history_parts AS p USING(bot, owner, friend, original)
            WHERE {_SCOPE} AND m.done=0 AND p.mirror IS NULL
            ORDER BY m.original LIMIT 1""", self.scope).fetchone()

    def uncertain(self):
        return self._pending() is not None

    def pending_description(self, entries):
        original, part = self._pending()
        for number, entry in enumerate(entries, 1):
            if entry.original == original:
                labels = {"main": "main post", "caption": "label or caption", "text": "text continuation",
                          "audio": "audio translation", "photo": "photo text translation"}
                label = labels.get((part or "").partition(":")[0], "media update")
                return f"Timeline item {number} · {entry.heading(self.contact_name)} · {label}"
        raise SetupError("The unconfirmed item is missing from this export. Resume with the original archive.")

    def reconcile(self, decision):
        pending = self._pending()
        if not pending or decision not in ("seen", "absent"):
            raise SetupError("Review the unconfirmed post in your private bot chat first.")
        original, part = pending
        key = (*self.scope, original)
        with self.db:
            if decision == "seen" and part is not None:
                # Zero records receipt without inventing a Telegram reply target.
                self.db.execute(f"UPDATE history_parts SET mirror=0 WHERE {_SCOPE} AND original=? AND part=?",
                                (*key, part))
            elif decision == "seen":
                # Legacy media sends lack a per-part journal.
                self.db.execute(f"UPDATE media SET done=1 WHERE {_SCOPE} AND original=?", key)
            else:
                if part is None and self._lookup(original):
                    raise SetupError("An earlier media post was already confirmed. Check the mirror.")
                self._unclaim(key, part)

    def _unclaim(self, key, part):
        if part == "photo:0":
            # Remember that this legacy OCR sequence must be resumed even if its first
            # post was explicitly rejected or the owner verified that it never arrived.
            self.db.execute("INSERT OR IGNORE INTO history_parts VALUES(?,?,?,?,?,0,'text',NULL)",
                            (*key, "photo:legacy"))
        self.db.execute(f"DELETE FROM history_parts WHERE {_SCOPE} AND original=? AND part=?",
                        (*key, part))
        if part in ("main", None):
            self.db.execute(f"DELETE FROM media WHERE {_SCOPE} AND original=? AND done=0", key)

    def _once(self, original, part, send, *args, route="text", layout=None, **kwargs):
        key = (*self.scope, original)
        previous = self.db.execute(
            f"SELECT mirror, layout FROM history_parts WHERE {_SCOPE} AND original=? AND part=?",
            (*key, part)).fetchone()
        if previous:
            if previous[0] is None:
                raise SetupError("Check the previous unconfirmed post before resuming.")
            if previous[1] != layout:
                raise SetupError("The partial item changed. Restore the same export and models before resuming.")
            return previous[0] or None
        # Commit the claim before the request. A crash or timeout leaves it pending.
        with self.db:
            if part == "main":
                self.db.execute("INSERT INTO media(bot,owner,friend,original) VALUES(?,?,?,?)", key)
            self.db.execute("INSERT INTO history_parts VALUES(?,?,?,?,?,NULL,?,?)", (*key, part, route, layout))
        try:
            sent = self._post(send, *args, silent=True, **kwargs)
        except (TelegramRateLimit, TelegramRejected):
            with self.db:
                self._unclaim(key, part)
            raise
        with self.db:
            self.db.execute(f"UPDATE history_parts SET mirror=? WHERE {_SCOPE} AND original=? AND part=?",
                            (sent, *key, part))
            if part == "main":
                self.db.execute(f"UPDATE media SET mirror=? WHERE {_SCOPE} AND original=?", (sent, *key))
        return sent

    def _extra(self, original, kind, text, posted):
        # A changed translation must not erase or shift an already delivered prefix.
        if not text and self.db.execute(
                f"SELECT 1 FROM history_parts WHERE {_SCOPE} AND original=? AND part=?",
                (*self.scope, original, f"{kind}:0")).fetchone():
            raise SetupError("The partial item changed. Restore the same export and models before resuming.")
        layout = sha256(text.encode()).digest() if text else None
        for i in range(0, len(text), 4096):
            self._once(original, f"{kind}:{i}", self.api.send_text, text[i:i + 4096],
                       layout=layout if i == 0 else None, reply_to=posted, allow_sending_without_reply=True)

    def _record(self, source, entry):
        original = entry.original
        reply = self._lookup(entry.parent) if entry.parent else None
        previous = self.db.execute(
            f"SELECT route, layout FROM history_parts WHERE {_SCOPE} AND original=? AND part='main'",
            (*self.scope, original)).fetchone()
        body = _body(entry, self.translate, self.contact_name, previous[1] if previous else None,
                     include_original=show_original(self.db, self.scope))
        layout = sha256(body.encode()).digest()
        # The confirmed main post determines how much text remains, even if a file
        # became available later or Telegram previously rejected the media.
        route = previous[0] if previous else None
        data = source.read(entry.ref, _UPLOAD) if entry.kind and entry.ref and route != "text" else None
        kind = entry.kind
        if data and kind == "photo" and len(data) > 10 * 1024 * 1024:
            kind = "document"
        if route not in (None, "text"):
            kind = route
            if not data:
                raise SetupError("The partial item changed. Restore the original media before resuming.")
        if data:
            caption = "" if kind in _NO_CAPTION else body[:1024]
            try:
                posted = self._once(original, "main", self.api.send_media, kind, data,
                                    route=kind, layout=layout, caption=caption, reply_to=reply)
            except TelegramRejected as rejection:
                if rejection.code not in (400, 413):
                    raise
                # Telegram rejected the format or size. The original is still in the export.
                route = "text"
            else:
                route = kind
                self._extra(original, "caption", body[len(caption):], posted)
        if route in (None, "text"):
            if entry.kind:
                body += "\n[Media unavailable. Check the original chat.]"
            posted = self._once(original, "main", self.api.send_text, body[:4096], reply_to=reply,
                                layout=layout, allow_sending_without_reply=True)
            self._extra(original, "text", body[4096:], posted)
        elif entry.kind in _AUDIO:
            try:
                english = self.speech.translate(data).strip()
            except SpeechError:
                english = "Audio translation unavailable. You can still play the original above."
            self._extra(original, "audio", "Ukrainian → English\n" + english if english else "", posted)
        elif entry.kind == "photo" and self.db.execute(
                f"SELECT 1 FROM history_parts WHERE {_SCOPE} AND original=? AND part GLOB 'photo:*' LIMIT 1",
                (*self.scope, original)).fetchone():
            if self.vision is None:
                raise SetupError("Restore the local photo reader before finishing the interrupted OCR reply.")
            try:
                english = self.vision.translate(data).strip()
            except Exception:
                english = "Image text translation unavailable."
            self._extra(original, "photo", "Image text → English\n" + english if english else "", posted)
        with self.db:
            self.db.execute(f"UPDATE history_parts SET layout=NULL WHERE {_SCOPE} AND original=?",
                            (*self.scope, original))
            self.db.execute(f"UPDATE media SET done=1 WHERE {_SCOPE} AND original=?",
                            (*self.scope, original))

    def run(self, source, limit=1, progress=None):
        entries = timeline(source.chat, owner=self.owner, friend=self.friend)
        if self.uncertain():
            raise SetupError("An earlier post is unconfirmed. Check your private bot chat before resuming.")
        if limit is not None and (type(limit) is not int or limit <= 0):
            raise SetupError("Enter a positive number of messages.")
        done = self._done()
        todo = [entry for entry in entries if entry.original not in done]
        if not todo:
            return 0
        self._bind_selection()
        count = 0
        for entry in todo[:limit]:
            self._record(source, entry)
            count += 1
            if progress:
                progress(len(entries) - len(todo) + count, len(entries))
        return count

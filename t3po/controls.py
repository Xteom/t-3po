"""Private owner actions. Only a verified tap or /ocr reply may read a photo."""

from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from itertools import islice
import re
import sys
import time

from .context import restricted
from .display import save_show_original, show_original, translated_text
from .mirror import LiveCopy, largest_photo
from .telegram import MAX_ALBUM_SIZE, TelegramError

_SCOPE = "(bot,owner,friend)=(?,?,?)"
_MAX_PENDING = 16
_GRID_THRESHOLD = 4
_ALBUM_WAIT = 1.0


@dataclass
class _Delivery:
    copy: LiveCopy
    title: str = ""
    source: str = ""
    needs_english: bool = False
    translation: Future | None = None
    album: tuple[str, int, str] | None = None
    collect_until: float = 0.0


def _human(user, owner):
    return (isinstance(user, dict) and user.get("is_bot") is False
            and type(user.get("id")) is int and user["id"] == owner)


def _private(msg, owner):
    if not isinstance(msg, dict) or restricted(msg) or "business_connection_id" in msg:
        return False
    chat = msg.get("chat")
    return (isinstance(chat, dict) and chat.get("type") == "private"
            and type(chat.get("id")) is int and chat["id"] == owner
            and not chat.get("has_protected_content") and type(msg.get("message_id")) is int
            and 0 < msg["message_id"] < 2**63 and type(msg.get("date")) is int and msg["date"] > 0)


class Controls:
    """Handle commands in the private mirror separately from business updates."""

    def __init__(self, mirror, *, codex, local_photo, local_text, context, text=False, photos=False,
                 relay=None, background=False):
        self.mirror, self.api, self.db = mirror, mirror.api, mirror.db
        self.scope = mirror.scope
        self.bot, self.owner, self.friend = self.scope
        self.codex, self.local_photo, self.local_text = codex, local_photo, local_text
        self.context = context
        self.relay = relay
        self._pending = deque()
        self._workers = ThreadPoolExecutor(max_workers=2) if background else None
        if relay is not None:
            relay.remember = self._remember_outgoing
            relay.discard = self._discard
        self.cache_failed = False
        self.panels = OrderedDict()
        self.latest_panel = None
        self.confirm_until = 0
        self.photo_prompts = OrderedDict()
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS preferences(
                bot INTEGER, owner INTEGER, friend INTEGER, text_since INTEGER, photos INTEGER,
                use_context INTEGER, PRIMARY KEY(bot,owner,friend))""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS photo_requests(
                bot INTEGER, owner INTEGER, friend INTEGER, photo INTEGER, reader TEXT,
                callback TEXT, started INTEGER, PRIMARY KEY(bot,owner,friend,photo,reader))""")
            # Startup options set defaults once. A later /offline must survive a restart.
            self.db.execute("INSERT OR IGNORE INTO preferences VALUES(?,?,?,?,?,1)",
                            (*self.scope, int(time.time()) if text else 0, int(photos)))
        since, images, window = self.db.execute(
            f"SELECT text_since,photos,use_context FROM preferences WHERE {_SCOPE}", self.scope
        ).fetchone()
        self.text_since, self.photos, self.use_context = since, bool(images), bool(window)
        self.cache("purge")
        if self.text and not self.cache_failed:
            self.cache("since", since)

    def cache(self, method, *args):
        try:
            return getattr(self.context, method)(*args)
        except Exception:
            # Failed storage must not suppress an already claimed mirror delivery.
            if not self.cache_failed:
                self.cache_failed = True
                self._invalidate()
            print("Context unavailable. Using offline text translation. "
                  "Check storage before relying on context deletion.", file=sys.stderr)
            return None

    @property
    def text(self):
        return bool(self.text_since)

    def _save(self):
        with self.db:
            self.db.execute(f"UPDATE preferences SET text_since=?,photos=?,use_context=? WHERE {_SCOPE}",
                            (self.text_since, self.photos, self.use_context, *self.scope))
        self.panels.clear()

    def _post(self, text, **options):
        return self.mirror._post(self.api.send_text, text, **options)

    def _bot_post(self, msg):
        if not _private(msg, self.owner):
            return False
        user = msg.get("from")
        return (isinstance(user, dict) and user.get("is_bot") is True
                and type(user.get("id")) is int and user["id"] == self.bot)

    def _photo(self, msg):
        if not self._bot_post(msg):
            return None
        photo = largest_photo(msg)
        if photo and self.db.execute(
                f"SELECT 1 FROM media WHERE {_SCOPE} AND mirror=? AND done=1",
                (*self.scope, msg["message_id"])).fetchone():
            return msg["message_id"], photo["file_id"]
        return None

    def _panel(self, text, buttons):
        self.latest_panel = None
        mid = self._post(text, buttons=buttons)
        self.latest_panel = mid
        self.panels[mid] = {data for row in buttons for _, data in row}
        if len(self.panels) > 12:
            self.panels.popitem(last=False)

    def _settings(self):
        def label(enabled):
            return "Codex · Luna Low" if enabled else "Offline"

        cache = "encrypted on this device" if self.context.persistent else "in memory until restart"
        if not self.use_context or not self.text:
            cache = "off"
        if self.cache_failed:
            cache = "unavailable · text is offline"

        def choice(name, active):
            return [("✓ Offline" if not active else "Offline", name + ":offline"),
                    ("✓ Codex" if active else "Codex", name + ":codex")]

        originals = show_original(self.db, self.scope)
        display_button = (("Hide original text", "original:hide") if originals else
                          ("Show original text", "original:show"))
        buttons = [[("Text · " + title, data) for title, data in choice("text", self.text)],
                   [("Photos · " + title, data) for title, data in choice("photo", self.photos)],
                   [("Turn context off" if self.use_context else "Turn context on", "context:toggle"),
                    ("Clear context", "context:forget")],
                   [display_button],
                   [("Use offline only", "all:offline")]]
        outbound = ""
        if self.relay is not None:
            enabled = self.relay.enabled
            destination = self.mirror.contact_name or "selected contact"
            outbound = (f"5 · Sending to {destination} — {'on' if enabled else 'off'}\n"
                        f"{self.relay.status()}\n")
            buttons.append([("Turn sending off", "relay:off") if enabled else
                            ("Enable sending…", "relay:enable")])
        self._panel(f"T-3PO settings\n\n1 · Text and captions — {label(self.text)}\n"
                    f"2 · Photos — {label(self.photos)}, on tap or /ocr\n"
                    f"3 · Text context — {cache}\n"
                    f"4 · Original text — {'shown' if originals else 'hidden'}\n{outbound}\n"
                    "Voice and video translation stays on this device. Codex uses your ChatGPT allowance. "
                    "Album photos have no buttons. Reply to one photo with /ocr to scan it immediately "
                    "or with 🔍 to get a button.", buttons)

    def _change(self, action):
        if action.startswith("relay:") and self.relay is not None:
            if action == "relay:enable":
                destination = self.mirror.contact_name or "selected contact"
                self._panel(f"Send to {destination} from your Telegram account? New messages "
                            "you type here will be sent as written, including replies and single "
                            "attachments with their captions. Use /stop to turn sending off.",
                            [[("Confirm sending", "relay:agree"), ("Cancel", "relay:cancel")]])
                self.confirm_until = time.monotonic() + 180
                return
            if action == "relay:agree" and self.relay.set_enabled(True) is False:
                self._post("Sending is off. Verify the selected conversation before enabling it.")
            self._settings()
            return
        if action in ("original:hide", "original:show"):
            save_show_original(self.db, self.scope, action == "original:show")
            self.panels.clear()
            self._settings()
            return
        if action == "text:codex" and not self.text:
            self._panel("Enable automatic text translation with Luna Low? OpenAI will receive new "
                        "Ukrainian texts and captions and, when context is on, excerpts from both "
                        "people including nearby replies. Context can last up to 30 days or 2,000 "
                        "messages. Confirm only if both people agree.",
                        [[("Both agree · enable text", "text:agree"), ("Cancel", "cancel")]])
            return
        if action == "photo:codex" and not self.photos:
            self._panel("Enable Codex for photos? Tapping Read & translate or replying with /ocr "
                        "sends the whole photo to OpenAI immediately. Faces and private details may be "
                        "visible. Confirm only if both people agree.",
                        [[("Both agree · enable photos", "photo:agree"), ("Cancel", "cancel")]])
            return
        if action == "context:forget":
            self._panel("Clear this chat’s translation context? Your mirror and pairing stay intact.",
                        [[("Clear context", "context:clear"), ("Cancel", "cancel")]])
            return
        self._apply_preference(action)
        self._settings()

    def _apply_preference(self, action):
        if action in ("text:offline", "all:offline", "text:agree", "context:clear", "context:toggle"):
            self._invalidate()
        if action in ("text:offline", "all:offline"):
            self.text_since = 0
        if action in ("photo:offline", "all:offline"):
            self.photos = False
        if action == "text:agree":
            self.text_since = int(time.time())
            self.cache("since", self.text_since)
        if action == "photo:agree":
            self.photos = True
        if action == "context:toggle":
            self.use_context = not self.use_context
        self._save()
        if action in ("context:clear", "text:offline", "all:offline") or not self.use_context:
            self.cache("clear")

    def _offer(self, photo, *, offline=False):
        target, _ = photo
        action = "photo:local" if offline else "photo:old"
        text = ("Codex is unavailable. Try this photo offline?" if offline else
                "Tap below to read this photo using " + ("Codex." if self.photos else "offline OCR."))
        label = "Read offline" if offline else "🔍 Read & translate"
        mid = self._post(text, reply_to=target, buttons=[[(label, action)]])
        self.photo_prompts[mid] = (action, photo, self.photos)
        if len(self.photo_prompts) > 32:
            self.photo_prompts.popitem(last=False)

    def _command(self, msg, queued):
        if not _private(msg, self.owner) or not _human(msg.get("from"), self.owner):
            return False
        command = msg.get("text")
        if command == "/stop" and self.relay is not None:
            self.relay.set_enabled(False)
            self.latest_panel = None
            self._post("Sending is off.")
        elif command == "/offline":
            self._change("all:offline")
        elif queued:
            return False
        elif command in ("/settings", "/status"):
            self._settings()
        elif command == "/codex":
            self._change("text:codex")
        elif command == "/forget":
            self._change("context:forget")
        elif command in ("/ocr", "🔍"):
            photo = self._photo(msg.get("reply_to_message"))
            if not photo:
                self._post("Reply to a photo I copied here with /ocr to scan it or 🔍 to get a button.")
            elif command == "🔍":
                self._offer(photo)
            else:
                now = time.time()
                if (msg.get("is_from_offline") or "edit_date" in msg
                        or not now - 300 <= msg["date"] <= now + 30):
                    self._post("Photo not scanned. Send a fresh /ocr reply to the photo.")
                else:
                    self._scan(f"ocr:{msg['message_id']}", photo, self.photos, command_date=msg["date"])
        else:
            return False
        return True

    def _callback(self, query, queued):
        mid, data, key = query.get("message"), query.get("data"), query.get("id")
        if (not _human(query.get("from"), self.owner) or not self._bot_post(mid)
                or not isinstance(key, str) or not key or len(key) > 128
                or not isinstance(data, str) or "inline_message_id" in query):
            return False
        if queued:
            self.api.answer_callback(key, "Please tap again now that the listener is online.")
            return False
        number = mid["message_id"]
        if data.startswith("relay:") and (number != self.latest_panel or
                (data == "relay:agree" and time.monotonic() > self.confirm_until)):
            self.api.answer_callback(key, "Expired. Open /settings again.")
            return False
        if data in self.panels.get(number, ()):
            # Honor a verified opt-out even if Telegram can no longer acknowledge the tap.
            if (data in ("text:offline", "photo:offline", "all:offline", "context:clear")
                    or (data == "context:toggle" and self.use_context)):
                self._apply_preference(data)
                self.api.answer_callback(key, "Settings")
                self._settings()
                return True
            if data == "relay:off" and self.relay is not None:
                self.relay.set_enabled(False)
            self.api.answer_callback(key, "Settings")
            self.panels.pop(number)
            self._change(data)
            return True
        photo = None
        if data == "photo:read":
            photo = self._photo(mid)
        elif number in self.photo_prompts:
            action, pending, previous = self.photo_prompts[number]
            if action == data and (previous == self.photos or data == "photo:local"):
                photo = pending
                self.photo_prompts.pop(number)
        if not photo:
            self.api.answer_callback(key, "Expired. Use /settings or reply with 🔍 for a new photo button.")
            return False
        return self._scan(key, photo, self.photos and data != "photo:local")

    def _scan(self, key, photo, cloud, *, command_date=None):
        target, file_id = photo
        mode = "Codex" if cloud else "offline OCR"
        now = int(time.time())
        # A second /ocr sent during a slow scan may reach us well after the cooldown.
        requested = now if command_date is None else min(now, command_date)
        with self.db:
            self.db.execute("DELETE FROM photo_requests WHERE started<?", (now - 86400,))
            claimed = self.db.execute("""INSERT INTO photo_requests VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(bot,owner,friend,photo,reader) DO UPDATE SET
                callback=excluded.callback,started=excluded.started
                WHERE photo_requests.callback<>excluded.callback
                AND photo_requests.started<=?""",
                (*self.scope, target, mode, key, now, requested - 15))
        if not claimed.rowcount:
            if command_date is None:
                self.api.answer_callback(key, "Already requested. Please wait a moment.")
            return False
        if command_date is None:
            # Telegram rejects expired queries. Do not start work unless it acknowledges this tap.
            self.api.answer_callback(key, "Reading with " + mode + "…")
        try:
            image = self.api.download(file_id)
        except TelegramError:
            self._post("Photo unavailable. Check the original chat.", reply_to=target)
            return False
        try:
            original, english = (self.codex if cloud else self.local_photo).photo(image)
        except Exception:
            if cloud:
                self._offer(photo, offline=True)
            else:
                self._post("Offline photo recognition is unavailable.", reply_to=target)
            return False
        result = (self._translated(original, english) if original and original.strip()
                  else "I couldn't find readable text in this photo.")
        self.mirror._reply(result, target, False)
        return True

    def _translated(self, original, english):
        return translated_text(original, english, show_original=show_original(self.db, self.scope))

    def _text_eligible(self, msg):
        return (self.text and not self.cache_failed and type(msg.get("date")) is int
                and self.text_since <= msg["date"] <= time.time() + 30
                and not restricted(msg) and msg["from"].get("is_bot") is False)

    def _remember_outgoing(self, msg):
        source = msg.get("text") or msg.get("caption")
        if self.use_context and isinstance(source, str) and source.strip() and self._text_eligible(msg):
            self.cache("remember", msg)

    @property
    def pending(self):
        return bool(self._pending)

    @property
    def poll_limit(self):
        # At capacity still accept one update, so a stop or deletion can get through.
        return max(1, _MAX_PENDING - len(self._pending))

    def _invalidate(self):
        # Discard completed results too. They may depend on context that just expired.
        for delivery in self._pending:
            if delivery.translation is not None:
                delivery.translation.cancel()
                delivery.translation = None
        if self._workers is not None:
            try:
                self.codex.reset()
            except Exception:
                # Do not let process cleanup prevent saving an opt-out or purging
                # context. Keep subsequent text processing local until restart.
                self.cache_failed = True
                print("Translation reset failed. Using offline text until restart.", file=sys.stderr)

    def _discard(self, connection, ids):
        removed = {n for n in ids if type(n) is int and 0 < n < 2**63}
        if removed and any(d.copy.connection == connection for d in self._pending):
            # Later requests may have captured an excerpt of a changed message.
            self._invalidate()
            for delivery in list(self._pending):
                copy = delivery.copy
                if copy.connection == connection and copy.item["id"] in removed:
                    self._pending.remove(delivery)
                    self.mirror.cancel_live(copy)
        self.cache("discard", connection, ids)

    def close(self):
        self._pending.clear()
        if self._workers is not None:
            self._workers.shutdown(cancel_futures=True)

    def _prepare(self, copy, msg, queued):
        delivery = _Delivery(copy)
        if copy.notice or copy.kind == "sticker":
            return delivery
        group = msg.get("media_group_id")
        if copy.item.get("album_photo") and copy.item.get("file_id") and isinstance(group, str):
            delivery.album = (copy.connection, msg["from"]["id"], group)
            delivery.collect_until = time.monotonic() + _ALBUM_WAIT
        source = msg.get("text") or msg.get("caption")
        has_text = isinstance(source, str) and bool(source.strip())
        if not copy.item.get("album_photo"):
            delivery.title = self.mirror.live_title(msg, include_sender=has_text or "photo" in msg)
        if not has_text:
            return delivery
        delivery.source = source
        delivery.needs_english = (msg["from"]["id"] == self.friend
                                  and bool(re.search("[А-Яа-яІіЇїЄєҐґ]", source)))
        if queued or not self._text_eligible(msg):
            return delivery
        # Snapshot before remembering this turn. The next arrival must already see it.
        previous = None
        if delivery.needs_english:
            previous = self.cache("previous", msg) if self.use_context else []
        if previous is not None and self._workers is None:
            try:
                delivery.translation = Future()
                delivery.translation.set_result(self.codex.translate(source, previous))
            except Exception:
                delivery.translation = None
        if self.use_context and not self.cache_failed:
            self.cache("remember", msg)
        if (previous is not None and self._workers is not None and not self.cache_failed
                and len(self._pending) < _MAX_PENDING):
            try:
                request = self.codex.translation_request(source, previous)
                delivery.translation = self._workers.submit(request)
            except Exception:
                delivery.translation = None
        return delivery

    def _render(self, delivery):
        title, source = delivery.title, delivery.source
        if not source:
            return title
        prefix = title + "\n" if title else ""
        english = ""
        if delivery.translation is not None:
            try:
                english = delivery.translation.result().strip()
            except Exception:
                pass
        if delivery.needs_english and not english:
            try:
                english = self.local_text(source).strip()
            except Exception:
                pass
            if not english:
                return f"{prefix}[Text translation unavailable]\n{source}"
        return prefix + self._translated(source, english)

    def _next_batch(self):
        """Wait for one quiet poll at the tail, never joining unrelated deliveries."""
        first = self._pending[0]
        batch = [first]
        if first.album is None:
            return batch
        parent = first.copy.parent
        for other in islice(self._pending, 1, MAX_ALBUM_SIZE):
            if other.album != first.album:
                break
            # Telegram may attach the reply only to the first member of an album.
            if other.copy.parent and parent and other.copy.parent != parent:
                break
            parent = parent or other.copy.parent
            batch.append(other)
        if (len(batch) == len(self._pending) and len(batch) < MAX_ALBUM_SIZE
                and time.monotonic() < batch[-1].collect_until):
            return []
        return batch if len(batch) >= _GRID_THRESHOLD else [first]

    def _post_next(self, batch):
        # Pop before sending so an unconfirmed Telegram operation can never be retried.
        for _ in batch:
            self._pending.popleft()
        if len(batch) == 1:
            delivery = batch[0]
            self.mirror.post_live(delivery.copy, self._render(delivery))
        elif not self.mirror.post_live_album([(d.copy, self._render(d)) for d in batch]):
            # A definite album rejection is safe to retry as ordinary, paced copies.
            for delivery in batch:
                delivery.album = None
            self._pending.extendleft(reversed(batch))

    def flush(self):
        # Apply the whole poll (including deletions and opt-outs) before posting.
        while self._pending:
            batch = self._next_batch()
            if not batch:
                break
            for delivery in batch:
                translation = delivery.translation
                if translation is None or translation.done():
                    continue
                if len(self._pending) <= _MAX_PENDING:
                    return
                # Never stall owner controls behind a full queue of slow jobs.
                translation.cancel()
                delivery.translation = None
            self._post_next(batch)
            if self.mirror.interval and len(self._pending) <= _MAX_PENDING:
                # Give the listener a chance to handle private actions between paced posts.
                break

    def handle(self, update, *, queued=False):
        if "message" in update:
            msg = update["message"]
            if self._command(msg, queued):
                return True
            return self.relay is not None and self.relay.handle(msg, queued=queued)
        if self.relay is not None and "edited_message" in update:
            return self.relay.handle(update["edited_message"], queued=queued, edited=True)
        connection = update.get("business_connection")
        if isinstance(connection, dict):
            if connection.get("is_enabled") is False:
                key = connection.get("id")
                ids = [d.copy.item["id"] for d in self._pending if d.copy.connection == key]
                if ids:
                    self._discard(key, ids)
            if self.relay is not None:
                self.relay.connection_update(connection)
            return False
        if isinstance(update.get("callback_query"), dict):
            return self._callback(update["callback_query"], queued)
        for name in ("edited_business_message", "deleted_business_messages"):
            event = update.get(name)
            if isinstance(event, dict) and self.mirror.verified_connection(event):
                ids = event.get("message_ids", [event.get("message_id")])
                if isinstance(ids, list):
                    self._discard(event["business_connection_id"], ids)
                    if name == "deleted_business_messages" and self.relay is not None:
                        self.relay.deleted(ids)
                return False
        if "business_message" not in update:
            return False
        copy = self.mirror.claim_live(update)
        if copy is None:
            return False
        self._pending.append(self._prepare(copy, update["business_message"], queued))
        if self._workers is None:
            self.flush()
        return True

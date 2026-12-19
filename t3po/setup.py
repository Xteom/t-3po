"""Guide a private, owner-confirmed history import from a local terminal."""

import getpass
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import warnings

from .archive import Archive
from .contacts import clean_name, save_label, saved_label, suggested_name
from .history import PreviewError, sample, timeline
from .importer import HistoryImporter, summary
from .mirror import SetupError, pair, paired_owner
from .speech import UkrainianEnglish, UkrainianSpeech
from .state import database
from .telegram import Telegram, TelegramError, TelegramRateLimit, TelegramRejected
from .vision import PhotoText


def _confirm(question: str, word: str = "yes") -> bool:
    choices = ("y", "yes") if word == "yes" else (word,)
    if input(f"{question} Type {' or '.join(choices)} to continue > ").strip().lower() in choices:
        return True
    print("Stopped. Run setup again to continue.")
    return False


def _require_terminal():
    if not all(stream and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise SetupError("Run this command in a private terminal without pipes or redirection.")


def _choose_label(db, scope, chat):
    default = saved_label(db, scope) or (suggested_name(chat) if chat else "Friend")
    answer = input(f"Contact label for new posts [{default}]. Press Enter or y to keep it, "
                   "or type a new name > ").strip()
    name = default if answer.lower() in ("", "y", "yes") else clean_name(answer)
    if not name:
        raise SetupError("Use a single-line contact name up to 80 characters. “You” is reserved.")
    save_label(db, scope, name)
    return name


def run_contact(path: Path | None, data: Path):
    """Set the label after import without a token or a connection to Telegram."""
    _require_terminal()
    if not (data / "mirror.sqlite3").is_file():
        raise SetupError("Pair and select a conversation using setup first.")
    with database(data) as db:
        chat = None
        default = data / "import" / "history.zip"
        if path is not None or default.is_file():
            with Archive(path or default) as source:
                chat = source.chat
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='selected_chat'").fetchone():
            raise SetupError("Select a conversation using setup first.")
        scopes = db.execute("""SELECT bot, owner, friend FROM selected_chat
                               JOIN pairing USING(bot,owner)""").fetchall()
        if chat is not None:
            scopes = [scope for scope in scopes if scope[2] == chat.get("id")]
        if len(scopes) != 1:
            raise SetupError("Could not identify one paired conversation. Use setup with the matching bot.")
        scope = scopes[0]
        if db.execute("""SELECT 1 FROM media WHERE (bot,owner,friend)=(?,?,?)
                         AND done=0 LIMIT 1""", scope).fetchone():
            raise SetupError("Finish the interrupted item in setup before changing the contact label.")
        if chat is not None:
            try:
                timeline(chat, owner=scope[1], friend=scope[2])
            except (ValueError, TypeError, OverflowError, OSError):
                raise SetupError("The export does not match the paired conversation.") from None
        _choose_label(db, scope, chat)
        print("Contact label saved privately. Existing posts are unchanged.")


def _token() -> str:
    """Read a credential without displaying or saving it."""
    token = os.environ.get("T3PO_BOT_TOKEN")
    if not token:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                token = getpass.getpass("Paste the bot token from @BotFather (hidden) > ")
            except getpass.GetPassWarning:
                raise SetupError("This terminal cannot accept hidden input. Use a private terminal.") from None
    if not token.strip():
        raise SetupError("A bot token is required to connect.")
    return token.strip()


def _models(directory, entries):
    opus = directory / "uk-en"
    whisper = Path(os.environ.get("T3PO_MODEL") or directory / "medium")
    translate = UkrainianEnglish(opus)
    speech = UkrainianSpeech(str(whisper), translator=translate)
    vision = None
    if any(e.kind == "photo" for e in entries):
        # Keep the local reader for old, partially delivered OCR replies only.
        # New photos need no OCR installation to be imported.
        vision = PhotoText(directory / "ocr", translate)
        print("Photo text can be read on demand in your private bot chat when the listener is active.")
    audio = any(e.kind in ("video", "document", "video_note", "voice") for e in entries)
    if audio or any(e.needs_translation for e in entries):
        if not all((opus / name).is_file() for name in ("source.spm", "target.spm", "model.bin", "config.json")):
            raise SetupError("Install the local Ukrainian to English translation model before setup.")
    if audio and not all((whisper / name).is_file() for name in ("model.bin", "tokenizer.json", "config.json")):
        raise SetupError("Install the local multilingual Whisper model or check T3PO_MODEL.")
    return speech, translate, vision


def _connect(db, chat):
    def verify_owner(owner):
        try:
            timeline(chat, owner=owner, friend=chat["id"])
        except ValueError:
            raise SetupError("The paired Telegram account does not match this conversation.") from None

    token = _token()
    unpaired = Telegram(token)
    bot = unpaired.bot_id()
    owner = paired_owner(db, bot)
    if owner is None:
        challenge = secrets.token_urlsafe(20)
        print("Send this only in your private chat with your bot within three minutes.")
        print(f"/start {challenge}", flush=True)
        owner = pair(db, bot, unpaired, challenge, verify_owner=verify_owner)
    else:
        verify_owner(owner)
    return bot, Telegram(token, owner)


def _progress(done, total):
    print(f"Processed {done}/{total} items.", end="\n" if done == total else "\r", flush=True)


def _deliver(importer, source, entries):
    if importer.uncertain():
        print("An earlier post is unconfirmed. Check your private bot chat before continuing.")
        print(importer.pending_description(entries))
        print("‘seen’ skips that post. Later parts may arrive without a reply link.")
        print("For older media-only imports, ‘seen’ skips the whole item.")
        decision = input("Type seen if it arrived, absent only if you verified it did not, "
                         "or press Enter to stop > ").strip().lower()
        if decision not in ("seen", "absent"):
            print("Stopped. No retry authorized.")
            return
        importer.reconcile(decision)
        if importer.uncertain():
            raise SetupError("Another delivery needs review. Run setup again.")
    if not importer.remaining(entries):
        print("No pending items. Keep the export until you verify the mirror and check for missing media.")
        return
    if not _confirm("Silently send any missing posts for one pending item to your private bot chat?"):
        return
    if importer.run(source, limit=1) != 1:
        raise SetupError("Could not confirm the trial. Check your private bot chat.")
    count = importer.remaining(entries)
    if count:
        if not _confirm(f"Check that item in your private bot chat. Import all {count} remaining items?", "all"):
            return
        importer.run(source, limit=None, progress=_progress)
    print("Processing finished. Keep the export until you verify the mirror and check for missing media.")
    print("Live delivery remains off.")


def _wizard(source, models, data):
    entries = timeline(source.chat)
    print(summary(source, entries))
    if not entries:
        print("No eligible history to import.")
        return
    if not _confirm("Do you have permission to copy this history to your private Telegram bot chat "
                    "and translate its audio and message text locally, including captions on photos?"):
        return
    speech, translate, vision = _models(models, entries)
    if not _confirm("Show up to five messages here? They may remain in terminal scrollback."):
        return
    print(sample(entries, translate))
    if not _confirm("Is this the intended friend and are the sender labels correct?"):
        return
    if not _confirm("Is Chat Automation disconnected, and may setup contact your dedicated bot on Telegram?"):
        return
    with database(data) as db:
        bot, api = _connect(db, source.chat)
        importer = HistoryImporter(db, bot, source.chat["id"], api, speech, translate, vision)
        # A partially delivered post must retain its original heading and checksum.
        if importer.incomplete():
            print("Keeping the previous sender label for this interrupted import.")
        else:
            importer.contact_name = _choose_label(db, importer.scope, source.chat)
        _deliver(importer, source, entries)


def run_setup(path: Path, models: Path, data: Path) -> None:
    """Check the export locally, then offer private pairing and a staged replay."""
    _require_terminal()
    try:
        with Archive(path) as source:
            _wizard(source, models, data)
    except PreviewError:
        raise SetupError("Could not preview the sample. Check the local translation model.") from None
    except (TelegramRateLimit, TelegramRejected):
        raise  # The CLI can report confirmed rejections and retry delays safely.
    except TelegramError:
        raise SetupError("Telegram did not confirm the request. Verify the token and check your "
                         "private bot chat before running setup again.") from None
    except (OSError, ValueError, OverflowError, TypeError, sqlite3.Error):
        raise SetupError("Check the single-chat export, local models and private data directory.") from None

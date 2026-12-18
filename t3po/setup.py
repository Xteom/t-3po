"""Guide a private, owner-confirmed history import from a local terminal."""

import getpass
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import warnings

from .archive import Archive
from .history import PreviewError, sample, timeline
from .importer import HistoryImporter, summary
from .mirror import SetupError, pair, paired_owner
from .speech import UkrainianEnglish, UkrainianSpeech
from .state import database
from .telegram import Telegram, TelegramError, TelegramRateLimit, TelegramRejected
from .vision import PhotoText


def _confirm(question: str, word: str = "yes") -> bool:
    if input(f"{question} Type {word} to continue > ").strip().lower() == word:
        return True
    print("Stopped. Run setup again to continue.")
    return False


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
        reader = PhotoText(directory / "ocr", translate)
        if reader.available():
            vision = reader
        else:
            print("Photo text recognition is unavailable. Photos can still be copied.")
    audio = any(e.kind in ("video", "document", "video_note", "voice") for e in entries)
    if audio or vision or any(e.needs_translation for e in entries):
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
                    "and translate it locally, including audio and photos?"):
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
        _deliver(importer, source, entries)


def run_setup(path: Path, models: Path, data: Path) -> None:
    """Check the export locally, then offer private pairing and a staged replay."""
    if not all(stream and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise SetupError("Run setup in a private terminal without pipes or redirection.")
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

"""Check one Telegram export offline and import it into your private bot chat."""

import argparse
from contextlib import closing, ExitStack
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import sys
import threading
import time

from .archive import Archive
from .history import PreviewError, preview_chat, timeline
from .importer import summary
from .mirror import MediaMirror, SetupError, pair, paired_owner
from .speech import SpeechError, UkrainianEnglish, UkrainianSpeech
from .state import database
from .telegram import Telegram, TelegramError, TelegramRateLimit, TelegramRejected


MODELS = Path(__file__).resolve().parents[1] / "private" / "models"
PRIVATE = Path.home() / ".local" / "share" / "t-3po"


class PrivateParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        # argparse's default error includes raw arguments such as private file paths.
        self.print_usage(sys.stderr)
        self.exit(2, f"Check the arguments with {self.prog} --help. Quote paths containing spaces.\n")


def options(argv):
    parser = PrivateParser(prog="python -m t3po", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("preview", help="Translate one local clip without contacting Telegram")
    preview.add_argument("clip", type=Path)
    check = commands.add_parser("check", help="Check export coverage offline without showing messages")
    setup = commands.add_parser("setup", help="Preview, pair and confirm a private history import")
    contact = commands.add_parser("contact", help="Change a paired contact label locally without posting")
    contact.add_argument("export", type=Path, nargs="?", help="Optional single-chat ZIP or result.json")
    sample = commands.add_parser("preview-chat", help="Preview a short chat sample offline in this terminal")
    for sub in (check, setup, sample):
        sub.add_argument("export", type=Path, nargs="?", default=PRIVATE / "import" / "history.zip",
                         help="Optional single-chat ZIP or result.json in place of the private archive")
    sample.add_argument("--consent", action="store_true", help="Confirm permission to translate past messages locally")
    sample.add_argument("--start", type=int, default=1, help="First eligible message number (default 1)")
    sample.add_argument("--limit", type=int, default=5, help="Number to preview, from 1 to 20 (default 5)")
    commands.add_parser("pair", help="Verify the private destination using a one-time bot command")
    commands.add_parser("clear-context", help="Clear the paired conversation's saved text context offline")
    live = commands.add_parser("listen", help="Mirror one connected conversation and handle private buttons")
    live.add_argument("--codex", action="store_true",
                      help="First use only, confirm both participants agree to send live text, context "
                           "and individually selected photos to OpenAI. Later use /settings.")
    live.add_argument("--remember-context", action="store_true",
                      help="Keep encrypted context across restarts when a secure OS keyring is available")
    live.add_argument("--recent", type=int, choices=range(0, 31), default=10, metavar="0-30")
    live.add_argument("--reply-radius", type=int, choices=range(0, 11), default=3, metavar="0-10")
    live.add_argument("--retention-days", type=int, choices=range(1, 31), default=30, metavar="1-30")
    live.add_argument("--context-limit", type=int, choices=range(1, 2001), default=2000, metavar="1-2000")
    history = commands.add_parser("replay-media", help="Post one unprocessed exported clip unless --all is set")
    history.add_argument("export", type=Path, help="Single-chat result.json")
    history.add_argument("--all", action="store_true", help="Replay all remaining eligible media")
    for sub in (live, history):
        sub.add_argument("--friend-id", required=True, type=int, help="Numeric ID of the selected private chat")
        sub.add_argument("--consent", action="store_true", help="Confirm permission to mirror and translate this conversation")
    return parser.parse_args(argv)


def listen(controls, api):
    print("Listening. Open /settings in your private bot chat. Press Ctrl+C to stop.", flush=True)
    offset = None
    queued = True
    flush_needed = False
    purge_at = time.monotonic() + 600
    while True:
        try:
            # If Telegram failed partway through a batch, release its ready
            # deliveries before accepting another batch into the bounded queue.
            if flush_needed:
                controls.flush()
                flush_needed = False
            if time.monotonic() >= purge_at:
                controls.cache("purge")
                purge_at = time.monotonic() + 600
            # Keep space for all new copies. Drain every full startup batch before
            # treating incoming messages or taps as fresh authorization.
            api.update_limit = controls.poll_limit
            if queued:
                updates = api.updates(offset, timeout=0)
            elif controls.pending:
                updates = api.updates(offset, timeout=1)
            else:
                updates = api.updates(offset)
            flush_needed = True
            for update in updates:
                if "callback_query" in update or "message" in update or "edited_message" in update:
                    # Never replay a private action after an uncertain send or an expired tap.
                    offset = update["update_id"] + 1
                controls.handle(update, queued=queued)
                offset = update["update_id"] + 1
            if len(updates) < api.update_limit:
                queued = False
        except TelegramRateLimit as rejected:
            time.sleep(rejected.retry_after)
        except TelegramError:
            print("Telegram request failed. Check the mirror. Unconfirmed posts will be skipped.",
                  file=sys.stderr)
            time.sleep(5)


def _terminate_listener(signum, frame):
    # Use the same cleanup path as Ctrl+C when a process manager stops the worker.
    raise KeyboardInterrupt


def _start_listener(args, mirror, api, translate):
    from .codex import Codex
    from .context import Context
    from .controls import Controls
    from .relay import Relay
    from .vision import PhotoText

    with closing(Context(PRIVATE, mirror.scope, persist=args.remember_context,
                         recent=args.recent, reply_radius=args.reply_radius,
                         retention_days=args.retention_days, max_messages=args.context_limit)) as context:
        provider = Codex(warm=True)
        controls = Controls(mirror, codex=provider, local_photo=PhotoText(MODELS / "ocr", translate),
                            local_text=translate, context=context, text=args.codex, photos=args.codex,
                            relay=Relay(mirror), background=True)
        if args.remember_context and not context.persistent:
            print("Encrypted context unavailable. Using memory for this session.", file=sys.stderr)
        text = "Codex Low" if controls.text else "offline"
        photo = "Codex Low" if controls.photos else "offline"
        print(f"Text and captions use {text}. Photos use {photo} only on a button tap or /ocr reply.")
        install_handler = (threading.current_thread() is threading.main_thread()
                           and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL)
        with ExitStack() as shutdown:
            if install_handler:
                signal.signal(signal.SIGTERM, _terminate_listener)
                shutdown.callback(signal.signal, signal.SIGTERM, signal.SIG_DFL)
            shutdown.callback(controls.close)
            shutdown.callback(provider.close)
            listen(controls, api)


def run(args):
    if args.command == "check":
        with Archive(args.export) as source:
            print(summary(source, timeline(source.chat)))
        return
    if args.command not in ("check", "preview", "preview-chat"):
        if (MODELS.parent / "mirror.sqlite3").exists() and not (PRIVATE / "mirror.sqlite3").exists():
            raise SetupError("Move the existing pairing database to the private data directory first. See README.")
    if args.command == "clear-context":
        from .context import Context
        with database(PRIVATE) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='selected_chat'").fetchone():
                raise SetupError("No conversation has been selected yet.")
            scopes = db.execute("SELECT bot,owner,friend FROM selected_chat").fetchall()
            if len(scopes) != 1:
                raise SetupError("Use /forget in the intended private bot chat to clear one conversation.")
            with closing(Context(PRIVATE, scopes[0])) as context:
                context.clear()
            print("Cleared this conversation's local context. Pairing and delivery records were kept.")
        return
    if args.command == "contact":
        from .setup import run_contact
        run_contact(args.export, PRIVATE)
        return
    if args.command == "setup":
        from .setup import run_setup
        run_setup(args.export, MODELS, PRIVATE)
        return
    if args.command == "preview-chat":
        if not args.consent:
            raise SetupError("Obtain permission to translate this history before using --consent.")
        translate = UkrainianEnglish(MODELS / "uk-en")
        print(preview_chat(args.export, translate, args.start, args.limit))
        return
    model = os.environ.get("T3PO_MODEL", str(MODELS / "medium"))
    translate = UkrainianEnglish(MODELS / "uk-en")
    speech = UkrainianSpeech(model, translator=translate)
    if args.command == "preview":
        if not args.clip.is_file() or args.clip.stat().st_size > 50 * 1024 * 1024:
            raise SetupError("Choose a local media file up to 50 MB.")
        text = speech.translate(args.clip.read_bytes())
        print(text or "No Ukrainian speech detected.")
        return
    if args.command != "pair" and not args.consent:
        raise SetupError("Obtain consent to mirror and translate the media before using --consent.")
    token = os.environ.get("T3PO_BOT_TOKEN")
    if not token:
        raise SetupError("Set T3PO_BOT_TOKEN privately before connecting to Telegram.")
    unpaired = Telegram(token)
    bot = unpaired.bot_id()
    with database(PRIVATE) as db:
        owner = paired_owner(db, bot)
        if args.command == "pair":
            if owner:
                raise SetupError("This bot is already paired.")
            challenge = secrets.token_urlsafe(20)
            print("Send this once in your private chat with the bot within three minutes:", flush=True)
            print(f"/start {challenge}", flush=True)
            pair(db, bot, unpaired, challenge)
            print("Private mirror paired. Chat Automation can stay disconnected during import.")
            return
        if not owner:
            raise SetupError("Run the pair command first.")
        api = Telegram(token, owner)
        mirror = MediaMirror(db, bot, args.friend_id, api, speech, interval=1.05)
        if mirror.incomplete():
            print("Some earlier deliveries are unconfirmed. Check your private chat. "
                  "They will not be replayed automatically.", file=sys.stderr)
        if args.command == "listen":
            _start_listener(args, mirror, api, translate)
        else:
            count = mirror.replay(args.export, limit=None if args.all else 1)
            print(f"New media records processed in the private mirror: {count}.")


def main(argv=None):
    args = options(argv)
    try:
        run(args)
    except (KeyboardInterrupt, EOFError):
        print("Stopped.")
        return 0 if args.command == "listen" else 130
    except (SetupError, PreviewError) as error:
        print(error, file=sys.stderr)
        return 2
    except TelegramRateLimit as limit:
        print(f"Telegram asked to wait {limit.retry_after} seconds. Resume after that delay.", file=sys.stderr)
        return 2
    except TelegramRejected as error:
        print(f"Telegram rejected the post (HTTP {error.code}). Check the bot and resume.", file=sys.stderr)
        return 2
    except TelegramError:
        print("Telegram did not confirm the operation. Verify the token, connection and private chat.",
              file=sys.stderr)
        return 2
    except SpeechError:
        print("Could not translate the clip. Check its format and the local multilingual model.",
              file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, KeyError, sqlite3.Error):
        print("Check the local export, media files and private database.", file=sys.stderr)
        return 2
    except ImportError:
        print("Install the media dependencies in the project virtual environment.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

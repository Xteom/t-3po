"""Check one Telegram export offline and import it into your private bot chat."""

import argparse
import os
from pathlib import Path
import secrets
import sqlite3
import sys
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
    live = commands.add_parser("listen", help="Receive media from one connected chat until Ctrl+C")
    history = commands.add_parser("replay-media", help="Post one unprocessed exported clip unless --all is set")
    history.add_argument("export", type=Path, help="Single-chat result.json")
    history.add_argument("--all", action="store_true", help="Replay all remaining eligible media")
    for sub in (live, history):
        sub.add_argument("--friend-id", required=True, type=int, help="Numeric ID of the selected private chat")
        sub.add_argument("--consent", action="store_true", help="Confirm permission to mirror and translate this media")
    return parser.parse_args(argv)


def listen(mirror, api):
    print("Listening for media. Press Ctrl+C to stop.", flush=True)
    offset = None
    while True:
        try:
            for update in api.updates(offset):
                mirror.live(update)
                offset = update["update_id"] + 1
        except TelegramRateLimit as rejected:
            time.sleep(rejected.retry_after)
        except TelegramError:
            print("Telegram request failed. Check the mirror. Unconfirmed posts will be skipped.",
                  file=sys.stderr)
            time.sleep(5)


def run(args):
    if args.command == "check":
        with Archive(args.export) as source:
            print(summary(source, timeline(source.chat)))
        return
    if args.command not in ("check", "preview", "preview-chat"):
        if (MODELS.parent / "mirror.sqlite3").exists() and not (PRIVATE / "mirror.sqlite3").exists():
            raise SetupError("Move the existing pairing database to the private data directory first. See README.")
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
    speech = UkrainianSpeech(model, translator=UkrainianEnglish(MODELS / "uk-en"))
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
            listen(mirror, api)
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

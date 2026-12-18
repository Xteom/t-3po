# T-3PO

A private Telegram mirror for one conversation. You can check an export and **preview the conversation offline**, including Ukrainian text and captions. Posting currently covers **videos, round video messages and voice notes**.

The bot posts the original playable media to your private T-3PO chat first. It listens for speech locally. When it recognizes Ukrainian, it replies to that media with the English translation. Silent clips and clips in other languages stay in the mirror without an audio translation. Videos sent as documents stay documents. Telegram posts retain original captions. Posting ordinary text, translated captions and photos, and sending your messages to your friend are future work.

**The only posting destination is the paired owner's private bot chat.** The bot does not send through your business account. It never needs account login codes or your Telegram session. Nothing starts automatically.

**For a complete history in order**, [prepare the export](#prepare-a-single-chat-export), [preview it](#preview-the-conversation-offline) and [pair your bot](#pair-your-private-mirror). Stop there until the full importer is ready. Running media replay or listening now would put those posts ahead of older text.

## Try it locally

These commands use Bash from the repository root. On the development computer the virtual environment and models are already installed. For another machine, follow [Install the media runtime](#install-the-media-runtime).

Try a short recording you have permission to process. This command prints the translation in your terminal and never contacts Telegram.

```sh
.venv/bin/python -B -m t3po preview "/path/to/recording.ogg"
```

MP4, Ogg/Opus voice notes and common embedded audio tracks are supported. T-3PO checks separate spans of speech so a clip can begin in English and switch to Ukrainian. Very short phrases, noise and rapid language changes can cause missed speech or errors. Check the original audio for anything important.

## Prepare a single chat export

1. Agree with your friend on copying and locally translating past and new messages, photos and recordings. Explain that copies and translations will remain in your private bot chat. Account for anyone else recorded. Review [Telegram's content terms](https://telegram.org/tos/content-licensing) and [bot terms](https://telegram.org/tos/bot-developers) before using real conversations.
2. In [Telegram Desktop](https://desktop.telegram.org/), open the conversation and choose **⋮ → Export chat history**. Choose machine-readable JSON, the entire date range, **videos, video messages and voice messages**. Include files if videos were sent as documents, and photos for the future full import. Set a suitable size limit.
3. Keep `result.json` and its media folders together in a private directory outside the repository. Use the export's top-level numeric `id` as the friend ID. Verify the chat name locally first. Keep the export, IDs and credentials private.

```sh
python3 -B tools/inspect_export.py "/path/to/result.json"
```

This read-only checker requires Python 3.10+ and no dependencies. It prints totals, including separate `videos`, `video_notes`, `voice_notes` and `self_destructing` counts. Categories can overlap. Missing or unsafe file references are counted as unavailable. The checker skips file lookups for identified disappearing messages. It never sends a message or runs translation.

## Preview the conversation offline

Run this in a private terminal after obtaining permission. Replace the example path with the full path to your export. **The preview prints real messages in your terminal**, where they may remain in scrollback. Keep its output private.

```sh
.venv/bin/python -B -m t3po preview-chat "/path/to/result.json" --consent
```

The preview counts eligible messages and estimates how much text needs translation across the whole chat. It shows the first five eligible entries, oldest first. Use `--start 6 --limit 5` for the next five. The limit is 20 per sample. Reply numbers refer to positions in this timeline. Times are in UTC.

- The export's chat ID identifies your friend. The other sender is labeled **You**. Confirm these labels locally. Preview does not verify your Telegram identity.
- The local model treats Cyrillic in your friend's text and captions as Ukrainian, which can give incorrect results in other languages. Your messages stay in the original language. Check the translation against the original. This estimate excludes speech and image text.
- Media appear as labels. The preview skips protected content and replaces identified disappearing messages with notices. It opens no attachments, makes no Telegram or translation API calls, and needs no token or database.

## Pair your private mirror

Use a dedicated bot with no other polling process or webhook. Create it with [@BotFather](https://t.me/BotFather) using `/newbot`. Keep it **disconnected from Chat Automation** for the initial import. Enter its token only in your local terminal. The following prompt hides the token and keeps it out of shell history.

```sh
(
  read -rs -p "Telegram bot token: " T3PO_BOT_TOKEN
  echo
  export T3PO_BOT_TOKEN
  .venv/bin/python -B -m t3po pair
)
```

Send the one-time `/start` command printed in your terminal to **your own bot in a private chat** within three minutes. Keep this code secret. Pairing binds the sender of that exact command to this bot in the local database. A plain `/start`, a group message or an unrelated user cannot claim the mirror without the code. Pairing and listening consume updates from the dedicated bot. The token entered above leaves scope when the command finishes.

## Choose how to receive media

Use the friend ID you verified in the export. The `--consent` flag confirms that you have permission to mirror and locally process the selected content. Use one mode at a time.

```sh
read -rs -p "Telegram bot token: " T3PO_BOT_TOKEN
echo
export T3PO_BOT_TOKEN
read -rp "Friend's numeric Telegram ID: " FRIEND_ID
```

### Exported history

This is a **media-only replay**. If you want all old text, images and media interleaved from the start, wait for the full importer. These commands post new copies into your mirror. Start with a single eligible item and check the destination, media and translation.

```sh
.venv/bin/python -B -m t3po replay-media "/path/to/result.json" --friend-id "$FRIEND_ID" --consent
```

To post all remaining eligible items after reviewing the sample, run the same command with `--all`. The replay uses silent notifications and original sender/date labels. Mute your bot chat to hide notifications entirely. Only confirmed media parents already in the mirror can be linked as replies.

### New media

Enable [Secretary Mode](https://core.telegram.org/bots/features#business-bots) for the dedicated bot in BotFather. In Telegram, go to **Settings → Chat Automation**. Connect the bot and select only the intended conversation. No outgoing reply, delete, payment or profile-management permissions are needed for this receive-only version. Rehearse with a separate consenting test conversation first, using its ID.

```sh
.venv/bin/python -B -m t3po listen --friend-id "$FRIEND_ID" --consent
```

The process accepts only matching private business messages on the paired account. It checks the connection before downloading or copying media. Keep the command running to receive new clips. Press Ctrl+C to stop. Disconnect the bot in Telegram to revoke account access. Run `unset T3PO_BOT_TOKEN` when finished. The [24-hour reply window](https://core.telegram.org/bots/api#businessbotrights) affects sending as your account, which this release never does.

## What happens when a clip cannot be translated

- **Disappearing media.** For a recognized self-destructing video, the mirror shows “View this self-destructing video in the original chat.” Voice notes and round videos have corresponding notices. There is no media lookup, translation or permanent copy of the recording. Telegram may omit an event or the information needed to recognize it. Protected messages are skipped.
- **Telegram limits.** Live mirroring reuses a Telegram file ID. The [cloud Bot API](https://core.telegram.org/bots/api#getfile) limits downloads to 20 MB, so a larger live clip may play in the mirror without translation. Export uploads are capped at 50 MB. Missing, unsafe and oversized exported files get a notice. Local decoding handles up to 16 streams and one hour of audio summed across tracks.
- **Failed audio processing.** The original stays in the mirror and gets a private error reply. A failed or uncertain Telegram post is never blindly resent. A confirmed rate-limit rejection gets one delayed retry. Inspect your mirror before trying to reconcile interrupted posts.
- **Privacy and duplicate prevention.** Keep `private/mirror.sqlite3` private and backed up. It stores the pairing, numeric message mappings and completion state, without captions, transcripts, media or the token. Removing it loses the pairing and duplicate protection. The speech models run locally. Telegram still stores the original messages and your new mirror posts. Disconnecting does not remove old copies.

## Install the media runtime

Use Python 3.12 with [uv](https://docs.astral.sh/uv/). The two model downloads need about 1.8 GB. This setup step requires internet access. Runtime speech processing uses the local model files.

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python - <<'PY'
from huggingface_hub import snapshot_download
for repo, revision, folder in [
    ("Systran/faster-whisper-medium", "08e178d48790749d25932bbc082711ddcfdfbc4f", "medium"),
    ("Sams200/opus-mt-uk-en", "a271c32f00c9a477993818cc0d51df3d3f6f9f4a", "uk-en"),
]:
    snapshot_download(repo, revision=revision, local_dir="private/models/" + folder,
                      allow_patterns=["*.json", "*.spm", "model.bin", "vocabulary.txt"])
PY
.venv/bin/python -B -m unittest discover -s tests -v
```

The optional FFmpeg executable enables generated-media tests. Runtime decoding uses PyAV. The models are [Whisper medium converted by SYSTRAN](https://huggingface.co/Systran/faster-whisper-medium) and [Helsinki-NLP OPUS-MT Ukrainian to English](https://huggingface.co/Helsinki-NLP/opus-mt-uk-en) using the [Sams200 CTranslate2 conversion](https://huggingface.co/Sams200/opus-mt-uk-en) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Set `T3PO_MODEL` to another local multilingual Whisper directory to trade accuracy for speed.

## Project notes

- [Design and safety checks](docs/superpowers/specs/2026-12-18-telegram-mirror-design.md)
- [First milestone implementation plan](docs/superpowers/plans/2026-12-18-offline-export-check.md)
- [Offline history preview plan](docs/superpowers/plans/2026-12-18-history-preview.md)

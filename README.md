# T-3PO

T-3PO mirrors one Telegram conversation into the paired owner's private bot chat. History import uses offline translation. The live listener supports text, photos, video, voice, stickers and GIFs. Choose local or Codex translation separately for messages and photos in `/settings`. T-3PO reads an image only when you tap its button or reply with `/ocr`.

## First import

Use a private terminal on Linux or macOS. Run the commands from the project directory. For a new installation, start with [the runtime setup](#install-the-media-runtime).

1. Agree with your friend on copying the conversation and translating it locally, including old messages, photos, video and voice. Account for anyone else recorded. Copies and translations remain on Telegram in your private bot chat. Review [Telegram's content terms](https://telegram.org/tos/content-licensing) and [bot terms](https://telegram.org/tos/bot-developers).
2. In [Telegram Desktop](https://telegram.org/blog/export-and-more), open just that chat. Choose **⋮ → Export chat history**, machine-readable JSON and the full date range. Include photos, videos, video messages, voice messages, stickers and files. Set a suitable size limit.
3. Keep the export outside Git. The default is `~/.local/share/t-3po/import/history.zip`. The ZIP can contain a nested folder with a single `result.json` and its media. T-3PO reads the ZIP directly. You can also supply a different ZIP or the path to an unpacked `result.json` after the command name.
4. Create a dedicated bot using [@BotFather](https://t.me/BotFather) and `/newbot`. Keep **Chat Automation disconnected**. Stop any other process using this bot, including webhooks or polling. Mute your private bot chat if you want to hide notifications entirely.

Check counts without displaying messages, translating anything, opening attachments or contacting Telegram.

```sh
.venv/bin/python -B -m t3po check
```

If media are missing, you can re-export before posting. Once a placeholder has been delivered, a rerun skips that original. To continue with the archive you checked, run the wizard.

```sh
.venv/bin/python -B -m t3po setup
```

### What the wizard asks you to do

Use `y` or `yes` at ordinary confirmation prompts. Uppercase works too. The bulk import and recovery steps keep their own explicit keywords.

- Confirm permission, then review a five-message sample in the terminal. **Private messages may remain in terminal scrollback.** Verify the selected conversation and sender labels before continuing. The sample shows media labels and translates text and captions locally.
- Confirm that Chat Automation is disconnected. Enter the bot token at the hidden prompt. Keep the token and one-time command private. An existing `T3PO_BOT_TOKEN` environment variable takes precedence. T-3PO never asks for a Telegram account login code.
- On first pairing, send the complete printed `/start` command to **your own bot** within three minutes. The wizard checks the senders against the export before saving the pairing.
- After account verification, the wizard suggests the contact name from the export or your previously saved label. Press Enter or type `y` to accept, or type a different label. The earlier preview uses generic sender labels for privacy.
- Type `y` or `yes` to send one pending item privately. Inspect that item in Telegram. Type `all` to send the remaining history. Any other answer stops the import. A single item may include separate replies for a label, long caption, or translated speech.

Keep the computer awake and the terminal open. T-3PO spaces requests at least 1.05 seconds apart to respect [Telegram's per-chat rate guidance](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this). Model processing, uploads and rate limits add time. All history posts use silent notifications. They appear as new bot messages with original sender and UTC date labels. The importer never sends, forwards, reacts, marks messages read or types in the original conversation.

### Set a contact label after import

Once the importer has exited, run this in a private terminal. The command uses the existing local pairing. It needs no token and sends nothing.

```sh
.venv/bin/python -B -m t3po contact
```

The first suggestion comes from the exported chat name. If that is missing, T-3PO looks for the contact's name on an eligible message and falls back to `Friend`. To use a different archive, supply its path after `contact`. With no archive and one paired chat, you can type a name manually. A saved label takes precedence on later runs.

New history posts and live messages use the chosen label. Your own messages use `You`. Previously delivered posts stay unchanged. The name is saved in the private database for the verified bot, owner and chat. Routing always uses numeric IDs. If an item was interrupted, finish it with `setup` before changing the label so its original text remains consistent.

## What gets copied

| Original | Private mirror |
| --- | --- |
| Text and captions | Your wording stays intact. Your friend's Cyrillic text gets an English translation first, followed by the original unless you hide it. Commands remain text and link previews are disabled. |
| Forwarded messages | **↪ Forwarded** appears below the sender when Telegram marks a message as forwarded. The label omits the original source. Replies to forwards get no label of their own unless they are also forwarded. |
| Replies | A native reply links to a confirmed earlier copy when possible. Missing or external parents stay unlinked. |
| Photos | Original photo with a **🔍 Read & translate** button. Use it once the listener is running. Photos over 10 MB and up to 50 MB travel as documents. |
| Videos, round videos and voice notes | Original playable media first, then a reply for detected Ukrainian speech. Videos sent as files stay documents. |
| Stickers and animations | Supported formats are uploaded. Stickers and round videos receive a separate label reply. |
| Disappearing media | A fixed notice directs you to the original chat. There is no copying or translation of the attachment or caption. |
| Protected messages | Skipped when identified. Events omitted by Telegram cannot be reconstructed. |
| Missing, unsafe, unsupported or oversized media | A private notice, retaining eligible text. The upload ceiling is 50 MB. |

Cyrillic text is assumed to be Ukrainian for this chat. Other languages, acronyms, stylized images and noisy or very short speech can give incorrect results. OCR reads text and does not describe a scene. The audio reader handles up to 16 embedded streams and one hour of audio summed across tracks. Check the original for anything important.

## Stop, resume and verify

Press Ctrl+C to stop. Run `setup` again with the same bot, archive and local database. Completed records and confirmed parts are skipped. A confirmed rate-limit rejection gets one delayed retry. If delivery is uncertain, inspect your private bot chat first. Type `seen` only if that post arrived, or `absent` only after confirming it did not. Press Enter if unsure. A post confirmed manually may lack a reply link because its Telegram ID was never returned.

Keep the export until you have verified the imported timeline and any missing media. The wizard leaves Chat Automation off and never deletes the archive. **Keep the pairing database** at `~/.local/share/t-3po/mirror.sqlite3`. It contains the contact label, numeric IDs, delivery state, part types, preferences and recent request identifiers. It contains no tokens, transcripts, captions or media. While a post is incomplete, a temporary checksum helps detect changes to text between attempts. If setup reports a changed partial item, restore the same archive and models. The checksum is cleared when the item finishes. Removing it loses pairing and duplicate protection. An older installation with `private/mirror.sqlite3` should move the database to the new location while all processes are stopped, retaining a private backup. Never overwrite an existing destination.

## Other commands

The checker accepts a JSON or ZIP path and requires only Python 3.10+ for counts. The sample accepts `--start` and `--limit` to preview up to 20 eligible entries. The clip command translates a local recording you have permission to process. These commands do not contact Telegram.

```sh
python3 -B tools/inspect_export.py "/path/to/result.json"
.venv/bin/python -B -m t3po preview-chat --consent --start 6 --limit 5
.venv/bin/python -B -m t3po preview "/path/to/recording.ogg"
```

The separate `pair` and `replay-media` commands remain available for media-only setups. Use `setup` for chronological imports. Running media replay or listening first would put those posts ahead of older text.

### Live translation after import

Wait for the importer to finish and verify its timeline. Run only one process for the bot. For live messages, enable [Secretary Mode](https://core.telegram.org/bots/features#business-bots) and connect the bot under **Settings → Chat Automation** to just the selected conversation. Leave all optional permissions off for a read-only mirror. The listener verifies the private chat and owner for each connection.

**Sending starts off.** To send from the private bot chat, first run the listener. In Telegram's Chat Automation settings, grant **Reply to Messages** for the selected contact only. Leave mark-as-read, deletion, payment and profile permissions off. Open `/settings` in the bot, verify the destination, tap **Enable sending…** and **Confirm sending**. If T-3PO is waiting for a connection, save a change to the reply permission while it is listening or wait for a new message in the selected chat. Check `/status` again.

While sending is on, ordinary new messages you send to the bot go to the selected contact from your Telegram account. T-3PO sends your words unchanged, with no translation or confirmation prompt. Single photos, videos, voice notes, round videos, audio, files, stickers and animations use Telegram's existing file IDs. Edits apply only to text or captions on messages successfully sent during this activation. Deletions stay on their original side. Type **`/stop`** or tap **Turn sending off** to stop sending and keep receiving translations.

- Commands, button taps, old messages and messages waiting at startup stay private. Forwards, grouped albums, scheduled messages, spoilers, protected content and disappearing media are excluded. Send unsupported items in the original chat.
- Reply to a new live copy or a message you successfully sent through this version. Imported posts and older copies lack verified reply targets. T-3PO refuses an unresolved reply. If the target disappears during delivery, [Telegram can deliver the message without a reply link](https://core.telegram.org/bots/api#replyparameters). T-3PO warns you when it cannot confirm the link.
- [Telegram requires an incoming message from your contact within the last 24 hours](https://core.telegram.org/bots/api#businessbotrights). Your own direct message does not reopen this window. T-3PO checks permissions before every send and reports failures privately. It skips messages older than five minutes and never queues or retries a failed or uncertain delivery. If delivery is unconfirmed, check the original chat before trying again.
- The private pairing database stores the sending switch, connection ID, permission status, message IDs, dates, content types and delivery state. The relay stores no message bodies or files there. Your existing translation context preferences still apply to confirmed outgoing text and captions.

New live stickers and animations appear in the same order as incoming text. Plain stickers appear on their own. Forwarded stickers receive a separate linked label. Animation captions follow your translation preferences. T-3PO reuses Telegram file IDs for stickers and GIFs without downloading them for OCR or speech recognition. It cannot recover a skipped update from a previous listener.

Forwarded text and captions use local translation and stay out of the conversation context. The live listener skips forwarded photos, including their captions. [Telegram's forwarding metadata](https://core.telegram.org/bots/api#messageorigin) describes where a message came from and cannot reliably identify news photos. The history importer still handles exported photos separately.

Agree with your contact on any cloud use before enabling it. Automatic text translation shares eligible incoming text and captions with OpenAI. When context is on, excerpts can include both participants' words. Image processing shares the entire selected photo, which can include faces or personal details. The two settings are independent. Review [Telegram's content terms](https://telegram.org/tos/content-licensing), [its business bot rules](https://telegram.org/tos/bot-developers) and [ChatGPT data controls](https://help.openai.com/en/articles/7730893-data-controls-in-chatgpt).

Use the [Codex CLI](https://developers.openai.com/codex/noninteractive/) signed in with ChatGPT. Run `codex login status` in your own terminal. T-3PO needs no copied subscription token or API key. It requests GPT-6 Luna with low reasoning at standard speed. Codex uses the [plan allowance or available credits](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business). ChatGPT Instant text pricing does not apply. There is no automatic switch to API billing. Review any extra credit or recharge settings on your account.

The following Bash example starts both Codex modes on the first run. Omit `--codex` for offline defaults. A stored preference takes precedence over this initial flag on later runs. You can enable either mode separately in the bot. Pillow is required to send a sanitized image to Codex. Local OCR also needs the Tesseract libraries and models described below.

```sh
(
  read -rs -p "Bot token: " T3PO_BOT_TOKEN
  echo
  export T3PO_BOT_TOKEN
  read -rp "Contact's numeric Telegram ID: " FRIEND_ID
  .venv/bin/python -B -m t3po listen --friend-id "$FRIEND_ID" --consent --codex
)
```

#### In your private bot chat

**Four or more photos from the same incoming Telegram album appear in a grid.** T-3PO waits about a second for consecutive photos in that album, up to [Telegram’s limit of ten](https://core.telegram.org/bots/api#sendmediagroup). One to three appear separately. Standalone photos keep their sender label and button, even if several arrive close together. Existing posts stay unchanged.

Album photos have no sender labels or buttons. Written captions and translations stay with their photos. Reply to a particular photo with **`/ocr`** to scan just that image immediately. If Telegram rejects the album format or size, T-3PO tries individual copies. If delivery is uncertain, it skips automatic retries to avoid duplicates.

| Action | What happens |
| --- | --- |
| Reply to a mirrored photo with `/ocr` or tap **🔍 Read & translate** | The selected reader immediately transcribes that photo and translates Ukrainian into English. The result replies to the photo. With Codex photos enabled, OpenAI receives the whole selected image and fixed instructions, without chat context or captions. This also works on older confirmed photos. |
| Reply to a mirrored photo with 🔍 | T-3PO offers a button for that photo and waits for your tap before scanning. |
| `/settings` or `/status` | Check the sending destination and permission, or change text, photo and context preferences. Enabling sending or switching to Codex requires confirmation. Reopen settings if a panel has expired. |
| `/stop` | Turn off sending to the contact. The listener keeps mirroring incoming messages. |
| **Hide original text** or **Show original text** | Choose whether to include the source below a translation. This applies to new messages, captions, history copies and text read from photos. |
| `/offline` | Turn both Codex modes off and clear translation context. Sending and mirroring keep their current settings. |
| `/codex` | Open the text opt-in. Photo settings stay separate. |
| `/forget` | Confirm removal of cached text for this conversation. Pairing, delivery mappings and Telegram posts stay intact. |

By default, T-3PO shows both versions with a divider on its own line.

```
Good morning!
➖➖➖➖➖
Доброго ранку!
```

Open `/settings` and tap **Hide original text** for translation only. If a translation fails, is identical or isn't needed, the original stays visible. The choice survives restarts and affects only how new copies appear. Existing posts, photo attachments, translation providers and context settings stay unchanged.

Only the paired owner can operate the controls. Start the listener before requesting a scan. On startup, queued business messages use local processing and old taps and `/ocr` replies are ignored. Queued `/offline` commands are honored. T-3PO skips scheduled scan commands, commands over five minutes old and rapid repeat requests. If a request expires, try again. Photos attached as documents, protected or disappearing items and inaccessible posts are ineligible for OCR.

Incoming Cyrillic texts and captions are treated as Ukrainian. T-3PO copies your own direct messages unchanged when Telegram supplies them. With Codex enabled, the model gets at most ten recent eligible messages by default. For replies it can also see the cached parent and three earlier and three later neighbors, all preceding the new message. Overlaps are removed. The combined excerpt is limited to 8,000 characters. The export never seeds the cache. Audio, including voice notes and videos, stays on the existing local speech path. Live clips over the [Telegram download limit](https://core.telegram.org/bots/api#getfile) may remain playable without translation.

#### Live translation speed

The first eligible text or caption starts a private [Codex app server](https://developers.openai.com/codex/app-server/). Two translations can run at once. Each gets a new temporary conversation with only the permitted context, captured in arrival order. T-3PO holds faster results behind earlier messages so replies stay attached. You see one final translation. Private controls and outgoing messages can still be processed while translations run. Telegram pacing, photo scans and local speech processing can still delay delivery.

The process stops after ten idle minutes, when you turn off text translation or clear context, and on normal listener shutdown. The next eligible request starts a fresh process. Its private temporary directory references the current user's owner-only Codex login file through a symbolic link. T-3PO never reads or copies the token. No Telegram credential, user config, tools, or previous thread history goes to the process. This requires the Codex CLI's isolated ephemeral threads and a file-based ChatGPT login. An incompatible CLI, unavailable login, rejected output or timeout causes local fallback. Unusually large bursts can also fall back to local translation to limit queued work.

If both translators fail, the original remains visible with a notice. Each requested Codex photo scan uses a separate single-use process. A failed Codex photo request offers an offline retry.

#### Keeping context across restarts

By default the cache lives only in memory. To keep context across restarts install the optional dependencies and append `--remember-context` to the listener command each time.

```sh
uv pip install --python .venv/bin/python -r requirements-context.txt
```

T-3PO encrypts message text using a key in the OS keyring (Secret Service or macOS Keychain). If a secure store cannot be used, it falls back to memory and reports that in the terminal. The owner-only `~/.local/share/t-3po/context.sqlite3` contains encrypted text plus readable routing IDs and dates. Context expires after 30 days or 2,000 messages, whichever comes first. Customize the limits with `--retention-days`, `--context-limit`, `--recent` and `--reply-radius`. Verified edit and deletion updates remove cached text without editing previous mirror posts.

After stopping the listener, `.venv/bin/python -B -m t3po clear-context` clears the sole selected conversation locally without contacting Telegram. Use `/forget` for a specific paired conversation. Local deletion does not erase backups, Telegram posts or provider records. Press Ctrl+C to stop listening and disconnect in Telegram to revoke access.

## Before sharing the source

Never publish a copy of the whole working directory. The default import ZIP and pairing database live outside the checkout. Local models, environments, credentials and the temporary `import/` folder are ignored by Git. Use the following checks, review the staged content and inspect author metadata before publishing any history.

```sh
python3 -B tools/check_privacy.py
git diff --cached --check
git status --short
```

The checker looks for risky paths and common credential, contact and local path patterns in staged and non-ignored working files. It cannot recognize every secret or inspect commit metadata. To produce a source-only ZIP from the reviewed commit without Git history, use `git archive --format=zip --output=../t-3po-source.zip 'HEAD^{tree}'`.

## Install the media runtime

Use Linux or macOS and Python 3.12 with [uv](https://docs.astral.sh/uv/). The two model downloads need about 1.8 GB. This setup step requires internet access. Runtime speech processing uses the local model files.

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
uv pip install --only-binary=:all: --python .venv/bin/python -r requirements-ocr.txt
.venv/bin/python -B -m tools.install_ocr
.venv/bin/python -B -m unittest discover -s tests -v
```

The optional FFmpeg executable enables generated-media tests. Runtime decoding uses PyAV. The models are [Whisper medium converted by SYSTRAN](https://huggingface.co/Systran/faster-whisper-medium) and [Helsinki-NLP OPUS-MT Ukrainian to English](https://huggingface.co/Helsinki-NLP/opus-mt-uk-en) using the [Sams200 CTranslate2 conversion](https://huggingface.co/Sams200/opus-mt-uk-en) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Set `T3PO_MODEL` to another local multilingual Whisper directory to trade accuracy for speed.

The optional photo reader uses Pillow, tesserocr and the [Apache-2.0 Tesseract fast models](https://github.com/tesseract-ocr/tessdata_fast) for Ukrainian and English. The installer checks the pinned model files before use. If compatible binary wheels are unavailable, omit the two OCR installation commands. Codex photo input needs only Pillow from the OCR requirements.

## Project notes

- [Choosing an album photo for OCR](docs/superpowers/specs/2026-12-19-album-ocr-design.md)
- [Translation layout and original text](docs/superpowers/specs/2026-12-19-original-text-design.md)
- [Forwarded labels](docs/superpowers/specs/2026-12-18-forwarded-labels-design.md)
- [Photo controls plan](docs/superpowers/plans/2026-12-18-photo-controls.md)
- [Live translation design](docs/superpowers/specs/2026-12-18-live-translation-design.md)
- [Photo button design](docs/superpowers/specs/2026-12-18-photo-button-design.md)
- [Design and safety checks](docs/superpowers/specs/2026-12-18-telegram-mirror-design.md)
- [First milestone implementation plan](docs/superpowers/plans/2026-12-18-offline-export-check.md)
- [Offline history preview plan](docs/superpowers/plans/2026-12-18-history-preview.md)
- [Private chronological history plan](docs/superpowers/plans/2026-12-18-private-history.md)

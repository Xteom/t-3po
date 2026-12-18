# T-3PO

A private English mirror of one Telegram conversation. Read your friend's Ukrainian messages in English, then reply in English to the same message in the original chat. She keeps using Telegram as usual.

**Current stage · Local setup and planning.** No bot is connected. Nothing has been imported, translated or sent. Development starts with made-up messages.

## What you can do now

1. **Discuss the scope with your friend.** Ask whether she is comfortable with translating the old conversation as well as new messages, pictures and voice notes. Describe where the copies will live. Before using a translation service, agree on that provider, what it receives and how either person can stop. We can work with fictional messages while you decide.
2. **Prepare a local copy when ready.** In [Telegram Desktop](https://desktop.telegram.org/), open just her chat. Choose **⋮ → Export chat history**, select **Machine-readable JSON**, the full available date range, photos and voice messages. Choose a size limit that includes the files you want. Keep the whole folder together, including `result.json` and the media subfolders. Save it somewhere private outside this repository. [Telegram's export instructions](https://telegram.org/blog/export-and-more) and [file layout](https://core.telegram.org/import-export) explain the format.
3. **Optionally reserve a bot name.** Open [@BotFather](https://t.me/BotFather), send `/newbot`, choose a display name and an available username ending in `bot`. Keep the token in a password manager. Leave the bot disconnected from your Telegram account. We'll start the private bot chat when pairing is ready.

**What to share here** — “The export is ready” is enough. Keep the token, login codes, API keys and conversation files private. No paid API key or hosting is needed for the offline work.

## Who does what

| Stage | Your part | My part | Ready to advance when… |
| --- | --- | --- | --- |
| 1. Offline inspection | Prepare the single-chat export when convenient. | Build a local checker and test malformed exports, replies, missing files and privacy with synthetic data. | The checker reports totals without message content, credentials or network access. |
| 2. Private preview | Start the bot privately, verify the destination and review the proposed translation cost. | Pair only your account, build a translation preview with synthetic examples, and test the destination restriction. | You recognize the private mirror and approve the translation quality, provider and spending limit. |
| 3. One-time import | Keep Chat Automation disconnected. Review a small sample in your own bot chat before the full run. | Translate incoming history, preserve your English, rebuild reply links, label dates and handle interruptions. | A replay test reaches only the owner, and restarting skips confirmed posts. You accept the timeline. |
| 4. Live rehearsal | Use a separate test conversation with a willing participant. | Verify incoming translations, photos, voice notes, reply targets, edits, duplicate prevention and rejected sends. | Test replies land on the intended message. Failed or uncertain sends never retry automatically. |
| 5. Go live | Select only your friend's chat in Telegram and decide when to enable sending. | Check the connection and permissions, test receive-only mode, and document how to stop or restart the service. | You can read the English mirror and deliberately reply from it. |

## What the import will look like

Both sides will appear as new bot posts **in your mirror only**, oldest first, with the original sender and date. The importer will be separate from live delivery. It will have one verified destination and no business connection. An old message from you will be a historical copy, never an instruction to send it again.

Mute the private bot chat before a large replay if you want to avoid notifications. At [Telegram's recommended pace](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this), 10,000 single-post messages take roughly 2 hours 47 minutes just to post. Media, translation and retries can add time. We will check for new messages since the export before switching to live operation.

## Once live

For the rehearsal and later the real conversation, use [Secretary Mode](https://core.telegram.org/bots/features#business-bots) in BotFather and **Settings → Chat Automation** in Telegram. Select just the intended chat. The bot needs permission to reply when you enable sending. It does not need deletion, profile management or payment permissions. Disconnect it in Chat Automation to stop account access.

If Telegram rejects a message under its [24-hour reply rule](https://core.telegram.org/bots/api#businessbotrights), only you see the error. The bot will never save that message for automatic delivery later.

> **Message not sent.** It’s been more than 24 hours since her last message. Send it in the original chat or wait for her to message you again.

## Project notes

- [Design and safety checks](docs/superpowers/specs/2026-12-18-telegram-mirror-design.md)
- [First milestone implementation plan](docs/superpowers/plans/2026-12-18-offline-export-check.md)

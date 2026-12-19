# T-3PO • One English mirror for one Telegram conversation

The owner reads and replies in a private chat with T-3PO. Their friend keeps using the existing chat. Her Ukrainian messages stay there, and the owner's replies reach her in English. Only the owner writes replies. Translation never authors a response.

**Implementation status.** The [setup guide](../../../README.md) covers offline checking, local text, speech and photo text translation, private pairing and chronological import from a single ZIP or JSON export. Live operation now includes messages and on-demand photo translation. See the [photo controls](2026-12-18-photo-button-design.md) and [live text design](2026-12-18-live-translation-design.md). Sending messages to the friend remains disabled.

## 1. Import before enabling live replies

Use a dedicated bot and a single [Telegram Desktop JSON export](https://core.telegram.org/import-export). The owner starts the bot privately and verifies the destination. Keep the bot disconnected from Chat Automation during initial import. This removes its authority to act as the owner while it posts historical copies. A full Telegram client would require an account session. A local archive alone would lose the scrollable Telegram history the owner wants.

1. **Inspect locally.** Open one personal chat export. Report aggregate counts and missing media without displaying message text, names or identifiers. Reject account-wide exports. No credentials, network calls or writes to the archive.
2. **Pair privately.** Bind the mirror to the owner's verified numeric Telegram ID using an owner-initiated private exchange and local confirmation. Never adopt the first stranger to send a message. Require the selected friend and owner to be distinct. Verify the export belongs to the intended conversation before posting.
3. **Preview the cost and content.** Test with synthetic data first. With permission for the selected content and provider, estimate translation volume and show the owner a small sample before starting a large job. Skip protected content. Replace identified self-destructing items with the private notices below before looking up any files or translating anything. Do not follow external URLs or media paths outside the export.
4. **Replay once.** Post both sides as new, silent bot messages in chronological order. Use the sender and original date as labels. Preserve the owner's English, translate the friend's messages, include available photos, videos, round videos and voice notes, and mark missing or unsupported media. Recreate replies using mirror message IDs where possible. Treat commands and links in the archive as inert text. Disable link previews.
5. **Resume safely.** Store mappings in SQLite keyed by owner, friend and original message ID, scoped to this bot. Record pending work before each request and the returned ID after success. Skip completed rows on restart. If Telegram may have accepted a request, stop for reconciliation instead of blindly resending. Respect [per-chat limits](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this) and Telegram retry delays. Ordinary startup never initiates a replay.

**Routing rule.** The importer can call only a mirror writer with a fixed, verified owner destination. It has no business connection, forwarding operation, arbitrary recipient, or access to live delivery. Exported IDs can identify records and resolve local replies. They cannot select a destination. Disable the live process during replay. Ignore owner input from before live activation, including anything typed during import. Never post a test message, typing indicator, reaction or read receipt to the original chat during import.

### Ordinary videos and voice messages

Send the original playable item to the paired owner before attempting speech recognition. Handle Telegram videos, round video notes, videos uploaded as documents and voice notes in both history and incoming business updates. Preserve the original caption. Use a separate reply for an export label when Telegram cannot attach a caption to the media.

Process audio locally, track by track. Identify speech spans with Silero, recognize Ukrainian with multilingual Whisper and translate those spans into English with OPUS-MT. Attach the translation as a native reply to the mirrored item. Silent and non-Ukrainian recordings need no translation reply. Keep the original playable even if decoding, downloading or translation fails, and tell the owner when processing failed. Never send audio or translation text to the friend.

### Disappearing media

When Telegram identifies a disappearing photo, show this one-line notice in the owner's mirror.

> View this self-destructing photo in the original chat.

Use the corresponding wording for videos and voice notes. If the type is unknown, say “Check the original chat for this self-destructing message.” Keep the notice in the conversation timeline even if the item has already expired. The original may no longer be viewable. Do not fetch, store, translate or repost the media, thumbnail or caption. Keep the notice out of AI context and out of the original chat.

The offline checker counts records marked with a positive [`self_destruct_period_seconds`](https://core.telegram.org/import-export#message). Replay can use the same notice text. Live delivery depends on the [Bot API](https://core.telegram.org/bots/api#message) exposing a recognizable event. An absent file, a forwarding restriction or a chat-wide auto-delete setting alone does not tell us that a particular photo was view-once. If an item is omitted entirely, there is no event to mirror.

## 2. Switch to live operation

After import, the owner enables [Secretary Mode and Chat Automation](https://core.telegram.org/bots/features#business-bots) and restricts access to the selected conversation. Verify the active connection, owner and chat on each update. Ignore unrelated updates before storing or translating anything. Begin with outbound sending disabled. Cover the gap between export and activation with an overlapping final export while still disconnected, if needed. Show any remaining gap to the owner.

| Event | Expected behavior |
| --- | --- |
| Telegram identifies self-destructing media | Send one private text notice as described above. This rule takes priority over ordinary translation. |
| An ordinary video or voice note arrives | Mirror the original and attach English text for Ukrainian speech as described above. |
| Friend sends text or a photo | Mirror the English translation, preserving tone and recent context. Include the original media, translate captions, and read image text only after the owner taps its button. |
| Owner writes directly in the original chat | Mirror their English unchanged when Telegram supplies the update. Suppress echoes of messages already sent through T-3PO. |
| Owner sends a new message in the private mirror after enabling live delivery | Deliver once in English through the verified connection to the selected friend. Never route setup commands, bot posts or replay records to the friend. |
| Either person replies to a message | Resolve the other side using the stored mapping. Use a native reply. Reject an unresolved outgoing reply with a private explanation. Verify historical ID compatibility in a test conversation before enabling replies to imported messages. |
| Someone edits a message | Update the matching copy where permitted. Report a rejected outgoing edit to the owner. Never turn an edit into a new send. |
| Someone deletes a message | Leave the other copy alone. |

**Expired window.** If Telegram rejects a send because of the [24-hour rule](https://core.telegram.org/bots/api#businessbotrights), reply privately to the failed message with “Message not sent. It’s been more than 24 hours since her last message. Send it in the original chat or wait for her to message you again.” No countdown, shortcut, queue or automatic resend. Distinguish other failures from expiry. For an uncertain outcome, say “Delivery unconfirmed. Check the original chat before trying again.”

## 3. Privacy and release checks

Use Python and SQLite locally. Keep credentials, the export, media, logs and the database outside version control. Keep translation context short and avoid retaining raw content in logs. Keep private AI processing off until the owner and friend have agreed to the scope, including history and media, and the applicable [Telegram AI terms](https://telegram.org/tos/content-licensing) and [bot terms](https://telegram.org/tos/bot-developers) have been addressed. Stop processing on withdrawal. Decide on provider, retention and cost before enabling real translation.

- Test a two-sided synthetic archive with a fake Telegram transport. Every import request must target the verified owner, with no business connection and no cross-chat reply. Test incorrect IDs, malicious content, restart, missing parents and rate limits.
- Test blocked sends, unknown outcomes, duplicate updates, stale input at activation, unrelated chats and revoked permissions. Assert zero delayed sends when a new incoming message reopens the window.
- Rehearse with a separate test conversation before enabling outbound delivery to the friend. The owner checks translations, reply targets and the imported timeline. Keep a disconnect option available through Telegram settings.

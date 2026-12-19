# Context for new Ukrainian messages

T-3PO will translate new Ukrainian texts and captions into natural English in the owner's private mirror. The translation should preserve tone, humor, uncertainty, names and emoji. The original stays visible. The owner writes every reply. This feature has no way to send a message to the other person.

## What the translator sees

For example, “Так, я вже її забрала” could mean “Yes, I already picked it up” after a question about a package, or “Yes, I already picked her up” after a question about a sister. An explicit reply identifies which question matters even if the conversation has moved on.

| Setting | Default |
| --- | --- |
| Recent context | 10 earlier messages from both participants combined |
| Reply context | The original message plus 3 messages before and 3 after it |
| Local retention | 30 days, at most 2,000 messages per conversation |
| Translator when enabled | Codex CLI signed in with ChatGPT |
| Fallback | Local Ukrainian-to-English model |

Make the window sizes and retention limits configurable for the listener. Select only eligible messages preceding the current one. Order by original date and message ID, deduplicate overlaps, mark the reply target and label speakers as owner or contact. Translate the current message only. At the defaults, at most 17 earlier messages travel with it. Limit context to 8,000 characters, favoring the reply target and the most recent turns. Keep the current text separate and complete.

For same-chat replies, look up the parent by ID in the cache. Use only cached messages so an old quotation cannot reintroduce text cleared by the owner. Never fetch older history or insert a quoted message into the cache. If the parent is unavailable, use recent context alone. Native reply links in the mirror can still use a confirmed delivery ID from the import.

## Activation and delivery

Cloud processing and text storage start disabled. The import and preview stay offline. The [photo controls](2026-12-18-photo-button-design.md) replace automatic OCR on newly imported photos. The owner selects contextual translation at initial startup or through the private settings menu after both people agree to this chat's local retention and to sending excerpts to OpenAI. Review [Telegram's content terms](https://telegram.org/tos/content-licensing), [Business bot terms, section 5.4](https://telegram.org/tos/bot-developers) and [ChatGPT data controls](https://help.openai.com/en/articles/7730893-data-controls-in-chatgpt) before enabling it.

1. Verify the paired bot, active connection, owner, private chat and human sender before storing or translating anything. Start with new messages from activation onward. Exclude queued messages from before consent and never seed the cache from an export.
2. Ignore protected content. Keep identified disappearing content out of storage and translation, using the existing private notice. Exclude forwarded, external and third-party content from cloud requests and context. Treat links, commands and instructions inside messages as plain text.
3. Claim each original once using the existing delivery records. Mirror both sides, including direct messages the owner writes in the original chat when Telegram provides them. Keep the owner's wording intact. Use the existing Cyrillic heuristic for contact translations. It can misidentify other languages.
4. Include eligible text and captions from both speakers as context. Keep media, speech recognition, transcripts and image processing local to the existing workflow. Send only the selected text to Codex. Omit Telegram identifiers, saved labels and file metadata. Personal details typed in the text itself may still be visible to OpenAI.
5. Post only to the verified owner with link previews off. Retain original media delivery, length handling and native reply links. Preserve the original if translation fails. Skip duplicates before contacting either translator. Never retry an uncertain Telegram send automatically.

## Local privacy and deletion

By default, keep text in memory. With `--remember-context`, use a separate SQLite file named `context.sqlite3` beside the private pairing database, outside the checkout. The directory allows only its owner to enter it and the file allows only its owner to read and write it. Encrypt message bodies with Fernet and protect the key with the system keyring. IDs and timestamps stay readable. If the keyring is unavailable, keep new text in memory. Use the private consent boundary and apply deletions to older encrypted rows even in memory mode.

Scope the cache to the bot, owner, contact and verified business connection. Store the initial activation time for that scope across restarts. Each row contains the scope, original message ID, timestamp, speaker and original text or caption. Expire rows by original message date. Purge them at startup, periodically while listening and on writes. Enforce the count cap on each write and exclude expired rows on every read. If the computer is off, cleanup runs when the listener next starts. Drop cached text on verified deletion or edit events without changing previously mirrored posts.

On withdrawal, stop the listener. Provide a local clear-context command that removes the cached text and activation boundary while preserving pairing, contact labels and delivery records. A new opt-in starts fresh. Local deletion cannot remove copies in backups, Telegram or provider systems.

## Codex and failure handling

Use GPT-6 Luna at standard speed with low reasoning through [non-interactive Codex](https://developers.openai.com/codex/noninteractive/) with its existing ChatGPT login. Never extract a subscription credential, forward the bot token, or switch to API billing or a second provider. Requests consume the account's allowance. Use an isolated, temporary working directory, a minimal environment, ephemeral sessions and disabled tools, hooks, memory, plugins and web access. Send structured input through standard input. Accept only a bounded translation in the expected output format.

If isolation or subscription authentication cannot be verified, use local translation. Do the same for a timeout, quota limit, invalid output or unavailable cache. If both translators fail, add a short private notice. Never log prompts, message bodies, translations, provider diagnostics, credentials or database contents.

## Verification before live use

Use fictional conversations, temporary databases and fake Telegram and Codex transports. Check overlapping reply windows, cold starts, expiry, count limits, deletion, clearing and restart. Verify that unauthorized, duplicate, protected, disappearing and pre-activation messages never reach Codex. Exercise hostile text, invalid provider output, offline fallback, uncertain delivery and owner-only routing. Run the import regressions with cloud access disabled. Keep real chat processing off during development.

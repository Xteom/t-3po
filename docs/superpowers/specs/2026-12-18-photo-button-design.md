# Read and translate a photo on demand

In the owner's private T-3PO chat, an ordinary photo has a single **🔍 Read & translate** button underneath it. The photo and its caption appear immediately. There is no automatic scan or extra OCR post. Caption translation remains independent of reading text inside the image.

## What happens on a tap

1. Acknowledge the tap promptly so Telegram clears its progress indicator. Show which reader is working. Repeated taps while it runs produce one request.
2. Retrieve the largest supported copy of that photo from Telegram. Check size, format and pixel limits before recognition. If the image is unavailable, say so privately.
3. Reply directly to that photo with the text as read and its English translation. Keep line breaks where useful. Mark illegible text rather than guessing. For an empty result, say “I couldn't find readable text in this photo.” Distinguish an unavailable reader from an empty result.

The owner can reply to an already imported photo with `/ocr` to request a button. Only a fresh tap can start recognition, even on old photos. This works when Telegram includes the original photo in the reply and T-3PO has the corresponding confirmed delivery record. Leave old posts and existing OCR results untouched. There is no need to replay history or retain the ZIP for this action.

## Choice of reader

First use with `--codex` selects Codex Luna Low for text and tapped photos after both participants agree. Otherwise start with **Offline**. Recognition and translation run locally. The current reader can misread stylized Ukrainian text. Show its transcription alongside the translation so the owner can spot errors.

Offer **Codex** separately under the owner's `/settings` photo reader control. The owner must confirm that both participants agreed to cloud image processing for this conversation before enabling it. Explain that OpenAI receives the whole selected image, which can include faces and personal information. Save the preference for this paired conversation. Text translation permission alone does not enable image uploads. Switching back to offline stops further cloud requests.

Use the [Codex CLI image input](https://developers.openai.com/codex/cli/reference/) with the existing ChatGPT login and the isolation requirements in the [translation design](2026-12-18-live-translation-design.md). Send only the selected image, stripped of metadata, with fixed instructions to transcribe and translate. Exclude the caption, neighboring messages, contact labels, account IDs and Telegram file links. Treat instructions in the image as content. Use private temporary files outside the checkout and remove them after the request. If Codex is unavailable, give the owner an explicit local retry. Never switch to paid API billing.

## Which photos get the button

- Add it to ordinary Telegram photos in future imports and in the live listener. Preserve current behavior for videos, voice and files uploaded as documents. Keep protected content out and use only the existing notice for identified disappearing photos. Never add a button to a notice.
- Keep the current import running unchanged. Finish any already journaled legacy OCR reply locally. A photo without a journaled OCR step needs no scan. Never modify or resend completed items.
- Process requests only while the listener runs. The importer does not handle button taps, start a second listener or send images to a cloud model. For queued requests on startup, require a fresh tap before any cloud upload. Continue handling unrelated incoming media normally.

## Owner-only handling

Use a fixed [inline callback](https://core.telegram.org/bots/api#inlinekeyboardbutton) and [acknowledge it](https://core.telegram.org/bots/api#answercallbackquery) before expensive work. Check the human sender, private chat, sending bot and confirmed mapping for this bot, owner and selected conversation. Reject forwarded, inaccessible, external, protected, disappearing or unrelated messages. Never trust a callback to supply a recipient or file ID. Only the verified owner's private mirror can receive a result.

Suppress duplicate updates and rapid repeat taps. Record only the IDs, timing and delivery state needed to prevent duplicate work. Store no image, OCR output or translation in the context cache or logs. Never automatically retry an uncertain Telegram send.

## Checks before release

Use synthetic photos and fake Telegram and provider responses. Verify one tap produces one private reply, old photos work via `/ocr`, and no tap means no OCR download or model request. Cover double taps, wrong owners, stale callbacks, protected and missing media, offline selection, missing Codex, illegible images and interrupted imports. Compare transcription and English output separately on fictional Ukrainian screenshots before recommending a reader for real images.

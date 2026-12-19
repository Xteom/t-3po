# Private photo controls implementation plan

> **For agentic workers:** Use superpowers:subagent-driven-development or superpowers:executing-plans task by task. Check each task after its tests.

**Goal**  A deliberate tap on a verified mirror photo is the only path to cloud image recognition. Telegram settings select offline or subscription translation independently for text and images.

**Architecture**  Keep history delivery separate from interactive polling. Use the verified owner's private bot chat for callbacks, settings and replies. Use an isolated Codex process with a fixed image-capable model and no API fallback.

**Tech stack**  Python, SQLite, Telegram Bot API, Pillow, Tesseract and Codex CLI.

## Global constraints

Use fictional input and fake transports. Never run the real importer, listener or a paid request during tests. No stored images, bot tokens, user names or raw translation logs. No live sends to the original chat. A command alone never scans an image.

## 1. Telegram transport and history

- [x] Test that `send_media("photo", data)` has one inline callback named `photo:read`, both as JSON and multipart. Assert `api.answer_callback("id", "Reading…")` has no destination and `api.send_text("Choose", buttons=[[("Offline", "text:offline")]])` allows callback buttons only.
- [x] Implement the above in `t3po/telegram.py`. Add callback, deletion and edit updates. Keep the single-owner send boundary.
- [x] In `t3po/importer.py` stop automatic recognition for new photos. Keep the earlier layout for unfinished legacy OCR replies. Test resumability, attachment order and zero reader calls on new photos in `tests/test_importer.py` and `tests/test_private_delivery.py`.
- [x] Run `python -B -m unittest discover -s tests -p 'test_telegram.py'` and the importer and delivery suites. Expect no failed tests.

## 2. Reader and translator

- [x] Test and implement `Codex().photo(data) -> (original, english)` and `Codex().translate(text, context) -> str` in `t3po/codex.py` with `tests/test_codex.py`. A fake executable must receive only a normalized image, no keys, and no messages in command arguments. Fail closed on non-ChatGPT authentication, unsafe configuration, timeout or malformed output.
- [x] Pin `gpt-6-luna`, low effort, standard speed. Run once per request in a private temporary directory with tools and external integrations disabled. Use structured output. No automatic retries with a different model.
- [x] Provide an offline transcription and translation in `t3po/vision.py`. Test that empty and unclear results stay distinct from reader failures.

## 3. Private controls and live delivery

- [x] Use a temporary database and synthetic business updates in `tests/test_controls.py`. A new photo produces one post and zero downloads. A verified tap produces one download and one linked response. Commands, duplicate or stale callbacks, foreign chats and unverified messages produce zero cloud calls.
- [x] In `t3po/controls.py` handle owner-only settings, explicit consent, request claims and old-photo button prompts. Make `/ocr` present a button only. In `t3po/mirror.py` verify the connection before admitting live photos and texts. Wire `t3po/__main__.py` to distinguish queued controls from fresh input.
- [x] For opt-in live text use only the authorized scope and prior messages. Test overlap, restart, expiry and deletion. Never fall back to plaintext persistence when a keyring is unavailable. Use local text translation on provider failure.
- [x] Document activation and limitations in `README.md`. Verify with `python -B -m unittest discover -s tests -q`, `python3 -B tools/check_privacy.py` and `git diff --check`. Review and commit the feature locally.

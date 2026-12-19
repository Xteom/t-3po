# Forwarded labels implementation plan

> **For agentic workers** Use the executing-plans skill and track each step below.

**Goal** Show `↪ Forwarded` under the sender on new supported copies.

**Architecture** Recognize message-level Telegram metadata once and retain only a boolean in the history timeline. Format the label independently of the message text so translation input and reply routing stay unchanged.

**Tech stack** Python, SQLite, unittest and fake transports.

## Global constraints

Never include source names or IDs. Never replay completed history. Leave protected and disappearing items under their existing rules. Skip forwarded live photos. Keep forwarded text out of cloud translation and context.

### 1. History and preview

- [x] In `tests/test_history.py` and `tests/test_importer.py`, check a preview, incoming text, an outgoing caption, a sticker, and a plain reply. Check that a forwarded item interrupted before the upgrade resumes without shifting the remaining text. Run the tests and confirm that unmarked forwards fail.
- [x] Add `is_forwarded(message)` and the shared label in `t3po/forwarding.py`. Pass a flag through `t3po/history.py` and render the label in `t3po/importer.py`. Preserve the old format for a partial post only when its exact checksum matches.
- [x] Run `python -B -m unittest discover -s tests -p 'test_importer.py'` and repeat for `test_history.py`. Confirm that changed partial bodies are rejected.

### 2. Live and replay

- [x] In `tests/test_controls.py` and `tests/test_mirror.py`, demonstrate missing labels for live forwards, media without captions and exported clips. Test hidden sources, ordinary replies, skipped photos, duplicate delivery and cloud exclusions.
- [x] Use the same marker in `t3po/controls.py` and `t3po/mirror.py`. Keep the privacy check in `t3po/context.py` at least as strict as before. Document the visible behavior in `README.md`.
- [x] Run `python -B -m unittest discover -s tests -q`, `python3 -B tools/check_privacy.py` and `git diff --check`. Review the local changes before integration.

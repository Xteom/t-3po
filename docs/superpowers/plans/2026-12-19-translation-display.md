# Translation display implementation plan

> **For agentic workers** Use subagent-driven development to implement and review each task.

**Goal** Give the paired owner one persistent control for original text and make both versions easy to distinguish.

**Architecture** Share one formatter between the live listener, photo reader results and new history copies. Keep the display preference separate from translation and consent settings so existing databases and older readers remain compatible.

**Tech stack** Python, SQLite, unittest and fake Telegram clients.

## Global constraints

Show originals by default. Keep original content when there is no usable translation. Do not modify prior posts or change access to Telegram, translation providers, photo processing or context. Keep all tests synthetic and offline.

### 1. Formatting and storage

- [x] In `tests/test_display.py`, test an empty database, separate conversations, a saved preference, exact line breaks and untranslated or identical output. Run the tests before implementing.
- [x] In `t3po/display.py`, provide `translated_text(original, english, *, show_original=True)`, `show_original(db, scope)` and `save_show_original(db, scope, enabled)`. Use the exact divider `➖➖➖➖➖` between distinct versions. Preserve all source spacing.
- [x] Run `python -B -m unittest discover -s tests -p test_display.py`. Verify no chat text is stored.

### 2. Live messages, photo results and settings

- [x] In `tests/test_controls.py`, exercise both button directions, stale or unauthorized taps, restart, translation failure, captions and photo results. Check old assertions for formatting. Run the focused suite and confirm failures.
- [x] In `t3po/controls.py`, integrate the display helpers, add the current setting and the corresponding action to the private settings panel, and preserve existing translation and context behavior. Apply formatting after translation and before Telegram length handling.
- [x] Rerun the controls suite. Check that pressing the button alone cannot send content to a translation provider.

### 3. History and verification

- [x] Demonstrate the new layout and interrupted deliveries with both old and new formats in `tests/test_importer.py`. Include a changed preference on resume.
- [x] In `t3po/importer.py`, apply the shared formatter to new posts and use the exact saved checksum when resuming. Preserve normal and pre-forward-label layouts without translating twice.
- [x] Update `README.md`. Run the importer suite, full tests, `python3 -B tools/check_privacy.py` and `git diff --check`. Review before local integration.

### 4. Keep readable photo text when a translation is incomplete

- [x] Reproduce missing dates and lost transcriptions with tests in `tests/test_controls.py`, `tests/test_vision.py` and `tests/test_codex.py`.
- [x] Keep non-Cyrillic lines in the translated copy in `t3po/vision.py`. Preserve the old format for interrupted OCR imports. Accept a valid transcription with no English result in `t3po/codex.py`, while rejecting translations without source text.
- [x] Verify the photo readers, callback handling and full suite again.

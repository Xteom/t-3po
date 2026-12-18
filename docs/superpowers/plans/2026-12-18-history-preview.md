# Offline history preview implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** — Let the owner check a short, chronological sample and estimate translation volume before posting any history.

**Architecture** — Reuse the single-chat reader, protection rules and local OPUS-MT model. Keep preview separate from pairing, Telegram, media decoding and SQLite. The aggregate checker must continue to work without translation dependencies or message output.

**Tech stack** — Python 3.12, unittest, SentencePiece and CTranslate2 on CPU.

## Task 1 · Preview one private chat offline

- [x] Write synthetic CLI tests in `tests/test_history.py` and a long input test in `tests/test_speech.py`. Run them before implementation and confirm the missing command and chunking cause failures.
- [x] Share export protection and text handling between `tools/inspect_export.py`, `t3po/mirror.py` and `t3po/history.py`. Validate the chat and eligible senders before rendering. Skip protected content, replace disappearing records with notices and leave attachments unopened.
- [x] Implement `preview-chat EXPORT --consent [--start N] [--limit N]` in `t3po/__main__.py`. Show totals and five messages by default. Display UTC dates, local reply numbers, original text and translated Cyrillic friend text. Keep controls inert in the terminal. Handle long model inputs in `t3po/speech.py`.
- [x] Update the setup guide and design status. Verify the full suite, help output and a fictional two-sided export with the installed local model. Check the diff, review and commit locally.

Run `.venv/bin/python -B -m unittest discover -s tests -q` from the repository root. The preview must run without a token, print no private metadata or raw errors, create no database and make no Telegram calls. Full posting and live replies remain separate milestones.

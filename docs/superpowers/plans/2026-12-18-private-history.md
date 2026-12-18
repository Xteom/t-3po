# Private chronological history implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** — Import one authorized chat once, privately and in order. Keep the archive and runtime state outside the checkout.

**Architecture** — Read from the single selected archive without extracting it. Use one validated timeline for preview and replay. Reuse the paired-owner Telegram transport and per-original mapping, with a durable delivery record for each part. Keep live delivery separate and disabled during import.

**Tech stack** — Python, SQLite, Telegram Bot API, OPUS-MT, Whisper and optional local OCR.

## Tasks

- [x] Test and implement bounded direct ZIP and JSON access in `t3po/archive.py` and `tools/inspect_export.py`. Reject ambiguous exports, unsafe paths and links. Count missing files without reading attachment bytes.
- [x] Test and extend the owner-only HTTP adapter in `t3po/telegram.py` for photos and other Telegram media. Distinguish explicit rejection and unknown delivery. Never let export data choose a destination.
- [x] Test and implement local Ukrainian image text recognition in `t3po/vision.py`. Disable external lookups and limit decoding. Use only synthetic inputs for development.
- [x] Test and implement preflight, private state storage, ordering, labels, reply mappings, silent paced import and safe restarts. Use `t3po/history.py`, `t3po/importer.py`, `t3po/mirror.py` and `t3po/__main__.py`. Require pairing and permission before posting. Confirm a single item before bulk import. Keep unknown outcomes blocked for explicit reconciliation.
- [x] Verify with synthetic end-to-end fixtures, fake HTTP and the local models. Check aggregate export coverage without displaying real content. Audit Git history and the worktree for private data, document setup and review changes.

Run `.venv/bin/python -B -m unittest discover -s tests -q` before integration. Do not send a Telegram request on the user's behalf during development. Do not remove a source archive before setup, delivery and independent confirmation are complete.

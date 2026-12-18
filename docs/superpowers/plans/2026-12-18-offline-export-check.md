# Offline export check implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Find out how much chat history is available and which media are missing before any upload or translation.

**Architecture:** A read-only Python command takes a single Telegram Desktop JSON file and reports counts. It checks relative file references inside the export directory without opening the media. It runs independently of all future Telegram, database and AI code.

**Tech stack:** Python 3.10 or later, standard library only, `unittest`.

## Global constraints

- No credentials, network calls or writes to the archive.
- Report aggregate counts and missing media without displaying message text, names or identifiers.
- Reject account-wide exports. Do not follow external URLs or media paths outside the export.
- Use only fictional data in tests. The full project sequence and owner actions are in the [setup guide](../../../README.md#who-does-what).

---

## Task 1 · Inspect one personal chat

The [setup guide](../../../README.md) contains the owner instructions. The executable [tests](../../../tests/test_inspect_export.py) and [checker](../../../tools/inspect_export.py) replace the draft code samples from the original plan.

### Acceptance criteria

- Accept a single `personal_chat` export. Count regular messages, service events, replies, photos, voice notes, unavailable media references and self-destructing messages. A reply can also be a photo. The counts overlap.
- Print one JSON object containing only totals. Reject malformed JSON (including nonstandard numeric constants), invalid message timers and unsuitable exports with exit code 2 and a generic error on stderr. The checker reads the JSON into memory and does not verify the participants.
- Check file availability only for ordinary messages. Treat anchored paths, parent traversal, symbolic links, Windows junctions and external URLs as unavailable. Do not open the media.
- A positive integer `self_destruct_period_seconds` selects a fixed [private mirror notice](../specs/2026-12-18-telegram-mirror-design.md#disappearing-media). Count the message under `self_destructing` as well as the relevant message, reply and media totals. Skip its file checks entirely. An absent or zero timer indicates an ordinary message. Service events stay separate.
- Use the photo, video, video message or voice notice when the kind is known. Otherwise use the generic message notice. Never interpolate the caption, filename or sender. The offline command counts these notices without sending or printing them.

### Execution checklist

- [x] Write synthetic examples covering the criteria above in `tests/test_inspect_export.py`.
- [x] Confirm the tests fail before the checker exists.
- [x] Implement `inspect_export(path)` and `self_destruct_notice(item)` in `tools/inspect_export.py`.
- [x] Verify the test suite, command help and setup instructions.
- [x] Review the changes and commit the checker, tests and documentation locally.

### Verification

Run these commands from the repository root. The test suite must pass and the help text must describe how to supply the export file. No token or chat data is required.

```sh
python3 -B -m unittest discover -s tests -v
python3 -B tools/inspect_export.py --help
git diff --check
```

**Verified on Linux with Python 3.10.12.** All 18 synthetic tests passed. A system call trace on two fictional exports confirmed the checker skipped disappearing media, made no network connections and left the archives unchanged. The Windows junction test used simulated file metadata. A real Telegram chat and native Windows have not been tested.

## Handoff to private preview

The next milestone uses a fake destination first. Exercise two senders, a historical command, a missing reply parent, reconnection and a mid-import interruption. Inspect every outgoing request. Block real replay if any request carries a business connection or targets anyone except the verified owner. This milestone does not enable live sending.

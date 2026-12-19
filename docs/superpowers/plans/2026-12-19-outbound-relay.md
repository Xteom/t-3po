# Outbound relay implementation plan

**Goal** — Send only new, intentional owner messages to the selected conversation using Telegram's business connection.

**Architecture** — Keep private bot posts and business sends separate. A listener-only relay owns the permission check, per-pairing switches, message claims and reply mapping. Use SQLite, the existing Telegram client and unittest.

- [x] Write failing transport tests in `tests/test_business.py`. Add `t3po/business.py` and share the validated HTTP exchange in `t3po/telegram.py`. Verify fixed destinations, exact payloads, reply confirmation, safe errors and no retries.
- [x] Write failing routing tests in `tests/test_relay.py`. Add `t3po/relay.py` with scoped activation, connection updates, freshness checks, durable claims, native reply targets, edits, deletion markers, private errors and echo suppression. Exercise only synthetic data.
- [x] Test private controls, startup draining and live routing. Wire `t3po/controls.py` and `t3po/__main__.py` to the relay. Preserve existing inbound translation and callbacks.
- [x] Document activation, controls and failure recovery in the README. Review changes and run `python -B -m unittest discover -s tests -q`, `python -B tools/check_privacy.py` and `git diff --check`.
- [ ] On the user's existing installation only, restart the listener once with sending enabled for the selected pairing. Verify service health and permission state without sending a test message or replaying anything.

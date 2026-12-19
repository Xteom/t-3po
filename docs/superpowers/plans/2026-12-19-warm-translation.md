# Faster live translation implementation plan

**Goal** — Reuse Codex for ten minutes between requests and overlap translation while retaining conversation order.

**Architecture** — A private stdio app-server transport runs isolated ephemeral requests. A bounded listener scheduler snapshots context, submits two translations and releases finished results in arrival order. The main thread owns Telegram delivery and SQLite. The existing CLI handles photo taps separately.

1. Test the app-server protocol with a fake duplex transport in `tests/test_warm_codex.py`. Implement `t3po/warm_codex.py` with subscription-only startup, bounded messages, per-thread routing, strict result checks, clean shutdown and idle expiry. Share validation with `t3po/codex.py`. Smoke-test the installed CLI using fictitious input.
2. Add tests for delayed translations, context, settings, deletion and native replies. Split claim and delivery in `t3po/mirror.py` and integrate ordered asynchronous work through `t3po/controls.py` and a bounded queue. Keep protected content, forwarded posts and history excluded from cloud processing.
3. Test the polling loop and service lifetime in `tests/test_cli.py`. Wire startup, short polling while work is pending, completion flushing, opt-out and shutdown in `t3po/__main__.py`. Preserve the existing service entry point.
4. Measure cold and warm requests and ordered concurrency using synthetic data. Update README. Review privacy, lifecycle and ordering. Run the full unittest suite, privacy audit and diff checks. Integrate locally following the owner's preference and verify the service without sending a Telegram test.

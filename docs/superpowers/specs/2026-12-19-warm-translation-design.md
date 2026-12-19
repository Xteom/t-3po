# Faster live translations

Keep one private Codex app-server process for live text and captions. Start it on the first eligible translation and close it ten minutes after the last active request finishes, on opt-out, or on listener shutdown. Restart on demand after a crash. Each request uses a fresh ephemeral thread, the existing Luna Low model, the ChatGPT subscription and only the selected context. Keep tools, integrations, project instructions and persistent conversation history disabled. Send input over private pipes. Never copy a credential, expose a listening port, or log message content.

Allow up to two incoming translations to run concurrently. Capture eligible context in arrival order so later messages can refer to earlier ones. Post final results in order and preserve reply links. Keep the listener responsive to outgoing messages and private controls. No preview posts or provisional translations. Keep Telegram operations and the pairing database on the listener thread. Bound pending work and preserve duplicate protection.

Honor the existing privacy checks, history rules, display preferences and offline fallback. Discard stale work after deletion or a settings change so pending tasks cannot undo a privacy choice. Keep individual photo scans on the existing tap-only path and local speech processing off the cloud. Never retry an uncertain Telegram send.

Test with fictional messages and simulated failures. Check cold and warm timing, simultaneous translations, automatic shutdown, context boundaries, ordering, callbacks, replies, restarts and failure recovery. Verify the running service after deployment without sending a message to the contact.

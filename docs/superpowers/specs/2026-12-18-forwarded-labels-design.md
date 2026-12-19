# Forwarded messages in the private mirror

Show **↪ Forwarded** on a line below the sender, before any translation or original caption. Keep the existing timestamp on history posts. The sender is still the saved contact name or **You**. For media without a caption field, use the existing label reply. This is a text label. Never ask Telegram to forward the message or expose the original source's name or ID.

Recognize forwarding metadata on the message itself in [Telegram Desktop exports](https://core.telegram.org/import-export#message) and [live messages](https://core.telegram.org/bots/api#message). Retain only a flag for rendering. A reply to a forward, a bot attribution or a copied message without a forwarding marker gets no label.

Apply the label to future history previews, imports, media replay and live copies. Keep the existing exclusions for protected and disappearing content. Forwarded text stays out of Codex and translation context. Continue skipping forwarded live photos, including their captions and buttons. Telegram's source categories cannot reliably distinguish news from personal photos. Keep ordinary photo handling unchanged.

Leave completed posts untouched. Resume an interrupted post using its previous format only when its recorded checksum matches. Test both directions, captions, anonymous sources, replies, privacy exclusions and duplicate prevention using fictional messages and a fake Telegram connection.

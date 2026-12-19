# Choosing an album photo for OCR

When Telegram marks an incoming photo with a [media group ID](https://core.telegram.org/bots/api#message), omit the automatic **🔍 Read & translate** button on every photo in the group. Keep the existing button on standalone photos. Use the Telegram group marker even across polling batches. Separate photos sent close together remain standalone.

Send four through ten consecutive photos in the same Telegram album as one native grid using [sendMediaGroup](https://core.telegram.org/bots/api#sendmediagroup). Send one through three separately. Allow about one second after the latest member for the next poll, ending collection early at ten or when the next message begins. Keep different senders, connections, album IDs and incompatible replies separate. Process only eligible photos. Keep conversation order and let private commands through while collecting.

Keep a private delivery record and native reply target for each photo. Verify the complete Telegram response before recording any returned IDs. Never resend an unconfirmed group. Omit the generated sender line on every album photo, including the first one. A photo without a caption goes out with no caption field. Preserve written captions and their usual translation layout, including any names in the text. Standalone photos retain their sender line.

The owner approved immediate scanning on a fresh `/ocr` reply to one confirmed photo. This uses the selected reader and sends only that image to OpenAI when Codex photos are enabled. Replying with 🔍 still offers a button. Neither collecting an album nor receiving a photo authorizes a scan. Existing posts, history import, forwarded and disappearing content restrictions, and outgoing delivery remain unchanged.

Verify the three/four boundary, cross-poll delivery, adjacent standalone photos, separate albums, and selecting one grid photo using simulated Telegram updates. Check the outgoing payload and ensure no unsolicited scans or sends.

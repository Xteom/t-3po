# Choosing an album photo for OCR

When Telegram marks an incoming photo with a [media group ID](https://core.telegram.org/bots/api#message), omit the automatic **🔍 Read & translate** button on every photo in the group. Keep the existing button on standalone photos. Use the Telegram group marker even across polling batches. Separate photos sent close together remain standalone.

Keep the existing individual copies, captions, order, private delivery records and native reply targets. The owner can reply to one photo with `/ocr` or 🔍, then tap the button for that image. No image is downloaded or shared with a reader before that tap. Existing posts, history import, forwarded and disappearing content restrictions, and outgoing delivery remain unchanged.

Verify two album photos, an adjacent standalone photo, and selecting only the second photo using simulated Telegram updates. Check the actual outgoing keyboard payload and ensure no unsolicited scans or sends.

# Choosing an album photo for OCR

When Telegram marks an incoming photo with a [media group ID](https://core.telegram.org/bots/api#message), omit the automatic **🔍 Read & translate** button on every photo in the group. Keep the existing button on standalone photos. Use the Telegram group marker even across polling batches. Separate photos sent close together remain standalone.

Keep the existing individual copies, order, private delivery records and native reply targets. Omit the generated sender line on every album photo, including the first one. A photo without a caption goes out with no caption field. Preserve written captions and their usual translation layout, including any names in the text. Standalone photos retain their sender line.

The owner approved immediate scanning on a fresh `/ocr` reply to one confirmed photo. This uses the selected reader and sends only that image to OpenAI when Codex photos are enabled. Replying with 🔍 still offers a button. Neither collecting an album nor receiving a photo authorizes a scan. Existing posts, history import, forwarded and disappearing content restrictions, and outgoing delivery remain unchanged.

Verify two album photos, an adjacent standalone photo, and selecting only the second photo using simulated Telegram updates. Check the actual outgoing keyboard payload and ensure no unsolicited scans or sends.

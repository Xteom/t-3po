"""Exercise the ZIP reader, importer, SQLite restart and HTTP adapter together."""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from t3po.archive import Archive
from t3po.importer import HistoryImporter
from t3po.mirror import paired_owner
from t3po.state import database
from t3po.telegram import Telegram


class PrivateDelivery(unittest.TestCase):
    def test_only_the_paired_owner_receives_history_across_restarts(self):
        def msg(n, **attrs):
            return {"type": "message", "id": n, "from_id": "user45", "date_unixtime": str(n), **attrs}

        messages = [
            msg(1, text="Привіт!"),
            msg(2, from_id="user23", text="/start https://example.org", reply_to_message_id=1),
            msg(3, photo="photos/test.jpg", reply_to_message_id=2),
            msg(4, media_type="voice_message", file="notes/note.ogg"),
            msg(5, media_type="video_message", file="notes/video.mp4"),
            msg(6, media_type="sticker", file="stickers/a.webp"),
            msg(7, text="hidden", photo="secret.jpg", self_destruct_period_seconds=25),
            msg(8, text="hidden", has_protected_content=True),
            msg(9, text="Missing video", media_type="video_file", file="../secret"),
        ]
        with tempfile.TemporaryDirectory() as folder, patch("socket.socket.connect", side_effect=AssertionError):
            root = Path(folder)
            path = root / "example.zip"
            with ZipFile(path, "w") as z:
                z.writestr("one/result.json", json.dumps(
                    {"type": "personal_chat", "id": 45, "messages": messages[::-1]}))
                for name in ("photos/test.jpg", "notes/note.ogg", "notes/video.mp4", "stickers/a.webp"):
                    z.writestr("one/" + name, b"playable")
                z.writestr("one/secret.jpg", b"hidden")
            requests = []

            def send(url, **kwargs):
                method = url.rsplit("/", 1)[-1]
                data = kwargs.get("json", kwargs.get("data"))
                self.assertIn(method, ("sendMessage", "sendPhoto", "sendVoice", "sendVideoNote", "sendSticker"))
                self.assertEqual(data["chat_id"], 23)
                self.assertNotIn("business_connection_id", data)
                self.assertNotIn("hidden", str(kwargs))
                self.assertNotIn("parse_mode", data)
                self.assertFalse(kwargs["allow_redirects"])
                if "files" in kwargs:
                    self.assertEqual(data["disable_notification"], "true")
                    self.assertEqual(next(iter(kwargs["files"].values()))[1], b"playable")
                else:
                    self.assertIs(data["disable_notification"], True)
                    self.assertIs(data["link_preview_options"]["is_disabled"], True)
                requests.append((method, data))
                result = {"message_id": 100 + len(requests), "chat": {"type": "private", "id": 23}}
                return SimpleNamespace(status_code=200, json=lambda: {"ok": True, "result": result})

            session = Mock()
            session.post.side_effect = send
            api = Telegram("9:fictional", 23, session=session)
            speech, ocr = Mock(), Mock()
            speech.translate.return_value = "Voice translation"
            ocr.translate.return_value = "Book title"
            for limit, expected in [(1, 1), (None, 7), (None, 0)]:
                with Archive(path) as archive, database(root / "state") as db:
                    if paired_owner(db, 9) is None:
                        with db:
                            db.execute("INSERT INTO pairing VALUES (9,23)")
                    importer = HistoryImporter(db, 9, 45, api, speech, lambda text: "Hello!", ocr, interval=0)
                    self.assertEqual(importer.run(archive, limit=limit), expected)
                    self.assertNotIn("Привіт", "\n".join(db.iterdump()))
            self.assertFalse((root / "one").exists())
            self.assertIn("Hello!", requests[0][1]["text"])
            self.assertEqual(requests[1][1]["reply_parameters"]["message_id"], 101)
            self.assertEqual(json.loads(requests[2][1]["reply_parameters"])["message_id"], 102)
            self.assertEqual(json.loads(requests[2][1]["reply_markup"]), {
                "inline_keyboard": [[{"text": "🔍 Read & translate", "callback_data": "photo:read"}]],
            })
            self.assertEqual(requests[3][0], "sendVoice")
            self.assertNotIn("Book title", str(requests))
            ocr.translate.assert_not_called()
            self.assertTrue(all("reply_markup" not in data for method, data in requests
                                if method != "sendPhoto"))
            self.assertIn("self-destructing", requests[-2][1]["text"])
            self.assertIn("unavailable", requests[-1][1]["text"])
            self.assertEqual(speech.translate.call_count, 2)
            self.assertEqual(len(requests), 12)
            session.get.assert_not_called()

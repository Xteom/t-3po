import hashlib
import importlib.util
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from t3po import vision
from tools import install_ocr


class PhotoTranslation(unittest.TestCase):
    def test_photo_preserves_transcription_and_english(self):
        self.translate.return_value = "Cat"
        with patch.object(vision, "_read_text", return_value="Кіт\n\nMonday\n14:30"):
            self.assertEqual(self.reader.photo(b"photo"), ("Кіт\n\nMonday\n14:30", "Cat\n\nMonday\n14:30"))
        self.translate.assert_called_once_with("Кіт")

    def test_photo_returns_transcription_when_translation_is_incomplete(self):
        for failure in ("  ", RuntimeError("sensitive")):
            self.translate.side_effect = ["Cat", failure]
            source = "Кіт\nMonday\nДім"
            with patch.object(vision, "_read_text", return_value=source):
                self.assertEqual(self.reader.photo(b"photo"), (source, ""))

    def setUp(self):
        self.translate = Mock()
        self.reader = vision.PhotoText("absent", self.translate)

    def test_translates_only_cyrillic_lines_in_order(self):
        self.translate.side_effect = [" Hello! ", "Kyiv 2026"]
        with patch.object(vision, "_read_text", return_value="  Привіт! \nEnglish\n\nКиїв 2026\n"):
            self.assertEqual(self.reader.translate(b"photo"), "Hello!\nKyiv 2026")
        self.assertEqual(self.translate.call_args_list, [call("Привіт!"), call("Київ 2026")])

    def test_no_translation_for_blank_or_latin_only(self):
        for text in ("", "  \n", "Monday 12:30\nhttps://example.org"):
            with patch.object(vision, "_read_text", return_value=text):
                self.assertEqual(self.reader.translate(b"photo"), "")
        self.translate.assert_not_called()

    def test_sentence_cases_long_all_caps_lines_only(self):
        self.translate.return_value = "Translation"
        source = "ПРИВІТ\n«ДОБРИЙ ДЕНЬ!»\n2026. КНИГА\nКИЇВ!\nПривіт, УКРАЇНО!\nABC"
        with patch.object(vision, "_read_text", return_value=source):
            self.reader.translate(b"photo")
        self.assertEqual(self.translate.call_args_list, [
            call("Привіт"), call("«Добрий день!»"), call("2026. Книга"),
            call("КИЇВ!"), call("Привіт, УКРАЇНО!"),
        ])

    def test_limits_recognized_text_before_translation(self):
        for text in ("я" * 16_001, "я\n" * 257):
            with patch.object(vision, "_read_text", return_value=text):
                with self.assertRaises(vision.VisionError):
                    self.reader.translate(b"photo")
        self.translate.assert_not_called()

    def test_sanitizes_failed_and_empty_model_output(self):
        self.translate.side_effect = [RuntimeError("private text"), "  "]
        with patch.object(vision, "_read_text", return_value="Привіт"):
            for _ in range(2):
                with self.assertRaises(vision.VisionError) as error:
                    self.reader.translate(b"photo")
                self.assertNotIn("private", str(error.exception))
                self.assertTrue(error.exception.__suppress_context__)

    def test_unavailable_without_dependencies_or_models(self):
        self.assertFalse(self.reader.available())
        with patch.dict(sys.modules, {"PIL": None, "tesserocr": None}):
            self.assertFalse(self.reader.available())
            with self.assertRaises(vision.VisionError):
                self.reader.translate(b"photo")
        self.translate.assert_not_called()


def blank(fmt="PNG", size=(80, 40)):
    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", size, "white").save(buffer, fmt)
    return buffer.getvalue()


@unittest.skipUnless(importlib.util.find_spec("PIL"), "optional Pillow package required")
class Decoding(unittest.TestCase):
    def setUp(self):
        self.engine = MagicMock()
        self.engine.__enter__.return_value = self.engine
        self.engine.GetUTF8Text.return_value = "Привіт"
        self.reader = vision.PhotoText("absent", {"Привіт": "Hello"}.__getitem__)

    def test_only_decoded_pixels_go_to_ocr(self):
        for fmt in ("JPEG", "PNG"):
            with self.subTest(fmt=fmt), patch.object(vision, "_engine", return_value=self.engine):
                self.assertEqual(self.reader.translate(blank(fmt)), "Hello")
                self.engine.SetImageBytes.assert_called_with(b"\xff" * 3200, 80, 40, 1, 80)

    def test_transparent_pixels_do_not_reveal_hidden_text(self):
        from PIL import Image

        data = BytesIO()
        image = Image.new("RGBA", (80, 40), (0, 0, 0, 0))
        image.putpixel((0, 0), (0, 0, 0, 255))
        image.save(data, "PNG")
        with patch.object(vision, "_engine", return_value=self.engine):
            self.reader.translate(data.getvalue())
        self.engine.SetImageBytes.assert_called_with(b"\x00" + b"\xff" * 3199, 80, 40, 1, 80)

    def test_rejects_bad_formats_truncation_and_oversized_images_before_ocr(self):
        with patch.object(vision, "_engine") as load:
            for data in (b"private text", b"https://example.org/photo", blank("GIF"),
                         blank("JPEG")[:100], blank(size=(10001, 2))):
                with self.assertRaises(vision.VisionError) as error:
                    self.reader.translate(data)
                self.assertNotIn("private", str(error.exception))
            with patch.object(vision, "_MAX_PIXELS", 3000), self.assertRaises(vision.VisionError):
                self.reader.translate(blank())
            with patch.object(vision, "_MAX_BYTES", 100), self.assertRaises(vision.VisionError):
                self.reader.translate(blank())
            load.assert_not_called()

    def test_ocr_timeout_does_not_return_partial_text(self):
        self.engine.Recognize.return_value = False
        with patch.object(vision, "_engine", return_value=self.engine):
            with self.assertRaises(vision.VisionError):
                self.reader.translate(blank())
        self.assertGreater(self.engine.Recognize.call_args.kwargs["timeout"], 0)
        self.engine.GetUTF8Text.assert_not_called()

    def test_local_models_on_synthetic_photo(self):
        models = Path("private/models/ocr")
        if not importlib.util.find_spec("tesserocr") or not (models / "ukr.traineddata").is_file():
            self.skipTest("optional local OCR models required")
        reader = vision.PhotoText(models, {"Привіт": "Hello"}.__getitem__)
        self.assertTrue(reader.available())
        from PIL import Image, ImageDraw, ImageFont

        # Draw П and И by hand. The other four capitals match Latin glyphs.
        image = Image.new("L", (310, 105), 255)
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=64)
        draw.line([(30, 75), (30, 33), (61, 33), (61, 75)], fill=0, width=6)
        draw.text((69, 75), "P", font=font, anchor="ls", fill=0)
        draw.line([(114, 30), (114, 73), (145, 32), (145, 75)], fill=0, width=6)
        draw.text((152, 75), "BIT", font=font, anchor="ls", fill=0)
        data = BytesIO()
        image.save(data, "PNG")
        with patch("socket.socket.connect", side_effect=AssertionError):
            self.assertEqual(reader.translate(data.getvalue()), "Hello")
            self.assertEqual(reader.translate(blank("JPEG", (320, 120))), "")


class ModelInstallation(unittest.TestCase):
    def test_bad_download_cannot_replace_an_existing_file(self):
        with TemporaryDirectory() as temp, patch.object(install_ocr, "urlopen", return_value=BytesIO(b"corrupt")):
            target = Path(temp) / "ukr.traineddata"
            target.write_bytes(b"original")
            with self.assertRaises(ValueError):
                install_ocr.install(Path(temp))
            self.assertEqual(target.read_bytes(), b"original")

    def test_installs_verified_bytes_and_reuses_without_a_network_call(self):
        digest = hashlib.sha256(b"model").hexdigest()
        with TemporaryDirectory() as temp, patch.object(install_ocr, "MODELS", {"ukr": digest}), \
                patch.object(install_ocr, "urlopen", return_value=BytesIO(b"model")) as fetch:
            target = Path(temp) / "ocr"
            install_ocr.install(target)
            install_ocr.install(target)
            self.assertEqual((target / "ukr.traineddata").read_bytes(), b"model")
            fetch.assert_called_once()

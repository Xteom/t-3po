"""Read Ukrainian text from in-memory photos using only local files."""

from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
from typing import Callable
import warnings


_MAX_BYTES = 10 * 1024 * 1024
_MAX_PIXELS = 20_000_000
MAX_MODEL_BYTES = 5_000_000
MODELS = {
    "ukr": "d59e53e2bded32f4445f124b4b00240fcac7e8044c003ab822ccb94f0b3db59b",
    "eng": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
}


class VisionError(Exception):
    """Photo decoding, recognition or translation failed."""


def verified_model(path: Path, digest: str) -> bool:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_MODEL_BYTES:
        return False
    return sha256(path.read_bytes()).hexdigest() == digest


@contextmanager
def _engine(directory):
    from tesserocr import PSM, PyTessBaseAPI

    if not all(verified_model(directory / f"{lang}.traineddata", digest)
               for lang, digest in MODELS.items()):
        raise ValueError
    with PyTessBaseAPI(path=str(directory) + os.sep, lang="ukr+eng", psm=PSM.SPARSE_TEXT,
                       variables={"debug_file": os.devnull}) as engine:
        if not MODELS.keys() <= set(engine.GetLoadedLanguages()):
            raise ValueError
        yield engine


def _read_text(directory, data):
    from PIL import Image, ImageOps

    if not 0 < len(data) <= _MAX_BYTES:
        raise ValueError
    with warnings.catch_warnings():
        # Treat decoder warnings as failures without printing untrusted metadata.
        warnings.simplefilter("error")
        with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
            if (image.width * image.height > _MAX_PIXELS or max(image.size) > 10_000
                    or getattr(image, "is_animated", False)):
                raise ValueError
            source = image.convert("RGBA") if image.has_transparency_data else image
            source.thumbnail((3072, 3072))
            ImageOps.exif_transpose(source, in_place=True)
            if source.mode == "RGBA":
                gray = Image.new("L", source.size, 255)
                gray.paste(source, mask=source.getchannel("A"))
            else:
                gray = source.convert("L")
    pixels = gray.tobytes()
    with _engine(directory) as engine:
        engine.SetImageBytes(pixels, gray.width, gray.height, 1, gray.width)
        if not engine.Recognize(timeout=30_000):
            raise ValueError
        return engine.GetUTF8Text()


def _translation_input(line: str) -> str:
    # OPUS-MT can misread uppercase headings. Preserve short acronyms and punctuation.
    if line.isupper() and sum(c.isalpha() for c in line) >= 5:
        first = next(i for i, c in enumerate(line) if c.isalpha())
        return line[:first] + line[first:].capitalize()
    return line


class PhotoText:
    def __init__(self, directory: str | Path, translator: Callable[[str], str]):
        self.directory = Path(directory)
        self.translator = translator

    def available(self) -> bool:
        """Check both optional libraries and load both local OCR languages."""
        try:
            from PIL import Image, ImageOps  # noqa: F401

            with _engine(self.directory):
                return True
        except Exception:
            return False

    def translate(self, image: bytes) -> str:
        """Legacy import continuation uses just the translated lines."""
        _, lines, targets = self._transcription(image)
        return "\n".join(self._translate_lines(lines, targets))

    def _transcription(self, image):
        try:
            text = _read_text(self.directory, image)
            if len(text) > 16_000:
                raise ValueError
            lines = text.splitlines()
            targets = [i for i, line in enumerate(lines) if re.search("[А-Яа-яІіЇїЄєҐґ]", line)]
            if len(targets) > 256:
                raise ValueError
            return text.strip(), lines, targets
        except Exception:
            raise VisionError("Could not read photo text locally.") from None

    def _translate_lines(self, lines, targets):
        try:
            translated = [self.translator(_translation_input(lines[i].strip())).strip() for i in targets]
            if not all(translated):
                raise ValueError
            return translated
        except Exception:
            raise VisionError("Could not translate photo text locally.") from None

    def photo(self, image: bytes) -> tuple[str, str]:
        """Keep dates, addresses and other untranslated lines in the English version."""
        original, lines, targets = self._transcription(image)
        if not targets:
            return original, ""
        try:
            translations = self._translate_lines(lines, targets)
        except VisionError:
            return original, ""
        for i, translation in zip(targets, translations):
            lines[i] = translation
        return original, "\n".join(lines).strip()

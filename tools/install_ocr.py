"""Install the pinned Apache-2.0 tessdata_fast models with python -m tools.install_ocr."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from t3po.vision import MAX_MODEL_BYTES, MODELS, verified_model


_REVISION = "87416418657359cb625c412a48b6e1d6d41c29bd"
_SOURCE = f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/{_REVISION}"


def install(directory: Path):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for language, digest in MODELS.items():
        target = directory / f"{language}.traineddata"
        if verified_model(target, digest):
            continue
        with urlopen(f"{_SOURCE}/{target.name}", timeout=30) as response:
            data = response.read(MAX_MODEL_BYTES + 1)
        if len(data) > MAX_MODEL_BYTES or sha256(data).hexdigest() != digest:
            raise ValueError("OCR model verification failed.")
        with TemporaryDirectory(dir=directory) as temporary:
            staged = Path(temporary) / target.name
            staged.write_bytes(data)
            staged.replace(target)


if __name__ == "__main__":
    try:
        install(Path("private/models/ocr"))
    except (OSError, ValueError):
        raise SystemExit("Could not download and verify the local OCR models.") from None
    print("Ukrainian and English OCR models verified.")

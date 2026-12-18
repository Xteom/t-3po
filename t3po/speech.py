"""Local Ukrainian-to-English speech translation for in-memory Telegram media."""

from io import BytesIO
import logging
import os
from pathlib import Path
from typing import Callable


_RATE = 16_000
_MAX_SAMPLES = 3600 * _RATE
_BLOCK_SECONDS = 60


class SpeechError(Exception):
    """Media decoding or local translation failed."""


def _load_model(name):
    from faster_whisper import WhisperModel, download_model

    path = name if Path(name).is_dir() else download_model(name, local_files_only=True)
    # A partial cache otherwise triggers Whisper's separate online tokenizer fallback.
    if not (Path(path) / "tokenizer.json").is_file():
        raise FileNotFoundError("Missing local tokenizer")
    model = WhisperModel(path, device="cpu", compute_type="int8", local_files_only=True)
    if not model.model.is_multilingual:
        raise ValueError("A multilingual Whisper model is required")
    model.logger = logging.Logger("t3po.speech", level=logging.CRITICAL + 1)
    return model


def _audio_blocks(data):
    """Demux only embedded audio, keeping at most one minute buffered per track."""
    import av

    options = {
        "format_whitelist": "mov,mp4,m4a,3gp,3g2,mj2,ogg,matroska,webm,wav,mp3,flac,aac",
        "protocol_whitelist": "none",
        "max_streams": "16",
    }
    with av.open(BytesIO(data), container_options=options) as media:
        tracks = media.streams.audio
        if not tracks:
            return
        converters = {
            track.index: av.AudioResampler(format="flt", layout="mono", rate=_RATE,
                                           frame_size=_RATE * _BLOCK_SECONDS)
            for track in tracks
        }
        total = 0
        for packet in media.demux(*tracks):
            converter = converters[packet.stream.index]
            for frame in packet.decode():
                if not frame.sample_rate or frame.samples > frame.sample_rate * _BLOCK_SECONDS:
                    raise ValueError("Invalid audio frame")
                total += frame.samples * _RATE / frame.sample_rate
                if total > _MAX_SAMPLES:
                    raise ValueError("Audio exceeds processing limit")
                frame.pts = None
                for block in converter.resample(frame):
                    yield block.to_ndarray()[0]
        if not total:
            raise ValueError("Unreadable audio stream")
        for converter in converters.values():
            for block in converter.resample(None):
                yield block.to_ndarray()[0]


def _speech_spans(block):
    # ONNX Runtime reads this when Silero VAD first starts.
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    from faster_whisper.vad import get_speech_timestamps

    spans = get_speech_timestamps(
        block, min_silence_duration_ms=500, max_speech_duration_s=15,
        min_speech_duration_ms=150, speech_pad_ms=200,
    )
    for span in spans:
        yield block[span["start"]:span["end"]]


def _translation_chunks(tokens):
    """Keep short turns together and split longer passages at sentence or word boundaries."""
    start = 0
    while start < len(tokens):
        end = min(start + 320, len(tokens))
        if len(tokens) > 128:
            boundary = next((i for i in range(start + 1, end + 1)
                             if tokens[i - 1].endswith((".", "!", "?", "…"))
                             and (i == len(tokens) or tokens[i].startswith("▁"))), None)
            if boundary:
                end = boundary
            elif end < len(tokens):
                end = next((i for i in range(end, start + 160, -1)
                            if tokens[i].startswith("▁")), end)
        yield tokens[start:end] + ["</s>"]
        start = end


class UkrainianEnglish:
    """Lazy local OPUS-MT translator for Ukrainian speech, messages and captions."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.model = None

    def __call__(self, text: str) -> str:
        if self.model is None:
            from ctranslate2 import Translator
            from sentencepiece import SentencePieceProcessor

            self.source = SentencePieceProcessor(model_file=str(self.directory / "source.spm"))
            self.target = SentencePieceProcessor(model_file=str(self.directory / "target.spm"))
            self.model = Translator(str(self.directory), device="cpu", compute_type="int8")
        tokens = self.source.encode(text, out_type=str)
        if not tokens:
            return ""
        results = self.model.translate_batch(list(_translation_chunks(tokens)), max_batch_size=16,
                                             beam_size=5, max_decoding_length=512)
        return " ".join(self.target.decode(r.hypotheses[0]).strip() for r in results).strip()


class UkrainianSpeech:
    def __init__(self, model_name: str = "base", *, translator: Callable[[str], str] | None = None):
        self.model_name = model_name
        self.translator = translator
        self._model = None

    def translate(self, data: bytes) -> str:
        """Return English for detected Ukrainian spans, or an empty string if absent."""
        translations = []
        try:
            for block in _audio_blocks(data):
                for span in _speech_spans(block):
                    if self._model is None:
                        self._model = _load_model(self.model_name)
                    segments, info = self._model.transcribe(
                        span, task="transcribe" if self.translator else "translate",
                        condition_on_previous_text=False,
                    )
                    # Whisper identifies the language before generating any text.
                    if info.language == "uk":
                        text = " ".join(segment.text.strip() for segment in segments).strip()
                        if text:
                            translations.append(self.translator(text) if self.translator else text)
        except Exception:
            raise SpeechError("Could not translate audio locally.") from None
        return " ".join(filter(None, translations))

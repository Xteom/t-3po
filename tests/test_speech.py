import importlib.util
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from t3po import speech


def segments(language, *words):
    return (SimpleNamespace(text=text) for text in words), SimpleNamespace(language=language)


class Translation(unittest.TestCase):
    def setUp(self):
        self.model = Mock()
        self.load = Mock(return_value=self.model)
        self.start(patch.object(speech, "_load_model", self.load))
        self.start(patch.object(speech, "_audio_blocks", return_value=[b"englishukrainian"]))
        self.vad = Mock(return_value=[{"start": 0, "end": 7}, {"start": 7, "end": 16}])
        self.start(patch.dict(sys.modules, {
            "faster_whisper.vad": SimpleNamespace(get_speech_timestamps=self.vad),
        }))

    def start(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_translates_later_ukrainian_only(self):
        self.model.transcribe.side_effect = [
            segments("en", "Ignore this"), segments("uk", " Good", " morning! "),
        ]
        self.assertEqual(speech.UkrainianSpeech().translate(b"media"), "Good morning!")
        self.load.assert_called_once_with("base")
        self.assertEqual([c.args[0] for c in self.model.transcribe.call_args_list],
                         [b"english", b"ukrainian"])
        for call in self.model.transcribe.call_args_list:
            self.assertEqual(call.kwargs["task"], "translate")
            self.assertIsNone(call.kwargs.get("language"))
        self.assertLessEqual(self.vad.call_args.kwargs["max_speech_duration_s"], 30)

    def test_other_languages_do_not_run_the_translation_generator(self):
        def unwanted():
            self.fail("translation ran for non-Ukrainian speech")
            yield

        self.model.transcribe.side_effect = [
            (unwanted(), SimpleNamespace(language=language)) for language in ["pl", "ru"]
        ]
        self.assertEqual(speech.UkrainianSpeech().translate(b"media"), "")
        self.assertEqual(self.model.transcribe.call_count, 2)

    def test_local_text_translator_only_receives_ukrainian_spans(self):
        self.model.transcribe.side_effect = [
            segments("en", "Ignore me"), segments("uk", " Привіт,", " як ти?"),
        ]
        translate = Mock(return_value="Hello, how are you?")
        translator = speech.UkrainianSpeech("medium", translator=translate)
        self.assertEqual(translator.translate(b"audio"), "Hello, how are you?")
        translate.assert_called_once_with("Привіт, як ти?")
        self.assertEqual(self.model.transcribe.call_args.kwargs["task"], "transcribe")

    def test_translation_model_receives_eos_and_decodes_target_tokens(self):
        decoder = Mock()
        decoder.decode.return_value = "Hello!"
        encoder = Mock()
        encoder.encode.return_value = ["▁Привіт", "!"]
        model = Mock()
        model.translate_batch.return_value = [SimpleNamespace(hypotheses=[["▁Hello", "!"]])]
        sp = Mock()
        sp.SentencePieceProcessor.side_effect = [encoder, decoder]
        with patch.dict(sys.modules, {"sentencepiece": sp,
                                    "ctranslate2": SimpleNamespace(Translator=Mock(return_value=model))}):
            translate = speech.UkrainianEnglish("models/uk-en")
            self.assertEqual(translate("Привіт!"), "Hello!")
            self.assertEqual(model.translate_batch.call_args.args[0], [["▁Привіт", "!", "</s>"]])
            decoder.decode.assert_called_once_with(["▁Hello", "!"])

    def test_long_text_translation_submits_every_token_in_bounded_chunks(self):
        translate = speech.UkrainianEnglish("models/uk-en")
        translate.model, translate.source, translate.target = Mock(), Mock(), Mock()
        words = [f"▁слово{n}" for n in range(900)]
        translate.source.encode.return_value = words
        translate.model.translate_batch.side_effect = lambda batch, **kwargs: [
            SimpleNamespace(hypotheses=[chunk[:-1]]) for chunk in batch
        ]
        translate.target.decode.side_effect = " ".join
        self.assertEqual(translate("long text"), " ".join(words))
        chunks = [chunk for c in translate.model.translate_batch.call_args_list for chunk in c.args[0]]
        self.assertTrue(all(len(chunk) <= 400 and chunk[-1] == "</s>" for chunk in chunks))
        self.assertEqual([word for chunk in chunks for word in chunk[:-1]], words)

    def test_long_passage_preserves_sentence_boundaries_including_the_last_sentence(self):
        translate = speech.UkrainianEnglish("models/uk-en")
        translate.model, translate.source, translate.target = Mock(), Mock(), Mock()
        translate.source.encode.return_value = ["▁Добрий", "▁день", "!"] * 120 + ["▁Лондон", "."]
        translate.model.translate_batch.side_effect = lambda batch, **kwargs: [
            SimpleNamespace(hypotheses=[chunk[:-1]]) for chunk in batch
        ]
        translate.target.decode.side_effect = " ".join
        self.assertTrue(translate("long passage").endswith("▁Лондон ."))
        chunks = [chunk for c in translate.model.translate_batch.call_args_list for chunk in c.args[0]]
        self.assertTrue(all(chunk[-2] in ("!", ".") for chunk in chunks))
        self.assertEqual(chunks[-1], ["▁Лондон", ".", "</s>"])

    def test_no_speech_never_loads_whisper(self):
        self.vad.return_value = []
        self.assertEqual(speech.UkrainianSpeech().translate(b"media"), "")
        self.vad.assert_called_once()
        self.load.assert_not_called()

    def test_vad_runs_with_onnx_telemetry_disabled(self):
        observed = []

        def check_telemetry(*args, **kwargs):
            observed.append(os.environ.get("ORT_DISABLE_TELEMETRY"))
            return []

        self.vad.side_effect = check_telemetry
        with patch.dict(os.environ, {"ORT_DISABLE_TELEMETRY": "0"}):
            self.assertEqual(speech.UkrainianSpeech().translate(b"media"), "")
        self.assertEqual(observed, ["1"])

    def test_unavailable_cache_raises_a_sanitized_error(self):
        self.load.side_effect = FileNotFoundError("private model path")
        with self.assertRaises(speech.SpeechError) as caught:
            speech.UkrainianSpeech().translate(b"media")
        self.assertNotIn("private", str(caught.exception))

    def test_errors_during_inference_are_sanitized(self):
        def failure():
            raise RuntimeError("private audio and cached path")
            yield

        self.model.transcribe.return_value = failure(), SimpleNamespace(language="uk")
        with self.assertRaises(speech.SpeechError) as caught:
            speech.UkrainianSpeech().translate(b"media")
        self.assertNotIn("private", str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)


class ModelCache(unittest.TestCase):
    def test_rejects_english_only_models_instead_of_silently_dropping_speech(self):
        whisper = Mock()
        whisper.WhisperModel.return_value.model.is_multilingual = False
        with patch.dict(sys.modules, {"faster_whisper": whisper}), \
                patch("pathlib.Path.is_file", return_value=True), self.assertRaises(ValueError):
            speech._load_model(".")

    def test_requires_a_cached_tokenizer_before_loading_the_cpu_model(self):
        whisper = Mock()
        whisper.download_model.return_value = "/cache/base"
        with patch.dict(sys.modules, {"faster_whisper": whisper}), \
                patch("pathlib.Path.is_file", return_value=False) as cached:
            with self.assertRaises(FileNotFoundError):
                speech._load_model("base")
            whisper.WhisperModel.assert_not_called()
            cached.return_value = True
            speech._load_model("base")
        whisper.download_model.assert_called_with("base", local_files_only=True)
        whisper.WhisperModel.assert_called_once_with(
            "/cache/base", device="cpu", compute_type="int8", local_files_only=True,
        )


@unittest.skipUnless(importlib.util.find_spec("av") and shutil.which("ffmpeg"),
                     "requires PyAV and ffmpeg to generate media fixtures")
class Media(unittest.TestCase):
    @staticmethod
    def generate(*args):
        return subprocess.check_output(["ffmpeg", "-v", "error", *args, "pipe:1"])

    def test_no_audio_stream(self):
        data = self.generate("-f", "lavfi", "-i", "color=size=32x32:duration=0.1",
                             "-movflags", "frag_keyframe+empty_moov", "-f", "mp4")
        self.assertEqual(speech.UkrainianSpeech().translate(data), "")

    @unittest.skipUnless(importlib.util.find_spec("faster_whisper"), "requires Silero VAD")
    def test_silent_telegram_opus_voice_note(self):
        data = self.generate("-f", "lavfi", "-i", "anullsrc=r=48000:d=1",
                             "-c:a", "libopus", "-f", "ogg")
        with patch.object(speech, "_load_model") as load:
            self.assertEqual(speech.UkrainianSpeech().translate(data), "")
            load.assert_not_called()

    def test_mp4_decodes_both_tracks_at_16khz(self):
        data = self.generate("-f", "lavfi", "-i", "color=size=32x32:duration=1",
                             "-f", "lavfi", "-i", "anullsrc=r=48000:d=1",
                             "-f", "lavfi", "-i", "sine=frequency=200:duration=1",
                             "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:a", "aac",
                             "-movflags", "frag_keyframe+empty_moov", "-f", "mp4")
        blocks = list(speech._audio_blocks(data))
        self.assertEqual(len(blocks), 2)
        for block in blocks:
            self.assertEqual(block.ndim, 1)
            self.assertEqual(str(block.dtype), "float32")
            self.assertAlmostEqual(len(block), 16000, delta=1024)
        self.assertEqual(abs(blocks[0]).max(), 0)
        self.assertGreater(abs(blocks[1]).max(), 0.05)

    def test_rejects_unreadable_media_and_playlists(self):
        for data in (b"private", b"ffconcat version 1.0\nfile '/private'\n",
                     b"#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\nhttps://private\n"):
            with self.subTest(data=data):
                with self.assertRaises(speech.SpeechError) as caught:
                    speech.UkrainianSpeech().translate(data)
                self.assertNotIn("private", str(caught.exception))

    def test_enforces_total_decoded_audio_limit(self):
        data = self.generate("-f", "lavfi", "-i", "sine=duration=2", "-f", "wav")
        with patch.object(speech, "_MAX_SAMPLES", 16000), self.assertRaises(speech.SpeechError):
            speech.UkrainianSpeech().translate(data)

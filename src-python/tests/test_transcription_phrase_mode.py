"""Auto / Manual phrase mode: config, controller, recorder and model wiring."""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import config as config_module
import model as model_module
from controller import Controller
from model import Model
from models.pipeline.pipeline_types import PipelineSource
from models.transcription.transcription_recorder import BaseEnergyAndAudioRecorder
from models.transcription.transcription_vad_segmenter import VadPhraseSegmenter

Config = config_module.Config


def _new_config_with_defaults():
    instance = object.__new__(Config)
    instance.init_config()
    return instance


class PhraseModeConfigTests(unittest.TestCase):
    def test_fresh_config_defaults_both_sources_to_auto(self):
        instance = _new_config_with_defaults()

        self.assertEqual(instance.MIC_PHRASE_MODE, "auto")
        self.assertEqual(instance.SPEAKER_PHRASE_MODE, "auto")

    def test_config_rejects_unknown_mode(self):
        instance = _new_config_with_defaults()
        instance.saveConfig = Mock()

        instance.MIC_PHRASE_MODE = "manual"
        instance.MIC_PHRASE_MODE = "loud"

        self.assertEqual(instance.MIC_PHRASE_MODE, "manual")

    def test_saved_config_without_the_keys_loads_auto_and_keeps_timeouts(self):
        instance = _new_config_with_defaults()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"MIC_PHRASE_TIMEOUT": 7, "SPEAKER_PHRASE_TIMEOUT": 6}, handle)
            instance._PATH_CONFIG = path
            instance.saveConfig = Mock()
            instance.load_config()

        self.assertEqual(instance.MIC_PHRASE_MODE, "auto")
        self.assertEqual(instance.SPEAKER_PHRASE_MODE, "auto")
        self.assertEqual(instance.MIC_PHRASE_TIMEOUT, 7)
        self.assertEqual(instance.SPEAKER_PHRASE_TIMEOUT, 6)


class PhraseModeControllerTests(unittest.TestCase):
    def test_setters_store_valid_modes(self):
        with patch.object(config_module.config, "_MIC_PHRASE_MODE", "auto"), \
                patch.object(config_module.config, "_SPEAKER_PHRASE_MODE", "auto"), \
                patch.object(config_module.config, "saveConfig"):
            mic = Controller.setMicPhraseMode("manual")
            speaker = Controller.setSpeakerPhraseMode("manual")

            self.assertEqual(mic, {"status": 200, "result": "manual"})
            self.assertEqual(speaker, {"status": 200, "result": "manual"})
            self.assertEqual(Controller.getMicPhraseMode()["result"], "manual")
            self.assertEqual(Controller.getSpeakerPhraseMode()["result"], "manual")

    def test_setters_reject_unknown_mode_and_keep_old_value(self):
        with patch.object(config_module.config, "_MIC_PHRASE_MODE", "auto"), \
                patch.object(config_module.config, "_SPEAKER_PHRASE_MODE", "manual"), \
                patch.object(config_module.config, "saveConfig"):
            mic = Controller.setMicPhraseMode("loud")
            speaker = Controller.setSpeakerPhraseMode(None)

            self.assertEqual(mic["status"], 400)
            self.assertEqual(mic["result"]["error_code"], "VALIDATION_MIC_PHRASE_MODE")
            self.assertEqual(mic["result"]["data"], "auto")
            self.assertEqual(speaker["status"], 400)
            self.assertEqual(speaker["result"]["error_code"], "VALIDATION_SPEAKER_PHRASE_MODE")
            self.assertEqual(config_module.config.SPEAKER_PHRASE_MODE, "manual")

    def test_endpoints_are_mapped(self):
        import mainloop

        for name in ("mic_phrase_mode", "speaker_phrase_mode"):
            self.assertIn(f"/get/data/{name}", mainloop.mapping)
            self.assertIn(f"/set/data/{name}", mainloop.mapping)


class _FakeRecognizer:
    def __init__(self):
        self.energy_calls = 0
        self.segmenter_kwargs = None

    def listen_energy_and_audio_in_background(self, **_kwargs):
        self.energy_calls += 1
        return "stop", "pause", "resume"

    def listen_with_segmenter_in_background(self, source, callback, segmenter, callback_energy=None, record_timeout=5):
        self.segmenter_kwargs = {
            "segmenter": segmenter,
            "callback_energy": callback_energy,
            "record_timeout": record_timeout,
        }
        return "stop", "pause", "resume"


class _FakeSource:
    SAMPLE_RATE = 48000
    SAMPLE_WIDTH = 2
    channels = 2
    stream = None


class PhraseModeRecorderTests(unittest.TestCase):
    def _recorder(self, phrase_mode):
        recorder = BaseEnergyAndAudioRecorder(_FakeSource(), 100, False, 3, 3, 3, phrase_mode=phrase_mode)
        recorder.recorder = _FakeRecognizer()
        return recorder

    def test_auto_mode_records_with_the_vad_segmenter(self):
        recorder = self._recorder("auto")
        probability = Mock(return_value=0.0)

        with patch(
            "models.transcription.transcription_recorder.SileroStreamingProbability",
            return_value=probability,
        ):
            recorder.recordIntoQueue(Mock(), None, on_heartbeat=Mock())

        fake = recorder.recorder
        self.assertEqual(fake.energy_calls, 0)
        self.assertIsInstance(fake.segmenter_kwargs["segmenter"], VadPhraseSegmenter)
        self.assertEqual(fake.segmenter_kwargs["segmenter"].sample_rate, 48000)
        self.assertEqual(fake.segmenter_kwargs["segmenter"].channels, 2)
        # Finite so a VRChat mute (pause) takes effect within a second, not after the next phrase.
        self.assertLessEqual(fake.segmenter_kwargs["record_timeout"], 1.0)
        self.assertIsNotNone(fake.segmenter_kwargs["callback_energy"])

    def test_manual_mode_keeps_the_energy_recorder(self):
        recorder = self._recorder("manual")

        recorder.recordIntoQueue(Mock(), None)

        self.assertEqual(recorder.recorder.energy_calls, 1)
        self.assertIsNone(recorder.recorder.segmenter_kwargs)


class PhraseModeModelTests(unittest.TestCase):
    def _start(self, source, mode):
        instance = object.__new__(Model)
        instance._inited = True
        instance._ensureTranscriptionLifecycleState()
        generation = 21
        instance._source_pipeline_generations = {source: generation}
        instance._source_pipeline_generation_counters[source] = generation
        for prefix in ("mic", "speaker"):
            setattr(instance, f"{prefix}_source_pipeline", object() if source.value == prefix else None)
            for attribute in ("print_transcript", "audio_recorder", "whisper_runtime_lease", "transcriber", "transcript_stop_event"):
                setattr(instance, f"{prefix}_{attribute}", None)
        instance.mic_mute_status = None
        instance.restartRecorder = Mock(return_value=True)
        instance._acquireWhisperRuntimeLease = Mock(return_value=None)
        instance._makeTranscriberPipelineContext = Mock(return_value=None)
        instance._startTranscriptStallWatchdog = Mock()
        seen = {}

        class Recorder:
            source = SimpleNamespace()

            def __init__(self, **kwargs):
                seen["recorder"] = kwargs

            def recordIntoQueue(self, *_args, **_kwargs):
                return None

            def resume(self):
                return None

            def stop(self, *_args):
                return None

        class Transcriber:
            def __init__(self, **kwargs):
                seen["transcriber"] = kwargs

            def resetAudioSource(self, _source):
                return None

        class IdleThread:
            def __init__(self, *_args, **_kwargs):
                return None

            def start(self):
                return None

            def stop(self):
                return None

            def join(self, timeout=None):
                return None

            def is_alive(self):
                return False

        profile = {
            "engine": "Google",
            "models": {key: "" for key in ("Whisper", "Whisper Thai", "Whisper Cloud", "Vosk", "Parakeet", "SenseVoice")},
            "device": {"device": "cpu", "device_index": 0},
            "compute_type": "auto",
            "whisper_decoding_profile": "balanced",
        }
        language = {"1": {"1": {"enable": True, "language": "English", "country": "United States"}}}
        config_values = {
            "_SELECTED_TAB_NO": "1",
            "_SELECTED_YOUR_LANGUAGES": language,
            "_SELECTED_TARGET_LANGUAGES": language,
            "_ENABLE_TRANSCRIPTION_SEND": True,
            "_ENABLE_TRANSCRIPTION_RECEIVE": True,
            "_SELECTED_MIC_HOST": "Host",
            "_SELECTED_MIC_DEVICE": "Mic",
            "_SELECTED_SPEAKER_DEVICE": "Speaker",
            "_MIC_RECORD_TIMEOUT": 3,
            "_MIC_PHRASE_TIMEOUT": 3,
            "_SPEAKER_RECORD_TIMEOUT": 3,
            "_SPEAKER_PHRASE_TIMEOUT": 3,
            "_MIC_PHRASE_MODE": mode,
            "_SPEAKER_PHRASE_MODE": mode,
            "_VRC_MIC_MUTE_SYNC": False,
            "_TRANSCRIPTION_PROFILE_SEND": profile,
            "_TRANSCRIPTION_PROFILE_RECEIVE": profile,
        }
        with (
            patch.multiple(model_module.config, **config_values),
            patch.object(model_module, "AudioTranscriber", Transcriber),
            patch.object(model_module, "threadFnc", IdleThread),
            patch.object(model_module, "SelectedMicEnergyAndAudioRecorder", Recorder),
            patch.object(model_module, "SelectedSpeakerEnergyAndAudioRecorder", Recorder),
            patch.object(model_module.device_manager, "getMicDevices", return_value={"Host": [{"name": "Mic"}]}),
            patch.object(model_module.device_manager, "getSpeakerDevices", return_value=[{"name": "Speaker"}]),
        ):
            if source is PipelineSource.MIC:
                self.assertTrue(instance._startMicTranscript(lambda _result: None, generation))
                instance.stopMicTranscript(stop_pipeline=False)
            else:
                self.assertTrue(instance._startSpeakerTranscript(lambda _result: None, generation))
                instance.stopSpeakerTranscript(stop_pipeline=False)
        return seen

    def test_auto_mode_starts_each_segment_as_a_new_phrase(self):
        for source in (PipelineSource.MIC, PipelineSource.SPEAKER):
            with self.subTest(source=source):
                seen = self._start(source, "auto")

                self.assertEqual(seen["recorder"]["phrase_mode"], "auto")
                self.assertEqual(seen["transcriber"]["phrase_timeout"], 0)

    def test_manual_mode_keeps_configured_phrase_timeout(self):
        for source in (PipelineSource.MIC, PipelineSource.SPEAKER):
            with self.subTest(source=source):
                seen = self._start(source, "manual")

                self.assertEqual(seen["recorder"]["phrase_mode"], "manual")
                self.assertEqual(seen["transcriber"]["phrase_timeout"], 3)


class AutoReadWindowTests(unittest.TestCase):
    def test_phrase_longer_than_the_read_window_arrives_whole(self):
        import threading
        import time as time_module
        import speech_recognition as sr
        from models.transcription.transcription_recorder import AUTO_PHRASE_READ_WINDOW_SECONDS

        chunk = b"\x01\x00" * 64

        class Stream:
            def read(self, size):
                time_module.sleep(0.05)
                return chunk

        class Source(sr.AudioSource):
            CHUNK = 64
            SAMPLE_WIDTH = 2
            SAMPLE_RATE = 16000

            def __init__(self):
                self.stream = None

            def __enter__(self):
                self.stream = Stream()
                return self

            def __exit__(self, *exc):
                self.stream = None

        reads_per_phrase = int(AUTO_PHRASE_READ_WINDOW_SECONDS / 0.05) + 10  # spans a window

        class Segmenter:
            sample_rate = 16000
            sample_width = 2

            def __init__(self):
                self.pending = b""

            def process(self, buffer):
                self.pending += buffer
                if len(self.pending) >= reads_per_phrase * len(chunk):
                    audio, self.pending = self.pending, b""
                    return [SimpleNamespace(audio=audio, reason="silence")]
                return []

            def flush(self):
                return None

        got = threading.Event()
        phrases = []

        def callback(_recognizer, audio):
            phrases.append(audio.get_raw_data())
            got.set()

        stop, _pause, _resume = sr.Recognizer().listen_with_segmenter_in_background(
            Source(), callback, Segmenter(), record_timeout=AUTO_PHRASE_READ_WINDOW_SECONDS
        )
        try:
            self.assertTrue(got.wait(5))
        finally:
            stop(wait_for_stop=False)
        self.assertEqual(len(phrases[0]), reads_per_phrase * len(chunk))


if __name__ == "__main__":
    unittest.main()

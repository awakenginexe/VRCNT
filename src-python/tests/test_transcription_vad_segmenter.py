"""Silero VAD phrase segmenter used by Auto phrase mode."""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from models.transcription.transcription_vad_segmenter import (
    PhraseSegment,
    SileroStreamingProbability,
    VadPhraseSegmenter,
)

FRAME_SECONDS = 512 / 16000  # one VAD frame, 32 ms


class FakeProbability:
    """Returns one scripted speech probability per 512-sample VAD frame."""

    def __init__(self, values):
        self.values = list(values)
        self.calls = 0

    def __call__(self, frame):
        assert frame.shape == (512,)
        value = self.values[self.calls] if self.calls < len(self.values) else 0.0
        self.calls += 1
        return value


def pcm_for_frames(frame_count, sample_rate=16000, channels=1):
    samples = int(round(frame_count * 512 * sample_rate / 16000))
    rng = np.random.default_rng(7)
    data = rng.integers(-2000, 2000, size=samples * channels, dtype=np.int16)
    return data.tobytes()


def feed(segmenter, data, chunk_bytes=2048):
    segments = []
    for offset in range(0, len(data), chunk_bytes):
        segments.extend(segmenter.process(data[offset:offset + chunk_bytes]))
    return segments


def drain(segmenter, segments):
    """Collect segments still queued after the input ends, then flush."""
    while True:
        more = segmenter.process(b"")
        if not more:
            break
        segments.extend(more)
    flushed = segmenter.flush()
    if flushed is not None:
        segments.append(flushed)
    return segments


class VadPhraseSegmenterTests(unittest.TestCase):
    def test_ends_on_silence_after_hangover(self):
        probability = FakeProbability([0.9] * 32 + [0.0] * 40)
        segmenter = VadPhraseSegmenter(16000, 2, 1, probability)

        segments = drain(segmenter, feed(segmenter, pcm_for_frames(72)))

        self.assertEqual(len(segments), 1)
        self.assertIsInstance(segments[0], PhraseSegment)
        self.assertEqual(segments[0].reason, "silence")
        seconds = len(segments[0].audio) / 2 / 16000
        self.assertGreaterEqual(seconds, 1.0)
        self.assertLessEqual(seconds, 1.4)

    def test_brief_dip_does_not_end_phrase(self):
        probability = FakeProbability([0.9] * 32 + [0.05] * 10 + [0.9] * 32 + [0.0] * 40)
        segmenter = VadPhraseSegmenter(16000, 2, 1, probability)

        segments = drain(segmenter, feed(segmenter, pcm_for_frames(114)))

        self.assertEqual([segment.reason for segment in segments], ["silence"])

    def test_silence_only_produces_nothing(self):
        segmenter = VadPhraseSegmenter(16000, 2, 1, FakeProbability([0.0] * 100))

        self.assertEqual(drain(segmenter, feed(segmenter, pcm_for_frames(100))), [])

    def test_long_speech_splits_at_quietest_frame(self):
        quiet_frame = int(14.2 / FRAME_SECONDS)
        values = [0.9] * 625
        values[quiet_frame] = 0.3
        segmenter = VadPhraseSegmenter(16000, 2, 1, FakeProbability(values))
        data = pcm_for_frames(625)

        segments = drain(segmenter, feed(segmenter, data))

        self.assertEqual(segments[0].reason, "max_duration")
        first_frames = len(segments[0].audio) / (512 * 2)
        self.assertLessEqual(abs(first_frames - quiet_frame), 1)
        self.assertEqual(b"".join(segment.audio for segment in segments), data)

    def test_native_stereo_48k_bytes_are_preserved(self):
        probability = FakeProbability([0.9] * 32 + [0.0] * 40)
        segmenter = VadPhraseSegmenter(48000, 2, 2, probability)
        data = pcm_for_frames(72, sample_rate=48000, channels=2)

        segments = drain(segmenter, feed(segmenter, data, chunk_bytes=4096))

        self.assertEqual(len(segments), 1)
        audio = segments[0].audio
        self.assertEqual(len(audio) % 4, 0)
        native_frame_bytes = 1536 * 4
        self.assertLessEqual(abs(len(audio) - 37 * native_frame_bytes), native_frame_bytes)
        self.assertEqual(audio, data[:len(audio)])
        self.assertEqual((segmenter.sample_rate, segmenter.sample_width), (48000, 2))

    def test_flush_returns_open_phrase(self):
        segmenter = VadPhraseSegmenter(16000, 2, 1, FakeProbability([0.9] * 40))
        data = pcm_for_frames(40)

        self.assertEqual(feed(segmenter, data), [])
        flushed = segmenter.flush()

        self.assertEqual(flushed.reason, "flush")
        self.assertEqual(flushed.audio, data)

    def test_flush_returns_none_when_idle(self):
        segmenter = VadPhraseSegmenter(16000, 2, 1, FakeProbability([]))

        self.assertIsNone(segmenter.flush())


class SileroStreamingProbabilityTests(unittest.TestCase):
    def test_real_silero_scores_silence_low(self):
        try:
            import onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("onnxruntime is not installed")
        probability = SileroStreamingProbability()

        scores = [probability(np.zeros(512, dtype=np.float32)) for _ in range(5)]

        self.assertTrue(all(0.0 <= score < 0.1 for score in scores), scores)


if __name__ == "__main__":
    unittest.main()

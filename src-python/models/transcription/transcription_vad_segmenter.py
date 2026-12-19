"""End spoken phrases at natural pauses with Silero VAD (Auto phrase mode).

The segmenter plugs into the pinned SpeechRecognition fork's
``listen_with_segmenter`` hook. VAD runs on a 16 kHz mono copy of the audio;
the returned phrase audio keeps the source's native rate and channel bytes, so
the transcriber's existing conversion path is unchanged.
"""

from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, List, Optional, Tuple

import numpy as np

VAD_SAMPLE_RATE = 16000
VAD_FRAME_SAMPLES = 512
VAD_CONTEXT_SAMPLES = 64
VAD_FRAME_MS = VAD_FRAME_SAMPLES * 1000 / VAD_SAMPLE_RATE  # 32 ms


@dataclass
class PhraseSegment:
    audio: bytes
    reason: str  # "silence", "max_duration" or "flush"


class SileroStreamingProbability:
    """Scores one 512-sample 16 kHz frame at a time, keeping Silero's state."""

    def __init__(self) -> None:
        from faster_whisper.vad import get_vad_model

        self._session = get_vad_model().session
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(VAD_CONTEXT_SAMPLES, dtype=np.float32)

    def __call__(self, frame: np.ndarray) -> float:
        frame = np.asarray(frame, dtype=np.float32)
        batch = np.concatenate([self._context, frame])[np.newaxis, :]
        out, self._h, self._c = self._session.run(
            None, {"input": batch, "h": self._h, "c": self._c}
        )
        self._context = frame[-VAD_CONTEXT_SAMPLES:].copy()
        return float(np.asarray(out).reshape(-1)[0])


class VadPhraseSegmenter:
    def __init__(
        self,
        sample_rate: int,
        sample_width: int,
        channels: int,
        probability: Optional[Callable[[np.ndarray], float]] = None,
        start_threshold: float = 0.25,
        end_threshold: float = 0.10,
        hangover_ms: int = 800,
        pre_roll_ms: int = 160,
        min_speech_ms: int = 64,
        max_segment_s: float = 15.0,
        cut_search_s: float = 1.5,
    ) -> None:
        if sample_width != 2:
            raise ValueError("VadPhraseSegmenter expects 16-bit PCM")
        self.sample_rate = int(sample_rate)
        self.sample_width = int(sample_width)
        self.channels = max(1, int(channels))
        self._probability = probability if probability is not None else SileroStreamingProbability()
        self._start = start_threshold
        self._end = end_threshold
        self._hangover_frames = max(1, round(hangover_ms / VAD_FRAME_MS))
        self._pre_roll_frames = max(0, round(pre_roll_ms / VAD_FRAME_MS))
        self._min_speech_frames = max(1, round(min_speech_ms / VAD_FRAME_MS))
        self._max_frames = max(2, int(max_segment_s * 1000 / VAD_FRAME_MS))
        self._cut_search_frames = max(1, int(cut_search_s * 1000 / VAD_FRAME_MS))
        self._frame_bytes = self.sample_width * self.channels

        self._pending = bytearray()
        self._vad_index = 0  # VAD frames produced so far
        self._pre_roll: Deque[Tuple[bytes, float]] = deque(maxlen=self._pre_roll_frames or 1)
        self._segment: List[Tuple[bytes, float]] = []
        self._speech_frames = 0
        self._silence_run = 0
        self._last_speech = -1  # index in _segment of the last speech frame
        self._ready: Deque[PhraseSegment] = deque()

    def _native_boundary(self, vad_index: int) -> int:
        return round(vad_index * VAD_FRAME_SAMPLES * self.sample_rate / VAD_SAMPLE_RATE)

    def _to_vad_frame(self, chunk: bytes) -> np.ndarray:
        samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
        if self.channels > 1:
            samples = samples.reshape(-1, self.channels).mean(axis=1)
        if samples.shape[0] == VAD_FRAME_SAMPLES:
            return samples
        positions = np.linspace(0, samples.shape[0] - 1, VAD_FRAME_SAMPLES)
        return np.interp(positions, np.arange(samples.shape[0]), samples).astype(np.float32)

    def process(self, pcm: bytes) -> List[PhraseSegment]:
        """Feed native PCM; returns at most one finished phrase per call.

        The fork only reads the first returned segment, so further finished
        phrases wait in a queue for the next call instead of being dropped.
        """
        self._pending.extend(pcm)
        while True:
            start = self._native_boundary(self._vad_index)
            need = (self._native_boundary(self._vad_index + 1) - start) * self._frame_bytes
            if len(self._pending) < need:
                break
            chunk = bytes(self._pending[:need])
            del self._pending[:need]
            self._vad_index += 1
            self._step(chunk, float(self._probability(self._to_vad_frame(chunk))))
        return [self._ready.popleft()] if self._ready else []

    def _step(self, chunk: bytes, probability: float) -> None:
        if not self._segment:
            if probability >= self._start:
                self._segment = list(self._pre_roll) if self._pre_roll_frames else []
                self._pre_roll.clear()
                self._segment.append((chunk, probability))
                self._speech_frames = 1
                self._silence_run = 0
                self._last_speech = len(self._segment) - 1
            elif self._pre_roll_frames:
                self._pre_roll.append((chunk, probability))
            return

        self._segment.append((chunk, probability))
        if probability >= self._start:
            self._speech_frames += 1
            self._last_speech = len(self._segment) - 1
        if probability < self._end:
            self._silence_run += 1
        else:
            self._silence_run = 0

        if self._silence_run >= self._hangover_frames:
            end = min(len(self._segment), self._last_speech + 1 + self._pre_roll_frames)
            if self._speech_frames >= self._min_speech_frames:
                self._emit(self._segment[:end], "silence")
            self._reset_segment()
        elif len(self._segment) >= self._max_frames:
            self._cut_at_quietest_frame()

    def _cut_at_quietest_frame(self) -> None:
        window_start = len(self._segment) - self._cut_search_frames
        window = [p for _, p in self._segment[window_start:]]
        cut = window_start + int(np.argmin(window))
        if cut <= 0:
            cut = len(self._segment)
        self._emit(self._segment[:cut], "max_duration")
        rest = self._segment[cut:]
        self._reset_segment()
        if rest:
            self._segment = rest
            speech = [i for i, (_, p) in enumerate(rest) if p >= self._start]
            self._speech_frames = len(speech)
            self._last_speech = speech[-1] if speech else 0
            self._silence_run = 0

    def _emit(self, frames: List[Tuple[bytes, float]], reason: str) -> None:
        self._ready.append(PhraseSegment(b"".join(chunk for chunk, _ in frames), reason))

    def _reset_segment(self) -> None:
        self._segment = []
        self._speech_frames = 0
        self._silence_run = 0
        self._last_speech = -1

    def flush(self) -> Optional[PhraseSegment]:
        """Returns the queued or still-open phrase, if any (for example on stop)."""
        if self._ready:
            return self._ready.popleft()
        if not self._segment:
            return None
        audio = b"".join(chunk for chunk, _ in self._segment) + bytes(self._pending)
        self._pending.clear()
        self._reset_segment()
        return PhraseSegment(audio, "flush")

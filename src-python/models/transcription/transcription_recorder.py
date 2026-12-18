"""Recorders that wrap speech_recognition microphone interfaces.

These classes provide small adapters that push raw audio bytes into queues.
They intentionally keep a thin API so the rest of the system can mock them
in tests.
"""

from datetime import datetime
from queue import Empty, Full
import audioop
import logging
from threading import BoundedSemaphore, Condition, Event, Lock, Thread, current_thread
import time
from typing import Any

from speech_recognition import Microphone as _SpeechRecognitionMicrophone
from speech_recognition import Recognizer
from speech_recognition import WaitTimeoutError

from audio_runtime import (
    audio_api_lock,
    get_shared_pyaudio,
    reset_shared_pyaudio,
)

from models.pipeline.pipeline_types import AudioChunk
from models.transcription.transcription_vad_segmenter import (
    SileroStreamingProbability,
    VadPhraseSegmenter,
)

AUTO_PHRASE_READ_WINDOW_SECONDS = 1.0


logger = logging.getLogger(__name__)
AUDIO_OPEN_TIMEOUT_SECONDS = 8.0
_audio_open_slot = BoundedSemaphore(1)


class _StreamStopping(OSError, WaitTimeoutError):
    """Read failed because we stopped the stream. The fork's energy listener
    only survives WaitTimeoutError; any other error leaks to stderr as a crash."""


class _LockedPortAudioStream:
    """Serialize PyAudio calls without holding the lock while idle."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._condition = Condition()
        self._stop_lock = Lock()
        self._close_lock = Lock()
        self._active_reads = 0
        self._stop_requested = False
        self._native_stopped = False
        self._closed = False

    def read(self, *args: Any, **kwargs: Any) -> Any:
        with self._condition:
            if self._stop_requested or self._closed:
                raise _StreamStopping("Audio stream is stopping")
            self._active_reads += 1
        try:
            return self._stream.read(*args, **kwargs)
        except OSError as error:
            if self._stop_requested:
                raise _StreamStopping("Audio stream is stopping") from error
            raise
        finally:
            with self._condition:
                self._active_reads -= 1
                self._condition.notify_all()

    def get_read_available(self) -> Any:
        try:
            with audio_api_lock:
                return self._stream.get_read_available()
        except OSError as error:
            if self._stop_requested or self._closed:
                raise _StreamStopping("Audio stream is stopping") from error
            raise

    def is_stopped(self) -> Any:
        with audio_api_lock:
            return self._stream.is_stopped()

    def stop_stream(self) -> Any:
        with self._stop_lock:
            with self._condition:
                self._stop_requested = True
            if not self._native_stopped:
                result = self._stream.stop_stream()
                self._native_stopped = True
                return result

    def close(self) -> Any:
        with self._close_lock:
            if self._closed:
                return None
            self.stop_stream()
            with self._condition:
                while self._active_reads:
                    self._condition.wait()
            with audio_api_lock:
                result = self._stream.close()
            self._closed = True
            return result


class SharedMicrophone(_SpeechRecognitionMicrophone):
    """SpeechRecognition microphone backed by one shared PyAudio context."""

    def __init__(
        self,
        device_index=None,
        sample_rate=None,
        chunk_size=1024,
        speaker=False,
        channels=1,
    ) -> None:
        assert device_index is None or isinstance(device_index, int), (
            "Device index must be None or an integer"
        )
        assert sample_rate is None or (
            isinstance(sample_rate, int) and sample_rate > 0
        ), "Sample rate must be None or a positive integer"
        assert isinstance(chunk_size, int) and chunk_size > 0, (
            "Chunk size must be a positive integer"
        )

        self.speaker = speaker
        self.pyaudio_module = _SpeechRecognitionMicrophone.get_pyaudio()
        audio = get_shared_pyaudio(self.pyaudio_module)
        if audio is None:
            raise AttributeError("Could not find PyAudio; check installation")

        with audio_api_lock:
            count = audio.get_device_count()
            if device_index is not None:
                assert 0 <= device_index < count, (
                    "Device index out of range ({0} devices available; "
                    "device index should be between 0 and {1} inclusive)"
                ).format(count, count - 1)
            if sample_rate is None:
                device_info = (
                    audio.get_device_info_by_index(device_index)
                    if device_index is not None
                    else audio.get_default_input_device_info()
                )
                assert isinstance(device_info.get("defaultSampleRate"), (float, int)) and (
                    device_info["defaultSampleRate"] > 0
                ), f"Invalid device info returned from PyAudio: {device_info}"
                sample_rate = int(device_info["defaultSampleRate"])

        self.device_index = device_index
        self.format = self.pyaudio_module.paInt16
        self.SAMPLE_WIDTH = self.pyaudio_module.get_sample_size(self.format)
        self.SAMPLE_RATE = sample_rate
        self.CHUNK = chunk_size
        self.channels = channels
        self.audio = None
        self.stream = None
        self._stream_closed = Event()
        self._stream_closed.set()

    def __enter__(self):
        assert self.stream is None, (
            "This audio source is already inside a context manager"
        )
        self.audio = get_shared_pyaudio(self.pyaudio_module)
        try:
            with audio_api_lock:
                if self.speaker:
                    raw_stream = self.audio.open(
                        input_device_index=self.device_index,
                        channels=self.channels,
                        format=self.format,
                        rate=self.SAMPLE_RATE,
                        frames_per_buffer=self.CHUNK,
                        input=True,
                    )
                else:
                    raw_stream = self.audio.open(
                        input_device_index=self.device_index,
                        channels=1,
                        format=self.format,
                        rate=self.SAMPLE_RATE,
                        frames_per_buffer=self.CHUNK,
                        input=True,
                    )
                self.stream = _SpeechRecognitionMicrophone.MicrophoneStream(
                    _LockedPortAudioStream(raw_stream)
                )
                self._stream_closed.clear()
        except Exception:
            self.audio = None
            self.stream = None
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        try:
            if self.stream is not None:
                self.stream.close()
        finally:
            self.stream = None
            self.audio = None
            self._stream_closed.set()

    def request_stop_stream(self) -> None:
        stream = self.stream
        if stream is not None:
            stream.pyaudio_stream.stop_stream()

    def wait_for_stream_close(self, timeout: float) -> bool:
        return self._stream_closed.wait(timeout)


# Keep the existing constructor seam used by tests and all recorder classes.
Microphone = SharedMicrophone


def _validate_audio_source(source: Any) -> Any:
    """Return an audio source only when its stream can be opened.

    The bundled SpeechRecognition fork catches stream-open failures inside
    ``Microphone.__enter__`` and returns the source with ``stream`` still set
    to ``None``. Its ``__exit__`` then tries to close that missing stream,
    which kills the background listener with an unrelated ``NoneType.close``
    error. Probe the source before handing it to that listener, and never call
    ``__exit__`` for a source that did not open.
    """
    try:
        source.__enter__()
        if getattr(source, "stream", None) is None:
            raise OSError("Audio device could not be opened")
    finally:
        if getattr(source, "stream", None) is not None:
            source.__exit__(None, None, None)
    return source


def _create_microphone(
    fallback_kwargs: dict[str, Any],
    **device_kwargs: Any,
) -> Any:
    """Create a validated selected source, then try its safe fallback."""
    deadline = time.monotonic() + AUDIO_OPEN_TIMEOUT_SECONDS
    if not _audio_open_slot.acquire(timeout=AUDIO_OPEN_TIMEOUT_SECONDS):
        raise TimeoutError("Audio device open is still pending")
    done = Event()
    abandoned = Event()
    result: dict[str, Any] = {}

    def open_source() -> None:
        try:
            try:
                source = _validate_audio_source(Microphone(**device_kwargs))
            except Exception:
                if abandoned.is_set():
                    return
                try:
                    source = _validate_audio_source(Microphone(**fallback_kwargs))
                except Exception as fallback_error:
                    result["error"] = OSError(
                        "Selected and default audio devices could not be opened"
                    )
                    result["error"].__cause__ = fallback_error
                else:
                    result["source"] = source
            else:
                result["source"] = source
        finally:
            _audio_open_slot.release()
            done.set()

    Thread(target=open_source, name="audio-device-open", daemon=True).start()
    if not done.wait(max(0, deadline - time.monotonic())):
        abandoned.set()
        raise TimeoutError("Audio device open timed out")
    if "error" in result:
        raise result["error"]
    return result["source"]


def _offer_audio(audio_queue: Any, chunk: AudioChunk, on_drop=None) -> bool:
    if hasattr(audio_queue, "offer"):
        result = audio_queue.offer(chunk)
        if result.dropped is not None and on_drop is not None:
            on_drop(result.dropped)
        return bool(result.accepted)
    try:
        audio_queue.put_nowait(chunk)
    except Full:
        pass
    else:
        return True

    # Conventional queues have no atomic replace operation. Bound recovery so
    # a continuously contended queue cannot make the capture callback spin.
    displaced_chunks = []
    accepted = False
    for _ in range(2):
        try:
            displaced = audio_queue.get_nowait()
        except Empty:
            pass
        else:
            displaced_chunks.append(displaced)

        try:
            audio_queue.put_nowait(chunk)
        except Full:
            continue
        else:
            accepted = True
            break

    if on_drop is not None:
        for displaced in displaced_chunks:
            on_drop(displaced)
    return accepted


def _unblocking_stopper(source: Any, stop: Any, resume: Any) -> Any:
    if not callable(stop):
        return stop

    def stopper(wait_for_stop: bool = True) -> None:
        wait_closed = getattr(source, "wait_for_stream_close", None)
        if callable(wait_closed):
            # Clear the run flag first so the forced read error ends the loop.
            stop(wait_for_stop=False)
        try:
            if callable(resume):
                resume()
            request_stop = getattr(source, "request_stop_stream", None)
            if callable(request_stop):
                request_stop()
        except Exception:
            logger.exception("Could not interrupt audio stream before listener stop")
        if callable(wait_closed):
            if wait_for_stop and not wait_closed(2.0):
                raise TimeoutError("Audio listener did not close after stream stop")
        else:
            stop(wait_for_stop=wait_for_stop)

    return stopper


class BaseRecorder:
    def __init__(self, source: Any, energy_threshold: int, dynamic_energy_threshold: bool, record_timeout: int) -> None:
        self.recorder = Recognizer()
        self.recorder.energy_threshold = energy_threshold
        self.recorder.dynamic_energy_threshold = dynamic_energy_threshold
        self.record_timeout = record_timeout
        self.stop = None

        if source is None:
            raise ValueError("audio source can't be None")

        self.source = source

    def adjustForNoise(self) -> None:
        with self.source:
            self.recorder.adjust_for_ambient_noise(self.source)

    def recordIntoQueue(
        self,
        audio_queue: Any,
        energy_queue: Any = None,
        *,
        on_drop=None,
        on_heartbeat=None,
    ) -> None:
        def record_callback(_, audio):
            captured_at = time.perf_counter()
            chunk = AudioChunk(
                data=audio.get_raw_data(),
                spoken_at=datetime.now(),
                captured_at_monotonic=captured_at,
            )
            _offer_audio(audio_queue, chunk, on_drop)
            if on_heartbeat is not None:
                on_heartbeat(captured_at)

        self.stop, self.pause, self.resume = self.recorder.listen_in_background(self.source, record_callback, phrase_time_limit=self.record_timeout)
        self.stop = _unblocking_stopper(self.source, self.stop, self.resume)


class SelectedMicRecorder(BaseRecorder):
    def __init__(self, device: dict, energy_threshold: int, dynamic_energy_threshold: bool, record_timeout: int) -> None:
        source = _create_microphone(
            {},
            speaker=True,
            device_index=int(device.get('index', -1)),
            sample_rate=int(device.get("defaultSampleRate", 16000)),
            channels=int(device.get("maxInputChannels", 1)),
        )
        super().__init__(source=source, energy_threshold=energy_threshold, dynamic_energy_threshold=dynamic_energy_threshold, record_timeout=record_timeout)
        # self.adjustForNoise()


class SelectedSpeakerRecorder(BaseRecorder):
    def __init__(self, device: dict, energy_threshold: int, dynamic_energy_threshold: bool, record_timeout: int) -> None:
        source = _create_microphone(
            {"speaker": True},
            speaker=True,
            device_index=int(device.get('index', -1)),
            sample_rate=int(device.get("defaultSampleRate", 16000)),
            channels=int(device.get("maxInputChannels", 1)),
        )
        super().__init__(source=source, energy_threshold=energy_threshold, dynamic_energy_threshold=dynamic_energy_threshold, record_timeout=record_timeout)
        # self.adjustForNoise()

class BaseEnergyRecorder:
    def __init__(self, source: Any) -> None:
        self.recorder = Recognizer()
        self.recorder.energy_threshold = 0
        self.recorder.dynamic_energy_threshold = False
        self.record_timeout = 0
        self.stop = None

        if source is None:
            raise ValueError("audio source can't be None")

        self.source = source

    def adjustForNoise(self) -> None:
        with self.source:
            self.recorder.adjust_for_ambient_noise(self.source)

    def recordIntoQueue(self, energy_queue: Any) -> None:
        def recordCallback(_, energy):
            energy_queue.put(energy)

        self.stop, self.pause, self.resume = self.recorder.listen_energy_in_background(self.source, recordCallback)
        self.stop = _unblocking_stopper(self.source, self.stop, self.resume)


class SelectedMicEnergyRecorder(BaseEnergyRecorder):
    def __init__(self, device: dict) -> None:
        source = _create_microphone(
            {},
            speaker=True,
            device_index=int(device.get('index', -1)),
            sample_rate=int(device.get("defaultSampleRate", 16000)),
            channels=int(device.get("maxInputChannels", 1)),
        )
        super().__init__(source=source)
        # self.adjustForNoise()


class SelectedSpeakerEnergyRecorder(BaseEnergyRecorder):
    def __init__(self, device: dict) -> None:
        source = _create_microphone(
            {"speaker": True},
            speaker=True,
            device_index=int(device.get('index', -1)),
            sample_rate=int(device.get("defaultSampleRate", 16000)),
            channels=int(device.get("maxInputChannels", 1)),
        )
        super().__init__(source=source)
        # self.adjustForNoise()

class BaseEnergyAndAudioRecorder:
    def __init__(
        self,
        source: Any,
        energy_threshold: int,
        dynamic_energy_threshold: bool,
        phrase_time_limit: int,
        phrase_timeout: int,
        record_timeout: int,
        phrase_mode: str = "manual",
    ) -> None:
        self.recorder = Recognizer()
        self.phrase_mode = phrase_mode
        self.recorder.energy_threshold = energy_threshold
        self.recorder.dynamic_energy_threshold = dynamic_energy_threshold
        self.phrase_time_limit = phrase_time_limit
        self.phrase_timeout = phrase_timeout
        # The pinned fork now enforces this limit. Zero is the existing
        # unlimited-recording setting, so do not pass it as an immediate limit.
        self.record_timeout = float("inf") if record_timeout <= 0 else record_timeout
        self.stop = None

        if source is None:
            raise ValueError("audio source can't be None")

        self.source = source

    def adjustForNoise(self) -> None:
        with self.source:
            self.recorder.adjust_for_ambient_noise(self.source)

    def recordIntoQueue(
        self,
        audio_queue: Any,
        energy_queue: Any = None,
        *,
        on_drop=None,
        on_heartbeat=None,
        on_voice_activity=None,
        on_audio_chunk=None,
    ) -> None:
        def audioRecordCallback(_, audio):
            captured_at = time.perf_counter()
            chunk = AudioChunk(
                data=audio.get_raw_data(),
                spoken_at=datetime.now(),
                captured_at_monotonic=captured_at,
            )
            accepted = _offer_audio(audio_queue, chunk, on_drop)
            if accepted and on_audio_chunk is not None:
                on_audio_chunk(captured_at)
            if on_heartbeat is not None:
                on_heartbeat(captured_at)

        def energyRecordCallback(energy):
            captured_at = time.perf_counter()
            if energy_queue is not None:
                energy_queue.put(energy)
            if on_voice_activity is not None:
                threshold = getattr(self.recorder, "energy_threshold", 0)
                on_voice_activity(energy > threshold, captured_at)
            if on_heartbeat is not None:
                on_heartbeat(captured_at)

        callback_energy = (
            energyRecordCallback
            if energy_queue is not None
            or on_heartbeat is not None
            or on_voice_activity is not None
            else None
        )

        if self.phrase_mode == "auto":
            segmenter = VadPhraseSegmenter(
                sample_rate=self.source.SAMPLE_RATE,
                sample_width=self.source.SAMPLE_WIDTH,
                channels=getattr(self.source, "channels", 1),
                probability=SileroStreamingProbability(),
            )
            # Phrase length is bounded by the segmenter. The 1 s read window only lets
            # the listener check pause (VRChat mute) and stop; the segmenter keeps its
            # state across windows, so no audio is lost.
            self.stop, self.pause, self.resume = self.recorder.listen_with_segmenter_in_background(
                self.source,
                audioRecordCallback,
                segmenter,
                callback_energy=callback_energy,
                record_timeout=AUTO_PHRASE_READ_WINDOW_SECONDS,
            )
            self.stop = _unblocking_stopper(self.source, self.stop, self.resume)
            return

        capture_read_timeout = self.record_timeout
        if getattr(audio_queue, "preserve_pending_audio", False) and self.phrase_time_limit > 0:
            # The pinned listener checks wall time before the audio-duration
            # phrase limit. A finite wall-time limit can discard a complete
            # phrase when reads lag under load. The phrase limit still bounds
            # each local Whisper chunk; stream stop handles native read stalls.
            capture_read_timeout = float("inf")

        self.stop, self.pause, self.resume = self.recorder.listen_energy_and_audio_in_background(
            source=self.source,
            callback=audioRecordCallback,
            phrase_time_limit=self.phrase_time_limit,
            callback_energy=callback_energy,
            phrase_timeout=self.phrase_timeout,
            record_timeout=capture_read_timeout,
        )
        self.stop = _unblocking_stopper(self.source, self.stop, self.resume)


class SelectedMicEnergyAndAudioRecorder(BaseEnergyAndAudioRecorder):
    def __init__(
        self,
        device: dict,
        energy_threshold: int,
        dynamic_energy_threshold: bool,
        phrase_time_limit: int,
        phrase_timeout: int = 1,
        record_timeout: int = 5,
        phrase_mode: str = "manual",
    ) -> None:
        source = _create_microphone(
            {},
            speaker=True,
            device_index=int(device.get('index', -1)),
            sample_rate=int(device.get("defaultSampleRate", 16000)),
            channels=int(device.get("maxInputChannels", 1)),
        )
        super().__init__(
            source=source,
            energy_threshold=energy_threshold,
            dynamic_energy_threshold=dynamic_energy_threshold,
            phrase_time_limit=phrase_time_limit,
            phrase_timeout=phrase_timeout,
            record_timeout=record_timeout,
            phrase_mode=phrase_mode,
        )
        # self.adjustForNoise()


class SelectedSpeakerEnergyAndAudioRecorder(BaseEnergyAndAudioRecorder):
    def __init__(
        self,
        device: dict,
        energy_threshold: int,
        dynamic_energy_threshold: bool,
        phrase_time_limit: int,
        phrase_timeout: int = 1,
        record_timeout: int = 5,
        phrase_mode: str = "manual",
    ) -> None:

        source = _create_microphone(
            {"speaker": True},
            speaker=True,
            device_index=int(device.get('index', -1)),
            sample_rate=int(device.get("defaultSampleRate", 16000)),
            channels=int(device.get("maxInputChannels", 1)),
        )
        super().__init__(
            source=source,
            energy_threshold=energy_threshold,
            dynamic_energy_threshold=dynamic_energy_threshold,
            phrase_time_limit=phrase_time_limit,
            phrase_timeout=phrase_timeout,
            record_timeout=record_timeout,
            phrase_mode=phrase_mode,
        )
        # self.adjustForNoise()


def _downmix_pcm(data: bytes, sample_width: int, channels: int) -> bytes:
    """Downmix interleaved signed PCM to one channel without phrase buffering."""
    if channels <= 1:
        return data
    if channels == 2:
        return audioop.tomono(data, sample_width, 0.5, 0.5)
    if sample_width != 2:
        data = audioop.lin2lin(data, sample_width, 2)

    samples = memoryview(data).cast("h")
    frame_count = len(samples) // channels
    mixed = bytearray(frame_count * 2)
    for frame_index in range(frame_count):
        offset = frame_index * channels
        value = round(sum(samples[offset : offset + channels]) / channels)
        value = max(-32768, min(32767, value))
        mixed[frame_index * 2 : frame_index * 2 + 2] = int(value).to_bytes(
            2,
            byteorder="little",
            signed=True,
        )
    return bytes(mixed)


def _convert_to_bing_pcm(
    data: bytes,
    *,
    sample_rate: int,
    sample_width: int,
    channels: int,
    rate_state,
):
    """Convert one capture frame to the Bing stream's 16 kHz mono PCM."""
    if sample_width != 2:
        data = audioop.lin2lin(data, sample_width, 2)
        sample_width = 2
    data = _downmix_pcm(data, sample_width, max(1, int(channels)))
    if int(sample_rate) != 16_000:
        data, rate_state = audioop.ratecv(
            data,
            2,
            1,
            int(sample_rate),
            16_000,
            rate_state,
        )
    return data, rate_state


class BingRealtimeAudioRecorder:
    """Read raw audio frames continuously for a Bing streaming session."""

    def __init__(
        self,
        source: Any,
        *,
        energy_threshold: int = 300,
        dynamic_energy_threshold: bool = False,
    ) -> None:
        if source is None:
            raise ValueError("audio source can't be None")
        self.source = source
        self.recorder = Recognizer()
        self.recorder.energy_threshold = energy_threshold
        self.recorder.dynamic_energy_threshold = dynamic_energy_threshold
        self._lock = Lock()
        self._stop_event = Event()
        self._pause_event = Event()
        self._worker_thread = None
        self._on_audio = None
        self._on_voice_activity = None
        self._on_heartbeat = None
        self._on_error = None
        self._rate_state = None

    @property
    def worker_thread(self):
        with self._lock:
            return self._worker_thread

    @property
    def is_running(self) -> bool:
        worker = self.worker_thread
        return worker is not None and worker.is_alive()

    def start(
        self,
        on_audio,
        *,
        on_voice_activity=None,
        on_heartbeat=None,
        on_error=None,
    ) -> None:
        if not callable(on_audio):
            raise TypeError("Bing audio callback must be callable")
        if self.stop() is False:
            raise TimeoutError("Previous Bing audio capture is still active")
        with self._lock:
            self._stop_event = Event()
            self._pause_event = Event()
            self._rate_state = None
            self._on_audio = on_audio
            self._on_voice_activity = on_voice_activity
            self._on_heartbeat = on_heartbeat
            self._on_error = on_error
            worker = Thread(
                target=self._run,
                name="bing-audio-capture",
                daemon=True,
            )
            self._worker_thread = worker
        worker.start()

    def stop(self) -> bool:
        with self._lock:
            stop_event = self._stop_event
            worker = self._worker_thread
            stop_event.set()
        request_stop = getattr(self.source, "request_stop_stream", None)
        if callable(request_stop):
            try:
                request_stop()
            except Exception:
                logger.exception("Could not interrupt Bing audio stream")
        if worker is not None and worker is not current_thread():
            worker.join(timeout=2.0)
            if worker.is_alive():
                logger.warning("Bing audio capture did not stop within 2 seconds")
                return False
        with self._lock:
            if self._worker_thread is worker and worker is not None and not worker.is_alive():
                self._worker_thread = None
        return True

    close = stop

    def pause(self) -> None:
        self._pause_event.set()

    def resume(self) -> None:
        self._pause_event.clear()

    def _run(self) -> None:
        try:
            with self.source as source:
                while not self._stop_event.is_set():
                    stream = getattr(source, "stream", None)
                    if stream is None:
                        raise OSError("Bing audio source stream is unavailable")
                    data = stream.read(source.CHUNK)
                    captured_at = time.perf_counter()
                    if self._on_heartbeat is not None:
                        self._on_heartbeat(captured_at)
                    if not data:
                        return
                    if self._pause_event.is_set():
                        continue

                    energy = audioop.rms(data, source.SAMPLE_WIDTH)
                    if self._on_voice_activity is not None:
                        self._on_voice_activity(energy > self.recorder.energy_threshold, captured_at)
                    if self.recorder.dynamic_energy_threshold:
                        seconds_per_buffer = float(source.CHUNK) / source.SAMPLE_RATE
                        damping = self.recorder.dynamic_energy_adjustment_damping ** seconds_per_buffer
                        target_energy = energy * self.recorder.dynamic_energy_ratio
                        self.recorder.energy_threshold = (
                            self.recorder.energy_threshold * damping
                            + target_energy * (1 - damping)
                        )

                    pcm, self._rate_state = _convert_to_bing_pcm(
                        data,
                        sample_rate=source.SAMPLE_RATE,
                        sample_width=source.SAMPLE_WIDTH,
                        channels=getattr(source, "channels", 1),
                        rate_state=self._rate_state,
                    )
                    if pcm:
                        self._on_audio(pcm, captured_at)
        except Exception:
            if not self._stop_event.is_set():
                logger.exception("Bing realtime audio capture failed")
                if self._on_error is not None:
                    try:
                        self._on_error("bing_audio_capture_failed")
                    except Exception:
                        logger.exception("Bing audio capture error callback failed")


class SelectedMicBingRealtimeRecorder(BingRealtimeAudioRecorder):
    def __init__(
        self,
        device: dict,
        energy_threshold: int,
        dynamic_energy_threshold: bool,
    ) -> None:
        source = _create_microphone(
            {},
            speaker=True,
            device_index=int(device.get("index", -1)),
            sample_rate=int(device.get("defaultSampleRate", 16_000)),
            channels=int(device.get("maxInputChannels", 1)),
        )
        super().__init__(
            source,
            energy_threshold=energy_threshold,
            dynamic_energy_threshold=dynamic_energy_threshold,
        )


class SelectedSpeakerBingRealtimeRecorder(BingRealtimeAudioRecorder):
    def __init__(
        self,
        device: dict,
        energy_threshold: int,
        dynamic_energy_threshold: bool,
    ) -> None:
        source = _create_microphone(
            {"speaker": True},
            speaker=True,
            device_index=int(device.get("index", -1)),
            sample_rate=int(device.get("defaultSampleRate", 16_000)),
            channels=int(device.get("maxInputChannels", 1)),
        )
        super().__init__(
            source,
            energy_threshold=energy_threshold,
            dynamic_energy_threshold=dynamic_energy_threshold,
        )

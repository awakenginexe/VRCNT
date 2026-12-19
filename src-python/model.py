import copy
import gc
import asyncio
import json
import logging
from collections import deque
from subprocess import Popen
from os import makedirs as os_makedirs
from os import path as os_path
from datetime import datetime
from time import monotonic, sleep, time
from queue import Queue
from threading import Condition, Event, Lock, RLock, Thread, current_thread
from requests import get as requests_get
from typing import Callable, Optional, cast
from packaging.version import parse

from flashtext import KeywordProcessor

from device_manager import device_manager
from config import config, normalize_overlay_settings

from models.translation.translation_translator import Translator
from models.osc.osc import OSCHandler
from models.osc.typing_coordinator import TypingCoordinator
from models.transcription.transcription_recorder import (
    SelectedMicEnergyAndAudioRecorder,
    SelectedSpeakerEnergyAndAudioRecorder,
    SelectedMicBingRealtimeRecorder,
    SelectedSpeakerBingRealtimeRecorder,
)
from models.transcription.transcription_recorder import SelectedMicEnergyRecorder, SelectedSpeakerEnergyRecorder
from models.pipeline.pipeline_types import (
    OutputConfigSnapshot,
    PipelineSource,
    PipelineStatusEvent,
)
from models.pipeline.latest_queue import LatestQueue
from models.pipeline.source_pipeline import SourcePipeline
from models.transcription.transcription_transcriber import (
    AudioTranscriber,
    TranscriberPipelineContext,
)
from models.transcription.transcription_bing import BingStreamingSession
from models.transcription.transcription_whisper_cloud import (
    resolve_whisper_cloud_api_key,
)
from models.transcription.whisper_runtime import (
    WhisperRuntimeBusy,
    WhisperRuntimeKey,
    WhisperRuntimeLease,
    WhisperRuntimeManager,
)
from models.translation.translation_languages import translation_lang
from models.transcription.transcription_languages import transcription_lang
from models.transcription.transcription_language_policy import runtime_language_slots
from models.transcription.transcription_profile import make_transcription_profile
from models.translation.translation_utils import checkCTranslate2Weight, checkCTranslate2Tokenizer, downloadCTranslate2Weight, downloadCTranslate2Tokenizer, backwardCompatibleRenameWeightsDir
from models.transcription.transcription_whisper import (
    checkWhisperWeight,
    downloadWhisperWeight,
    resolveWhisperComputeType,
)
from models.transcription.transcription_whisper_thai import (
    checkWhisperThaiWeight,
    downloadWhisperThaiWeight,
)
from models.transcription.transcription_vosk import checkVoskWeight, downloadVoskWeight
from models.transcription.transcription_parakeet import checkParakeetWeight, downloadParakeetWeight
from models.transcription.transcription_sensevoice import checkSenseVoiceWeight, downloadSenseVoiceWeight
from models.transliteration.transliteration_transliterator import Transliterator
from models.overlay.overlay import Overlay
from models.overlay.overlay_image import OverlayImage
from models.watchdog.watchdog import Watchdog
from models.websocket.websocket_server import WebSocketServer
from models.clipboard.clipboard import Clipboard
from models.telemetry import Telemetry
from utils import errorLogging, setupLogger, printLog
from errors import DeviceUnavailableError, ErrorCode


logger = logging.getLogger(__name__)

TRANSCRIPT_THREAD_JOIN_TIMEOUT = 2.0
TRANSCRIPT_STALL_RESTART_SECONDS = 90.0
TRANSCRIPT_STALL_CHECK_SECONDS = 5.0
TRANSCRIPTION_SOURCE_READY_TIMEOUT_SECONDS = 10.0
DEFAULT_TRANSLATION_ENGINE = "CTranslate2"
TRANSCRIPTION_AUDIO_QUEUE_SIZE = 4
LOCAL_WHISPER_AUDIO_QUEUE_SIZE = 24
TRANSCRIPTION_PIPELINE_METRIC_HISTORY_SIZE = 256


def _tunedWhisperModel(direction: str) -> str:
    """Return the Whisper Tuning model of the profile used for ``direction``."""

    profile = getattr(
        config,
        "TRANSCRIPTION_PROFILE_RECEIVE" if direction == "received" else "TRANSCRIPTION_PROFILE_SEND",
        None,
    )
    models = profile.get("models", {}) if isinstance(profile, dict) else {}
    return models.get("Whisper Thai") or getattr(config, "WHISPER_THAI_WEIGHT_TYPE", "")


def _runtimeTranscriptionLanguageLists(
    engine: str,
    selected_languages: dict,
    direction: str,
) -> tuple[list[str], list[str]]:
    active_slots = runtime_language_slots(
        engine,
        selected_languages,
        direction,
        tuned_model=_tunedWhisperModel(direction),
    )
    return (
        [slot["language"] for slot in active_slots],
        [slot["country"] for slot in active_slots],
    )


class _MetricAudioQueue(LatestQueue):
    """Bounded capture queue with non-blocking admission metrics."""

    def __init__(
        self,
        source: PipelineSource,
        emit_metric: Callable,
        *,
        preserve_pending_audio: bool = False,
    ) -> None:
        super().__init__(
            LOCAL_WHISPER_AUDIO_QUEUE_SIZE
            if preserve_pending_audio
            else TRANSCRIPTION_AUDIO_QUEUE_SIZE
        )
        self._source = source
        self._emit_metric = emit_metric
        self._dropped_count = 0
        self.preserve_pending_audio = preserve_pending_audio
        self._completed_count = 0
        self._inflight_count = 0

    def progress(self) -> tuple[int, int]:
        if not self.preserve_pending_audio:
            return 0, 0
        with self._condition:
            if self._closed:
                return 0, 0
            position = self._completed_count + (1 if self._inflight_count else 0)
            total = self._completed_count + self._inflight_count + len(self._items)
            return position, total

    def start_processing(self) -> None:
        if not self.preserve_pending_audio:
            return
        with self._condition:
            if self._closed:
                return
            self._inflight_count += 1
            depth = len(self._items)
        position, total = self.progress()
        self._emit_metric(
            self._source,
            stage="queue",
            outcome="running",
            queue_depth=depth,
            dropped_count=self._dropped_count,
            audio_queue_position=position,
            audio_queue_total=total,
        )

    def finish_processing(self) -> None:
        if not self.preserve_pending_audio:
            return
        with self._condition:
            if self._closed or not self._inflight_count:
                return
            self._inflight_count -= 1
            self._completed_count += 1
            depth = len(self._items)
            if not depth and not self._inflight_count:
                self._completed_count = 0
        position, total = self.progress()
        self._emit_metric(
            self._source,
            stage="queue",
            outcome="success",
            queue_depth=depth,
            dropped_count=self._dropped_count,
            audio_queue_position=position,
            audio_queue_total=total,
        )

    def offer(self, item):
        result = super().offer(item)
        if result.accepted:
            position, total = self.progress()
            self._emit_metric(
                self._source,
                stage="queue",
                outcome="waiting",
                queue_depth=result.depth,
                dropped_count=self._dropped_count,
                audio_queue_position=position if self.preserve_pending_audio else None,
                audio_queue_total=total if self.preserve_pending_audio else None,
            )
        return result

    def record_drop(self) -> None:
        self._dropped_count += 1
        position, total = self.progress()
        self._emit_metric(
            self._source,
            stage="queue",
            outcome="skipped_overload",
            queue_depth=self.qsize(),
            dropped_count=self._dropped_count,
            error_code="audio_queue_overload",
            audio_queue_position=position if self.preserve_pending_audio else None,
            audio_queue_total=total if self.preserve_pending_audio else None,
        )

    def drain(self):
        with self._condition:
            cancelled = list(self._items)
            self._items.clear()
            report_cancellation = (
                self.preserve_pending_audio and not self._closed and bool(cancelled)
            )
            if report_cancellation:
                self._dropped_count += len(cancelled)
                self._completed_count = 0
                position = int(bool(self._inflight_count))
                total = self._inflight_count
        if report_cancellation:
            self._emit_metric(
                self._source,
                stage="queue",
                outcome="skipped",
                queue_depth=0,
                dropped_count=self._dropped_count,
                error_code="audio_queue_cancelled",
                audio_queue_position=position,
                audio_queue_total=total,
            )
        return cancelled

    def close(self) -> None:
        with self._condition:
            was_closed = self._closed
        super().close()
        cancelled = len(self.drain())
        with self._condition:
            inflight = self._inflight_count
            self._inflight_count = 0
            self._completed_count = 0
        if cancelled or (self.preserve_pending_audio and not was_closed):
            self._dropped_count += cancelled
            self._emit_metric(
                self._source,
                stage="queue",
                outcome="skipped",
                queue_depth=0,
                dropped_count=self._dropped_count,
                error_code=(
                    "audio_queue_cancelled"
                    if cancelled or inflight
                    else "audio_queue_stopped"
                ),
                audio_queue_position=0 if self.preserve_pending_audio else None,
                audio_queue_total=0 if self.preserve_pending_audio else None,
            )


def normalizeTranslationEngineSelection(selection, fallback: str = DEFAULT_TRANSLATION_ENGINE) -> list[str]:
    if isinstance(selection, str):
        return [selection] if selection else [fallback]
    if isinstance(selection, list):
        engines = []
        for engine in selection:
            if isinstance(engine, str) and engine and engine not in engines:
                engines.append(engine)
        return engines or [fallback]
    return [fallback]


def boundedTranslationProviderSnapshot(selection) -> tuple[str, ...]:
    """Return at most two providers without local fallback behind online."""
    if isinstance(selection, str):
        values = [selection]
    elif isinstance(selection, (list, tuple)):
        values = selection
    else:
        values = []

    providers = []
    for value in values:
        if not isinstance(value, str):
            continue
        provider = value.strip()
        if not provider or provider in providers:
            continue
        if provider == "CTranslate2" and providers and providers[0] != "CTranslate2":
            continue
        providers.append(provider)
        if len(providers) == 2:
            break
    return tuple(providers)


def collapseTranslationProviderSnapshot(selection):
    """Collapse a bounded provider snapshot without inventing a provider."""
    providers = boundedTranslationProviderSnapshot(selection)
    if not providers:
        return ""
    if len(providers) == 1:
        return providers[0]
    return list(providers)


def collapseTranslationEngineSelection(engines: list[str], fallback: str = DEFAULT_TRANSLATION_ENGINE):
    normalized = normalizeTranslationEngineSelection(engines, fallback=fallback)
    if len(normalized) == 1:
        return normalized[0]
    return normalized[:2]

class threadFnc(Thread):
    """A tiny Thread wrapper that repeatedly calls a function.

    Usage: threadFnc(fnc, end_fnc=None, daemon=True, *args, **kwargs)
    The target function will be called repeatedly inside run().
    """
    def __init__(self, fnc, end_fnc=None, daemon: bool = True, *args, **kwargs):
        # Do not pass target to super; manage call explicitly so we can
        # store args/kwargs on the instance for later use.
        super(threadFnc, self).__init__(daemon=daemon)
        self.fnc = fnc
        self.end_fnc = end_fnc
        self.loop = True
        self._pause = False
        self._args = args
        self._kwargs = kwargs

    def stop(self) -> None:
        self.loop = False

    def pause(self) -> None:
        self._pause = True

    def resume(self) -> None:
        self._pause = False

    def run(self) -> None:
        try:
            while self.loop:
                try:
                    self.fnc(*self._args, **self._kwargs)
                except Exception:
                    # Protect the thread from terminating on user exceptions
                    errorLogging()
                while self._pause:
                    sleep(0.1)
        finally:
            if callable(self.end_fnc):
                try:
                    self.end_fnc()
                except Exception:
                    errorLogging()
        return

class Model:
    _instance = None
    _init_lock = RLock()
    _transcription_metric_state_init_lock = RLock()

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(Model, cls).__new__(cls)
            # Do NOT call init() here to avoid heavy import-time work.
            # Callers should call `model.init()` explicitly or rely on
            # `ensure_initialized()` which will lazy-initialize on demand.
            cls._instance._inited = False
        return cls._instance

    def init(self):
        """Perform full initialization of resources.

        This method performs heavy construction (models, overlay, threads)
        and is intentionally not called at import time. Call explicitly
        or let `ensure_initialized()` call it lazily.
        """
        with self._init_lock:
            self._initResources()

    def _initResources(self):
        if getattr(self, '_inited', False):
            return

        recovery_callback = getattr(
            self,
            "_transcription_recovery_callback",
            None,
        )
        metric_callback = getattr(
            self,
            "_transcription_pipeline_metric_callback",
            None,
        )
        mic_voice_activity_callback = getattr(
            self,
            "_mic_voice_activity_callback",
            None,
        )
        self.logger = None
        self.th_check_device = None
        self.mic_print_transcript = None
        self.mic_audio_recorder = None
        self.mic_transcriber = None
        self.mic_whisper_runtime_lease = None
        self.mic_transcript_stop_event = None
        self.mic_energy_recorder = None
        self.mic_energy_plot_progressbar = None
        self.speaker_print_transcript = None
        self.speaker_audio_queue = None
        self.speaker_audio_recorder = None
        self.speaker_transcriber = None
        self.speaker_whisper_runtime_lease = None
        self.speaker_transcript_stop_event = None
        self.speaker_energy_recorder = None
        self.speaker_energy_plot_progressbar = None

        self.previous_send_message = ""
        self.previous_receive_message = ""
        self.translator = Translator()
        self.translator.setLocalDecodingOptions(
            getattr(config, "CTRANSLATE2_DECODING_PROFILE", "balanced"),
            getattr(config, "CTRANSLATE2_CUSTOM_BEAM_SIZE", 0),
        )
        self._translation_round_robin_indexes: dict[tuple[str, ...], int] = {}
        self._translation_round_robin_lock = RLock()
        self.keyword_processor = KeywordProcessor()
        self.translation_history: list[dict] = []
        self.translation_history_max_items = 20
        overlay_small_log_settings = copy.deepcopy(config.OVERLAY_SMALL_LOG_SETTINGS)
        overlay_large_log_settings = copy.deepcopy(config.OVERLAY_LARGE_LOG_SETTINGS)
        overlay_large_log_settings["ui_scaling"] = overlay_large_log_settings["ui_scaling"] * 0.25
        overlay_settings = {
            "small": overlay_small_log_settings,
            "large": overlay_large_log_settings,
        }
        self.overlay = Overlay(overlay_settings)
        self.overlay_image = OverlayImage(config.PATH_LOCAL)
        self.mic_audio_queue = None
        self.mic_mute_status = None
        self.transliterator = None
        self.watchdog = Watchdog(config.WATCHDOG_TIMEOUT, config.WATCHDOG_INTERVAL)
        self.osc_handler = OSCHandler(config.OSC_IP_ADDRESS, config.OSC_PORT)
        self._osc_mute_state_lock = Lock()
        self._osc_mute_refresh_lock = Lock()
        self._osc_mute_revision = 0
        self._osc_receive_generation = 0
        self._typing_coordinator = TypingCoordinator(
            on_start=self._startMicTypingIndicator,
            on_stop=self._stopMicTypingIndicator,
        )
        self.websocket_server = None
        self.websocket_server_loop = False
        self.websocket_server_alive = False
        self.th_websocket_server = None
        # default no-op callbacks for energy check functions
        self.check_mic_energy_fnc: Callable[[float], None] = lambda v: None
        self.check_speaker_energy_fnc: Callable[[float], None] = lambda v: None
        self.clipboard = Clipboard()
        self.telemetry = Telemetry()
        self.whisper_runtime_manager = WhisperRuntimeManager()
        self._source_whisper_runtime_managers: dict[PipelineSource, WhisperRuntimeManager] = {}
        self._transcription_pipeline_metric_lock = RLock()
        self.transcription_pipeline_metrics = deque(
            maxlen=TRANSCRIPTION_PIPELINE_METRIC_HISTORY_SIZE
        )
        self._transcription_pipeline_metric_callback = metric_callback
        self._transcription_recovery_callback = recovery_callback
        self._mic_voice_activity_callback = mic_voice_activity_callback
        self.mic_source_pipeline: Optional[SourcePipeline] = None
        self.speaker_source_pipeline: Optional[SourcePipeline] = None
        self._source_pipeline_generations: dict[PipelineSource, int] = {}
        self._source_pipeline_generation_counters: dict[PipelineSource, int] = {
            PipelineSource.MIC: 0,
            PipelineSource.SPEAKER: 0,
        }
        self._source_transcription_sessions: dict[PipelineSource, dict] = {}
        self._source_heartbeat_timestamps: dict[PipelineSource, float] = {}
        self._source_session_lock = RLock()
        self._source_session_condition = Condition(self._source_session_lock)
        self._source_pipeline_transitions: set[PipelineSource] = set()

        self._inited = True

    @staticmethod
    def _sourceTranscriptionProfile(source: Optional[PipelineSource] = None) -> dict:
        profile_name = None
        if source is PipelineSource.MIC:
            profile_name = "TRANSCRIPTION_PROFILE_SEND"
            engine_name = "SELECTED_TRANSCRIPTION_ENGINE_SEND"
            device_name = "SELECTED_TRANSCRIPTION_COMPUTE_DEVICE_SEND"
            compute_type_name = "SELECTED_TRANSCRIPTION_COMPUTE_TYPE_SEND"
        elif source is PipelineSource.SPEAKER:
            profile_name = "TRANSCRIPTION_PROFILE_RECEIVE"
            engine_name = "SELECTED_TRANSCRIPTION_ENGINE_RECEIVE"
            device_name = "SELECTED_TRANSCRIPTION_COMPUTE_DEVICE_RECEIVE"
            compute_type_name = "SELECTED_TRANSCRIPTION_COMPUTE_TYPE_RECEIVE"
        else:
            engine_name = "SELECTED_TRANSCRIPTION_ENGINE"
            device_name = "SELECTED_TRANSCRIPTION_COMPUTE_DEVICE"
            compute_type_name = "SELECTED_TRANSCRIPTION_COMPUTE_TYPE"
        if profile_name is not None:
            stored = getattr(config, profile_name, None)
            if isinstance(stored, dict):
                return copy.deepcopy(stored)
        return make_transcription_profile(
            engine=getattr(config, engine_name, config.SELECTED_TRANSCRIPTION_ENGINE),
            models={
                "Whisper": getattr(config, "WHISPER_WEIGHT_TYPE", ""),
                "Whisper Thai": getattr(config, "WHISPER_THAI_WEIGHT_TYPE", ""),
                "Whisper Cloud": getattr(
                    config,
                    "SELECTED_WHISPER_CLOUD_MODEL",
                    "whisper-large-v3-turbo",
                ),
                "Vosk": getattr(config, "VOSK_WEIGHT_TYPE", ""),
                "Parakeet": getattr(config, "PARAKEET_WEIGHT_TYPE", ""),
                "SenseVoice": getattr(config, "SENSEVOICE_WEIGHT_TYPE", ""),
            },
            device=getattr(config, device_name, config.SELECTED_TRANSCRIPTION_COMPUTE_DEVICE),
            compute_type=getattr(config, compute_type_name, config.SELECTED_TRANSCRIPTION_COMPUTE_TYPE),
            whisper_decoding_profile=getattr(config, "WHISPER_DECODING_PROFILE", "balanced"),
        )

    @classmethod
    def _sourceTranscriptionRuntimeSettings(cls, source: Optional[PipelineSource] = None) -> tuple[str, dict, str]:
        profile = cls._sourceTranscriptionProfile(source)
        return profile["engine"], profile["device"], profile["compute_type"]

    def _sourceWhisperRuntimeManager(
        self,
        source: Optional[PipelineSource],
    ) -> WhisperRuntimeManager:
        """Return a source fallback when the shared runtime has another key.

        Matching source profiles still use the primary manager so they share a
        single loaded model. When microphone and speaker select different
        local Whisper weights, each source gets its own manager because a
        faster-whisper model cannot swap weights while it still has leases.
        """
        if source is None:
            return self.whisper_runtime_manager
        managers = getattr(self, "_source_whisper_runtime_managers", None)
        if not isinstance(managers, dict):
            managers = {}
            self._source_whisper_runtime_managers = managers
        manager = managers.get(source)
        if manager is None:
            primary_manager = self.whisper_runtime_manager
            manager = WhisperRuntimeManager(
                factory=getattr(primary_manager, "_factory", None),
                unload=getattr(primary_manager, "_unload", None),
            )
            managers[source] = manager
        return manager

    def _acquireWhisperRuntimeLease(
        self,
        source: Optional[PipelineSource] = None,
    ) -> Optional[WhisperRuntimeLease]:
        engine, selected_device, selected_compute_type = self._sourceTranscriptionRuntimeSettings(source)
        profile = self._sourceTranscriptionProfile(source)
        if engine not in ("Whisper", "Whisper Thai"):
            return None
        whisper_weight_type = profile["models"].get(engine, "")
        check_weight = (
            checkWhisperThaiWeight
            if engine == "Whisper Thai"
            else checkWhisperWeight
        )
        if check_weight(config.PATH_DATA, whisper_weight_type) is not True:
            return None
        device = selected_device["device"]
        device_index = selected_device["device_index"]
        compute_type = resolveWhisperComputeType(
            device,
            device_index,
            selected_compute_type,
        )
        key = WhisperRuntimeKey(
            weight_type=whisper_weight_type,
            device=device,
            device_index=device_index,
            compute_type=compute_type,
        )
        try:
            return self.whisper_runtime_manager.acquire(config.PATH_DATA, key)
        except WhisperRuntimeBusy:
            if source is None:
                raise
            return self._sourceWhisperRuntimeManager(source).acquire(
                config.PATH_DATA,
                key,
            )

    def _recordTranscriptionPipelineMetric(
        self,
        event: PipelineStatusEvent,
    ) -> None:
        self._ensureTranscriptionMetricState()
        with self._transcription_pipeline_metric_lock:
            self.transcription_pipeline_metrics.append(event)
            callback = self._transcription_pipeline_metric_callback
        if callable(callback):
            try:
                callback(event)
            except Exception:
                # Status transport is diagnostic and must never terminate a
                # capture, queue, or transcription worker.
                errorLogging()

    def _ensureTranscriptionMetricState(self) -> None:
        """Backfill bounded metric state for focused/bare Model instances."""
        with self._transcription_metric_state_init_lock:
            if not hasattr(self, "_transcription_pipeline_metric_lock"):
                self._transcription_pipeline_metric_lock = RLock()
            if not hasattr(self, "transcription_pipeline_metrics"):
                self.transcription_pipeline_metrics = deque(
                    maxlen=TRANSCRIPTION_PIPELINE_METRIC_HISTORY_SIZE
                )
            if not hasattr(self, "_transcription_pipeline_metric_callback"):
                self._transcription_pipeline_metric_callback = None

    def setTranscriptionPipelineMetricCallback(
        self,
        callback: Optional[Callable[[PipelineStatusEvent], None]],
    ) -> None:
        """Register the optional non-owning Controller status callback."""
        if callback is not None and not callable(callback):
            raise TypeError("metric callback must be callable or None")
        self._ensureTranscriptionMetricState()
        with self._transcription_pipeline_metric_lock:
            self._transcription_pipeline_metric_callback = callback

    def clearTranscriptionPipelineMetricCallback(
        self,
        callback: Callable[[PipelineStatusEvent], None],
    ) -> bool:
        """Detach ``callback`` without clearing a newer Controller owner."""
        self._ensureTranscriptionMetricState()
        with self._transcription_pipeline_metric_lock:
            if self._transcription_pipeline_metric_callback != callback:
                return False
            self._transcription_pipeline_metric_callback = None
            return True

    def setMicVoiceActivityCallback(
        self,
        callback: Optional[Callable[[bool, float], None]],
    ) -> None:
        """Register the non-owning Controller callback for mic activity."""
        if callback is not None and not callable(callback):
            raise TypeError("mic voice activity callback must be callable or None")
        self._ensureTranscriptionLifecycleState()
        self._mic_voice_activity_callback = callback

    def clearMicVoiceActivityCallback(
        self,
        callback: Callable[[bool, float], None],
    ) -> bool:
        """Detach a Controller callback without clearing a newer owner."""
        self._ensureTranscriptionLifecycleState()
        if self._mic_voice_activity_callback != callback:
            return False
        self._mic_voice_activity_callback = None
        return True

    def _ensureTranscriptionLifecycleState(self) -> None:
        """Backfill lifecycle-only state for focused/bare Model instances."""
        if not hasattr(self, "_source_session_lock"):
            self._source_session_lock = RLock()
        with self._source_session_lock:
            if not hasattr(self, "_source_session_condition"):
                self._source_session_condition = Condition(
                    self._source_session_lock
                )
            if not hasattr(self, "_source_pipeline_transitions"):
                self._source_pipeline_transitions = set()
            if not hasattr(self, "_source_pipeline_generations"):
                self._source_pipeline_generations = {}
            if not hasattr(self, "_source_pipeline_generation_counters"):
                self._source_pipeline_generation_counters = {
                    PipelineSource.MIC: 0,
                    PipelineSource.SPEAKER: 0,
                }
            if not hasattr(self, "_source_transcription_sessions"):
                self._source_transcription_sessions = {}
            if not hasattr(self, "_source_heartbeat_timestamps"):
                self._source_heartbeat_timestamps = {}
            if not hasattr(self, "_source_pending_capture_ready"):
                self._source_pending_capture_ready = {}
            if not hasattr(self, "_mic_voice_activity_callback"):
                self._mic_voice_activity_callback = None
        self._ensureTranscriptionMetricState()

    def _ensureTypingCoordinator(self) -> TypingCoordinator:
        """Backfill typing state for focused/bare Model instances."""
        coordinator = getattr(self, "_typing_coordinator", None)
        if not all(
            callable(getattr(coordinator, method, None))
            for method in (
                "update_voice_activity",
                "begin_processing",
                "end_processing",
                "reset",
            )
        ):
            coordinator = TypingCoordinator(
                on_start=self._startMicTypingIndicator,
                on_stop=self._stopMicTypingIndicator,
            )
            self._typing_coordinator = coordinator
        return coordinator

    def _emitTranscriptionLifecycleMetric(
        self,
        source: PipelineSource,
        *,
        stage: str,
        outcome: str,
        queue_depth: int = 0,
        dropped_count: int = 0,
        queue_age_ms: Optional[int] = None,
        duration_ms: Optional[int] = None,
        error_code: Optional[str] = None,
        engine: Optional[str] = None,
        audio_queue_position: Optional[int] = None,
        audio_queue_total: Optional[int] = None,
    ) -> None:
        self._recordTranscriptionPipelineMetric(
            PipelineStatusEvent(
                schema_version=1,
                trace_id=None,
                source=source,
                stage=stage,
                engine=engine,
                target_slot=None,
                outcome=outcome,
                queue_age_ms=queue_age_ms,
                duration_ms=duration_ms,
                queue_depth=max(0, queue_depth),
                dropped_count=max(0, dropped_count),
                observed_at_ms=int(time() * 1000),
                error_code=error_code,
                audio_queue_position=audio_queue_position,
                audio_queue_total=audio_queue_total,
            )
        )

    def setTranscriptionRecoveryCallback(
        self,
        callback: Optional[
            Callable[[PipelineSource, int, str, Event], None]
        ],
    ) -> None:
        """Register the non-blocking Controller recovery offer callback."""
        self._transcription_recovery_callback = callback

    def _recordTranscriptionRecoveryRequest(
        self,
        source: PipelineSource,
        generation: int,
        error_code: str,
        safe_to_restart: Event,
    ) -> None:
        callback = getattr(self, "_transcription_recovery_callback", None)
        if callable(callback):
            callback(source, generation, error_code, safe_to_restart)

    def recordTranscriptionRecovery(
        self,
        source: PipelineSource,
        error_code: str,
    ) -> None:
        self._emitTranscriptionLifecycleMetric(
            source,
            stage="transcription",
            outcome="recovered",
            error_code=error_code,
            engine="Whisper",
        )

    def recordTranscriptionRecoveryFailure(
        self,
        source: PipelineSource,
        error_code: str,
    ) -> None:
        del error_code  # Never expose provider/runtime exception text in metrics.
        self._emitTranscriptionLifecycleMetric(
            source,
            stage="transcription",
            outcome="error",
            error_code="recovery_failed",
            engine="Whisper",
        )

    @staticmethod
    def _sourcePipelineAttribute(source: PipelineSource) -> str:
        if source is PipelineSource.MIC:
            return "mic_source_pipeline"
        if source is PipelineSource.SPEAKER:
            return "speaker_source_pipeline"
        raise ValueError(f"unknown pipeline source: {source}")

    def getSourcePipeline(self, source: PipelineSource) -> Optional[SourcePipeline]:
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            return getattr(self, self._sourcePipelineAttribute(source), None)

    def getSourcePipelineGeneration(
        self,
        source: PipelineSource,
    ) -> Optional[int]:
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            return self._source_pipeline_generations.get(source)

    def nextSourcePipelineGeneration(self, source: PipelineSource) -> int:
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            # The shared OSC dispatcher invalidates by generation alone, so
            # identities must be unique across microphone and speaker sessions.
            current = max(self._source_pipeline_generation_counters.values(), default=0)
            generation = current + 1
            self._source_pipeline_generation_counters[source] = generation
            return generation

    def isTranscriptionSourceActive(self, source: PipelineSource) -> bool:
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            session = self._source_transcription_sessions.get(source)
            current_generation = self._source_pipeline_generations.get(source)
            pipeline = getattr(
                self,
                self._sourcePipelineAttribute(source),
                None,
            )
            return bool(
                session is not None
                and not session["stop_event"].is_set()
                and current_generation == session["generation"]
                and pipeline is not None
            )

    def isTranscriptionSourceReady(
        self,
        source: PipelineSource,
        generation: Optional[int] = None,
    ) -> bool:
        """Return true only after the current capture path has heartbeated."""
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            session = self._source_transcription_sessions.get(source)
            current_generation = self._source_pipeline_generations.get(source)
            pipeline = getattr(
                self,
                self._sourcePipelineAttribute(source),
                None,
            )
            expected_generation = (
                current_generation if generation is None else generation
            )
            ready_event = session.get("capture_ready_event") if session else None
            return bool(
                session is not None
                and ready_event is not None
                and ready_event.is_set()
                and not session["stop_event"].is_set()
                and current_generation == expected_generation
                and session.get("generation") == expected_generation
                and pipeline is not None
            )

    def waitForTranscriptionSourceReady(
        self,
        source: PipelineSource,
        generation: Optional[int] = None,
        timeout: float = TRANSCRIPTION_SOURCE_READY_TIMEOUT_SECONDS,
    ) -> bool:
        """Wait for a real capture heartbeat without masking a stale session."""
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            current_generation = self._source_pipeline_generations.get(source)
            expected_generation = (
                current_generation if generation is None else generation
            )
            session = self._source_transcription_sessions.get(source)
            if (
                session is None
                or session.get("generation") != expected_generation
                or current_generation != expected_generation
            ):
                return False
            ready_event = session.get("capture_ready_event")
        if ready_event is None or ready_event.wait(max(0.0, float(timeout))) is not True:
            return False
        return self.isTranscriptionSourceReady(source, expected_generation)

    def isSourcePipelineGenerationCurrent(
        self,
        source: PipelineSource,
        generation: int,
    ) -> bool:
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            return (
                self._source_pipeline_generations.get(source) == generation
                and getattr(
                    self,
                    self._sourcePipelineAttribute(source),
                    None,
                )
                is not None
            )

    def _beginSourcePipelineTransition(self, source: PipelineSource) -> None:
        self._ensureTranscriptionLifecycleState()
        with self._source_session_condition:
            while source in self._source_pipeline_transitions:
                self._source_session_condition.wait()
            self._source_pipeline_transitions.add(source)

    def _endSourcePipelineTransition(self, source: PipelineSource) -> None:
        with self._source_session_condition:
            self._source_pipeline_transitions.discard(source)
            self._source_session_condition.notify_all()

    def transliterateTranscriptionMessage(
        self,
        message: str,
        language: str,
        output_config: OutputConfigSnapshot,
    ) -> tuple[dict[str, str], ...]:
        if language != "Japanese":
            return ()
        if (
            not output_config.convert_message_to_hiragana
            and not output_config.convert_message_to_romaji
        ):
            return ()
        return tuple(
            copy.deepcopy(
                self.convertMessageToTransliteration(
                    message,
                    hiragana=output_config.convert_message_to_hiragana,
                    romaji=output_config.convert_message_to_romaji,
                )
            )
        )

    def ensureSourcePipeline(
        self,
        source: PipelineSource,
        callbacks: dict[str, Callable],
        generation: int,
    ) -> SourcePipeline:
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        required_callbacks = (
            "emit_initial",
            "emit_update",
            "emit_metric",
            "emit_final",
        )
        missing = [name for name in required_callbacks if not callable(callbacks.get(name))]
        if missing:
            raise ValueError(
                "missing source pipeline callbacks: " + ", ".join(missing)
            )

        self._beginSourcePipelineTransition(source)
        pipeline = None
        try:
            attribute = self._sourcePipelineAttribute(source)
            with self._source_session_lock:
                self._source_pipeline_generation_counters[source] = max(
                    generation,
                    self._source_pipeline_generation_counters.get(source, 0),
                )
                current = getattr(self, attribute, None)
                current_generation = self._source_pipeline_generations.get(source)
                if current is not None and current_generation == generation:
                    return current

                # Publication and detachment are one identity transaction.
                setattr(self, attribute, None)
                self._source_pipeline_generations.pop(source, None)

            # Destruction may join workers and invoke third-party cleanup, so it
            # must happen after the atomic detach and outside the identity lock.
            self._stopDetachedSourcePipeline(current, current_generation)

            pipeline = SourcePipeline(
                source=source,
                translator=self.translator,
                transliterate=self.transliterateTranscriptionMessage,
                emit_initial=callbacks["emit_initial"],
                emit_update=callbacks["emit_update"],
                emit_metric=callbacks["emit_metric"],
                emit_final=callbacks["emit_final"],
                is_generation_current=lambda candidate: (
                    self.isSourcePipelineGenerationCurrent(source, candidate)
                ),
                rotate_providers=self.rotateTranslationProviderCandidates,
                local_fallback_enabled=lambda: (
                    config.ENABLE_CTRANSLATE2_AUTO_FALLBACK
                ),
                prepare_local_fallback=self.prepareCTranslate2AutoFallback,
            )
            pipeline.start(generation)
            with self._source_session_lock:
                setattr(self, attribute, pipeline)
                self._source_pipeline_generations[source] = generation
            return pipeline
        except Exception:
            if pipeline is not None:
                try:
                    pipeline.stop(generation, discard_pending=True)
                except Exception:
                    errorLogging()
            raise
        finally:
            self._endSourcePipelineTransition(source)

    def stopSourcePipeline(self, source: PipelineSource) -> None:
        self.ensure_initialized()
        self._beginSourcePipelineTransition(source)
        try:
            pipeline, generation = self._detachSourcePipeline(source)
            self._stopDetachedSourcePipeline(pipeline, generation)
        finally:
            self._endSourcePipelineTransition(source)

    def _detachSourcePipeline(
        self,
        source: PipelineSource,
    ) -> tuple[Optional[SourcePipeline], Optional[int]]:
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            attribute = self._sourcePipelineAttribute(source)
            pipeline = getattr(self, attribute, None)
            generation = self._source_pipeline_generations.pop(source, None)
            if getattr(self, attribute, None) is pipeline:
                setattr(self, attribute, None)
            return pipeline, generation

    @staticmethod
    def _stopDetachedSourcePipeline(
        pipeline: Optional[SourcePipeline],
        generation: Optional[int],
    ) -> None:
        if pipeline is not None and generation is not None:
            pipeline.stop(generation, discard_pending=True)

    def _makeTranscriberPipelineContext(
        self,
        source: PipelineSource,
        lease: Optional[WhisperRuntimeLease],
        generation: Optional[int] = None,
    ) -> TranscriberPipelineContext:
        self._ensureTranscriptionLifecycleState()
        if generation is None:
            generation = self.getSourcePipelineGeneration(source)
        if generation is None:
            generation = self.nextSourcePipelineGeneration(source)
        return TranscriberPipelineContext(
            source=source,
            whisper_runtime_lease=lease,
            whisper_decoding_profile=self._sourceTranscriptionProfile(source)["whisper_decoding_profile"],
            generation=generation,
            is_generation_current=lambda candidate: (
                self.isSourcePipelineGenerationCurrent(source, candidate)
            ),
            emit_metric=self._recordTranscriptionPipelineMetric,
            request_recovery=self._recordTranscriptionRecoveryRequest,
        )

    def _closeWhisperRuntimeLease(
        self,
        lease: Optional[WhisperRuntimeLease],
    ) -> None:
        if lease is None:
            return
        try:
            lease.close()
        except Exception:
            errorLogging()
            try:
                manager = getattr(lease, "_manager", self.whisper_runtime_manager)
                manager.retry_failed_unload()
            except Exception:
                errorLogging()
                raise

    def ensure_initialized(self) -> None:
        """Ensure the model has been initialized. This is safe to call from
        public methods that require initialized resources.
        """
        if not getattr(self, '_inited', False):
            try:
                self.init()
            except Exception:
                # Log and continue; callers should handle missing features.
                errorLogging()

    def backwardCompatibleTranslatorCTranslate2ModelRenameWeightsDir(self):
        return backwardCompatibleRenameWeightsDir(config.PATH_DATA)
        
    def checkTranslatorCTranslate2ModelWeight(self, weight_type:str):
        return checkCTranslate2Weight(config.PATH_DATA, weight_type)

    def checkTranslatorCTranslate2ModelTokenizer(self, weight_type:str):
        return checkCTranslate2Tokenizer(config.PATH_DATA, weight_type)

    def changeTranslatorCTranslate2Model(self):
        self.ensure_initialized()
        self.translator.changeCTranslate2Model(
            path=config.PATH_DATA,
            model_type=config.CTRANSLATE2_WEIGHT_TYPE,
            device=config.SELECTED_TRANSLATION_COMPUTE_DEVICE["device"],
            device_index=config.SELECTED_TRANSLATION_COMPUTE_DEVICE["device_index"],
            compute_type=config.SELECTED_TRANSLATION_COMPUTE_TYPE
            )

    def unloadTranslatorCTranslate2Model(self):
        self.ensure_initialized()
        self.translator.unloadCTranslate2Model()

    def downloadCTranslate2ModelWeight(self, weight_type, callback=None, end_callback=None):
        return downloadCTranslate2Weight(config.PATH_DATA, weight_type, callback, end_callback)

    def downloadCTranslate2ModelTokenizer(self, weight_type):
        return downloadCTranslate2Tokenizer(config.PATH_DATA, weight_type)

    def isLoadedCTranslate2Model(self):
        self.ensure_initialized()
        return self.translator.isLoadedCTranslate2Model()

    def isChangedTranslatorParameters(self):
        self.ensure_initialized()
        return self.translator.isChangedTranslatorParameters()

    def setChangedTranslatorParameters(self, is_changed):
        self.ensure_initialized()
        self.translator.setChangedTranslatorParameters(is_changed)

    def checkTranscriptionWhisperModelWeight(self, weight_type:str):
        return checkWhisperWeight(config.PATH_DATA, weight_type)

    def downloadWhisperModelWeight(self, weight_type, callback=None, end_callback=None, cancel_event=None):
        return downloadWhisperWeight(config.PATH_DATA, weight_type, callback, end_callback, cancel_event)

    def checkTranscriptionWhisperThaiModelWeight(self, weight_type: str):
        return checkWhisperThaiWeight(config.PATH_DATA, weight_type)

    def downloadWhisperThaiModelWeight(self, weight_type, callback=None, end_callback=None, cancel_event=None):
        return downloadWhisperThaiWeight(config.PATH_DATA, weight_type, callback, end_callback, cancel_event)

    def checkTranscriptionVoskModelWeight(self, weight_type:str):
        return checkVoskWeight(config.PATH_DATA, weight_type)

    def downloadVoskModelWeight(self, weight_type, callback=None, end_callback=None, cancel_event=None):
        return downloadVoskWeight(config.PATH_DATA, weight_type, callback, end_callback, cancel_event)

    def checkTranscriptionParakeetModelWeight(self, weight_type:str):
        return checkParakeetWeight(config.PATH_DATA, weight_type)

    def downloadParakeetModelWeight(self, weight_type, callback=None, end_callback=None, cancel_event=None):
        return downloadParakeetWeight(config.PATH_DATA, weight_type, callback, end_callback, cancel_event)

    def checkTranscriptionSenseVoiceModelWeight(self, weight_type:str):
        return checkSenseVoiceWeight(config.PATH_DATA, weight_type)

    def downloadSenseVoiceModelWeight(self, weight_type, callback=None, end_callback=None, cancel_event=None):
        return downloadSenseVoiceWeight(config.PATH_DATA, weight_type, callback, end_callback, cancel_event)

    def resetKeywordProcessor(self):
        self.ensure_initialized()
        del self.keyword_processor
        self.keyword_processor = KeywordProcessor()

    def authenticationTranslatorDeepLAuthKey(self, auth_key: str) -> bool:
        self.ensure_initialized()
        result = self.translator.authenticationDeepLAuthKey(auth_key)
        return result

    def authenticationTranslatorGoogleCloudAuthKey(self, auth_key: str):
        self.ensure_initialized()
        return self.translator.authenticationGoogleCloudAuthKey(auth_key)

    def setTranslatorMyMemoryCredentials(self, email, api_key) -> None:
        self.ensure_initialized()
        self.translator.setMyMemoryCredentials(email, api_key)

    def authenticationTranslatorPlamoAuthKey(self, auth_key: str) -> bool:
        result = self.translator.authenticationPlamoAuthKey(auth_key, root_path=config.PATH_LOCAL)
        return result

    def getTranslatorPlamoModelList(self) -> list[str]:
        self.ensure_initialized()
        return self.translator.getPlamoModelList()

    def setTranslatorPlamoModel(self, model: str) -> bool:
        self.ensure_initialized()
        result = self.translator.setPlamoModel(model=model)
        return result

    def updateTranslatorPlamoClient(self) -> None:
        self.ensure_initialized()
        self.translator.updatePlamoClient()

    def authenticationTranslatorGeminiAuthKey(self, auth_key: str) -> bool:
        result = self.translator.authenticationGeminiAuthKey(auth_key, root_path=config.PATH_LOCAL)
        return result

    def getTranslatorGeminiModelList(self) -> list[str]:
        self.ensure_initialized()
        return self.translator.getGeminiModelList()

    def setTranslatorGeminiModel(self, model: str) -> bool:
        self.ensure_initialized()
        result = self.translator.setGeminiModel(model=model)
        return result

    def updateTranslatorGeminiClient(self) -> None:
        self.ensure_initialized()
        self.translator.updateGeminiClient()

    def authenticationTranslatorOpenAIAuthKey(self, auth_key: str, base_url: Optional[str] = None) -> bool:
        result = self.translator.authenticationOpenAIAuthKey(auth_key, base_url=base_url, root_path=config.PATH_LOCAL)
        return result

    def getTranslatorOpenAIModelList(self) -> list[str]:
        self.ensure_initialized()
        return self.translator.getOpenAIModelList()

    def setTranslatorOpenAIModel(self, model: str) -> bool:
        self.ensure_initialized()
        result = self.translator.setOpenAIModel(model=model)
        return result

    def updateTranslatorOpenAIClient(self) -> None:
        self.ensure_initialized()
        self.translator.updateOpenAIClient()

    def authenticationTranslatorDeepSeekAuthKey(self, auth_key: str) -> bool:
        self.ensure_initialized()
        return self.translator.authenticationDeepSeekAuthKey(
            auth_key,
            root_path=config.PATH_LOCAL,
        )

    def getTranslatorDeepSeekModelList(self) -> list[str]:
        self.ensure_initialized()
        return self.translator.getDeepSeekModelList()

    def getTranslatorDeepSeekLastError(self):
        self.ensure_initialized()
        return self.translator.getDeepSeekLastError()

    def setTranslatorDeepSeekModel(self, model: str) -> bool:
        self.ensure_initialized()
        return self.translator.setDeepSeekModel(model=model)

    def updateTranslatorDeepSeekClient(self) -> None:
        self.ensure_initialized()
        self.translator.updateDeepSeekClient()

    def clearTranslatorDeepSeekClient(self) -> None:
        self.ensure_initialized()
        self.translator.clearDeepSeekClient()

    def authenticationTranslatorGroqAuthKey(self, auth_key: str) -> bool:
        result = self.translator.authenticationGroqAuthKey(auth_key, root_path=config.PATH_LOCAL)
        return result

    def getTranslatorGroqModelList(self) -> list[str]:
        self.ensure_initialized()
        return self.translator.getGroqModelList()

    def setTranslatorGroqModel(self, model: str) -> bool:
        self.ensure_initialized()
        result = self.translator.setGroqModel(model=model)
        return result

    def updateTranslatorGroqClient(self) -> None:
        self.ensure_initialized()
        self.translator.updateGroqClient()

    def authenticationTranslatorOpenRouterAuthKey(self, auth_key: str) -> bool:
        result = self.translator.authenticationOpenRouterAuthKey(auth_key, root_path=config.PATH_LOCAL)
        return result

    def getTranslatorOpenRouterModelList(self) -> list[str]:
        self.ensure_initialized()
        return self.translator.getOpenRouterModelList()

    def setTranslatorOpenRouterModel(self, model: str) -> bool:
        self.ensure_initialized()
        result = self.translator.setOpenRouterModel(model=model)
        return result

    def updateTranslatorOpenRouterClient(self) -> None:
        self.ensure_initialized()
        self.translator.updateOpenRouterClient()

    def getTranslatorLMStudioConnected(self) -> bool:
        self.ensure_initialized()
        return self.translator.getLMStudioConnected()

    def authenticationTranslatorLMStudio(self, base_url: str) -> bool:
        result = self.translator.setLMStudioClientURL(base_url=base_url, root_path=config.PATH_LOCAL)
        return result

    def getTranslatorLMStudioModelList(self) -> list[str]:
        self.ensure_initialized()
        return self.translator.getLMStudioModelList()

    def setTranslatorLMStudioModel(self, model: str) -> bool:
        self.ensure_initialized()
        return self.translator.setLMStudioModel(model=model)

    def updateTranslatorLMStudioClient(self) -> None:
        self.ensure_initialized()
        self.translator.updateLMStudioClient()

    def getTranslatorOllamaConnected(self) -> bool:
        self.ensure_initialized()
        return self.translator.getOllamaConnected()

    def authenticationTranslatorOllama(self) -> bool:
        result = self.translator.checkOllamaClient(root_path=config.PATH_LOCAL)
        return result

    def getTranslatorOllamaModelList(self) -> list[str]:
        self.ensure_initialized()
        return self.translator.getOllamaModelList()

    def setTranslatorOllamaModel(self, model: str) -> bool:
        self.ensure_initialized()
        return self.translator.setOllamaModel(model=model)

    def updateTranslatorOllamaClient(self) -> None:
        self.ensure_initialized()
        self.translator.updateOllamaClient()

    def startLogger(self):
        self.ensure_initialized()
        os_makedirs(config.PATH_LOGS, exist_ok=True)
        file_name = os_path.join(config.PATH_LOGS, f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.log")
        self.logger = setupLogger("log", file_name)
        self.logger.disabled = False

    def stopLogger(self):
        self.ensure_initialized()
        self.logger.disabled = True
        self.logger = None

    def getListLanguageAndCountry(self):
        transcription_langs = list(transcription_lang.keys())
        translation_langs = []
        for tl_key in translation_lang.keys():
            if tl_key == "CTranslate2":
                for lang in translation_lang[tl_key][config.CTRANSLATE2_WEIGHT_TYPE]["source"]:
                    translation_langs.append(lang)
            else:
                for lang in translation_lang[tl_key]["source"]:
                    translation_langs.append(lang)
        translation_langs = list(set(translation_langs))
        supported_langs = list(filter(lambda x: x in transcription_langs, translation_langs))

        languages = []
        for language in supported_langs:
            for country in transcription_lang[language]:
                languages.append(
                    {
                        "language" : language,
                        "country" : country,
                        "bing_supported": bool(
                            transcription_lang[language][country].get("Bing", "")
                        ),
                    }
                )
        languages = sorted(languages, key=lambda x: x['language'])
        return languages

    def findTranslationEngines(self, source_lang, target_lang, engines_status):
        selectable_engines = [key for key, value in engines_status.items() if value is True]
        compatible_engines = []
        for engine in list(translation_lang.keys()):
            if engine == "CTranslate2":
                languages = translation_lang.get(engine, {}).get(config.CTRANSLATE2_WEIGHT_TYPE, {}).get("source", {})
            else:
                languages = translation_lang.get(engine, {}).get("source", {})
            source_langs = [e["language"] for e in list(source_lang.values()) if e["enable"] is True]
            target_langs = [e["language"] for e in list(target_lang.values()) if e["enable"] is True]
            language_list = list(languages.keys())

            if all(e in language_list for e in source_langs) and all(e in language_list for e in target_langs):
                if engine in selectable_engines:
                    compatible_engines.append(engine)

        return compatible_engines

    def addTranslationHistory(self, source: str, text: str) -> None:
        """Add a message to translation context history.
        
        Args:
            source: "chat" | "mic" | "speaker"
            text: message content
        """
        self.ensure_initialized()
        if not text or not text.strip():
            return
        
        history_item = {
            "source": source,
            "text": text.strip(),
            "timestamp": datetime.now().isoformat(),
        }
        self.translation_history.append(history_item)
        
        # 最大件数を超えた場合は古いものを削除
        if len(self.translation_history) > self.translation_history_max_items:
            self.translation_history = self.translation_history[-self.translation_history_max_items:]
    
    def getTranslationHistory(self, max_items: int = None) -> list[dict]:
        """Get recent translation context history.
        
        Args:
            max_items: Maximum number of items to return (newest first)
        
        Returns:
            List of history items
        """
        self.ensure_initialized()
        if max_items is None or max_items <= 0:
            return self.translation_history
        return self.translation_history[-max_items:]
    
    def clearTranslationHistory(self) -> None:
        """Clear all translation context history."""
        self.ensure_initialized()
        self.translation_history = []

    def _getSelectedTranslationEngineCandidates(self) -> tuple[str, ...]:
        selected = config.SELECTED_TRANSLATION_ENGINES.get(config.SELECTED_TAB_NO)
        return boundedTranslationProviderSnapshot(selected)

    def _ensureTranslationRoundRobinState(self) -> None:
        if not hasattr(self, "_translation_round_robin_lock"):
            self._translation_round_robin_lock = RLock()
        if not hasattr(self, "_translation_round_robin_indexes"):
            self._translation_round_robin_indexes = {}

    def resetTranslationProviderRotation(self) -> None:
        self._ensureTranslationRoundRobinState()
        with self._translation_round_robin_lock:
            self._translation_round_robin_indexes.clear()

    def _ensureTranslationLocalFallbackState(self) -> None:
        if not hasattr(self, "_translation_local_fallback_lock"):
            self._translation_local_fallback_lock = RLock()

    def prepareCTranslate2AutoFallback(self) -> None:
        """Load the local translator only when an enabled fallback is needed."""
        self._ensureTranslationLocalFallbackState()
        with self._translation_local_fallback_lock:
            if (
                self.isLoadedCTranslate2Model() is False
                or self.isChangedTranslatorParameters() is True
            ):
                self.changeTranslatorCTranslate2Model()
                self.setChangedTranslatorParameters(False)

    def getSelectedTranslationRateLimitStatus(self) -> Optional[dict]:
        providers = self._getSelectedTranslationEngineCandidates()
        if not providers or providers[0] == "CTranslate2":
            return None
        cooldowns = self.translator.getRateLimitedProviderCooldowns(providers)
        if len(cooldowns) != len(providers):
            return None
        return {
            "reason": "rate_limited",
            "engines": list(providers),
            "retry_after_seconds": min(cooldowns.values()),
        }

    def rotateTranslationProviderCandidates(self, selection) -> tuple[str, ...]:
        """Alternate online primary providers while preserving fallback order."""
        providers = boundedTranslationProviderSnapshot(selection)
        if len(providers) < 2 or providers[0] == "CTranslate2":
            return providers

        self._ensureTranslationRoundRobinState()
        with self._translation_round_robin_lock:
            index = self._translation_round_robin_indexes.get(providers, 0)
            self._translation_round_robin_indexes[providers] = (
                index + 1
            ) % len(providers)

        return providers[index:] + providers[:index]

    def getTranslate(self, translator_name, source_language, target_language, target_country, message, fallback_to_ctranslate2=True):
        self.ensure_initialized()
        if source_language == target_language:
            return message, True

        success_flag = False
        
        # Get context history for LLM-based translators
        history = self.getTranslationHistory()
        
        translation = self.translator.translate(
                        translator_name=translator_name,
                        weight_type=config.CTRANSLATE2_WEIGHT_TYPE,
                        source_language=source_language,
                        target_language=target_language,
                        target_country=target_country,
                        message=message,
                        context_history=history
                )

        if isinstance(translation, str):
            success_flag = True
        return translation, success_flag

    def getTranslateWithTranslatorCandidates(self, translator_names, source_language, target_language, target_country, message):
        last_translation = False
        providers = self.rotateTranslationProviderCandidates(translator_names)
        for provider in providers:
            translation, success_flag = self.getTranslate(
                provider,
                source_language,
                target_language,
                target_country,
                message,
                fallback_to_ctranslate2=False,
            )
            if success_flag is True:
                return translation, True
            last_translation = translation
        if (
            config.ENABLE_CTRANSLATE2_AUTO_FALLBACK is True
            and providers
            and providers[0] != "CTranslate2"
        ):
            try:
                self.prepareCTranslate2AutoFallback()
                return self.getTranslate(
                    "CTranslate2",
                    source_language,
                    target_language,
                    target_country,
                    message,
                    fallback_to_ctranslate2=False,
                )
            except Exception:
                errorLogging()
        return last_translation, False

    def getInputTranslate(self, message, source_language=None):
        self.ensure_initialized()
        translator_names = self._getSelectedTranslationEngineCandidates()
        if source_language is None:
            source_language=config.SELECTED_YOUR_LANGUAGES[config.SELECTED_TAB_NO]["1"]["language"]
        target_languages=config.SELECTED_TARGET_LANGUAGES[config.SELECTED_TAB_NO]

        translations = []
        success_flags = []
        for value in target_languages.values():
            if value["enable"] is True:
                target_language = value["language"]
                target_country = value["country"]
                if target_language is not None or target_country is not None:
                    translation, success_flag = self.getTranslateWithTranslatorCandidates(
                        translator_names,
                        source_language,
                        target_language,
                        target_country,
                        message
                        )
                    translations.append(translation)
                    success_flags.append(success_flag)

        return translations, success_flags

    def getOutputTranslate(self, message, source_language=None):
        self.ensure_initialized()
        translator_names = self._getSelectedTranslationEngineCandidates()
        if source_language is None:
            source_language=config.SELECTED_TARGET_LANGUAGES[config.SELECTED_TAB_NO]["1"]["language"]
        target_language=config.SELECTED_YOUR_TRANSLATION_LANGUAGES[config.SELECTED_TAB_NO]["1"]["language"]
        target_country=config.SELECTED_YOUR_TRANSLATION_LANGUAGES[config.SELECTED_TAB_NO]["1"]["country"]

        translation, success_flag = self.getTranslateWithTranslatorCandidates(
            translator_names,
            source_language,
            target_language,
            target_country,
            message
            )
        return [translation], [success_flag]

    def addKeywords(self):
        self.ensure_initialized()
        for f in config.MIC_WORD_FILTER:
            self.keyword_processor.add_keyword(f)

    def checkKeywords(self, message):
        self.ensure_initialized()
        return len(self.keyword_processor.extract_keywords(message)) != 0

    def detectRepeatSendMessage(self, message):
        repeat_flag = False
        if self.previous_send_message == message:
            repeat_flag = True
        self.previous_send_message = message
        return repeat_flag

    def detectRepeatReceiveMessage(self, message):
        repeat_flag = False
        if self.previous_receive_message == message:
            repeat_flag = True
        self.previous_receive_message = message
        return repeat_flag

    def startTransliteration(self):
        self.ensure_initialized()
        if self.transliterator is None:
            self.transliterator = Transliterator()

    def stopTransliteration(self):
        self.ensure_initialized()
        if self.transliterator is not None:
            self.transliterator = None

    def convertMessageToTransliteration(self, message: str, hiragana: bool=True, romaji: bool=True) -> list:
        self.ensure_initialized()
        if hiragana is False and romaji is False:
            return []

        keys_to_keep = {"orig"}
        if hiragana:
            keys_to_keep.add("hira")
        if romaji:
            keys_to_keep.add("hepburn")

        if self.transliterator is None:
            self.startTransliteration()

        data_list = self.transliterator.analyze(message, use_macron=False)
        filtered_list = [
            {key: value for key, value in item.items() if key in keys_to_keep}
            for item in data_list
        ]
        return filtered_list

    def setOscIpAddress(self, ip_address):
        self.ensure_initialized()
        self.osc_handler.setOscIpAddress(ip_address)

    def setOscPort(self, port):
        self.ensure_initialized()
        self.osc_handler.setOscPort(port)

    def oscStartSendTyping(self):
        self.ensure_initialized()
        self.osc_handler.sendTyping(flag=True)

    def oscStopSendTyping(self):
        self.ensure_initialized()
        self.osc_handler.sendTyping(flag=False)

    def _startMicTypingIndicator(self) -> None:
        if config.SEND_MESSAGE_TO_VRC is not True:
            return
        try:
            self.oscStartSendTyping()
        except Exception:
            errorLogging()

    def _stopMicTypingIndicator(self) -> None:
        try:
            self.oscStopSendTyping()
        except Exception:
            errorLogging()

    def beginMicTypingProcessing(self) -> None:
        self._ensureTypingCoordinator().begin_processing()

    def endMicTypingProcessing(self) -> None:
        self._ensureTypingCoordinator().end_processing()

    def resetMicTyping(self) -> None:
        self._ensureTypingCoordinator().reset()

    def oscSendMessage(
        self,
        message: str,
        generation: Optional[int] = None,
    ) -> bool:
        self.ensure_initialized()
        return self.osc_handler.sendMessage(
            message=message,
            notification=config.NOTIFICATION_VRC_SFX,
            generation=generation,
        )

    def clearOscMessageQueue(self) -> None:
        self.ensure_initialized()
        clear_queue = getattr(
            getattr(self, "osc_handler", None),
            "clearChatboxQueue",
            None,
        )
        if callable(clear_queue):
            clear_queue()

    def invalidateOscMessageGeneration(self, generation: int) -> None:
        self.ensure_initialized()
        invalidate = getattr(
            getattr(self, "osc_handler", None),
            "invalidateChatboxGeneration",
            None,
        )
        if callable(invalidate):
            invalidate(generation)

    def setMuteSelfStatus(self):
        self.ensure_initialized()
        self.mic_mute_status = self.osc_handler.getOSCParameterMuteSelf()

    def _refreshOscMuteState(self, generation):
        with self._osc_mute_refresh_lock:
            try:
                with self._osc_mute_state_lock:
                    if generation != self._osc_receive_generation or not config.VRC_MIC_MUTE_SYNC:
                        return
                    revision = self._osc_mute_revision
                value = self.osc_handler.getOSCParameterMuteSelf()
                with self._osc_mute_state_lock:
                    if (generation != self._osc_receive_generation
                            or revision != self._osc_mute_revision
                            or not config.VRC_MIC_MUTE_SYNC or not isinstance(value, bool)):
                        return
                    self.mic_mute_status = value
                if config.ENABLE_TRANSCRIPTION_SEND:
                    self.changeMicTranscriptStatus()
            except Exception:
                errorLogging()

    def startReceiveOSC(self):
        self.ensure_initialized()
        self._osc_receive_generation += 1
        generation = self._osc_receive_generation
        previous_stop = getattr(self, "_osc_mute_refresh_stop", None)
        if previous_stop is not None:
            previous_stop.set()
            self._osc_mute_refresh_event.set()
        refresh, query, stop = Event(), Event(), Event()
        self._osc_mute_refresh_event = refresh
        self._osc_mute_refresh_stop = stop

        def refreshWorker():
            while True:
                refresh.wait()
                refresh.clear()
                if stop.is_set():
                    return
                if query.is_set():
                    query.clear()
                    self._refreshOscMuteState(generation)
                elif (generation == self._osc_receive_generation
                      and config.ENABLE_TRANSCRIPTION_SEND and config.VRC_MIC_MUTE_SYNC):
                    self.changeMicTranscriptStatus()

        def changeHandlerMute(address, osc_arguments):
            if not isinstance(osc_arguments, bool):
                return
            with self._osc_mute_state_lock:
                changed = self.mic_mute_status != osc_arguments
                self._osc_mute_revision += 1
                self.mic_mute_status = osc_arguments
            if changed:
                query.clear()
                refresh.set()

        def avatarChanged(address, *_args):
            if config.VRC_MIC_MUTE_SYNC:
                with self._osc_mute_state_lock:
                    self._osc_mute_revision += 1
                query.set()
                refresh.set()

        # Coalesce events so discovery and capture transitions cannot block OSC reception.
        Thread(target=refreshWorker, name="osc_mute_refresh", daemon=True).start()
        self.osc_handler.setDictFilterAndTarget({
            self.osc_handler.osc_parameter_muteself: changeHandlerMute,
            "/avatar/change": avatarChanged,
        })
        self.osc_handler.receiveOscParameters()

    def stopReceiveOSC(self):
        self.ensure_initialized()
        self._osc_receive_generation += 1
        stop = getattr(self, "_osc_mute_refresh_stop", None)
        if stop is not None:
            stop.set()
            self._osc_mute_refresh_event.set()
        self.osc_handler.oscServerStop()

    def getIsOscQueryEnabled(self):
        self.ensure_initialized()
        return self.osc_handler.getIsOscQueryEnabled()

    @staticmethod
    def checkSoftwareUpdated():
        update_flag = False
        version = ""
        release_url = config.UPDATER_URL
        try:
            update_info_url = config.LATEST_JSON_URL or config.GITHUB_URL
            if not update_info_url:
                return {
                    "is_update_available": False,
                    "new_version": "",
                    "release_url": release_url,
                }

            response = requests_get(update_info_url, timeout=5)
            response.raise_for_status()
            json_data = response.json()
            version = json_data.get("version", "")
            if isinstance(version, str):
                version = version.strip().lstrip("v")
                new_version = parse(version)
                current_version = parse(config.VERSION)
                if new_version > current_version:
                    update_flag = True
        except Exception:
            errorLogging()
        return {
            "is_update_available": update_flag,
            "new_version": version,
            "release_url": release_url,
        }

    @staticmethod
    def updateSoftware():
        if config.UPDATER_URL:
            Popen(["cmd", "/c", "start", "", config.UPDATER_URL], shell=False)

    def getListMicHost(self):
        self.ensure_initialized()
        try:
            dm = device_manager.getMicDevices()
            result = [host for host in dm.keys()]
        except Exception:
            errorLogging()
            result = []
        return result

    def getMicDefaultDevice(self):
        self.ensure_initialized()
        try:
            dm = device_manager.getMicDevices()
            result = dm.get(config.SELECTED_MIC_HOST, [{"name": "NoDevice"}])[0]["name"]
        except Exception:
            errorLogging()
            result = "NoDevice"
        return result

    def getListMicDevice(self):
        self.ensure_initialized()
        try:
            dm = device_manager.getMicDevices()
            result = [device["name"] for device in dm.get(config.SELECTED_MIC_HOST, [{"name": "NoDevice"}])]
        except Exception:
            errorLogging()
            result = ["NoDevice"]
        return result

    def getListSpeakerDevice(self):
        self.ensure_initialized()
        try:
            sd = device_manager.getSpeakerDevices()
            result = [device["name"] for device in sd]
        except Exception:
            errorLogging()
            result = ["NoDevice"]
        return result

    def _currentBingLanguageSelection(
        self,
        source: PipelineSource,
    ) -> tuple[str, Optional[str]]:
        selected_map = (
            config.SELECTED_YOUR_LANGUAGES
            if source is PipelineSource.MIC
            else config.SELECTED_TARGET_LANGUAGES
        )
        selected = selected_map.get(config.SELECTED_TAB_NO, {})
        if not selected:
            selected = selected_map.get(str(config.SELECTED_TAB_NO), {})
        languages, countries = _runtimeTranscriptionLanguageLists(
            "Bing",
            selected,
            "microphone" if source is PipelineSource.MIC else "received",
        )
        if not languages or not countries:
            return "", None
        language = languages[0]
        country = countries[0]
        locale = transcription_lang.get(language, {}).get(country, {}).get("Bing", "")
        return str(locale or ""), language

    def _makeBingStreamingSession(
        self,
        source: PipelineSource,
        generation: int,
        recorder,
        result_callback: Optional[Callable[[dict], object]],
    ) -> tuple[BingStreamingSession, Callable[[], None]]:
        active_language: list[Optional[str]] = [None]
        phrase_started_at: list[Optional[float]] = [None]
        initial_locale, initial_language = self._currentBingLanguageSelection(source)
        active_language[0] = initial_language

        def sync_locale() -> None:
            locale, language = self._currentBingLanguageSelection(source)
            active_language[0] = language
            session.ensure_locale(locale)

        def on_voice_activity(speaking: bool, captured_at: float) -> None:
            if speaking and phrase_started_at[0] is None:
                phrase_started_at[0] = captured_at
            if source is PipelineSource.MIC:
                self._recordVoiceActivity(
                    source,
                    generation,
                    speaking,
                    captured_at,
                )

        def emit_result(text: str, *, interim: bool) -> None:
            if not text or not self.isSourcePipelineGenerationCurrent(source, generation):
                return
            callback_at = monotonic()
            started_at = phrase_started_at[0] or monotonic()
            result = {
                "confidence": 0.0 if interim else 1.0,
                "text": text,
                "language": active_language[0],
                "started_at_monotonic": started_at,
                "interim": interim,
                "transcription_engine": "Bing",
            }
            if not interim:
                phrase_started_at[0] = None
            if interim:
                self._emitTranscriptionLifecycleMetric(
                    source,
                    stage="transcription",
                    outcome="running",
                    engine="Bing",
                )
            else:
                self._emitTranscriptionLifecycleMetric(
                    source,
                    stage="transcription",
                    outcome="success",
                    engine="Bing",
                    duration_ms=max(
                        0,
                        round((callback_at - started_at) * 1000),
                    ),
                )
            self._emitTranscriptionLifecycleMetric(
                source,
                stage="queue",
                outcome="success",
                engine="Bing",
                duration_ms=0,
                queue_depth=0,
            )
            logger.debug(
                "Bing STT result callback source=%s kind=%s monotonic=%.6f",
                source.value,
                "hypothesis" if interim else "phrase",
                callback_at,
            )
            if callable(result_callback):
                result_callback(result)

        def on_error(error_code: str) -> None:
            if self.isSourcePipelineGenerationCurrent(source, generation):
                self._emitTranscriptionLifecycleMetric(
                    source,
                    stage="transcription",
                    outcome="error",
                    engine="Bing",
                    error_code=str(error_code),
                )

        def on_timing(stage: str, observed_at: float, details: dict) -> None:
            capture_to_socket = details.get("capture_to_socket_ms")
            logger.debug(
                "Bing STT timing source=%s stage=%s monotonic=%.6f%s",
                source.value,
                stage,
                observed_at,
                (
                    f" capture_to_socket_ms={capture_to_socket}"
                    if capture_to_socket is not None
                    else ""
                ),
            )
            if stage == "connection_start":
                # A reconnect can follow a transient socket-close metric. As
                # soon as the replacement socket is live, publish the direct
                # streaming state again so diagnostics reflect the session
                # that is actually carrying audio.
                self._emitBingDirectStreamingStatus(source)

        session = BingStreamingSession(
            initial_locale,
            recorder,
            on_hypothesis=lambda text: emit_result(text, interim=True),
            on_phrase=lambda text: emit_result(text, interim=False),
            on_error=on_error,
            on_voice_activity=on_voice_activity,
            on_heartbeat=lambda captured_at: self._recordCaptureHeartbeat(
                source,
                generation,
                captured_at,
            ),
            on_timing=on_timing,
        )
        return session, sync_locale

    def _emitBingDirectStreamingStatus(self, source: PipelineSource) -> None:
        """Publish direct-streaming status without inventing a work queue."""
        self._emitTranscriptionLifecycleMetric(
            source,
            stage="transcription",
            outcome="running",
            engine="Bing",
        )
        self._emitTranscriptionLifecycleMetric(
            source,
            stage="queue",
            outcome="success",
            engine="Bing",
            duration_ms=0,
            queue_depth=0,
        )

    def _registerPendingCaptureReady(
        self,
        source: PipelineSource,
        generation: int,
        ready_event: Event,
    ) -> None:
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            self._source_pending_capture_ready[source] = (generation, ready_event)

    def _clearPendingCaptureReady(
        self,
        source: PipelineSource,
        generation: Optional[int] = None,
    ) -> None:
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            pending_capture = self._source_pending_capture_ready.get(source)
            if pending_capture is None:
                return
            if generation is None or pending_capture[0] == generation:
                self._source_pending_capture_ready.pop(source, None)

    def _recordCaptureHeartbeat(
        self,
        source: PipelineSource,
        generation: int,
        captured_at: float,
    ) -> None:
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            pending_capture = self._source_pending_capture_ready.get(source)
            if (
                pending_capture is not None
                and pending_capture[0] == generation
            ):
                pending_capture[1].set()
            session = self._source_transcription_sessions.get(source)
            if (
                session is not None
                and session.get("generation") == generation
                and not session["stop_event"].is_set()
                and self._source_pipeline_generations.get(source) == generation
                and getattr(
                    self,
                    self._sourcePipelineAttribute(source),
                    None,
                )
                is not None
            ):
                self._source_heartbeat_timestamps[source] = captured_at
                session["heartbeat_at"] = captured_at
                ready_event = session.get("capture_ready_event")
                if ready_event is not None:
                    ready_event.set()

    def _recordVoiceActivity(
        self,
        source: PipelineSource,
        generation: int,
        speaking: bool,
        captured_at: float,
    ) -> None:
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            session = self._source_transcription_sessions.get(source)
            stop_event = session.get("stop_event") if session is not None else None
            if not (
                source is PipelineSource.MIC
                and session is not None
                and session.get("generation") == generation
                and stop_event is not None
                and not stop_event.is_set()
                and self._source_pipeline_generations.get(source) == generation
                and getattr(
                    self,
                    self._sourcePipelineAttribute(source),
                    None,
                )
                is not None
            ):
                return
            if speaking and session.get("speech_started_at") is None:
                session["speech_started_at"] = captured_at
            self._ensureTypingCoordinator().update_voice_activity(
                bool(speaking),
                at=captured_at,
            )
            callback = getattr(self, "_mic_voice_activity_callback", None)
            if callable(callback):
                try:
                    callback(bool(speaking), captured_at)
                except Exception:
                    errorLogging()

    def _recordAudioDrop(
        self,
        source: PipelineSource,
        audio_queue: _MetricAudioQueue,
    ) -> None:
        audio_queue.record_drop()
        if source is PipelineSource.MIC:
            self.endMicTypingProcessing()

    def _recordAudioChunk(
        self,
        source: PipelineSource,
        generation: int,
        captured_at: float,
    ) -> None:
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            session = self._source_transcription_sessions.get(source)
            stop_event = session.get("stop_event") if session is not None else None
            if not (
                source is PipelineSource.MIC
                and session is not None
                and session.get("generation") == generation
                and stop_event is not None
                and not stop_event.is_set()
                and self._source_pipeline_generations.get(source) == generation
                and getattr(
                    self,
                    self._sourcePipelineAttribute(source),
                    None,
                )
                is not None
            ):
                return
            speech_started_at = session.pop("speech_started_at", None)
            queue_depth = getattr(session.get("audio_queue"), "qsize", lambda: 0)()
            self.beginMicTypingProcessing()
        if speech_started_at is not None:
            self._emitTranscriptionLifecycleMetric(
                source,
                stage="capture",
                outcome="phrase_ready",
                queue_depth=queue_depth,
                duration_ms=max(
                    0,
                    round((captured_at - speech_started_at) * 1000),
                ),
            )

    def _recorderCallbacks(
        self,
        source: PipelineSource,
        generation: int,
        audio_queue: _MetricAudioQueue,
    ) -> dict[str, Callable]:
        return {
            "on_drop": lambda _chunk: self._recordAudioDrop(source, audio_queue),
            "on_heartbeat": lambda captured_at: self._recordCaptureHeartbeat(
                source,
                generation,
                captured_at,
            ),
            "on_voice_activity": lambda speaking, captured_at: self._recordVoiceActivity(
                source,
                generation,
                speaking,
                captured_at,
            ),
            "on_audio_chunk": lambda captured_at: self._recordAudioChunk(
                source,
                generation,
                captured_at,
            ),
        }

    def _recordIntoTranscriptionQueue(
        self,
        recorder,
        source: PipelineSource,
        generation: int,
        audio_queue: _MetricAudioQueue,
    ) -> None:
        callbacks = self._recorderCallbacks(source, generation, audio_queue)
        try:
            recorder.recordIntoQueue(audio_queue, None, **callbacks)
        except TypeError as error:
            # Focused compatibility adapters may implement the historical
            # two-argument recorder seam. Runtime recorders accept callbacks.
            if "unexpected keyword argument" not in str(error):
                raise
            recorder.recordIntoQueue(audio_queue, None)

    def restartRecorder(
        self,
        source: PipelineSource,
        generation: int,
    ) -> bool:
        """Replace only capture for a current session; keep its worker/lease."""
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        with self._source_session_lock:
            session = self._source_transcription_sessions.get(source)
            if (
                session is None
                or session["generation"] != generation
                or session["stop_event"].is_set()
                or not self.isSourcePipelineGenerationCurrent(source, generation)
                or session.get("recorder_restarting") is True
            ):
                return False
            session["recorder_restarting"] = True
            old_recorder = session["recorder"]
            recorder_factory = session["recorder_factory"]
            audio_queue = session["audio_queue"]
            transcriber = session.get("transcriber")

        if isinstance(transcriber, BingStreamingSession):
            try:
                new_recorder = recorder_factory()
                transcriber.replace_recorder(new_recorder)
            except Exception:
                with self._source_session_lock:
                    session = self._source_transcription_sessions.get(source)
                    if session is not None and session["generation"] == generation:
                        session["recorder_restarting"] = False
                self._emitTranscriptionLifecycleMetric(
                    source,
                    stage="capture",
                    outcome="error",
                    error_code="recorder_restart_failed",
                )
                errorLogging()
                return False

            with self._source_session_lock:
                session = self._source_transcription_sessions.get(source)
                if (
                    session is None
                    or session["generation"] != generation
                    or session["stop_event"].is_set()
                    or not self.isSourcePipelineGenerationCurrent(source, generation)
                ):
                    if session is not None and session["generation"] == generation:
                        session["recorder_restarting"] = False
                    stale = True
                else:
                    stale = False
                    session["recorder_restarting"] = False
                    session["recorder"] = new_recorder
                    session["heartbeat_at"] = monotonic()
                    self._source_heartbeat_timestamps[source] = session["heartbeat_at"]
                    if source is PipelineSource.MIC:
                        self.mic_audio_recorder = new_recorder
                    else:
                        self.speaker_audio_recorder = new_recorder

            if stale:
                self._requestRecorderStop(new_recorder, resume_first=True)
                return False
            self._emitTranscriptionLifecycleMetric(
                source,
                stage="capture",
                outcome="recovered",
            )
            return True

        self._requestRecorderStop(old_recorder, resume_first=True)
        try:
            new_recorder = recorder_factory()
            self._recordIntoTranscriptionQueue(
                new_recorder,
                source,
                generation,
                audio_queue,
            )
        except Exception:
            with self._source_session_lock:
                session = self._source_transcription_sessions.get(source)
                if session is not None and session["generation"] == generation:
                    session["recorder_restarting"] = False
            self._emitTranscriptionLifecycleMetric(
                source,
                stage="capture",
                outcome="error",
                error_code="recorder_restart_failed",
            )
            errorLogging()
            return False

        with self._source_session_lock:
            session = self._source_transcription_sessions.get(source)
            if (
                session is None
                or session["generation"] != generation
                or session["stop_event"].is_set()
                or not self.isSourcePipelineGenerationCurrent(source, generation)
            ):
                if session is not None and session["generation"] == generation:
                    session["recorder_restarting"] = False
                stale = True
            else:
                stale = False
                session["recorder_restarting"] = False
                session["recorder"] = new_recorder
                session["heartbeat_at"] = monotonic()
                self._source_heartbeat_timestamps[source] = session["heartbeat_at"]
                if source is PipelineSource.MIC:
                    self.mic_audio_recorder = new_recorder
                else:
                    self.speaker_audio_recorder = new_recorder
                transcriber = session.get("transcriber")

        if stale:
            self._requestRecorderStop(new_recorder, resume_first=True)
            return False
        if isinstance(transcriber, AudioTranscriber):
            try:
                transcriber.resetAudioSource(new_recorder.source)
            except Exception:
                self._emitTranscriptionLifecycleMetric(
                    source,
                    stage="capture",
                    outcome="error",
                    error_code="recorder_source_reset_failed",
                )
                errorLogging()

        self._emitTranscriptionLifecycleMetric(
            source,
            stage="capture",
            outcome="recovered",
        )
        return True

    def _startCaptureHeartbeatWatchdog(
        self,
        source: PipelineSource,
        generation: int,
        stop_event: Event,
        stall_seconds: float,
    ) -> None:
        def watchCaptureHeartbeat():
            last_recovery_heartbeat = None
            while not stop_event.wait(TRANSCRIPT_STALL_CHECK_SECONDS):
                with self._source_session_lock:
                    session = self._source_transcription_sessions.get(source)
                    if (
                        session is None
                        or session.get("generation") != generation
                        or session.get("stop_event") is not stop_event
                        or self._source_pipeline_generations.get(source)
                        != generation
                        or getattr(
                            self,
                            self._sourcePipelineAttribute(source),
                            None,
                        )
                        is None
                    ):
                        return
                    heartbeat_at = self._source_heartbeat_timestamps.get(source)
                if heartbeat_at is None or monotonic() - heartbeat_at <= stall_seconds:
                    continue
                if heartbeat_at == last_recovery_heartbeat:
                    continue
                try:
                    recovered = self.restartRecorder(source, generation)
                except Exception:
                    errorLogging()
                    recovered = False
                if recovered is True:
                    last_recovery_heartbeat = heartbeat_at

        watchdog_thread = Thread(
            target=watchCaptureHeartbeat,
            name=f"{source.value}-capture-watchdog-{generation}",
            daemon=True,
        )
        watchdog_thread.start()

    def startMicTranscript(self, fnc, generation: Optional[int] = None) -> bool:
        self.ensure_initialized()
        self.resetMicTyping()
        if (
            isinstance(self.mic_print_transcript, threadFnc)
            or isinstance(
                self.mic_audio_recorder,
                SelectedMicEnergyAndAudioRecorder,
            )
            or isinstance(self.mic_audio_recorder, SelectedMicBingRealtimeRecorder)
            or self.mic_whisper_runtime_lease is not None
        ):
            self.stopMicTranscript(stop_pipeline=False)
        try:
            return self._startMicTranscript(fnc, generation=generation)
        except Exception:
            try:
                self.stopMicTranscript(stop_pipeline=False)
            except Exception:
                errorLogging()
            raise

    def validateMicTranscriptDevice(self) -> dict:
        """Return the selected mic or fail before source workers are created."""
        self.ensure_initialized()
        mic_host_name = config.SELECTED_MIC_HOST
        mic_device_name = config.SELECTED_MIC_DEVICE
        mic_device_list = device_manager.getMicDevices().get(
            mic_host_name,
            [{"name": "NoDevice"}],
        )
        selected_mic_device = [
            device
            for device in mic_device_list
            if device["name"] == mic_device_name
        ]
        if len(selected_mic_device) == 0 or mic_device_name == "NoDevice":
            raise DeviceUnavailableError(ErrorCode.DEVICE_NO_MIC)
        return selected_mic_device[0]

    def _startMicTranscript(self, fnc, generation: Optional[int] = None) -> bool:
        self.ensure_initialized()
        if config.ENABLE_TRANSCRIPTION_SEND is False:
            return False
        if generation is None:
            generation = self.getSourcePipelineGeneration(PipelineSource.MIC)
        if generation is None:
            generation = self.nextSourcePipelineGeneration(PipelineSource.MIC)
        mic_device = self.validateMicTranscriptDevice()
        if mic_device is not None:
            transcription_engine, transcription_device, transcription_compute_type = self._sourceTranscriptionRuntimeSettings(
                PipelineSource.MIC
            )
            if transcription_engine == "Bing":
                self.mic_audio_queue = None
            else:
                self.mic_audio_queue = _MetricAudioQueue(
                    PipelineSource.MIC,
                    self._emitTranscriptionLifecycleMetric,
                    preserve_pending_audio=transcription_engine in (
                        "Whisper", "Whisper Thai"
                    ),
                )
            # self.mic_energy_queue = Queue()

            record_timeout = config.MIC_RECORD_TIMEOUT
            phrase_timeout = config.MIC_PHRASE_TIMEOUT
            if record_timeout > phrase_timeout:
                record_timeout = phrase_timeout
            phrase_mode = config.MIC_PHRASE_MODE

            if transcription_engine == "Bing":
                def recorder_factory():
                    return SelectedMicBingRealtimeRecorder(
                        device=mic_device,
                        energy_threshold=config.MIC_THRESHOLD,
                        dynamic_energy_threshold=config.MIC_AUTOMATIC_THRESHOLD,
                    )
            else:
                def recorder_factory():
                    return SelectedMicEnergyAndAudioRecorder(
                        device=mic_device,
                        energy_threshold=config.MIC_THRESHOLD,
                        dynamic_energy_threshold=config.MIC_AUTOMATIC_THRESHOLD,
                        phrase_time_limit=record_timeout,
                        phrase_timeout=phrase_timeout,
                        record_timeout=record_timeout,
                        phrase_mode=phrase_mode,
                    )

            try:
                self.mic_audio_recorder = recorder_factory()
            except Exception:
                self._emitTranscriptionLifecycleMetric(
                    PipelineSource.MIC,
                    stage="capture",
                    outcome="error",
                    error_code="recorder_construction_failed",
                )
                raise
            capture_ready_event = Event()
            self._registerPendingCaptureReady(
                PipelineSource.MIC,
                generation,
                capture_ready_event,
            )
            # Bing owns direct frame streaming; other engines retain the
            # existing phrase-based recorder and queue.
            if transcription_engine != "Bing":
                self._recordIntoTranscriptionQueue(
                    self.mic_audio_recorder,
                    PipelineSource.MIC,
                    generation,
                    self.mic_audio_queue,
                )
            self._emitTranscriptionLifecycleMetric(
                PipelineSource.MIC,
                stage="capture",
                outcome="running",
            )
            whisper_runtime_lease = None
            bing_locale_sync = lambda: None
            try:
                transcription_profile = self._sourceTranscriptionProfile(PipelineSource.MIC)
                transcription_models = transcription_profile["models"]
                whisper_cloud_api_key = resolve_whisper_cloud_api_key(
                    getattr(config, "AUTH_KEYS", {}),
                    getattr(config, "USE_SPLIT_GROQ_API_KEY", False),
                )
                whisper_runtime_lease = self._acquireWhisperRuntimeLease(PipelineSource.MIC)
                self.mic_whisper_runtime_lease = whisper_runtime_lease
                if transcription_engine == "Bing":
                    self.mic_transcriber, bing_locale_sync = self._makeBingStreamingSession(
                        PipelineSource.MIC,
                        generation,
                        self.mic_audio_recorder,
                        fnc,
                    )
                    self.mic_transcriber.start()
                    self._emitBingDirectStreamingStatus(PipelineSource.MIC)
                else:
                    self.mic_transcriber = AudioTranscriber(
                        speaker=False,
                        source=self.mic_audio_recorder.source,
                        # Auto: every VAD segment is already a whole phrase.
                        phrase_timeout=0 if phrase_mode == "auto" else phrase_timeout,
                        max_phrases=config.MIC_MAX_PHRASES,
                        transcription_engine=transcription_engine,
                        root=config.PATH_DATA,
                        whisper_weight_type=transcription_models.get(
                            transcription_engine,
                            transcription_models["Whisper"],
                        ),
                        vosk_weight_type=transcription_models["Vosk"],
                        parakeet_weight_type=transcription_models["Parakeet"],
                        sensevoice_weight_type=transcription_models["SenseVoice"],
                        whisper_cloud_model=transcription_models.get(
                            "Whisper Cloud",
                            getattr(config, "SELECTED_WHISPER_CLOUD_MODEL", "whisper-large-v3-turbo"),
                        ),
                        groq_api_key=whisper_cloud_api_key,
                        device=transcription_device["device"],
                        device_index=transcription_device["device_index"],
                        compute_type=transcription_compute_type,
                        pipeline_context=self._makeTranscriberPipelineContext(
                            PipelineSource.MIC,
                            whisper_runtime_lease,
                            generation,
                        ),
                    )
            except Exception:
                raise

            if config.ENABLE_TRANSCRIPTION_SEND is False:
                self.stopMicTranscript(stop_pipeline=False)
                return False

            audio_queue = self.mic_audio_queue
            transcriber = self.mic_transcriber
            stop_event = Event()
            self.mic_transcript_stop_event = stop_event
            heartbeat_at = monotonic()
            with self._source_session_lock:
                self._source_heartbeat_timestamps[PipelineSource.MIC] = heartbeat_at
                self._source_transcription_sessions[PipelineSource.MIC] = {
                    "generation": generation,
                    "callback": fnc,
                    "audio_queue": audio_queue,
                    "recorder": self.mic_audio_recorder,
                    "recorder_factory": recorder_factory,
                    "transcriber": transcriber,
                    "worker": None,
                    "lease": whisper_runtime_lease,
                    "stop_event": stop_event,
                    "heartbeat_at": heartbeat_at,
                    "capture_ready_event": capture_ready_event,
                    "speech_started_at": None,
                }
                pending_capture = self._source_pending_capture_ready.get(
                    PipelineSource.MIC
                )
                if (
                    pending_capture is not None
                    and pending_capture[0] == generation
                    and pending_capture[1] is capture_ready_event
                ):
                    self._source_pending_capture_ready.pop(
                        PipelineSource.MIC,
                        None,
                    )
            stall_seconds = max(
                TRANSCRIPT_STALL_RESTART_SECONDS,
                float(record_timeout) * 4.0,
                float(phrase_timeout) * 4.0,
            )

            def sendMicTranscript():
                if stop_event.is_set():
                    return
                consumed_count = 0
                trace_submitted = False

                def on_audio_consumed():
                    nonlocal consumed_count
                    consumed_count += 1
                    if audio_queue is not None:
                        audio_queue.start_processing()

                try:
                    if isinstance(transcriber, BingStreamingSession):
                        bing_locale_sync()
                        sleep(0.05)
                        return
                    selected_your_languages = config.SELECTED_YOUR_LANGUAGES[config.SELECTED_TAB_NO]
                    languages, countries = _runtimeTranscriptionLanguageLists(
                        transcription_engine,
                        selected_your_languages,
                        "microphone",
                    )
                    if isinstance(transcriber, AudioTranscriber) is True:
                        res = transcriber.transcribeAudioQueue(
                            audio_queue,
                            languages,
                            countries,
                            config.MIC_AVG_LOGPROB,
                            config.MIC_NO_SPEECH_PROB,
                            config.MIC_NO_REPEAT_NGRAM_SIZE,
                            config.MIC_VAD_FILTER,
                            config.MIC_VAD_PARAMETERS,
                            on_audio_consumed=on_audio_consumed,
                        )
                        if (
                            res
                            and not stop_event.is_set()
                            and self.isSourcePipelineGenerationCurrent(
                                PipelineSource.MIC,
                                generation,
                            )
                        ):
                            result = transcriber.getTranscript()
                            trace_submitted = bool(fnc(result))
                except Exception:
                    errorLogging()
                finally:
                    if audio_queue is not None:
                        for _ in range(consumed_count):
                            audio_queue.finish_processing()
                    retained_count = 1 if trace_submitted and consumed_count > 0 else 0
                    for _ in range(max(0, consumed_count - retained_count)):
                        self.endMicTypingProcessing()

            def endMicTranscript():
                stop_event.set()
                self.resetMicTyping()
                close_transcriber = getattr(transcriber, "close", None)
                if callable(close_transcriber):
                    close_transcriber()
                if audio_queue is not None:
                    audio_queue.drain()
                # while not self.mic_energy_queue.empty():
                #     self.mic_energy_queue.get()
                if self.mic_audio_queue is audio_queue:
                    self.mic_audio_queue = None
                if self.mic_transcriber is transcriber:
                    self.mic_transcriber = None
                if self.mic_transcript_stop_event is stop_event:
                    self.mic_transcript_stop_event = None
                gc.collect()

            # def sendMicEnergy():
            #     if mic_energy_queue.empty() is False:
            #         energy = mic_energy_queue.get()
            #         # print("mic energy:", energy)
            #         try:
            #             fnc(energy)
            #         except Exception:
            #             pass
            #     sleep(0.01)

            self.mic_print_transcript = threadFnc(sendMicTranscript, end_fnc=endMicTranscript)
            self.mic_print_transcript.daemon = True
            self.mic_print_transcript.start()
            with self._source_session_lock:
                session = self._source_transcription_sessions.get(PipelineSource.MIC)
                if session is not None and session["generation"] == generation:
                    session["worker"] = self.mic_print_transcript

            self._startTranscriptStallWatchdog(
                "Mic",
                stop_event,
                {
                    "source": PipelineSource.MIC,
                    "generation": generation,
                },
                stall_seconds,
                lambda: self.restartRecorder(PipelineSource.MIC, generation),
            )

            # self.mic_get_energy = threadFnc(sendMicEnergy)
            # self.mic_get_energy.daemon = True
            # self.mic_get_energy.start()

            self.changeMicTranscriptStatus()
            return True

    def resumeMicTranscript(self):
        self.ensure_initialized()
        # キューをクリア
        if hasattr(self.mic_audio_queue, "drain"):
            self.mic_audio_queue.drain()
        elif isinstance(self.mic_audio_queue, Queue):
            while not self.mic_audio_queue.empty():
                self.mic_audio_queue.get()

        # 文字起こしを再開
        # if isinstance(self.mic_print_transcript, threadFnc):
        #     self.mic_print_transcript.resume()

        # 音声のレコードを再開
        if isinstance(self.mic_transcriber, BingStreamingSession):
            self.mic_transcriber.resume()
        elif isinstance(self.mic_audio_recorder, SelectedMicEnergyAndAudioRecorder):
            self.mic_audio_recorder.resume()
        elif isinstance(self.mic_audio_recorder, SelectedMicBingRealtimeRecorder):
            self.mic_audio_recorder.resume()

    def pauseMicTranscript(self):
        self.ensure_initialized()
        # 文字起こしを一時停止
        # if isinstance(self.mic_print_transcript, threadFnc):
        #     self.mic_print_transcript.pause()

        # 音声のレコードを一時停止
        if isinstance(self.mic_transcriber, BingStreamingSession):
            self.mic_transcriber.pause()
        elif isinstance(self.mic_audio_recorder, SelectedMicEnergyAndAudioRecorder):
            self.mic_audio_recorder.pause()
        elif isinstance(self.mic_audio_recorder, SelectedMicBingRealtimeRecorder):
            self.mic_audio_recorder.pause()

    # VRAM 不足エラーを検出するメソッドを追加
    def detectVRAMError(self, error):
        error_str = str(error)
        if isinstance(error, ValueError) and len(error.args) > 0 and error.args[0] == "VRAM_OUT_OF_MEMORY":
            return True, error.args[1] if len(error.args) > 1 else "VRAM out of memory"
        if "CUDA out of memory" in error_str or "CUBLAS_STATUS_ALLOC_FAILED" in error_str:
            return True, error_str
        return False, None

    @staticmethod
    def _requestRecorderStop(recorder, resume_first: bool = False) -> None:
        if recorder is None:
            return
        try:
            if resume_first:
                resume = getattr(recorder, "resume", None)
                if callable(resume):
                    resume()

            stop = getattr(recorder, "stop", None)
            if callable(stop):
                try:
                    stop(False)
                except TypeError:
                    stop()
        except Exception:
            errorLogging()

    @staticmethod
    def _requestTranscriptThreadStop(thread) -> bool:
        if not isinstance(thread, threadFnc):
            return True
        try:
            thread.stop()
            if thread is current_thread():
                return False
            # A provider call already in progress cannot be cancelled safely.
            # Google recognition has a bounded operation timeout; other
            # third-party providers must cooperate or shutdown waits here.
            thread.join(timeout=TRANSCRIPT_THREAD_JOIN_TIMEOUT)
            if thread.is_alive():
                thread.join()
            return not thread.is_alive()
        except Exception:
            errorLogging()
            return False

    def _startTranscriptStallWatchdog(
        self,
        label: str,
        stop_event: Event,
        activity_state: dict,
        stall_seconds: float,
        restart_callback: Callable[[], None],
    ) -> None:
        source = activity_state.get("source")
        generation = activity_state.get("generation")
        if isinstance(source, PipelineSource) and isinstance(generation, int):
            self._startCaptureHeartbeatWatchdog(
                source,
                generation,
                stop_event,
                stall_seconds,
            )
            return

        def watchTranscriptStall():
            while stop_event.wait(TRANSCRIPT_STALL_CHECK_SECONDS) is False:
                busy_since = activity_state.get("busy_since")
                if busy_since is None:
                    continue
                if monotonic() - busy_since <= stall_seconds:
                    continue
                try:
                    printLog(
                        f"{label} transcription stalled; restarting",
                        {"stall_seconds": round(monotonic() - busy_since, 2)},
                    )
                except Exception:
                    errorLogging()
                stop_event.set()
                try:
                    restart_callback()
                except Exception:
                    errorLogging()
                break

        watchdog_thread = Thread(target=watchTranscriptStall)
        watchdog_thread.daemon = True
        watchdog_thread.start()

    def changeMicTranscriptStatus(self):
        if config.VRC_MIC_MUTE_SYNC is True:
            match self.mic_mute_status:
                case True:
                    self.pauseMicTranscript()
                case False:
                    self.resumeMicTranscript()
                case None:
                    # Do not admit microphone audio while VRChat's mute state
                    # is unknown. OSCQuery will resume capture once it reports
                    # an explicit unmuted value.
                    self.pauseMicTranscript()
                case _:
                    pass
        else:
            self.resumeMicTranscript()

    def stopMicTranscript(self, stop_pipeline: bool = True):
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        self.resetMicTyping()
        detached_pipeline = (None, None)
        transition_started = False
        if stop_pipeline:
            self._beginSourcePipelineTransition(PipelineSource.MIC)
            transition_started = True
            try:
                # Invalidate output admission atomically; worker joins still
                # follow recorder/queue order below.
                detached_pipeline = self._detachSourcePipeline(
                    PipelineSource.MIC
                )
            except Exception:
                self._endSourcePipelineTransition(PipelineSource.MIC)
                raise

        stop_event = self.mic_transcript_stop_event
        if hasattr(stop_event, "set"):
            stop_event.set()
        audio_queue = self.mic_audio_queue
        if hasattr(audio_queue, "close"):
            audio_queue.close()
        close_transcriber = getattr(self.mic_transcriber, "close", None)
        if callable(close_transcriber):
            close_transcriber()
        try:
            recorder = self.mic_audio_recorder
            self.mic_audio_recorder = None
            self._requestRecorderStop(recorder, resume_first=True)

            thread = self.mic_print_transcript
            self._requestTranscriptThreadStop(thread)
            if self.mic_print_transcript is thread:
                self.mic_print_transcript = None
        finally:
            if transition_started:
                try:
                    self._stopDetachedSourcePipeline(*detached_pipeline)
                finally:
                    self._endSourcePipelineTransition(PipelineSource.MIC)

        retired_generation = detached_pipeline[1]
        if retired_generation is None:
            retired_generation = self.getSourcePipelineGeneration(
                PipelineSource.MIC
            )
        if retired_generation is not None:
            self.invalidateOscMessageGeneration(retired_generation)
        self._clearPendingCaptureReady(PipelineSource.MIC)

        whisper_runtime_lease = self.mic_whisper_runtime_lease
        close_error = None
        try:
            self._closeWhisperRuntimeLease(whisper_runtime_lease)
        except Exception as error:
            close_error = error
        else:
            if self.mic_whisper_runtime_lease is whisper_runtime_lease:
                self.mic_whisper_runtime_lease = None
        finally:
            with self._source_session_lock:
                session = self._source_transcription_sessions.get(
                    PipelineSource.MIC
                )
                if session is not None and session.get("worker") is thread:
                    self._source_transcription_sessions.pop(
                        PipelineSource.MIC,
                        None,
                    )
                    self._source_heartbeat_timestamps.pop(
                        PipelineSource.MIC,
                        None,
                    )
            self.mic_transcriber = None
            self.mic_audio_queue = None
            self.mic_transcript_stop_event = None
        if close_error is not None:
            raise close_error
        # if isinstance(self.mic_get_energy, threadFnc):
        #     self.mic_get_energy.stop()
        #     self.mic_get_energy = None

    def startCheckMicEnergy(self, fnc:Optional[Callable[[float], None]]=None) -> None:
        self.ensure_initialized()
        # fnc may be None or a callable. Use cast after checking for None to satisfy type checker.
        if fnc is not None:
            self.check_mic_energy_fnc = cast(Callable[[float], None], fnc)

        mic_host_name = config.SELECTED_MIC_HOST
        mic_device_name = config.SELECTED_MIC_DEVICE

        mic_device_list = device_manager.getMicDevices().get(mic_host_name, [{"name": "NoDevice"}])
        selected_mic_device = [device for device in mic_device_list if device["name"] == mic_device_name]

        if len(selected_mic_device) == 0 or mic_device_name == "NoDevice":
            self.check_mic_energy_fnc(False)
        else:
            def sendMicEnergy():
                if mic_energy_queue.empty() is False:
                    energy = mic_energy_queue.get()
                    try:
                        self.check_mic_energy_fnc(energy)
                    except Exception:
                        errorLogging()
                sleep(0.01)

            mic_energy_queue: Queue = Queue()
            mic_device = selected_mic_device[0]
            try:
                self.mic_energy_recorder = SelectedMicEnergyRecorder(mic_device)
                self.mic_energy_recorder.recordIntoQueue(mic_energy_queue)
                self.mic_energy_plot_progressbar = threadFnc(sendMicEnergy)
                self.mic_energy_plot_progressbar.daemon = True
                self.mic_energy_plot_progressbar.start()
            except Exception:
                try:
                    self.stopCheckMicEnergy()
                except Exception:
                    errorLogging()
                raise

    def stopCheckMicEnergy(self):
        self.ensure_initialized()
        self._stopEnergyCheckResources(
            "mic_energy_plot_progressbar",
            "mic_energy_recorder",
            SelectedMicEnergyRecorder,
        )

    def startSpeakerTranscript(
        self,
        fnc: Optional[Callable[[dict], None]] = None,
        generation: Optional[int] = None,
    ) -> bool:
        self.ensure_initialized()
        if (
            isinstance(self.speaker_print_transcript, threadFnc)
            or isinstance(
                self.speaker_audio_recorder,
                SelectedSpeakerEnergyAndAudioRecorder,
            )
            or isinstance(
                self.speaker_audio_recorder,
                SelectedSpeakerBingRealtimeRecorder,
            )
            or self.speaker_whisper_runtime_lease is not None
        ):
            self.stopSpeakerTranscript(stop_pipeline=False)
        try:
            return self._startSpeakerTranscript(fnc, generation=generation)
        except Exception:
            try:
                self.stopSpeakerTranscript(stop_pipeline=False)
            except Exception:
                errorLogging()
            raise

    def validateSpeakerTranscriptDevice(self) -> dict:
        """Return the selected speaker or fail before source workers start."""
        self.ensure_initialized()
        speaker_device_name = config.SELECTED_SPEAKER_DEVICE
        speaker_device_list = device_manager.getSpeakerDevices()
        selected_speaker_device = [
            device
            for device in speaker_device_list
            if device["name"] == speaker_device_name
        ]
        if (
            len(selected_speaker_device) == 0
            or speaker_device_name == "NoDevice"
        ):
            raise DeviceUnavailableError(ErrorCode.DEVICE_NO_SPEAKER)
        return selected_speaker_device[0]

    def _startSpeakerTranscript(
        self,
        fnc: Optional[Callable[[dict], None]] = None,
        generation: Optional[int] = None,
    ) -> bool:
        self.ensure_initialized()
        if config.ENABLE_TRANSCRIPTION_RECEIVE is False:
            return False
        if generation is None:
            generation = self.getSourcePipelineGeneration(PipelineSource.SPEAKER)
        if generation is None:
            generation = self.nextSourcePipelineGeneration(PipelineSource.SPEAKER)
        speaker_device = self.validateSpeakerTranscriptDevice()
        if speaker_device is not None:
            transcription_engine, transcription_device, transcription_compute_type = self._sourceTranscriptionRuntimeSettings(
                PipelineSource.SPEAKER
            )
            if transcription_engine == "Bing":
                speaker_audio_queue = None
            else:
                speaker_audio_queue = _MetricAudioQueue(
                    PipelineSource.SPEAKER,
                    self._emitTranscriptionLifecycleMetric,
                    preserve_pending_audio=transcription_engine in (
                        "Whisper", "Whisper Thai"
                    ),
                )
            self.speaker_audio_queue = speaker_audio_queue
            record_timeout = config.SPEAKER_RECORD_TIMEOUT
            phrase_timeout = config.SPEAKER_PHRASE_TIMEOUT
            if record_timeout > phrase_timeout:
                record_timeout = phrase_timeout
            phrase_mode = config.SPEAKER_PHRASE_MODE

            if transcription_engine == "Bing":
                def recorder_factory():
                    return SelectedSpeakerBingRealtimeRecorder(
                        device=speaker_device,
                        energy_threshold=config.SPEAKER_THRESHOLD,
                        dynamic_energy_threshold=config.SPEAKER_AUTOMATIC_THRESHOLD,
                    )
            else:
                def recorder_factory():
                    return SelectedSpeakerEnergyAndAudioRecorder(
                        device=speaker_device,
                        energy_threshold=config.SPEAKER_THRESHOLD,
                        dynamic_energy_threshold=config.SPEAKER_AUTOMATIC_THRESHOLD,
                        phrase_time_limit=record_timeout,
                        phrase_timeout=phrase_timeout,
                        record_timeout=record_timeout,
                        phrase_mode=phrase_mode,
                    )

            try:
                self.speaker_audio_recorder = recorder_factory()
            except Exception:
                self._emitTranscriptionLifecycleMetric(
                    PipelineSource.SPEAKER,
                    stage="capture",
                    outcome="error",
                    error_code="recorder_construction_failed",
                )
                raise
            capture_ready_event = Event()
            self._registerPendingCaptureReady(
                PipelineSource.SPEAKER,
                generation,
                capture_ready_event,
            )
            # Bing owns direct frame streaming; other engines retain the
            # existing phrase-based recorder and queue.
            if transcription_engine != "Bing":
                self._recordIntoTranscriptionQueue(
                    self.speaker_audio_recorder,
                    PipelineSource.SPEAKER,
                    generation,
                    speaker_audio_queue,
                )
            self._emitTranscriptionLifecycleMetric(
                PipelineSource.SPEAKER,
                stage="capture",
                outcome="running",
            )
            whisper_runtime_lease = None
            try:
                transcription_profile = self._sourceTranscriptionProfile(PipelineSource.SPEAKER)
                transcription_models = transcription_profile["models"]
                whisper_cloud_api_key = resolve_whisper_cloud_api_key(
                    getattr(config, "AUTH_KEYS", {}),
                    getattr(config, "USE_SPLIT_GROQ_API_KEY", False),
                )
                whisper_runtime_lease = self._acquireWhisperRuntimeLease(PipelineSource.SPEAKER)
                self.speaker_whisper_runtime_lease = whisper_runtime_lease
                bing_locale_sync = lambda: None
                if transcription_engine == "Bing":
                    self.speaker_transcriber, bing_locale_sync = self._makeBingStreamingSession(
                        PipelineSource.SPEAKER,
                        generation,
                        self.speaker_audio_recorder,
                        fnc,
                    )
                    self.speaker_transcriber.start()
                    self._emitBingDirectStreamingStatus(PipelineSource.SPEAKER)
                else:
                    self.speaker_transcriber = AudioTranscriber(
                        speaker=True,
                        source=self.speaker_audio_recorder.source,
                        # Auto: every VAD segment is already a whole phrase.
                        phrase_timeout=0 if phrase_mode == "auto" else phrase_timeout,
                        max_phrases=config.SPEAKER_MAX_PHRASES,
                        transcription_engine=transcription_engine,
                        root=config.PATH_DATA,
                        whisper_weight_type=transcription_models.get(
                            transcription_engine,
                            transcription_models["Whisper"],
                        ),
                        vosk_weight_type=transcription_models["Vosk"],
                        parakeet_weight_type=transcription_models["Parakeet"],
                        sensevoice_weight_type=transcription_models["SenseVoice"],
                        whisper_cloud_model=transcription_models.get(
                            "Whisper Cloud",
                            getattr(config, "SELECTED_WHISPER_CLOUD_MODEL", "whisper-large-v3-turbo"),
                        ),
                        groq_api_key=whisper_cloud_api_key,
                        device=transcription_device["device"],
                        device_index=transcription_device["device_index"],
                        compute_type=transcription_compute_type,
                        pipeline_context=self._makeTranscriberPipelineContext(
                            PipelineSource.SPEAKER,
                            whisper_runtime_lease,
                            generation,
                        ),
                    )
            except Exception:
                raise

            if config.ENABLE_TRANSCRIPTION_RECEIVE is False:
                self.stopSpeakerTranscript(stop_pipeline=False)
                return False

            transcriber = self.speaker_transcriber
            stop_event = Event()
            self.speaker_transcript_stop_event = stop_event
            heartbeat_at = monotonic()
            with self._source_session_lock:
                self._source_heartbeat_timestamps[PipelineSource.SPEAKER] = heartbeat_at
                self._source_transcription_sessions[PipelineSource.SPEAKER] = {
                    "generation": generation,
                    "callback": fnc,
                    "audio_queue": speaker_audio_queue,
                    "recorder": self.speaker_audio_recorder,
                    "recorder_factory": recorder_factory,
                    "transcriber": transcriber,
                    "worker": None,
                    "lease": whisper_runtime_lease,
                    "stop_event": stop_event,
                    "heartbeat_at": heartbeat_at,
                    "capture_ready_event": capture_ready_event,
                }
                pending_capture = self._source_pending_capture_ready.get(
                    PipelineSource.SPEAKER
                )
                if (
                    pending_capture is not None
                    and pending_capture[0] == generation
                    and pending_capture[1] is capture_ready_event
                ):
                    self._source_pending_capture_ready.pop(
                        PipelineSource.SPEAKER,
                        None,
                    )
            stall_seconds = max(
                TRANSCRIPT_STALL_RESTART_SECONDS,
                float(record_timeout) * 4.0,
                float(phrase_timeout) * 4.0,
            )

            def sendSpeakerTranscript():
                if stop_event.is_set():
                    return
                consumed_count = 0

                def on_audio_consumed():
                    nonlocal consumed_count
                    consumed_count += 1
                    if speaker_audio_queue is not None:
                        speaker_audio_queue.start_processing()

                try:
                    if isinstance(transcriber, BingStreamingSession):
                        bing_locale_sync()
                        sleep(0.05)
                        return
                    selected_target_languages = config.SELECTED_TARGET_LANGUAGES[config.SELECTED_TAB_NO]
                    languages, countries = _runtimeTranscriptionLanguageLists(
                        transcription_engine,
                        selected_target_languages,
                        "received",
                    )
                    if isinstance(transcriber, AudioTranscriber) is True:
                        res = transcriber.transcribeAudioQueue(
                            speaker_audio_queue,
                            languages,
                            countries,
                            config.SPEAKER_AVG_LOGPROB,
                            config.SPEAKER_NO_SPEECH_PROB,
                            config.SPEAKER_NO_REPEAT_NGRAM_SIZE,
                            config.SPEAKER_VAD_FILTER,
                            config.SPEAKER_VAD_PARAMETERS,
                            on_audio_consumed=on_audio_consumed,
                        )
                        if (
                            res
                            and not stop_event.is_set()
                            and self.isSourcePipelineGenerationCurrent(
                                PipelineSource.SPEAKER,
                                generation,
                            )
                        ):
                            result = transcriber.getTranscript()
                            if callable(fnc):
                                fnc(result)
                except Exception:
                    errorLogging()
                finally:
                    if speaker_audio_queue is not None:
                        for _ in range(consumed_count):
                            speaker_audio_queue.finish_processing()

            def endSpeakerTranscript():
                stop_event.set()
                close_transcriber = getattr(transcriber, "close", None)
                if callable(close_transcriber):
                    close_transcriber()
                if speaker_audio_queue is not None:
                    speaker_audio_queue.drain()
                # while not speaker_energy_queue.empty():
                #     speaker_energy_queue.get()
                if self.speaker_audio_queue is speaker_audio_queue:
                    self.speaker_audio_queue = None
                if self.speaker_transcriber is transcriber:
                    self.speaker_transcriber = None
                if self.speaker_transcript_stop_event is stop_event:
                    self.speaker_transcript_stop_event = None
                gc.collect()

            # def sendSpeakerEnergy():
            #     if speaker_energy_queue.empty() is False:
            #         energy = speaker_energy_queue.get()
            #         # print("speaker energy:", energy)
            #         try:
            #             fnc(energy)
            #         except Exception:
            #             pass
            #     sleep(0.01)

            self.speaker_print_transcript = threadFnc(sendSpeakerTranscript, end_fnc=endSpeakerTranscript)
            self.speaker_print_transcript.daemon = True
            self.speaker_print_transcript.start()
            with self._source_session_lock:
                session = self._source_transcription_sessions.get(
                    PipelineSource.SPEAKER
                )
                if session is not None and session["generation"] == generation:
                    session["worker"] = self.speaker_print_transcript

            self._startTranscriptStallWatchdog(
                "Speaker",
                stop_event,
                {
                    "source": PipelineSource.SPEAKER,
                    "generation": generation,
                },
                stall_seconds,
                lambda: self.restartRecorder(
                    PipelineSource.SPEAKER,
                    generation,
                ),
            )

            # self.speaker_get_energy = threadFnc(sendSpeakerEnergy)
            # self.speaker_get_energy.daemon = True
            # self.speaker_get_energy.start()
            return True

    def stopSpeakerTranscript(self, stop_pipeline: bool = True):
        self.ensure_initialized()
        self._ensureTranscriptionLifecycleState()
        detached_pipeline = (None, None)
        transition_started = False
        if stop_pipeline:
            self._beginSourcePipelineTransition(PipelineSource.SPEAKER)
            transition_started = True
            try:
                detached_pipeline = self._detachSourcePipeline(
                    PipelineSource.SPEAKER
                )
            except Exception:
                self._endSourcePipelineTransition(PipelineSource.SPEAKER)
                raise

        stop_event = self.speaker_transcript_stop_event
        if hasattr(stop_event, "set"):
            stop_event.set()
        audio_queue = self.speaker_audio_queue
        if hasattr(audio_queue, "close"):
            audio_queue.close()
        close_transcriber = getattr(self.speaker_transcriber, "close", None)
        if callable(close_transcriber):
            close_transcriber()
        try:
            recorder = self.speaker_audio_recorder
            self.speaker_audio_recorder = None
            self._requestRecorderStop(recorder, resume_first=True)

            thread = self.speaker_print_transcript
            self._requestTranscriptThreadStop(thread)
            if self.speaker_print_transcript is thread:
                self.speaker_print_transcript = None
        finally:
            if transition_started:
                try:
                    self._stopDetachedSourcePipeline(*detached_pipeline)
                finally:
                    self._endSourcePipelineTransition(PipelineSource.SPEAKER)

        retired_generation = detached_pipeline[1]
        if retired_generation is None:
            retired_generation = self.getSourcePipelineGeneration(
                PipelineSource.SPEAKER
            )
        if retired_generation is not None:
            self.invalidateOscMessageGeneration(retired_generation)
        self._clearPendingCaptureReady(PipelineSource.SPEAKER)

        whisper_runtime_lease = self.speaker_whisper_runtime_lease
        close_error = None
        try:
            self._closeWhisperRuntimeLease(whisper_runtime_lease)
        except Exception as error:
            close_error = error
        else:
            if self.speaker_whisper_runtime_lease is whisper_runtime_lease:
                self.speaker_whisper_runtime_lease = None
        finally:
            with self._source_session_lock:
                session = self._source_transcription_sessions.get(
                    PipelineSource.SPEAKER
                )
                if session is not None and session.get("worker") is thread:
                    self._source_transcription_sessions.pop(
                        PipelineSource.SPEAKER,
                        None,
                    )
                    self._source_heartbeat_timestamps.pop(
                        PipelineSource.SPEAKER,
                        None,
                    )
            self.speaker_transcriber = None
            self.speaker_audio_queue = None
            self.speaker_transcript_stop_event = None
        if close_error is not None:
            raise close_error
        # if isinstance(self.speaker_get_energy, threadFnc):
        #     self.speaker_get_energy.stop()
        #     self.speaker_get_energy = None

    def startCheckSpeakerEnergy(self, fnc:Optional[Callable[[float], None]]=None) -> None:
        self.ensure_initialized()
        # Accept None as default and assign safely with cast after None-check
        if fnc is not None:
            self.check_speaker_energy_fnc = cast(Callable[[float], None], fnc)

        speaker_device_name = config.SELECTED_SPEAKER_DEVICE
        speaker_device_list = device_manager.getSpeakerDevices()
        selected_speaker_device = [device for device in speaker_device_list if device["name"] == speaker_device_name]

        if len(selected_speaker_device) == 0 or speaker_device_name == "NoDevice":
            self.check_speaker_energy_fnc(False)
        else:
            def sendSpeakerEnergy():
                if not speaker_energy_queue.empty():
                    energy = speaker_energy_queue.get()
                    try:
                        self.check_speaker_energy_fnc(energy)
                    except Exception:
                        errorLogging()
                sleep(0.01)

            speaker_energy_queue: Queue = Queue()
            speaker_device = selected_speaker_device[0]
            try:
                self.speaker_energy_recorder = SelectedSpeakerEnergyRecorder(speaker_device)
                self.speaker_energy_recorder.recordIntoQueue(speaker_energy_queue)
                self.speaker_energy_plot_progressbar = threadFnc(sendSpeakerEnergy)
                self.speaker_energy_plot_progressbar.daemon = True
                self.speaker_energy_plot_progressbar.start()
            except Exception:
                try:
                    self.stopCheckSpeakerEnergy()
                except Exception:
                    errorLogging()
                raise

    def stopCheckSpeakerEnergy(self):
        self.ensure_initialized()
        self._stopEnergyCheckResources(
            "speaker_energy_plot_progressbar",
            "speaker_energy_recorder",
            SelectedSpeakerEnergyRecorder,
        )

    def _stopEnergyCheckResources(
        self,
        thread_attribute: str,
        recorder_attribute: str,
        recorder_type,
    ) -> None:
        """Detach and stop one energy monitor, preserving the first error."""
        progress_thread = getattr(self, thread_attribute, None)
        recorder = getattr(self, recorder_attribute, None)
        setattr(self, thread_attribute, None)
        setattr(self, recorder_attribute, None)

        first_error = None
        if isinstance(progress_thread, threadFnc):
            try:
                progress_thread.stop()
            except Exception as error:
                first_error = error
            try:
                progress_thread.join()
            except Exception as error:
                if first_error is None:
                    first_error = error

        if isinstance(recorder, recorder_type):
            try:
                recorder.resume()
            except Exception as error:
                if first_error is None:
                    first_error = error
            try:
                recorder.stop()
            except Exception as error:
                if first_error is None:
                    first_error = error

        if first_error is not None:
            raise first_error

    @staticmethod
    def _overlayTargetLanguageList(
        target_language: Optional[dict],
        translation_target_slots: Optional[list[str]] = None,
    ) -> list:
        if not isinstance(target_language, dict):
            return []
        if translation_target_slots is not None:
            target_items = (
                target_language.get(str(slot)) for slot in translation_target_slots
            )
        else:
            target_items = target_language.values()
        return [
            data.get("language")
            for data in target_items
            if isinstance(data, dict) and data.get("enable") is True
        ]

    def createOverlayImageSmallLog(
        self,
        message: Optional[str],
        your_language: Optional[str],
        translation: list,
        target_language: Optional[dict],
        transliteration_message: Optional[dict] = None,
        transliteration_translation: Optional[list] = None,
        translation_target_slots: Optional[list[str]] = None,
    ) -> object:
        self.ensure_initialized()
        target_language_list = self._overlayTargetLanguageList(
            target_language,
            translation_target_slots,
        )

        # 翻訳行ルビ (任意) が指定されていれば渡す。後方互換のため None / 不正型は空リストに。
        if not isinstance(transliteration_message, list):
            transliteration_message = []
        if not isinstance(transliteration_translation, list):
            transliteration_translation = [[] for _ in translation]

        return self.overlay_image.createOverlayImageSmallLog(
            message,
            your_language,
            translation,
            target_language_list,
            transliteration_message=transliteration_message,
            transliteration_translation=transliteration_translation,
            accent_color=config.OVERLAY_SMALL_LOG_SETTINGS.get("accent_color", "theme-neon-cyan"),
            background_mode=config.OVERLAY_SMALL_LOG_SETTINGS.get("background_mode", "transparent_black"),
            message_text_scale=config.OVERLAY_SMALL_LOG_SETTINGS.get("message_text_scale", 1.0),
            color_palette=config.OVERLAY_COLOR_PALETTE,
            overlay_style=normalize_overlay_settings(config.OVERLAY_SMALL_LOG_SETTINGS, "small"),
        )

    def createOverlayImageSmallMessage(self, message):
        self.ensure_initialized()
        ui_language = config.UI_LANGUAGE
        convert_languages = {
            "en": "Default",
            "jp": "Japanese",
            "ko":"Korean",
            "zh-Hans":"Chinese Simplified",
            "zh-Hant":"Chinese Traditional",
        }
        language = convert_languages.get(ui_language, "Default")
        return self.overlay_image.createOverlayImageSmallLog(
            message,
            language,
            accent_color=config.OVERLAY_SMALL_LOG_SETTINGS.get("accent_color", "theme-neon-cyan"),
            background_mode=config.OVERLAY_SMALL_LOG_SETTINGS.get("background_mode", "transparent_black"),
            message_text_scale=config.OVERLAY_SMALL_LOG_SETTINGS.get("message_text_scale", 1.0),
            color_palette=config.OVERLAY_COLOR_PALETTE,
            overlay_style=normalize_overlay_settings(config.OVERLAY_SMALL_LOG_SETTINGS, "small"),
        )

    def clearOverlayImageSmallLog(self):
        self.ensure_initialized()
        self.overlay.clearImage("small")

    def updateOverlaySmallLog(self, img):
        self.ensure_initialized()
        self.overlay.updateImage(img, "small")

    def updateOverlaySmallLogSettings(self):
        self.ensure_initialized()
        size = "small"

        if (self.overlay.settings[size]["x_pos"] != config.OVERLAY_SMALL_LOG_SETTINGS["x_pos"] or
            self.overlay.settings[size]["y_pos"] != config.OVERLAY_SMALL_LOG_SETTINGS["y_pos"] or
            self.overlay.settings[size]["z_pos"] != config.OVERLAY_SMALL_LOG_SETTINGS["z_pos"] or
            self.overlay.settings[size]["x_rotation"] != config.OVERLAY_SMALL_LOG_SETTINGS["x_rotation"] or
            self.overlay.settings[size]["y_rotation"] != config.OVERLAY_SMALL_LOG_SETTINGS["y_rotation"] or
            self.overlay.settings[size]["z_rotation"] != config.OVERLAY_SMALL_LOG_SETTINGS["z_rotation"] or
            self.overlay.settings[size]["tracker"] != config.OVERLAY_SMALL_LOG_SETTINGS["tracker"]):
            self.overlay.updatePosition(
                config.OVERLAY_SMALL_LOG_SETTINGS["x_pos"],
                config.OVERLAY_SMALL_LOG_SETTINGS["y_pos"],
                config.OVERLAY_SMALL_LOG_SETTINGS["z_pos"],
                config.OVERLAY_SMALL_LOG_SETTINGS["x_rotation"],
                config.OVERLAY_SMALL_LOG_SETTINGS["y_rotation"],
                config.OVERLAY_SMALL_LOG_SETTINGS["z_rotation"],
                config.OVERLAY_SMALL_LOG_SETTINGS["tracker"],
                size,
            )
        if (self.overlay.settings[size]["display_duration"] != config.OVERLAY_SMALL_LOG_SETTINGS["display_duration"]):
            self.overlay.updateDisplayDuration(config.OVERLAY_SMALL_LOG_SETTINGS["display_duration"], size)
        if (self.overlay.settings[size]["fadeout_duration"] != config.OVERLAY_SMALL_LOG_SETTINGS["fadeout_duration"]):
            self.overlay.updateFadeoutDuration(config.OVERLAY_SMALL_LOG_SETTINGS["fadeout_duration"], size)
        if (self.overlay.settings[size]["opacity"] != config.OVERLAY_SMALL_LOG_SETTINGS["opacity"]):
            self.overlay.updateOpacity(config.OVERLAY_SMALL_LOG_SETTINGS["opacity"], size, True)
        if (self.overlay.settings[size]["ui_scaling"] != config.OVERLAY_SMALL_LOG_SETTINGS["ui_scaling"]):
            self.overlay.updateUiScaling(config.OVERLAY_SMALL_LOG_SETTINGS["ui_scaling"], size)

    def createOverlayImageLargeLog(
        self,
        message_type: str,
        message: Optional[str],
        your_language: Optional[str],
        translation: list,
        target_language: Optional[dict] = None,
        transliteration_message: Optional[list] = None,
        transliteration_translation: Optional[list] = None,
        translation_target_slots: Optional[list[str]] = None,
    ) -> object:
        self.ensure_initialized()
        target_language_list = self._overlayTargetLanguageList(
            target_language,
            translation_target_slots,
        )
        newest_first = config.OVERLAY_LARGE_LOG_SETTINGS.get("log_order") == "newest_first"
        return self.overlay_image.createOverlayImageLargeLog(
            message_type,
            message,
            your_language,
            translation,
            target_language_list,
            transliteration_message,
            transliteration_translation,
            newest_first=newest_first,
            accent_color=config.OVERLAY_LARGE_LOG_SETTINGS.get("accent_color", "theme-neon-cyan"),
            background_mode=config.OVERLAY_LARGE_LOG_SETTINGS.get("background_mode", "transparent_black"),
            message_text_scale=config.OVERLAY_LARGE_LOG_SETTINGS.get("message_text_scale", 1.0),
            color_palette=config.OVERLAY_COLOR_PALETTE,
            overlay_style=normalize_overlay_settings(config.OVERLAY_LARGE_LOG_SETTINGS, "large"),
        )

    def createOverlayImageLargeMessage(self, message):
        self.ensure_initialized()
        ui_language = config.UI_LANGUAGE
        convert_languages = {
            "en": "Default",
            "jp": "Japanese",
            "ko":"Korean",
            "zh-Hans":"Chinese Simplified",
            "zh-Hant":"Chinese Traditional",
        }
        language = convert_languages.get(ui_language, "Default")
        overlay_image = OverlayImage(config.PATH_LOCAL)
        accent_color = config.OVERLAY_LARGE_LOG_SETTINGS.get("accent_color", "theme-neon-cyan")
        background_mode = config.OVERLAY_LARGE_LOG_SETTINGS.get("background_mode", "transparent_black")
        message_text_scale = config.OVERLAY_LARGE_LOG_SETTINGS.get("message_text_scale", 1.0)
        overlay_style = normalize_overlay_settings(config.OVERLAY_LARGE_LOG_SETTINGS, "large")

        for _ in range(2):
            overlay_image.createOverlayImageLargeLog("send", message, language, newest_first=config.OVERLAY_LARGE_LOG_SETTINGS.get("log_order") == "newest_first", accent_color=accent_color, background_mode=background_mode, message_text_scale=message_text_scale, color_palette=config.OVERLAY_COLOR_PALETTE, overlay_style=overlay_style)
            overlay_image.createOverlayImageLargeLog("receive", message, language, newest_first=config.OVERLAY_LARGE_LOG_SETTINGS.get("log_order") == "newest_first", accent_color=accent_color, background_mode=background_mode, message_text_scale=message_text_scale, color_palette=config.OVERLAY_COLOR_PALETTE, overlay_style=overlay_style)
        return overlay_image.createOverlayImageLargeLog("send", message, language, newest_first=config.OVERLAY_LARGE_LOG_SETTINGS.get("log_order") == "newest_first", accent_color=accent_color, background_mode=background_mode, message_text_scale=message_text_scale, color_palette=config.OVERLAY_COLOR_PALETTE, overlay_style=overlay_style)

    def clearOverlayImageLargeLog(self):
        self.ensure_initialized()
        self.overlay.clearImage("large")

    def updateOverlayLargeLog(self, img):
        self.ensure_initialized()
        self.overlay.updateImage(img, "large")

    def updateOverlayLargeLogSettings(self):
        self.ensure_initialized()
        size = "large"
        if (self.overlay.settings[size]["x_pos"] != config.OVERLAY_LARGE_LOG_SETTINGS["x_pos"] or
            self.overlay.settings[size]["y_pos"] != config.OVERLAY_LARGE_LOG_SETTINGS["y_pos"] or
            self.overlay.settings[size]["z_pos"] != config.OVERLAY_LARGE_LOG_SETTINGS["z_pos"] or
            self.overlay.settings[size]["x_rotation"] != config.OVERLAY_LARGE_LOG_SETTINGS["x_rotation"] or
            self.overlay.settings[size]["y_rotation"] != config.OVERLAY_LARGE_LOG_SETTINGS["y_rotation"] or
            self.overlay.settings[size]["z_rotation"] != config.OVERLAY_LARGE_LOG_SETTINGS["z_rotation"] or
            self.overlay.settings[size]["tracker"] != config.OVERLAY_LARGE_LOG_SETTINGS["tracker"]):
            self.overlay.updatePosition(
                config.OVERLAY_LARGE_LOG_SETTINGS["x_pos"],
                config.OVERLAY_LARGE_LOG_SETTINGS["y_pos"],
                config.OVERLAY_LARGE_LOG_SETTINGS["z_pos"],
                config.OVERLAY_LARGE_LOG_SETTINGS["x_rotation"],
                config.OVERLAY_LARGE_LOG_SETTINGS["y_rotation"],
                config.OVERLAY_LARGE_LOG_SETTINGS["z_rotation"],
                config.OVERLAY_LARGE_LOG_SETTINGS["tracker"],
                size,
            )
        if (self.overlay.settings[size]["display_duration"] != config.OVERLAY_LARGE_LOG_SETTINGS["display_duration"]):
            self.overlay.updateDisplayDuration(config.OVERLAY_LARGE_LOG_SETTINGS["display_duration"], size)
        if (self.overlay.settings[size]["fadeout_duration"] != config.OVERLAY_LARGE_LOG_SETTINGS["fadeout_duration"]):
            self.overlay.updateFadeoutDuration(config.OVERLAY_LARGE_LOG_SETTINGS["fadeout_duration"], size)
        if (self.overlay.settings[size]["opacity"] != config.OVERLAY_LARGE_LOG_SETTINGS["opacity"]):
            self.overlay.updateOpacity(config.OVERLAY_LARGE_LOG_SETTINGS["opacity"], size, True)
        if (self.overlay.settings[size]["ui_scaling"] != config.OVERLAY_LARGE_LOG_SETTINGS["ui_scaling"]):
            self.overlay.updateUiScaling(config.OVERLAY_LARGE_LOG_SETTINGS["ui_scaling"] * 0.25, size)

    def startOverlay(self):
        self.ensure_initialized()
        self.overlay.startOverlay()

    def shutdownOverlay(self):
        self.ensure_initialized()
        self.overlay.shutdownOverlay()

    def startWatchdog(self):
        self.ensure_initialized()
        self.th_watchdog = threadFnc(self.watchdog.start)
        self.th_watchdog.daemon = True
        self.th_watchdog.start()

    def feedWatchdog(self):
        self.ensure_initialized()
        self.watchdog.feed()

    def setWatchdogCallback(self, callback):
        self.ensure_initialized()
        self.watchdog.setCallback(callback)

    def stopWatchdog(self):
        self.ensure_initialized()
        if isinstance(self.th_watchdog, threadFnc):
            self.th_watchdog.stop()
            self.th_watchdog.join()
            self.th_watchdog = None

    def message_handler(websocket, message):
        """WebSocketメッセージ受信時の処理"""
        pass

    def startWebSocketServer(self, host, port):
        """WebSocketサーバーを起動し、別スレッドで実行する"""
        self.ensure_initialized()
        if self.websocket_server_alive is True:
            # サーバーが既に起動している場合は何もしない
            return

        self.websocket_server_loop = True
        self.websocket_server_alive = False  # 初期状態を明示

        async def WebSocketServerMain():
            try:
                self.websocket_server = WebSocketServer(
                    host=host,
                    port=port,
                    token=config.WEBSOCKET_TOKEN,
                )
                self.websocket_server.set_message_handler(self.message_handler)
                self.websocket_server.start()
                self.websocket_server_alive = True

                # イベントループが終了するまで待機
                while self.websocket_server_loop:
                    # self.websocket_server.send("Server is running...")
                    await asyncio.sleep(0.5)  # 応答性向上のため間隔短縮

            except Exception:
                errorLogging()
                # 具体的なエラー内容をログに残す場合
                # self.logger.error(f"WebSocket server error: {str(e)}")
            finally:
                # 確実にサーバーを停止
                if hasattr(self, 'websocket_server') and self.websocket_server:
                    self.websocket_server.stop()
                self.websocket_server_alive = False

        self.th_websocket_server = Thread(target=lambda: asyncio.run(WebSocketServerMain()))
        self.th_websocket_server.daemon = True
        self.th_websocket_server.start()

    def stopWebSocketServer(self):
        """WebSocketサーバーを停止する"""
        self.ensure_initialized()
        if not hasattr(self, 'th_websocket_server') or self.th_websocket_server is None:
            return

        self.websocket_server_loop = False

        try:
            # 一定時間待機してからタイムアウト
            self.th_websocket_server.join(timeout=2.0)

            if self.th_websocket_server.is_alive():
                # タイムアウト後もスレッドが生きている場合の処理
                self.logger.warning("WebSocket server thread did not terminate properly")
        except Exception:
            errorLogging()
        finally:
            self.th_websocket_server = None
            self.websocket_server = None
            self.websocket_server_alive = False

    def checkWebSocketServerAlive(self):
        """WebSocketサーバーの稼働状態を確認する"""
        self.ensure_initialized()
        return self.websocket_server_alive

    def websocketSendMessage(self, message_dict:dict):
        """
        WebSocketサーバーから全クライアントにメッセージを送信する
        :param message_dict: 送信するメッセージの辞書
        :return: 送信成功したかどうか
        """
        self.ensure_initialized()
        if not self.websocket_server_alive or not self.websocket_server:
            return False
        try:
            message_json = json.dumps(message_dict)
            return self.websocket_server.send(message_json)
        except Exception:
            errorLogging()
            return False

    def setCopyToClipboardAndPasteFromClipboard(self, text:str) -> bool:
        self.ensure_initialized()
        try:
            if isinstance(self.clipboard, Clipboard):
                self.clipboard.copy_and_paste(text)
                return True
            else:
                return False
        except Exception:
            errorLogging()
            return False

    def telemetryInit(self, enabled: bool, app_version: str):
        """Model 内で Telemetry を初期化"""
        self.telemetry.init(enabled=enabled, app_version=app_version)

    def shutdownTranscriptionPipelines(self) -> None:
        """Stop both source pipelines, then retire every Whisper runtime.

        Recorder and pipeline callbacks already executing are cooperative
        boundaries: they cannot be force-cancelled, so shutdown waits for them.
        Google recognition itself is bounded by its configured operation timeout.
        """
        if not getattr(self, "_inited", False):
            return
        first_error = None
        for stop in (
            self.stopCheckMicEnergy,
            self.stopCheckSpeakerEnergy,
            self.stopMicTranscript,
            self.stopSpeakerTranscript,
        ):
            try:
                stop()
            except Exception as error:
                if first_error is None:
                    first_error = error
                errorLogging()
        managers = [self.whisper_runtime_manager]
        managers.extend(
            getattr(self, "_source_whisper_runtime_managers", {}).values()
        )
        seen_managers = set()
        for manager in managers:
            if id(manager) in seen_managers:
                continue
            seen_managers.add(id(manager))
            try:
                manager.shutdown()
            except Exception as error:
                if first_error is None:
                    first_error = error
                errorLogging()
        close_chatbox = getattr(
            getattr(self, "osc_handler", None),
            "closeChatboxDispatcher",
            None,
        )
        if callable(close_chatbox):
            try:
                close_chatbox()
            except Exception as error:
                if first_error is None:
                    first_error = error
                errorLogging()
        if first_error is not None:
            raise first_error

    def telemetryShutdown(self):
        """Model cleanup on application shutdown."""
        # Telemetry 終了（app_closed 送信）
        if hasattr(self, "telemetry") and self.telemetry:
            self.telemetry.shutdown()

    def telemetryTrack(self, event: str, payload: dict = None):
        """汎用テレメトリイベント送信 (Model ラッパー)"""
        if hasattr(self, "telemetry") and self.telemetry:
            self.telemetry.track(event, payload)

    def telemetryTrackCoreFeature(self, feature: str):
        """コア機能テレメトリイベント送信 (Model ラッパー)"""
        if hasattr(self, "telemetry") and self.telemetry:
            self.telemetry.track_core_feature(feature)

model = Model()

import copy
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from models.pipeline.pipeline_types import (
    FinalOutputTask,
    PipelineSource,
    TranslationAttempt,
    TranslationStatus,
    TranslationUpdate,
)
from models.translation import translation_translator
from models.translation.translation_deepseek import DeepSeekProviderError
from models.translation.translation_translator import Translator
import controller as controller_module
import model as model_module

requests = translation_translator.requests
WAIT_SECONDS = 2.0


class FakeProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.providers = []

    def translate(self, **arguments):
        self.providers.append(arguments["translator_name"])
        index = len(self.providers) - 1
        if index >= len(self.responses):
            raise AssertionError("unexpected extra provider call")
        return self.responses[index]


class BlockingContextClient:
    def __init__(self):
        self.current_context = None
        self.first_translate_entered = threading.Event()
        self.release_first_translate = threading.Event()
        self.second_context_set = threading.Event()
        self.active_calls = 0
        self.calls_overlapped = False
        self._active_lock = threading.Lock()

    def setContextHistory(self, context):
        self.current_context = context[0]["request"]
        if self.current_context == "B":
            self.second_context_set.set()

    def translate(self, message, input_lang, output_lang):
        request = self.current_context
        with self._active_lock:
            self.active_calls += 1
            if self.active_calls > 1:
                self.calls_overlapped = True
        try:
            if request == "A":
                self.first_translate_entered.set()
                self.release_first_translate.wait(timeout=2.0)
            return self.current_context
        finally:
            with self._active_lock:
                self.active_calls -= 1


class IndependentlyBlockingContextClient:
    def __init__(self, entered, release):
        self.context = None
        self.entered = entered
        self.release = release

    def setContextHistory(self, context):
        self.context = context[0]["request"]

    def translate(self, message, input_lang, output_lang):
        self.entered.set()
        self.release.wait(timeout=2.0)
        return self.context


class RecordingContextClient:
    def __init__(self):
        self.context = "unset"
        self.context_calls = []

    def setContextHistory(self, context):
        self.context_calls.append(context)
        self.context = context[0]["request"] if context else "empty"

    def translate(self, message, input_lang, output_lang):
        return self.context


class BlockingDeepSeekClient:
    def __init__(self):
        self.first_translate_entered = threading.Event()
        self.release_first_translate = threading.Event()
        self.second_translate_entered = threading.Event()
        self.active_calls = 0
        self.calls_overlapped = False
        self.calls = []
        self._active_lock = threading.Lock()

    def setContextHistory(self, _context):
        raise AssertionError("DeepSeek must not receive conversation history")

    def translate(self, message, input_lang, output_lang, timeout_seconds):
        with self._active_lock:
            self.active_calls += 1
            if self.active_calls > 1:
                self.calls_overlapped = True
        try:
            self.calls.append((message, input_lang, output_lang, timeout_seconds))
            if message == "A":
                self.first_translate_entered.set()
                self.release_first_translate.wait(WAIT_SECONDS)
            else:
                self.second_translate_entered.set()
            return message
        finally:
            with self._active_lock:
                self.active_calls -= 1


class FakeCTranslate2Tokenizer:
    def __init__(self):
        self.src_lang = None
        self.lang_code_to_token = {"en": "__en__"}

    @staticmethod
    def encode(_message):
        return [1]

    @staticmethod
    def convert_ids_to_tokens(values):
        return ["source"] if values == [1] else ["translated"]

    @staticmethod
    def convert_tokens_to_ids(_values):
        return [2]

    @staticmethod
    def decode(_values):
        return "translated"


class BlockingNativeCTranslate2Translator:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.unload_model = Mock()

    def translate_batch(self, *_args, **_kwargs):
        self.entered.set()
        self.release.wait(WAIT_SECONDS)
        return [SimpleNamespace(hypotheses=[["__en__", "translated"]])]


class RacingCTranslate2Tokenizer:
    def __init__(self):
        self._src_lang = None
        self.lang_code_to_token = {"en": "__en__"}
        self.first_encode_entered = threading.Event()
        self.release_first_encode = threading.Event()

    @property
    def src_lang(self):
        return self._src_lang

    @src_lang.setter
    def src_lang(self, value):
        self._src_lang = value

    def encode(self, message):
        if message == "first":
            self.first_encode_entered.set()
            self.release_first_encode.wait(WAIT_SECONDS)
        return [f"{self.src_lang}:{message}"]

    @staticmethod
    def convert_ids_to_tokens(values):
        return list(values)

    @staticmethod
    def convert_tokens_to_ids(values):
        return list(values)

    @staticmethod
    def decode(_values):
        return "translated"


class RecordingNativeCTranslate2Translator:
    def __init__(self):
        self.sources = []
        self.lock = threading.Lock()

    def translate_batch(self, sources, **_kwargs):
        with self.lock:
            self.sources.append(tuple(sources[0]))
        return [SimpleNamespace(hypotheses=[["__en__", "translated"]])]


class FakeNllbTokenizer:
    def __init__(self):
        self.encode_calls = []

    def encode(self, _message, add_special_tokens=True):
        self.encode_calls.append(add_special_tokens)
        return [1, 2, 3, 4] if add_special_tokens else [1, 2]

    @staticmethod
    def convert_ids_to_tokens(values):
        return {
            (1, 2): ["▁hello", "▁world"],
            (1, 2, 3, 4): ["▁hello", "▁world", "</s>", "<unk>"],
        }[tuple(values)]

    @staticmethod
    def convert_tokens_to_ids(values):
        return list(values)

    @staticmethod
    def decode(values):
        return "".join(values)


class RecordingNllbTranslator:
    def __init__(self):
        self.sources = []
        self.target_prefixes = []

    def translate_batch(self, sources, **kwargs):
        self.sources.append(tuple(sources[0]))
        self.target_prefixes.append(kwargs["target_prefix"])
        return [SimpleNamespace(hypotheses=[["jpn_Jpan", "translated", "<unk>"]])]


class CaptureStartedPipeline:
    """Deterministic source-session boundary for controller integration tests."""

    def __init__(self, emit_initial):
        self.emit_initial = emit_initial
        self.traces = []

    def submit_trace(self, trace):
        self.traces.append(trace)
        self.emit_initial(trace)
        return True


class TranslationAttemptTests(unittest.TestCase):
    def setUp(self):
        self.translator = Translator()

    def _attempt(self, **overrides):
        arguments = {
            "translator_name": "Google",
            "weight_type": "unused",
            "source_language": "Japanese",
            "target_language": "English",
            "target_country": "United States",
            "message": "message",
            "context_history": None,
            "timeout_seconds": 5.0,
        }
        arguments.update(overrides)
        return self.translator.translateAttempt(**arguments)

    @staticmethod
    def _mark_ctranslate2_loaded(translator, native=None):
        native = native or BlockingNativeCTranslate2Translator()
        translator.ctranslate2_translator = native
        translator.ctranslate2_tokenizer = FakeCTranslate2Tokenizer()
        translator.is_loaded_ctranslate2_model = True
        return native

    def test_parallel_local_jobs_keep_source_language_attached_to_own_text(self):
        tokenizer = RacingCTranslate2Tokenizer()
        native = RecordingNativeCTranslate2Translator()
        self.translator.ctranslate2_translator = native
        self.translator.ctranslate2_tokenizer = tokenizer
        self.translator.is_loaded_ctranslate2_model = True
        results = []

        first = threading.Thread(
            target=lambda: results.append(
                self.translator.translateCTranslate2(
                    "first",
                    "ja",
                    "en",
                    "m2m100_418M-ct2-int8",
                )
            ),
            daemon=True,
        )
        second = threading.Thread(
            target=lambda: results.append(
                self.translator.translateCTranslate2(
                    "second",
                    "zh",
                    "en",
                    "m2m100_418M-ct2-int8",
                )
            ),
            daemon=True,
        )

        try:
            first.start()
            self.assertTrue(tokenizer.first_encode_entered.wait(WAIT_SECONDS))
            second.start()
            second.join(0.05)
        finally:
            tokenizer.release_first_encode.set()
            first.join(WAIT_SECONDS)
            second.join(WAIT_SECONDS)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(sorted(native.sources), [("ja:first",), ("zh:second",)])
        self.assertEqual(results, ["translated", "translated"])

    def test_nllb_uses_explicit_source_language_and_does_not_surface_unknown_tokens(self):
        tokenizer = FakeNllbTokenizer()
        native = RecordingNllbTranslator()
        self.translator.ctranslate2_translator = native
        self.translator.ctranslate2_tokenizer = tokenizer
        self.translator.is_loaded_ctranslate2_model = True

        result = self.translator.translateCTranslate2(
            "hello world",
            "eng_Latn",
            "jpn_Jpan",
            "nllb-200-distilled-600M-ct2-int8",
        )

        self.assertEqual(result, "translated")
        self.assertEqual(tokenizer.encode_calls, [False])
        self.assertEqual(
            native.sources,
            [("▁hello", "▁world", "</s>", "eng_Latn")],
        )
        self.assertEqual(native.target_prefixes, [[['jpn_Jpan']]])

    def test_unload_waits_for_active_local_inference_and_clears_references(self):
        native = self._mark_ctranslate2_loaded(
            self.translator,
            BlockingNativeCTranslate2Translator(),
        )
        result = []
        translation = threading.Thread(
            target=lambda: result.append(
                self.translator.translateCTranslate2(
                    "message",
                    "ja",
                    "en",
                    "m2m100_418M-ct2-int8",
                )
            ),
            daemon=True,
        )
        translation.start()
        self.assertTrue(native.entered.wait(WAIT_SECONDS))

        unloaded = threading.Event()
        teardown = threading.Thread(
            target=lambda: (
                self.translator.unloadCTranslate2Model(),
                unloaded.set(),
            ),
            daemon=True,
        )
        teardown.start()
        self.assertFalse(unloaded.wait(0.05))
        native.release.set()
        translation.join(WAIT_SECONDS)
        teardown.join(WAIT_SECONDS)

        self.assertFalse(translation.is_alive())
        self.assertFalse(teardown.is_alive())
        self.assertEqual(result, ["translated"])
        native.unload_model.assert_called_once_with(to_cpu=False)
        self.assertIsNone(self.translator.ctranslate2_translator)
        self.assertIsNone(self.translator.ctranslate2_tokenizer)
        self.assertFalse(self.translator.isLoadedCTranslate2Model())

    def test_unload_error_still_clears_local_model_state(self):
        native = self._mark_ctranslate2_loaded(self.translator)
        native.unload_model.side_effect = RuntimeError("unload failed")

        with patch.object(translation_translator, "errorLogging") as log_error:
            self.translator.unloadCTranslate2Model()

        log_error.assert_called_once_with()
        self.assertIsNone(self.translator.ctranslate2_translator)
        self.assertIsNone(self.translator.ctranslate2_tokenizer)
        self.assertFalse(self.translator.isLoadedCTranslate2Model())

    def test_local_attempt_is_rejected_during_lifecycle_transition(self):
        native = self._mark_ctranslate2_loaded(self.translator)
        self.translator._ctranslate2_transitioning = True

        result = self.translator.translateCTranslate2(
            "message",
            "ja",
            "en",
            "m2m100_418M-ct2-int8",
        )

        self.assertIs(result, False)
        self.assertFalse(native.entered.is_set())

    def test_model_facade_exposes_ctranslate2_unload(self):
        instance = object.__new__(model_module.Model)
        instance._inited = True
        instance.translator = Mock()

        instance.unloadTranslatorCTranslate2Model()

        instance.translator.unloadCTranslate2Model.assert_called_once_with()

    def test_google_and_bing_web_providers_receive_timeout(self):
        for provider in ("Google", "Bing"):
            with self.subTest(provider=provider):
                web_translator = Mock(return_value="translated")
                self.translator._web_translator = web_translator

                with patch.object(self.translator, "getLanguageCode", return_value=("ja", "en")):
                    result = self.translator._translate_once(
                        provider,
                        "unused",
                        "Japanese",
                        "English",
                        "United States",
                        "message",
                        None,
                        5.0,
                    )

                self.assertEqual(result, "translated")
                self.assertEqual(web_translator.call_count, 1)
                self.assertEqual(web_translator.call_args.kwargs["timeout"], 5.0)

    def test_chinese_traditional_target_is_converted_to_taiwan_script(self):
        with patch.object(self.translator, "_translate_once", return_value="软件和网络"):
            attempt = self._attempt(
                target_language="Chinese Traditional",
                target_country="Taiwan",
            )

        self.assertEqual(attempt.status, TranslationStatus.SUCCESS)
        self.assertEqual(attempt.message, "軟體和網路")

    def test_chinese_simplified_target_is_left_unchanged(self):
        with patch.object(self.translator, "_translate_once", return_value="软件和网络"):
            attempt = self._attempt(
                target_language="Chinese Simplified",
                target_country="China",
            )

        self.assertEqual(attempt.message, "软件和网络")

    def test_timeout_exceptions_are_exact_and_classified(self):
        self.assertEqual(
            translation_translator.PROVIDER_TIMEOUT_EXCEPTIONS,
            (TimeoutError, requests.exceptions.Timeout),
        )

        for timeout_exception in (TimeoutError("late"), requests.exceptions.Timeout("late")):
            with self.subTest(exception=type(timeout_exception).__name__):
                self.translator._clearProviderCooldown("Google")
                with patch.object(self.translator, "_translate_once", side_effect=timeout_exception), patch.object(
                    translation_translator, "perf_counter", side_effect=[10.0, 10.025]
                ):
                    attempt = self._attempt()

                self.assertEqual(attempt.status, TranslationStatus.TIMEOUT)
                self.assertEqual(attempt.engine, "Google")
                self.assertIsNone(attempt.message)
                self.assertEqual(attempt.duration_ms, 25)
                self.assertEqual(attempt.error_code, "provider_timeout")

    def test_repeated_google_and_bing_calls_do_not_wait_for_pacing(self):
        for provider in ("Google", "Bing"):
            with self.subTest(provider=provider):
                self.translator._provider_next_request_at.clear()
                self.translator._web_translator = Mock(
                    return_value="translated"
                )
                with (
                    patch.object(
                        self.translator,
                        "getLanguageCode",
                        return_value=("ja", "en"),
                    ),
                    patch.object(
                        translation_translator,
                        "monotonic",
                        side_effect=[100.0, 100.2],
                    ),
                    patch.object(
                        translation_translator,
                        "sleep",
                    ) as paced_sleep,
                ):
                    for _ in range(2):
                        self.translator._translate_once(
                            provider,
                            "unused",
                            "Japanese",
                            "English",
                            "United States",
                            "message",
                            None,
                            5.0,
                        )

                paced_sleep.assert_not_called()

    def test_repeated_deepl_web_calls_keep_spaced_request_slots(self):
        self.translator._web_translator = Mock(return_value="translated")
        with (
            patch.object(
                self.translator,
                "getLanguageCode",
                return_value=("ja", "en"),
            ),
            patch.object(
                translation_translator,
                "monotonic",
                side_effect=[100.0, 100.2],
            ),
            patch.object(translation_translator, "sleep") as paced_sleep,
        ):
            for _ in range(2):
                self.translator._translate_once(
                    "DeepL",
                    "unused",
                    "Japanese",
                    "English",
                    "United States",
                    "message",
                    None,
                    5.0,
                )

        paced_sleep.assert_called_once()
        self.assertAlmostEqual(
            paced_sleep.call_args.args[0],
            (
                translation_translator
                .MIN_UNAUTHENTICATED_PROVIDER_INTERVAL_SECONDS
                - 0.2
            ),
        )

    def test_bing_timeout_is_classified_through_provider_dispatch(self):
        timeout_exception = translation_translator.PROVIDER_TIMEOUT_EXCEPTIONS[1]
        self.assertIs(timeout_exception, requests.exceptions.Timeout)
        web_translator = Mock(side_effect=timeout_exception("late"))
        self.translator._web_translator = web_translator

        with patch.object(self.translator, "getLanguageCode", return_value=("ja", "en")), patch.object(
            translation_translator, "perf_counter", side_effect=[12.0, 12.01]
        ):
            attempt = self._attempt(translator_name="Bing")

        self.assertEqual(attempt.status, TranslationStatus.TIMEOUT)
        self.assertEqual(attempt.engine, "Bing")
        self.assertIsNone(attempt.message)
        self.assertEqual(attempt.error_code, "provider_timeout")
        self.assertEqual(web_translator.call_count, 1)
        self.assertEqual(web_translator.call_args.kwargs["timeout"], 5.0)

    def test_same_provider_context_and_call_are_atomic(self):
        client = BlockingContextClient()
        self.translator._web_translator = Mock()
        self.translator.plamo_client = client
        results = {}
        second_attempting = threading.Event()

        def run_attempt(request):
            if request == "B":
                second_attempting.set()
            results[request] = self._attempt(
                translator_name="Plamo_API",
                context_history=[{"request": request}],
            )

        first = threading.Thread(target=run_attempt, args=("A",), daemon=True)
        second = threading.Thread(target=run_attempt, args=("B",), daemon=True)
        with patch.object(self.translator, "getLanguageCode", return_value=("ja", "en")):
            first.start()
            self.assertTrue(client.first_translate_entered.wait(timeout=1.0))
            second.start()
            self.assertTrue(second_attempting.wait(timeout=1.0))
            second_entered_before_release = client.second_context_set.wait(timeout=0.1)
            client.release_first_translate.set()
            first.join(timeout=1.0)
            second.join(timeout=1.0)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertFalse(second_entered_before_release)
        self.assertFalse(client.calls_overlapped)
        self.assertEqual(results["A"].message, "A")
        self.assertEqual(results["B"].message, "B")

    def test_deepseek_uses_normalized_languages_without_context_history(self):
        client = Mock()
        client.translate.return_value = "translated"
        self.translator.deepseek_client = client

        with patch.object(
            self.translator,
            "getLanguageCode",
            return_value=("normalized-source", "normalized-target"),
        ):
            attempt = self._attempt(
                translator_name="DeepSeek_API",
                source_language="English",
                target_language="Japanese",
                context_history=[{"text": "previous message"}],
                timeout_seconds=4.5,
            )

        self.assertEqual(attempt.status, TranslationStatus.SUCCESS)
        self.assertEqual(attempt.message, "translated")
        client.translate.assert_called_once_with(
            "message",
            input_lang="normalized-source",
            output_lang="normalized-target",
            timeout_seconds=4.5,
        )
        client.setContextHistory.assert_not_called()

    def test_deepseek_same_provider_calls_are_locked_without_history(self):
        client = BlockingDeepSeekClient()
        self.translator.deepseek_client = client
        self.translator._web_translator = Mock()
        results = {}

        def run_attempt(message):
            results[message] = self._attempt(
                translator_name="DeepSeek_API",
                message=message,
            )

        with patch.object(self.translator, "getLanguageCode", return_value=("ja", "en")):
            first = threading.Thread(target=run_attempt, args=("A",), daemon=True)
            second = threading.Thread(target=run_attempt, args=("B",), daemon=True)
            first.start()
            self.assertTrue(client.first_translate_entered.wait(WAIT_SECONDS))
            second.start()
            self.assertFalse(client.second_translate_entered.wait(0.1))
            client.release_first_translate.set()
            first.join(WAIT_SECONDS)
            second.join(WAIT_SECONDS)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertFalse(client.calls_overlapped)
        self.assertEqual([results["A"].message, results["B"].message], ["A", "B"])

    def test_deepseek_429_enters_existing_cooldown_without_affecting_google(self):
        client = Mock()
        client.translate.side_effect = DeepSeekProviderError(
            "rate_limited",
            status_code=429,
            retry_after=12,
        )
        self.translator.deepseek_client = client
        self.translator._provider_cooldowns["Google"] = 100.0

        with patch.object(self.translator, "getLanguageCode", return_value=("ja", "en")):
            attempt = self._attempt(translator_name="DeepSeek_API")

        self.assertEqual(attempt.error_code, "provider_rate_limited")
        self.assertEqual(attempt.retry_after_seconds, 12)
        self.assertIn("DeepSeek_API", self.translator._provider_cooldowns)
        self.assertEqual(self.translator._provider_cooldowns["Google"], 100.0)

    def test_deepseek_timeout_uses_existing_timeout_quarantine(self):
        client = Mock()
        client.translate.side_effect = DeepSeekProviderError("timeout")
        self.translator.deepseek_client = client

        with patch.object(self.translator, "getLanguageCode", return_value=("ja", "en")):
            attempt = self._attempt(translator_name="DeepSeek_API")

        self.assertEqual(attempt.status, TranslationStatus.TIMEOUT)
        self.assertEqual(attempt.error_code, "provider_timeout")
        self.assertEqual(
            self.translator.getProviderCooldownSnapshot(["DeepSeek_API"])[
                "DeepSeek_API"
            ]["reason"],
            "timeout",
        )

    def test_model_facade_exposes_deepseek_client_methods(self):
        instance = object.__new__(model_module.Model)
        instance._inited = True
        instance.translator = Mock()
        instance.translator.authenticationDeepSeekAuthKey.return_value = True
        instance.translator.getDeepSeekModelList.return_value = [
            "deepseek-v4-flash",
            "deepseek-v4-pro",
        ]

        self.assertTrue(hasattr(instance, "authenticationTranslatorDeepSeekAuthKey"))
        self.assertTrue(instance.authenticationTranslatorDeepSeekAuthKey("not-a-real-secret"))
        self.assertEqual(
            instance.getTranslatorDeepSeekModelList(),
            ["deepseek-v4-flash", "deepseek-v4-pro"],
        )
        self.assertTrue(instance.setTranslatorDeepSeekModel("deepseek-v4-pro"))
        instance.updateTranslatorDeepSeekClient()

        instance.translator.authenticationDeepSeekAuthKey.assert_called_once()
        instance.translator.setDeepSeekModel.assert_called_once_with(
            model="deepseek-v4-pro"
        )
        instance.translator.updateDeepSeekClient.assert_called_once_with()

    def test_first_deepseek_auth_call_initializes_the_model_facade(self):
        instance = object.__new__(model_module.Model)
        translator = Mock()
        translator.authenticationDeepSeekAuthKey.return_value = True

        def initialize():
            instance.translator = translator

        instance.ensure_initialized = Mock(side_effect=initialize)

        self.assertTrue(
            instance.authenticationTranslatorDeepSeekAuthKey("not-a-real-secret")
        )
        instance.ensure_initialized.assert_called_once_with()
        translator.authenticationDeepSeekAuthKey.assert_called_once_with(
            "not-a-real-secret",
            root_path=model_module.config.PATH_LOCAL,
        )

    def test_same_provider_empty_context_clears_stale_history(self):
        client = RecordingContextClient()
        self.translator._web_translator = Mock()
        self.translator.plamo_client = client
        context_a = [{"request": "A"}]

        with patch.object(self.translator, "getLanguageCode", return_value=("ja", "en")):
            attempts = [
                self._attempt(translator_name="Plamo_API", context_history=context_a),
                self._attempt(translator_name="Plamo_API", context_history=[]),
                self._attempt(translator_name="Plamo_API", context_history=None),
            ]

        self.assertEqual([attempt.message for attempt in attempts], ["A", "empty", "empty"])
        self.assertEqual(client.context_calls, [context_a, [], []])

    def test_different_provider_context_calls_do_not_share_a_lock(self):
        release = threading.Event()
        plamo_entered = threading.Event()
        gemini_entered = threading.Event()
        self.translator._web_translator = Mock()
        self.translator.plamo_client = IndependentlyBlockingContextClient(plamo_entered, release)
        self.translator.gemini_client = IndependentlyBlockingContextClient(gemini_entered, release)
        results = []

        def run_attempt(provider, request):
            results.append(
                self._attempt(
                    translator_name=provider,
                    context_history=[{"request": request}],
                )
            )

        first = threading.Thread(target=run_attempt, args=("Plamo_API", "A"), daemon=True)
        second = threading.Thread(target=run_attempt, args=("Gemini_API", "B"), daemon=True)
        with patch.object(self.translator, "getLanguageCode", return_value=("ja", "en")):
            first.start()
            second.start()
            both_entered = plamo_entered.wait(timeout=1.0) and gemini_entered.wait(timeout=1.0)
            release.set()
            first.join(timeout=1.0)
            second.join(timeout=1.0)

        self.assertTrue(both_entered)
        self.assertEqual({attempt.message for attempt in results}, {"A", "B"})

    def test_duration_uses_rounded_milliseconds(self):
        with patch.object(self.translator, "_translate_once", return_value="translated"), patch.object(
            translation_translator, "perf_counter", side_effect=[3.0, 3.0016]
        ):
            attempt = self._attempt()

        self.assertEqual(attempt.duration_ms, 2)

    def test_success_returns_structured_attempt(self):
        with patch.object(self.translator, "_translate_once", return_value="translated"), patch.object(
            translation_translator, "perf_counter", side_effect=[2.0, 2.008]
        ):
            attempt = self._attempt()

        self.assertEqual(attempt.status, TranslationStatus.SUCCESS)
        self.assertEqual(attempt.engine, "Google")
        self.assertEqual(attempt.message, "translated")
        self.assertEqual(attempt.duration_ms, 8)
        self.assertIsNone(attempt.error_code)

    def test_non_timeout_error_is_logged_and_classified(self):
        with patch.object(self.translator, "_translate_once", side_effect=ValueError("bad provider")), patch.object(
            translation_translator, "errorLogging"
        ) as error_logging, patch.object(translation_translator, "perf_counter", side_effect=[4.0, 4.003]):
            attempt = self._attempt()

        error_logging.assert_called_once_with()
        self.assertEqual(attempt.status, TranslationStatus.ERROR)
        self.assertEqual(attempt.engine, "Google")
        self.assertIsNone(attempt.message)
        self.assertEqual(attempt.duration_ms, 3)
        self.assertEqual(attempt.error_code, "provider_error")

    def test_rate_limit_uses_retry_after_and_skips_calls_during_cooldown(self):
        error = requests.exceptions.HTTPError("429 Too Many Requests")
        error.response = SimpleNamespace(
            status_code=429,
            headers={"Retry-After": "12"},
        )
        with patch.object(
            self.translator,
            "_translate_once",
            side_effect=error,
        ):
            attempt = self._attempt(translator_name="Google")

        self.assertEqual(attempt.status, TranslationStatus.ERROR)
        self.assertEqual(attempt.error_code, "provider_rate_limited")
        self.assertEqual(attempt.retry_after_seconds, 12)

        with patch.object(
            self.translator,
            "_translate_once",
            return_value="must not run",
        ) as translate_once:
            cooldown_attempt = self._attempt(translator_name="Google")

        translate_once.assert_not_called()
        self.assertEqual(
            cooldown_attempt.error_code,
            "provider_rate_limited",
        )
        self.assertGreaterEqual(cooldown_attempt.retry_after_seconds, 1)

    def test_expired_cooldown_allows_next_real_message_to_probe_and_recover(self):
        self.translator._provider_cooldowns["Google"] = 50.0
        self.translator._provider_cooldown_reasons["Google"] = "rate_limited"
        self.translator._provider_rate_limit_counts["Google"] = 2

        with (
            patch.object(
                translation_translator,
                "monotonic",
                return_value=51.0,
            ),
            patch.object(
                self.translator,
                "_translate_once",
                return_value="recovered",
            ) as translate_once,
            patch.object(
                translation_translator,
                "perf_counter",
                side_effect=[10.0, 10.004],
            ),
        ):
            attempt = self._attempt(translator_name="Google")

        translate_once.assert_called_once()
        self.assertEqual(attempt.status, TranslationStatus.SUCCESS)
        self.assertEqual(attempt.message, "recovered")
        self.assertNotIn("Google", self.translator._provider_cooldowns)
        self.assertNotIn("Google", self.translator._provider_rate_limit_counts)

    def test_only_one_real_message_probes_an_expired_provider_cooldown(self):
        with patch.object(
            translation_translator,
            "monotonic",
            return_value=10.0,
        ):
            self.translator._rememberProviderCooldown("Google", 1)

        probe_entered = threading.Event()
        release_probe = threading.Event()
        provider_calls = []
        attempts = {}

        def blocked_probe(*_args, **_kwargs):
            provider_calls.append("Google")
            probe_entered.set()
            self.assertTrue(release_probe.wait(WAIT_SECONDS))
            return "recovered"

        def run_probe(name):
            attempts[name] = self._attempt(
                translator_name="Google",
                message=name,
            )

        with (
            patch.object(
                translation_translator,
                "monotonic",
                return_value=12.0,
            ),
            patch.object(
                self.translator,
                "_translate_once",
                side_effect=blocked_probe,
            ),
        ):
            first = threading.Thread(target=run_probe, args=("first",))
            first.start()
            self.assertTrue(probe_entered.wait(WAIT_SECONDS))

            second = threading.Thread(target=run_probe, args=("second",))
            second.start()
            second.join(WAIT_SECONDS)
            self.assertFalse(second.is_alive())
            release_probe.set()
            first.join(WAIT_SECONDS)

        self.assertEqual(provider_calls, ["Google"])
        self.assertEqual(attempts["first"].status, TranslationStatus.SUCCESS)
        self.assertEqual(
            attempts["second"].error_code,
            "provider_rate_limited",
        )
        self.assertNotIn("Google", self.translator._provider_cooldowns)

    def test_late_success_cannot_clear_a_newer_timeout_cooldown(self):
        provider_entered = threading.Event()
        release_provider = threading.Event()
        result = {}

        def late_success(*_args, **_kwargs):
            provider_entered.set()
            self.assertTrue(release_provider.wait(WAIT_SECONDS))
            return "late success"

        with patch.object(
            self.translator,
            "_translate_once",
            side_effect=late_success,
        ):
            worker = threading.Thread(
                target=lambda: result.setdefault("attempt", self._attempt())
            )
            worker.start()
            self.assertTrue(provider_entered.wait(WAIT_SECONDS))
            self.translator.rememberProviderTimeout("Google")
            release_provider.set()
            worker.join(WAIT_SECONDS)

        self.assertFalse(worker.is_alive())
        self.assertEqual(result["attempt"].status, TranslationStatus.SUCCESS)
        self.assertEqual(
            self.translator.getProviderCooldownSnapshot(["Google"])["Google"][
                "reason"
            ],
            "timeout",
        )

    def test_concurrent_success_cannot_clear_a_newer_rate_limit(self):
        success_entered = threading.Event()
        release_success = threading.Event()
        attempts = {}
        rate_limit = requests.exceptions.HTTPError("429 Too Many Requests")
        rate_limit.response = SimpleNamespace(
            status_code=429,
            headers={"Retry-After": "12"},
        )

        def provider_result(
            _translator_name,
            _weight_type,
            _source_language,
            _target_language,
            _target_country,
            message,
            _context_history,
            _timeout_seconds,
        ):
            if message == "slow-success":
                success_entered.set()
                self.assertTrue(release_success.wait(WAIT_SECONDS))
                return "success"
            raise rate_limit

        def run_attempt(message):
            attempts[message] = self._attempt(message=message)

        with patch.object(
            self.translator,
            "_translate_once",
            side_effect=provider_result,
        ):
            successful = threading.Thread(
                target=run_attempt,
                args=("slow-success",),
            )
            successful.start()
            self.assertTrue(success_entered.wait(WAIT_SECONDS))
            limited = threading.Thread(
                target=run_attempt,
                args=("rate-limited",),
            )
            limited.start()
            limited.join(WAIT_SECONDS)
            release_success.set()
            successful.join(WAIT_SECONDS)

        self.assertEqual(
            attempts["rate-limited"].error_code,
            "provider_rate_limited",
        )
        self.assertEqual(
            attempts["slow-success"].status,
            TranslationStatus.SUCCESS,
        )
        self.assertIn(
            "Google",
            self.translator.getProviderCooldownSnapshot(["Google"]),
        )

    def test_cooldown_callback_reports_independent_absolute_deadlines(self):
        snapshots = []
        self.translator.setProviderCooldownCallback(
            lambda payload: snapshots.append(payload)
        )

        with (
            patch.object(translation_translator, "monotonic", return_value=50.0),
            patch.object(translation_translator, "time", return_value=1_000.0),
        ):
            self.translator._rememberProviderCooldown("Google", 30)

        self.assertEqual(
            snapshots[-1]["Google"],
            {
                "reason": "rate_limited",
                "retry_after_seconds": 30,
                "retry_at_ms": 1_030_000,
            },
        )

    def test_timeout_quarantine_is_visible_and_does_not_sleep(self):
        with patch.object(translation_translator, "sleep") as sleep_mock:
            seconds = self.translator.rememberProviderTimeout("Bing")

        self.assertGreaterEqual(seconds, 1)
        self.assertEqual(
            self.translator.getProviderCooldownSnapshot(["Bing"])["Bing"][
                "reason"
            ],
            "timeout",
        )
        sleep_mock.assert_not_called()

    def test_native_timeout_quarantines_provider_before_next_sentence(self):
        with patch.object(
            self.translator,
            "_translate_once",
            side_effect=requests.exceptions.Timeout("late"),
        ):
            attempt = self._attempt(translator_name="Google")

        self.assertEqual(attempt.status, TranslationStatus.TIMEOUT)
        self.assertEqual(
            self.translator.getProviderCooldownSnapshot(["Google"])["Google"][
                "reason"
            ],
            "timeout",
        )

    def test_empty_provider_results_are_errors(self):
        for empty_result in (False, "", None):
            with self.subTest(result=empty_result):
                with patch.object(self.translator, "_translate_once", return_value=empty_result):
                    attempt = self._attempt()

                self.assertEqual(attempt.status, TranslationStatus.ERROR)
                self.assertEqual(attempt.engine, "Google")
                self.assertIsNone(attempt.message)
                self.assertGreaterEqual(attempt.duration_ms, 0)
                self.assertEqual(attempt.error_code, "empty_provider_result")

    def test_same_language_returns_original_without_calling_provider(self):
        with patch.object(self.translator, "_translate_once") as translate_once:
            attempt = self._attempt(
                source_language="Japanese",
                target_language="Japanese",
                message="same",
            )

        translate_once.assert_not_called()
        self.assertEqual(attempt.status, TranslationStatus.SUCCESS)
        self.assertEqual(attempt.engine, "Google")
        self.assertEqual(attempt.message, "same")
        self.assertEqual(attempt.duration_ms, 0)
        self.assertIsNone(attempt.error_code)


class LegacyTranslationTests(unittest.TestCase):
    def _legacy_arguments(self):
        return {
            "translator_name": "Google",
            "weight_type": "unused",
            "source_language": "Japanese",
            "target_language": "English",
            "target_country": "United States",
            "message": "message",
        }

    def test_legacy_translate_adapts_one_attempt_to_string_or_false(self):
        translator = Translator()
        success = TranslationAttempt(
            status=TranslationStatus.SUCCESS,
            engine="Google",
            message="translated",
            duration_ms=1,
            error_code=None,
        )
        failure = TranslationAttempt(
            status=TranslationStatus.ERROR,
            engine="Google",
            message=None,
            duration_ms=1,
            error_code="provider_error",
        )
        with patch.object(translator, "translateAttempt", side_effect=[success, failure]) as translate_attempt:
            self.assertEqual(translator.translate(**self._legacy_arguments()), "translated")
            self.assertIs(translator.translate(**self._legacy_arguments()), False)

        self.assertEqual(translate_attempt.call_count, 2)
        self.assertEqual(translate_attempt.call_args.kwargs["timeout_seconds"], 5.0)

    def test_bounded_snapshot_preserves_order_and_never_injects_ctranslate2(self):
        snapshot = model_module.boundedTranslationProviderSnapshot(
            [" Google ", "", "Google", " Bing ", "CTranslate2"]
        )
        self.assertIs(type(snapshot), tuple)
        self.assertEqual(
            snapshot,
            ("Google", "Bing"),
        )
        self.assertEqual(model_module.boundedTranslationProviderSnapshot(["", "  ", None]), ())
        self.assertEqual(model_module.boundedTranslationProviderSnapshot("  Google  "), ("Google",))
        self.assertEqual(
            model_module.boundedTranslationProviderSnapshot(["Google", "CTranslate2"]),
            ("Google",),
        )
        self.assertEqual(
            model_module.boundedTranslationProviderSnapshot(
                ["Google", "CTranslate2", "Bing"]
            ),
            ("Google", "Bing"),
        )
        self.assertEqual(
            model_module.boundedTranslationProviderSnapshot(["CTranslate2", "Bing"]),
            ("CTranslate2", "Bing"),
        )
        self.assertEqual(
            model_module.collapseTranslationProviderSnapshot(["Google", "CTranslate2"]),
            "Google",
        )
        self.assertEqual(model_module.collapseTranslationProviderSnapshot([]), "")

    def _make_model(self, selection, provider):
        instance = object.__new__(model_module.Model)
        instance._inited = True
        instance.translator = provider
        instance.translation_history = []
        instance._translation_round_robin_indexes = {}
        target_languages = {
            "1": {
                "1": {
                    "enable": True,
                    "language": "English",
                    "country": "United States",
                }
            }
        }
        your_translation_languages = {
            "1": {
                "1": {
                    "enable": True,
                    "language": "English",
                    "country": "United States",
                }
            }
        }
        config_patch = patch.multiple(
            model_module.config,
            _SELECTED_TAB_NO="1",
            _SELECTED_TRANSLATION_ENGINES={"1": selection},
            _SELECTED_TARGET_LANGUAGES=target_languages,
            _SELECTED_YOUR_TRANSLATION_LANGUAGES=your_translation_languages,
            _CTRANSLATE2_WEIGHT_TYPE="unused",
        )
        return instance, config_patch

    def test_input_and_output_try_at_most_two_selected_providers(self):
        for method_name in ("getInputTranslate", "getOutputTranslate"):
            with self.subTest(method=method_name):
                provider = FakeProvider([False, False])
                instance, config_patch = self._make_model(
                    ["Google", "Bing", "CTranslate2"],
                    provider,
                )
                with config_patch:
                    translations, success = getattr(instance, method_name)(
                        "message",
                        source_language="Japanese",
                    )

                self.assertEqual(provider.providers, ["Google", "Bing"])
                self.assertEqual(translations, [False])
                self.assertEqual(success, [False])

    def test_online_providers_alternate_primary_for_each_translation_request(self):
        provider = FakeProvider(["one", "two", "three", "four"])
        instance, config_patch = self._make_model(["Google", "Bing"], provider)

        with config_patch:
            results = [
                instance.getInputTranslate(
                    f"message-{index}",
                    source_language="Japanese",
                )
                for index in range(4)
            ]

        self.assertEqual(
            provider.providers,
            ["Google", "Bing", "Google", "Bing"],
        )
        self.assertEqual(
            [translations[0] for translations, _success in results],
            ["one", "two", "three", "four"],
        )

    def test_online_rotation_keeps_the_other_provider_as_fallback(self):
        provider = FakeProvider([False, "first", False, "second"])
        instance, config_patch = self._make_model(["Google", "Bing"], provider)

        with config_patch:
            first = instance.getInputTranslate(
                "message-1",
                source_language="Japanese",
            )
            second = instance.getInputTranslate(
                "message-2",
                source_language="Japanese",
            )

        self.assertEqual(
            provider.providers,
            ["Google", "Bing", "Bing", "Google"],
        )
        self.assertEqual(first, (["first"], [True]))
        self.assertEqual(second, (["second"], [True]))

    def test_empty_selection_terminates_without_calling_a_provider(self):
        for method_name in ("getInputTranslate", "getOutputTranslate"):
            with self.subTest(method=method_name):
                provider = FakeProvider([])
                instance, config_patch = self._make_model(["", "  "], provider)
                with config_patch:
                    translations, success = getattr(instance, method_name)(
                        "message",
                        source_language="Japanese",
                    )

                self.assertEqual(provider.providers, [])
                self.assertEqual(translations, [False])
                self.assertEqual(success, [False])

    def test_online_primary_never_falls_back_to_ctranslate2(self):
        provider = FakeProvider([False])
        instance, config_patch = self._make_model(["Google"], provider)
        with config_patch:
            translations, success = instance.getInputTranslate("message", source_language="Japanese")

        self.assertEqual(provider.providers, ["Google"])
        self.assertEqual(translations, [False])
        self.assertEqual(success, [False])

        provider = FakeProvider([False])
        instance, config_patch = self._make_model(["Google", "CTranslate2"], provider)
        with config_patch:
            translations, success = instance.getInputTranslate("message", source_language="Japanese")

        self.assertEqual(provider.providers, ["Google"])
        self.assertEqual(translations, [False])
        self.assertEqual(success, [False])

    def test_ctranslate2_primary_may_fall_back_to_online_secondary(self):
        provider = FakeProvider([
            False,
            "online translation 1",
            False,
            "online translation 2",
        ])
        instance, config_patch = self._make_model(["CTranslate2", "Bing"], provider)
        with config_patch:
            first = instance.getInputTranslate(
                "message",
                source_language="Japanese",
            )
            second = instance.getInputTranslate(
                "message 2",
                source_language="Japanese",
            )

        self.assertEqual(
            provider.providers,
            ["CTranslate2", "Bing", "CTranslate2", "Bing"],
        )
        self.assertEqual(first, (["online translation 1"], [True]))
        self.assertEqual(second, (["online translation 2"], [True]))


class TypedChatTranslationTests(unittest.TestCase):
    def test_two_failures_report_existing_error_without_mutating_engine_selection(self):
        selected_engines = {"1": ["Google", "Bing"]}
        original_selection = copy.deepcopy(selected_engines)
        fake_model = Mock()
        fake_model.getInputTranslate.return_value = ([False, False], [False, False])
        fake_model.checkWebSocketServerAlive.return_value = False

        controller = controller_module.Controller()
        controller.run_mapping = {"error_translation_engine": "/error/translation-engine"}
        controller.run = Mock()
        controller.changeToCTranslate2Process = Mock()

        with patch.object(controller_module, "model", fake_model), patch.multiple(
            controller_module.config,
            _SELECTED_TAB_NO="1",
            _SELECTED_TRANSLATION_ENGINES=selected_engines,
            _ENABLE_TRANSLATION=True,
            _USE_EXCLUDE_WORDS=False,
            _CONVERT_MESSAGE_TO_HIRAGANA=False,
            _CONVERT_MESSAGE_TO_ROMAJI=False,
            _SELECTED_TAB_TARGET_LANGUAGES_NO_LIST=["1", "2"],
            _SEND_MESSAGE_TO_VRC=False,
            _OVERLAY_LARGE_LOG=False,
            _LOGGER_FEATURE=False,
        ):
            result = controller.chatMessage({"id": "chat-1", "message": "hello"})
            current_selection = controller_module.config.SELECTED_TRANSLATION_ENGINES

        self.assertEqual(result["status"], 200)
        controller.changeToCTranslate2Process.assert_not_called()
        self.assertEqual(current_selection, original_selection)
        self.assertTrue(
            any(call.args[1] == "/error/translation-engine" for call in controller.run.call_args_list)
        )


class ControllerTranslationSanitizationTests(unittest.TestCase):
    def _config_patch(
        self,
        *,
        send_only_translated=False,
        send_original_while_translating=False,
        overlay_only_translated=False,
        overlay_only_received=False,
    ):
        return patch.multiple(
            controller_module.config,
            _SELECTED_TAB_NO="1",
            _SELECTED_TRANSLATION_ENGINES={"1": ["Google", "Bing"]},
            _ENABLE_TRANSLATION=True,
            _USE_EXCLUDE_WORDS=False,
            _CONVERT_MESSAGE_TO_HIRAGANA=True,
            _CONVERT_MESSAGE_TO_ROMAJI=False,
            _SELECTED_TAB_TARGET_LANGUAGES_NO_LIST=["1", "2"],
            _SELECTED_YOUR_LANGUAGES={
                "1": {"1": {"enable": True, "language": "English", "country": "United States"}}
            },
            _SELECTED_TARGET_LANGUAGES={
                "1": {
                    "1": {"enable": True, "language": "Japanese", "country": "Japan"},
                    "2": {"enable": True, "language": "French", "country": "France"},
                }
            },
            _SELECTED_YOUR_TRANSLATION_LANGUAGES={
                "1": {
                    "1": {"enable": True, "language": "Japanese", "country": "Japan"},
                    "2": {"enable": False, "language": "French", "country": "France"},
                }
            },
            _SEND_MESSAGE_TO_VRC=True,
            _SEND_ONLY_TRANSLATED_MESSAGES=send_only_translated,
            _SEND_ORIGINAL_WHILE_TRANSLATING=send_original_while_translating,
            _OVERLAY_SMALL_LOG=True,
            _OVERLAY_LARGE_LOG=True,
            _OVERLAY_SHOW_ONLY_TRANSLATED_MESSAGES=overlay_only_translated,
            _OVERLAY_SHOW_ONLY_RECEIVED_MESSAGES=overlay_only_received,
            _LOGGER_FEATURE=True,
            _ENABLE_TRANSCRIPTION_SEND=True,
            _ENABLE_TRANSCRIPTION_RECEIVE=True,
            _SEND_RECEIVED_MESSAGE_TO_VRC=True,
            _ENABLE_CLIPBOARD=True,
            _WEBSOCKET_SERVER=True,
            _SEND_MESSAGE_FORMAT_PARTS={
                "message": {"prefix": "", "suffix": ""},
                "separator": "\n",
                "translation": {"prefix": "", "separator": "\n", "suffix": ""},
                "translation_first": False,
            },
            _RECEIVED_MESSAGE_FORMAT_PARTS={
                "message": {"prefix": "", "suffix": ""},
                "separator": "\n",
                "translation": {"prefix": "", "separator": "\n", "suffix": ""},
                "translation_first": False,
            },
        )

    def _fake_model(self):
        fake_model = Mock()
        fake_model.checkKeywords.return_value = False
        fake_model.detectRepeatSendMessage.return_value = False
        fake_model.detectRepeatReceiveMessage.return_value = False
        fake_model.checkWebSocketServerAlive.return_value = True
        fake_model.logger = Mock()
        fake_model.createOverlayImageLargeLog.return_value = "large-image"
        fake_model.createOverlayImageSmallLog.return_value = "small-image"

        def transliterate(message, **kwargs):
            self.assertIs(type(message), str)
            self.assertTrue(message)
            return [{"orig": message, "hira": f"kana:{message}"}]

        fake_model.convertMessageToTransliteration.side_effect = transliterate
        fake_model.getTranslationHistory.return_value = []
        fake_model.getSourcePipelineGeneration.return_value = 0
        fake_model.isSourcePipelineGenerationCurrent.return_value = True

        def pipeline_transliterate(message, language, output_config):
            if language != "Japanese":
                return ()
            if (
                not output_config.convert_message_to_hiragana
                and not output_config.convert_message_to_romaji
            ):
                return ()
            return tuple(
                fake_model.convertMessageToTransliteration(
                    message,
                    hiragana=output_config.convert_message_to_hiragana,
                    romaji=output_config.convert_message_to_romaji,
                )
            )

        fake_model.transliterateTranscriptionMessage.side_effect = pipeline_transliterate
        return fake_model

    def _controller(self):
        controller = controller_module.Controller()
        controller.run_mapping = {
            "error_translation_engine": "/error/translation-engine",
            "transcription_mic": "/transcription/mic",
            "transcription_speaker": "/transcription/speaker",
            "word_filter": "/word-filter",
        }
        controller.run = Mock()
        controller.changeToCTranslate2Process = Mock()
        controller.messageFormatter = Mock(return_value="formatted")
        controller._is_overlay_available = Mock(return_value=True)
        return controller

    @staticmethod
    def _run_payload(controller, endpoint):
        return next(call.args[2] for call in controller.run.call_args_list if call.args[1] == endpoint)

    def _run_progressive_output(
        self,
        controller,
        fake_model,
        source,
        result,
        legacy_translation_result,
    ):
        pipeline = CaptureStartedPipeline(controller._emitInitialTranscriptionTrace)
        fake_model.getSourcePipeline.return_value = pipeline

        callback = (
            controller.micMessage
            if source is PipelineSource.MIC
            else controller.speakerMessage
        )
        callback({**result, "started_at_monotonic": 10.0})
        self.assertEqual(len(pipeline.traces), 1)
        trace = pipeline.traces[0]

        values, flags = legacy_translation_result
        updates = []
        for index, target in enumerate(trace.targets):
            value = values[index] if index < len(values) else None
            succeeded = (
                index < len(flags)
                and flags[index] is True
                and isinstance(value, str)
                and bool(value)
            )
            if succeeded:
                transliteration = fake_model.transliterateTranscriptionMessage(
                    value,
                    target.language,
                    trace.output_config,
                )
                update = TranslationUpdate(
                    trace_id=trace.trace_id,
                    target_slot=target.target_slot,
                    status=TranslationStatus.SUCCESS,
                    engine="Google",
                    message=value,
                    transliteration=transliteration,
                    duration_ms=1,
                    queue_position=0,
                    error_code=None,
                )
            else:
                update = TranslationUpdate(
                    trace_id=trace.trace_id,
                    target_slot=target.target_slot,
                    status=TranslationStatus.ERROR,
                    engine="Google",
                    message=None,
                    transliteration=(),
                    duration_ms=1,
                    queue_position=0,
                    error_code="provider_error",
                )
            updates.append(update)
            controller._emitTranslationUpdate(update)

        task = FinalOutputTask(
            trace_id=trace.trace_id,
            generation=trace.generation,
            source=trace.source,
            original_message=trace.original_message,
            source_language=trace.source_language,
            original_transliteration=trace.original_transliteration,
            targets=trace.targets,
            translations=tuple(updates),
            output_config=trace.output_config,
            started_at_monotonic=trace.started_at_monotonic,
        )
        if source is PipelineSource.MIC:
            controller._finalizeMicOutput(task)
        else:
            controller._finalizeSpeakerOutput(task)

        source_endpoint = (
            "/transcription/mic"
            if source is PipelineSource.MIC
            else "/transcription/speaker"
        )
        self.assertEqual(controller.run.call_args_list[0].args[1], source_endpoint)
        initial_payload = controller.run.call_args_list[0].args[2]
        self.assertTrue(
            all(item["message"] is None for item in initial_payload["translations"])
        )
        self.assertTrue(
            all(update.message is None or isinstance(update.message, str) for update in updates)
        )
        fake_model.getInputTranslate.assert_not_called()
        fake_model.getOutputTranslate.assert_not_called()
        return trace, tuple(updates)

    def test_chat_partial_failure_keeps_string_slots_and_sanitizes_side_effects(self):
        fake_model = self._fake_model()
        fake_model.getInputTranslate.return_value = (["translated", False], [True, False])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch():
            result = controller.chatMessage({"id": "chat-1", "message": "hello"})
            current_selection = controller_module.config.SELECTED_TRANSLATION_ENGINES

        self.assertEqual(
            [item["message"] for item in result["result"]["translations"]],
            ["translated", ""],
        )
        expected_target = {
            "1": {"enable": True, "language": "Japanese", "country": "Japan"}
        }
        self.assertEqual(controller.messageFormatter.call_args.args[1], ["translated"])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[3], ["translated"])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[4], expected_target)
        websocket_payload = fake_model.websocketSendMessage.call_args.args[0]
        self.assertEqual(websocket_payload["translation"], ["translated"])
        self.assertEqual(websocket_payload["dst_languages"], expected_target)
        fake_model.logger.info.assert_called_once_with("[CHAT] hello (translated)")
        self.assertEqual(current_selection, {"1": ["Google", "Bing"]})
        controller.changeToCTranslate2Process.assert_not_called()

    def test_chat_received_only_hides_send_overlay_but_keeps_osc(self):
        fake_model = self._fake_model()
        fake_model.getInputTranslate.return_value = (["translated", False], [True, False])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch(
            overlay_only_received=True,
        ):
            controller.chatMessage({"id": "chat-received-only", "message": "hello"})

        fake_model.oscSendMessage.assert_called_once()
        fake_model.createOverlayImageLargeLog.assert_not_called()

    def test_chat_total_failure_suppresses_translated_only_side_effects(self):
        fake_model = self._fake_model()
        fake_model.getInputTranslate.return_value = ([False, False], [False, False])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch(
            send_only_translated=True,
            overlay_only_translated=True,
        ):
            result = controller.chatMessage({"id": "chat-2", "message": "hello"})

        self.assertEqual(
            [item["message"] for item in result["result"]["translations"]],
            ["", ""],
        )
        fake_model.convertMessageToTransliteration.assert_not_called()
        controller.messageFormatter.assert_not_called()
        fake_model.oscSendMessage.assert_not_called()
        fake_model.createOverlayImageLargeLog.assert_not_called()
        self.assertEqual(fake_model.websocketSendMessage.call_args.args[0]["translation"], [])
        fake_model.logger.info.assert_called_once_with("[CHAT] hello")

    def test_chat_reversed_partial_failure_keeps_target_two_metadata_aligned(self):
        fake_model = self._fake_model()
        fake_model.getInputTranslate.return_value = ([False, "deux"], [False, True])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch():
            result = controller.chatMessage({"id": "chat-3", "message": "hello"})

        expected_target = {
            "2": {"enable": True, "language": "French", "country": "France"}
        }
        self.assertEqual(
            [item["message"] for item in result["result"]["translations"]],
            ["", "deux"],
        )
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[3], ["deux"])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[4], expected_target)
        websocket_payload = fake_model.websocketSendMessage.call_args.args[0]
        self.assertEqual(websocket_payload["translation"], ["deux"])
        self.assertEqual(websocket_payload["dst_languages"], expected_target)
        fake_model.convertMessageToTransliteration.assert_not_called()

    def test_mic_partial_failure_sanitizes_all_outputs_without_engine_mutation(self):
        fake_model = self._fake_model()
        fake_model.getInputTranslate.return_value = (["translated", False], [True, False])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch():
            _, updates = self._run_progressive_output(
                controller,
                fake_model,
                PipelineSource.MIC,
                {"text": "spoken", "language": "English"},
                fake_model.getInputTranslate.return_value,
            )
            current_selection = controller_module.config.SELECTED_TRANSLATION_ENGINES

        payload = self._run_payload(controller, "/transcription/mic")
        self.assertEqual([item["message"] for item in payload["translations"]], [None, None])
        self.assertEqual([update.message for update in updates], ["translated", None])
        self.assertEqual(
            [update.status for update in updates],
            [TranslationStatus.SUCCESS, TranslationStatus.ERROR],
        )
        expected_target = {
            "1": {"enable": True, "language": "Japanese", "country": "Japan"},
            "2": {"enable": True, "language": "French", "country": "France"},
        }
        controller.messageFormatter.assert_not_called()
        fake_model.oscSendMessage.assert_called_once_with("spoken\ntranslated")
        fake_model.setCopyToClipboardAndPasteFromClipboard.assert_called_once_with(
            "spoken\ntranslated"
        )
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[3], ["translated"])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[4], expected_target)
        websocket_payload = fake_model.websocketSendMessage.call_args.args[0]
        self.assertEqual(websocket_payload["translation"], ["translated"])
        self.assertEqual(websocket_payload["dst_languages"], expected_target)
        fake_model.logger.info.assert_called_once_with("[SENT] spoken (translated)")
        fake_model.convertMessageToTransliteration.assert_called_once()
        self.assertEqual(current_selection, {"1": ["Google", "Bing"]})
        controller.changeToCTranslate2Process.assert_not_called()

    def test_mic_sends_original_before_translation_when_requested(self):
        fake_model = self._fake_model()
        fake_model.getInputTranslate.return_value = (["translated", False], [True, False])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch(
            send_original_while_translating=True,
        ):
            self._run_progressive_output(
                controller,
                fake_model,
                PipelineSource.MIC,
                {"text": "spoken", "language": "English"},
                fake_model.getInputTranslate.return_value,
            )

        self.assertEqual(
            [call.args[0] for call in fake_model.oscSendMessage.call_args_list],
            ["spoken", "spoken\ntranslated"],
        )

    def test_mic_reversed_partial_failure_keeps_target_two_metadata_aligned(self):
        fake_model = self._fake_model()
        fake_model.getInputTranslate.return_value = ([False, "deux"], [False, True])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch():
            _, updates = self._run_progressive_output(
                controller,
                fake_model,
                PipelineSource.MIC,
                {"text": "spoken", "language": "English"},
                fake_model.getInputTranslate.return_value,
            )

        expected_target = {
            "1": {"enable": True, "language": "Japanese", "country": "Japan"},
            "2": {"enable": True, "language": "French", "country": "France"},
        }
        payload = self._run_payload(controller, "/transcription/mic")
        self.assertEqual([item["message"] for item in payload["translations"]], [None, None])
        self.assertEqual([update.message for update in updates], [None, "deux"])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[3], ["deux"])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[4], expected_target)
        websocket_payload = fake_model.websocketSendMessage.call_args.args[0]
        self.assertEqual(websocket_payload["translation"], ["deux"])
        self.assertEqual(websocket_payload["dst_languages"], expected_target)
        fake_model.convertMessageToTransliteration.assert_not_called()

    def test_speaker_total_failure_uses_original_only_and_string_response_slot(self):
        fake_model = self._fake_model()
        fake_model.getOutputTranslate.return_value = ([False], [False])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch():
            _, updates = self._run_progressive_output(
                controller,
                fake_model,
                PipelineSource.SPEAKER,
                {"text": "heard", "language": "English"},
                fake_model.getOutputTranslate.return_value,
            )
            current_selection = controller_module.config.SELECTED_TRANSLATION_ENGINES

        payload = self._run_payload(controller, "/transcription/speaker")
        self.assertEqual([item["message"] for item in payload["translations"]], [None])
        self.assertEqual([update.message for update in updates], [None])
        self.assertTrue(all(type(update.message) is not bool for update in updates))
        fake_model.convertMessageToTransliteration.assert_not_called()
        controller.messageFormatter.assert_not_called()
        fake_model.oscSendMessage.assert_called_once_with("heard")
        self.assertEqual(fake_model.createOverlayImageSmallLog.call_args.args[2], [])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[3], [])
        self.assertEqual(fake_model.websocketSendMessage.call_args.args[0]["translation"], [])
        fake_model.logger.info.assert_called_once_with("[RECEIVED] heard")
        self.assertEqual(current_selection, {"1": ["Google", "Bing"]})
        controller.changeToCTranslate2Process.assert_not_called()

    def test_speaker_first_success_keeps_target_one_metadata_aligned(self):
        fake_model = self._fake_model()
        fake_model.getOutputTranslate.return_value = (["ichi", False], [True, False])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch():
            _, updates = self._run_progressive_output(
                controller,
                fake_model,
                PipelineSource.SPEAKER,
                {"text": "heard", "language": "English"},
                fake_model.getOutputTranslate.return_value,
            )

        expected_target = {
            "1": {"enable": True, "language": "Japanese", "country": "Japan"},
            "2": {"enable": False, "language": "French", "country": "France"},
        }
        payload = self._run_payload(controller, "/transcription/speaker")
        self.assertEqual([item["message"] for item in payload["translations"]], [None])
        self.assertEqual([update.message for update in updates], ["ichi"])
        self.assertEqual(fake_model.createOverlayImageSmallLog.call_args.args[2], ["ichi"])
        self.assertEqual(fake_model.createOverlayImageSmallLog.call_args.args[3], expected_target)
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[3], ["ichi"])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[4], expected_target)
        websocket_payload = fake_model.websocketSendMessage.call_args.args[0]
        self.assertEqual(websocket_payload["translation"], ["ichi"])
        self.assertEqual(websocket_payload["dst_languages"], expected_target)
        fake_model.convertMessageToTransliteration.assert_called_once()

    def test_speaker_ignores_extra_results_beyond_the_preferred_target(self):
        fake_model = self._fake_model()
        fake_model.getOutputTranslate.return_value = ([False, "deux"], [False, True])
        controller = self._controller()

        with patch.object(controller_module, "model", fake_model), self._config_patch():
            _, updates = self._run_progressive_output(
                controller,
                fake_model,
                PipelineSource.SPEAKER,
                {"text": "heard", "language": "English"},
                fake_model.getOutputTranslate.return_value,
            )

        expected_target = {
            "1": {"enable": True, "language": "Japanese", "country": "Japan"},
            "2": {"enable": False, "language": "French", "country": "France"},
        }
        payload = self._run_payload(controller, "/transcription/speaker")
        self.assertEqual([item["message"] for item in payload["translations"]], [None])
        self.assertEqual([update.message for update in updates], [None])
        self.assertEqual(fake_model.createOverlayImageSmallLog.call_args.args[2], [])
        self.assertEqual(fake_model.createOverlayImageSmallLog.call_args.args[3], expected_target)
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[3], [])
        self.assertEqual(fake_model.createOverlayImageLargeLog.call_args.args[4], expected_target)
        websocket_payload = fake_model.websocketSendMessage.call_args.args[0]
        self.assertEqual(websocket_payload["translation"], [])
        self.assertEqual(websocket_payload["dst_languages"], expected_target)
        fake_model.convertMessageToTransliteration.assert_not_called()


if __name__ == "__main__":
    unittest.main()

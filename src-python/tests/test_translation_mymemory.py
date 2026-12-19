"""MyMemory: free online translator with an optional email and key."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import config as config_module
import controller as controller_module
from controller import Controller
from models.pipeline.pipeline_types import TranslationStatus
from models.translation.translation_mymemory import (
    MYMEMORY_MAX_QUERY_BYTES,
    MYMEMORY_URL,
    MyMemoryClient,
    MyMemoryError,
)
from models.translation.translation_translator import Translator
from utils import redact_endpoint_payload

QUOTA_TEXT = "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY. NEXT AVAILABLE IN  05 HOURS"


def _response(payload, status_code=200):
    response = Mock()
    response.status_code = status_code
    response.json.return_value = payload
    return response


def _ok(text):
    return _response({"responseData": {"translatedText": text}, "responseStatus": 200})


class MyMemoryClientTests(unittest.TestCase):
    def test_translate_returns_text_without_optional_parameters(self):
        session = Mock()
        session.get.return_value = _ok("こんにちは")
        client = MyMemoryClient(session=session)

        self.assertEqual(client.translate("Hello", "en", "ja"), "こんにちは")
        self.assertEqual(session.get.call_args.args[0], MYMEMORY_URL)
        self.assertEqual(session.get.call_args.kwargs["params"], {"q": "Hello", "langpair": "en|ja"})

    def test_email_and_key_are_sent_only_when_set(self):
        session = Mock()
        session.get.return_value = _ok("x")
        client = MyMemoryClient(email="me@example.com", api_key="fake-mymemory-key", session=session)

        client.translate("Hello", "en", "ja")

        params = session.get.call_args.kwargs["params"]
        self.assertEqual(params["de"], "me@example.com")
        self.assertEqual(params["key"], "fake-mymemory-key")

    def test_quota_warning_is_a_rate_limit(self):
        for payload in (
            {"responseData": {"translatedText": QUOTA_TEXT}, "responseStatus": 200},
            {"responseData": {"translatedText": "x"}, "responseStatus": 429},
            {"responseData": {"translatedText": "x"}, "responseStatus": "429"},
        ):
            with self.subTest(payload=payload):
                session = Mock()
                session.get.return_value = _response(payload)
                with self.assertRaises(MyMemoryError) as raised:
                    MyMemoryClient(session=session).translate("Hello", "en", "ja")
                self.assertEqual(raised.exception.status_code, 429)

    def test_other_failures_carry_their_status(self):
        session = Mock()
        session.get.return_value = _response(
            {"responseData": {"translatedText": "INVALID LANGUAGE PAIR"}, "responseStatus": "403"}
        )

        with self.assertRaises(MyMemoryError) as raised:
            MyMemoryClient(session=session).translate("Hello", "en", "xx")

        self.assertEqual(raised.exception.status_code, 403)

    def test_network_errors_keep_email_key_and_text_out_of_tracebacks(self):
        import traceback
        import requests

        url = "https://api.mymemory.translated.net/get?q=private-chat-7d&de=me%40example.com&key=fake-mymemory-key"
        for raised, category in ((requests.ConnectionError(f"Max retries exceeded with url: {url}"), None),
                                 (requests.ReadTimeout(f"Read timed out. url: {url}"), "timeout")):
            with self.subTest(raised=type(raised).__name__):
                session = Mock()
                session.get.side_effect = raised
                client = MyMemoryClient(email="me@example.com", api_key="fake-mymemory-key", session=session)
                chat = "".join(["private", "-chat-7d"])
                try:
                    client.translate(chat, "en", "ja")
                except MyMemoryError as error:
                    logged = "".join(traceback.format_exception(error))
                    self.assertEqual(getattr(error, "category", None), category)
                else:
                    self.fail("MyMemoryError not raised")
                for secret in ("me@example.com", "me%40example.com", "fake-mymemory-key", chat):
                    self.assertNotIn(secret, logged)

    def test_long_text_is_split_under_the_byte_limit_and_joined_in_order(self):
        sentence = "我们今天在这个世界里一起说话。"  # 15 chars, 45 bytes
        text = sentence * 23  # 1,035 bytes
        session = Mock()
        sent = []

        def fake_get(url, params, timeout):
            sent.append(params["q"])
            return _ok(f"[{len(sent)}]")

        session.get.side_effect = fake_get

        result = MyMemoryClient(session=session).translate(text, "zh-CN", "en")

        self.assertGreaterEqual(len(sent), 3)
        self.assertTrue(all(len(q.encode("utf-8")) <= MYMEMORY_MAX_QUERY_BYTES for q in sent))
        self.assertEqual("".join(sent), text)
        self.assertTrue(all(q.endswith("。") for q in sent))
        self.assertEqual(result, "".join(f"[{i}]" for i in range(1, len(sent) + 1)))

    def test_split_message_shares_one_timeout(self):
        import models.translation.translation_mymemory as mymemory_module

        clock = [100.0]
        timeouts = []

        def slow_get(url, params, timeout):
            timeouts.append(timeout)
            clock[0] += 2.0
            return _ok("x")

        session = Mock()
        session.get.side_effect = slow_get
        text = " ".join(["word"] * 300)  # four pieces

        with patch.object(mymemory_module, "monotonic", lambda: clock[0]):
            with self.assertRaises(MyMemoryError) as raised:
                MyMemoryClient(session=session).translate(text, "en", "ja", timeout=5.0)

        self.assertEqual(raised.exception.category, "timeout")
        self.assertEqual(timeouts, [5.0, 3.0, 1.0])

    def test_long_text_without_punctuation_splits_at_spaces(self):
        text = " ".join(["word"] * 200)  # 999 bytes
        session = Mock()
        sent = []
        session.get.side_effect = lambda url, params, timeout: (sent.append(params["q"]), _ok("w"))[1]

        result = MyMemoryClient(session=session).translate(text, "en", "ja")

        self.assertTrue(all(len(q.encode("utf-8")) <= MYMEMORY_MAX_QUERY_BYTES for q in sent))
        self.assertEqual(" ".join(sent), text)
        self.assertEqual(result, " ".join(["w"] * len(sent)))


class MyMemoryTranslatorTests(unittest.TestCase):
    def _attempt(self, translator):
        return translator.translateAttempt(
            translator_name="MyMemory",
            weight_type="",
            source_language="English",
            target_language="Chinese Simplified",
            target_country="China",
            message="Hello",
            timeout_seconds=5.0,
        )

    def test_language_codes_use_regional_chinese(self):
        self.assertEqual(
            Translator.getLanguageCode("MyMemory", "", "China", "English", "Chinese Simplified"),
            ("en", "zh-CN"),
        )
        self.assertEqual(
            Translator.getLanguageCode("MyMemory", "", "Taiwan", "English", "Chinese Traditional"),
            ("en", "zh-TW"),
        )

    def test_success_and_quota_warning(self):
        translator = Translator()
        translator.mymemory_client = Mock()
        translator.mymemory_client.translate.return_value = "你好"

        attempt = self._attempt(translator)
        self.assertEqual(attempt.status, TranslationStatus.SUCCESS)
        self.assertEqual(attempt.message, "你好")

        translator = Translator()
        translator.mymemory_client = Mock()
        translator.mymemory_client.translate.side_effect = MyMemoryError(QUOTA_TEXT, status_code=429)
        attempt = self._attempt(translator)
        self.assertEqual(attempt.error_code, "provider_rate_limited")
        self.assertIsNone(attempt.message)

    def test_credentials_rebuild_the_client(self):
        translator = Translator()

        translator.setMyMemoryCredentials("me@example.com", "fake-mymemory-key")

        self.assertEqual(translator.mymemory_client.email, "me@example.com")
        self.assertEqual(translator.mymemory_client.api_key, "fake-mymemory-key")


class MyMemoryControllerTests(unittest.TestCase):
    def _config(self):
        return SimpleNamespace(AUTH_KEYS={"MyMemory_Email": None, "MyMemory_API": None})

    def test_email_is_validated_saved_and_deleted(self):
        fake_config, fake_model = self._config(), Mock()
        controller = object.__new__(Controller)

        with patch.object(controller_module, "config", fake_config), \
                patch.object(controller_module, "model", fake_model), \
                patch.object(controller_module, "printLog") as print_log:
            rejected = controller.setMyMemoryEmail("not-an-email")
            saved = controller.setMyMemoryEmail(" me@example.com ")
            fetched = controller.getMyMemoryEmail()
            saved_key = controller.setMyMemoryAuthKey("fake-mymemory-key")
            deleted = controller.delMyMemoryEmail()
            deleted_key = controller.delMyMemoryAuthKey()

        self.assertEqual(rejected["status"], 400)
        self.assertEqual(rejected["result"]["error_code"], "VALIDATION_MYMEMORY_EMAIL")
        self.assertEqual(saved, {"status": 200, "result": "me@example.com"})
        self.assertEqual(fetched, {"status": 200, "result": "me@example.com"})
        self.assertEqual(saved_key, {"status": 200, "result": "fake-mymemory-key"})
        self.assertEqual(deleted, {"status": 200, "result": None})
        self.assertEqual(deleted_key, {"status": 200, "result": None})
        self.assertEqual(fake_config.AUTH_KEYS, {"MyMemory_Email": None, "MyMemory_API": None})
        fake_model.setTranslatorMyMemoryCredentials.assert_called_with(None, None)
        self.assertNotIn("me@example.com", repr(print_log.call_args_list))
        self.assertNotIn("fake-mymemory-key", repr(print_log.call_args_list))

    def test_empty_email_and_null_key_clear_the_setting(self):
        fake_config = SimpleNamespace(AUTH_KEYS={"MyMemory_Email": "me@example.com", "MyMemory_API": "k"})
        controller = object.__new__(Controller)

        with patch.object(controller_module, "config", fake_config), \
                patch.object(controller_module, "model", Mock()), \
                patch.object(controller_module, "printLog"):
            cleared_email = controller.setMyMemoryEmail("  ")
            cleared_key = controller.setMyMemoryAuthKey(None)

        self.assertEqual(cleared_email, {"status": 200, "result": None})
        self.assertEqual(cleared_key, {"status": 200, "result": None})
        self.assertEqual(fake_config.AUTH_KEYS, {"MyMemory_Email": None, "MyMemory_API": None})

    def test_endpoints_are_mapped_and_redacted(self):
        import mainloop

        for name in ("mymemory_email", "mymemory_auth_key"):
            for verb in ("get", "set", "delete"):
                self.assertIn(f"/{verb}/data/{name}", mainloop.mapping)
            self.assertEqual(redact_endpoint_payload(f"/set/data/{name}", "secret"), "[redacted]")

    def test_fast_startup_enables_mymemory_only_when_online(self):
        controller = object.__new__(Controller)
        for online in (True, False):
            fake_config = SimpleNamespace(SELECTABLE_TRANSLATION_ENGINE_STATUS={"MyMemory": None})
            with patch.object(controller_module, "config", fake_config):
                controller._applyFastStartupTranslationStatus(online, False)
            self.assertIs(fake_config.SELECTABLE_TRANSLATION_ENGINE_STATUS["MyMemory"], online)


class MyMemoryConfigTests(unittest.TestCase):
    def test_engine_and_optional_slots_exist_and_old_configs_still_load(self):
        instance = object.__new__(config_module.Config)
        instance.init_config()

        self.assertIn("MyMemory", instance.SELECTABLE_TRANSLATION_ENGINE_LIST)
        legacy = {key: None for key in instance.AUTH_KEYS if not key.startswith("MyMemory")}
        normalized = config_module._auth_keys_validator(legacy, instance)
        self.assertIsNone(normalized["MyMemory_Email"])
        self.assertIsNone(normalized["MyMemory_API"])


if __name__ == "__main__":
    unittest.main()

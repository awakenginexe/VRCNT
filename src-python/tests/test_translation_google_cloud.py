"""Google Cloud Translation (Basic v2) with the user's own API key."""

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
from models.translation.translation_google_cloud import (
    GOOGLE_CLOUD_TRANSLATE_URL,
    GoogleCloudTranslationClient,
    GoogleCloudTranslationError,
)
from models.translation.translation_translator import Translator
from utils import redact_endpoint_payload

FAKE_KEY = "fake-google-cloud-key"


def _response(status_code, payload):
    response = Mock()
    response.status_code = status_code
    response.json.return_value = payload
    response.headers = {}
    return response


class GoogleCloudClientTests(unittest.TestCase):
    def test_translate_posts_plain_text_and_returns_translation(self):
        session = Mock()
        session.post.return_value = _response(
            200, {"data": {"translations": [{"translatedText": "你好 & <世界>"}]}}
        )
        client = GoogleCloudTranslationClient(FAKE_KEY, timeout=4.0, session=session)

        result = client.translate("Hello & <world>", "en", "zh-TW")

        self.assertEqual(result, "你好 & <世界>")
        url = session.post.call_args.args[0]
        kwargs = session.post.call_args.kwargs
        self.assertEqual(url, GOOGLE_CLOUD_TRANSLATE_URL)
        self.assertEqual(kwargs["headers"], {"X-goog-api-key": FAKE_KEY})
        self.assertEqual(
            kwargs["json"],
            {"q": "Hello & <world>", "source": "en", "target": "zh-TW", "format": "text"},
        )
        self.assertEqual(kwargs["timeout"], 4.0)

    def test_http_errors_carry_status_and_hide_the_key(self):
        session = Mock()
        session.post.return_value = _response(
            429, {"error": {"code": 429, "message": f"Quota exceeded for key={FAKE_KEY}"}}
        )
        client = GoogleCloudTranslationClient(FAKE_KEY, timeout=4.0, session=session)

        with self.assertRaises(GoogleCloudTranslationError) as raised:
            client.translate("Hello", "en", "ja")

        self.assertEqual(raised.exception.status_code, 429)
        self.assertNotIn(FAKE_KEY, str(raised.exception))

    def test_key_travels_in_a_header_not_the_url(self):
        session = Mock()
        session.post.return_value = _response(200, {"data": {"translations": [{"translatedText": "x"}]}})
        session.get.return_value = _response(200, {"data": {"languages": []}})
        client = GoogleCloudTranslationClient(FAKE_KEY, timeout=4.0, session=session)

        client.translate("Hello", "en", "ja")
        client.validate()

        for call in (session.post.call_args, session.get.call_args):
            self.assertNotIn("params", call.kwargs)
            self.assertEqual(call.kwargs["headers"], {"X-goog-api-key": FAKE_KEY})

    def test_network_errors_keep_the_key_out_of_tracebacks(self):
        import traceback
        import requests

        url = f"{GOOGLE_CLOUD_TRANSLATE_URL}?key={FAKE_KEY}&q=private-chat-7d"
        for raised, category in ((requests.ConnectionError(f"Max retries exceeded with url: {url}"), None),
                                 (requests.ConnectTimeout(f"timed out: {url}"), "timeout")):
            with self.subTest(raised=type(raised).__name__):
                session = Mock()
                session.post.side_effect = raised
                session.get.side_effect = raised
                client = GoogleCloudTranslationClient(FAKE_KEY, timeout=4.0, session=session)
                chat = "".join(["private", "-chat-7d"])
                for call in (lambda: client.translate(chat, "en", "ja"), client.validate):
                    try:
                        call()
                    except GoogleCloudTranslationError as error:
                        logged = "".join(traceback.format_exception(error))
                        self.assertEqual(getattr(error, "category", None), category)
                    else:
                        self.fail("GoogleCloudTranslationError not raised")
                    self.assertNotIn(FAKE_KEY, logged)
                    self.assertNotIn(chat, logged)

    def test_validate_lists_languages_with_the_key(self):
        session = Mock()
        session.get.return_value = _response(200, {"data": {"languages": [{"language": "en"}]}})
        client = GoogleCloudTranslationClient(FAKE_KEY, timeout=4.0, session=session)

        self.assertTrue(client.validate())
        self.assertEqual(session.get.call_args.kwargs["headers"], {"X-goog-api-key": FAKE_KEY})

        session.get.return_value = _response(400, {"error": {"message": "API key not valid."}})
        self.assertFalse(client.validate())

    def test_billing_or_api_403_is_not_a_rejected_key(self):
        session = Mock()
        session.get.return_value = _response(403, {"error": {"message": "Billing is disabled."}})
        client = GoogleCloudTranslationClient(FAKE_KEY, timeout=4.0, session=session)

        # 403 means billing, API enablement or key restrictions: fixable without a new key.
        with self.assertRaises(GoogleCloudTranslationError) as raised:
            client.validate()
        self.assertEqual(raised.exception.status_code, 403)

    def test_validate_raises_when_the_key_cannot_be_checked(self):
        session = Mock()
        session.get.return_value = _response(503, {"error": {"message": "Backend unavailable"}})
        client = GoogleCloudTranslationClient(FAKE_KEY, timeout=4.0, session=session)

        with self.assertRaises(GoogleCloudTranslationError):
            client.validate()


class GoogleCloudTranslatorTests(unittest.TestCase):
    def setUp(self):
        self.translator = Translator()

    def _attempt(self, **overrides):
        arguments = {
            "translator_name": "Google_Cloud_API",
            "weight_type": "",
            "source_language": "English",
            "target_language": "Japanese",
            "target_country": "Japan",
            "message": "Hello",
            "timeout_seconds": 5.0,
        }
        arguments.update(overrides)
        return self.translator.translateAttempt(**arguments)

    def test_chinese_traditional_uses_zh_tw(self):
        source, target = Translator.getLanguageCode(
            "Google_Cloud_API", "", "Taiwan", "English", "Chinese Traditional"
        )

        self.assertEqual((source, target), ("en", "zh-TW"))

    def test_success_goes_through_the_client(self):
        client = Mock()
        client.translate.return_value = "こんにちは"
        self.translator.google_cloud_client = client

        attempt = self._attempt()

        self.assertEqual(attempt.status, TranslationStatus.SUCCESS)
        self.assertEqual(attempt.message, "こんにちは")
        client.translate.assert_called_once_with("Hello", "en", "ja", timeout=5.0)

    def test_429_is_rate_limited_and_400_is_a_provider_error(self):
        for status_code, error_code in ((429, "provider_rate_limited"), (400, "provider_error")):
            with self.subTest(status_code=status_code):
                translator = Translator()
                client = Mock()
                client.translate.side_effect = GoogleCloudTranslationError("failed", status_code=status_code)
                translator.google_cloud_client = client
                self.translator = translator

                attempt = self._attempt()

                self.assertEqual(attempt.error_code, error_code)
                self.assertIsNone(attempt.message)

    def test_authentication_keeps_the_client_only_when_the_key_works(self):
        with patch(
            "models.translation.translation_translator.GoogleCloudTranslationClient"
        ) as client_class:
            client_class.return_value.validate.return_value = True
            self.assertTrue(self.translator.authenticationGoogleCloudAuthKey(FAKE_KEY))
            working = client_class.return_value
            self.assertIs(self.translator.google_cloud_client, working)

            # A rejected or unchecked new key leaves the saved, working key in use.
            client_class.return_value = Mock()
            client_class.return_value.validate.return_value = False
            self.assertIs(self.translator.authenticationGoogleCloudAuthKey("bad-key"), False)
            self.assertIs(self.translator.google_cloud_client, working)

            # Network trouble is "could not check", not a rejected key.
            client_class.return_value.validate.side_effect = OSError("offline")
            self.assertIsNone(self.translator.authenticationGoogleCloudAuthKey("bad-key"))
            self.assertIs(self.translator.google_cloud_client, working)


class GoogleCloudControllerTests(unittest.TestCase):
    def _controller(self):
        instance = object.__new__(Controller)
        instance.updateTranslationEngineAndEngineList = Mock()
        return instance

    def _config(self):
        return SimpleNamespace(
            AUTH_KEYS={"Google_Cloud_API": None},
            SELECTABLE_TRANSLATION_ENGINE_STATUS={"Google_Cloud_API": False},
        )

    def test_valid_key_is_saved_and_enables_the_engine(self):
        fake_config, fake_model = self._config(), Mock()
        fake_model.authenticationTranslatorGoogleCloudAuthKey.return_value = True
        controller = self._controller()

        with patch.object(controller_module, "config", fake_config), \
                patch.object(controller_module, "model", fake_model), \
                patch.object(controller_module, "printLog") as print_log:
            saved = controller.setGoogleCloudAuthKey(FAKE_KEY)

        self.assertEqual(saved, {"status": 200, "result": FAKE_KEY})
        self.assertEqual(fake_config.AUTH_KEYS["Google_Cloud_API"], FAKE_KEY)
        self.assertTrue(fake_config.SELECTABLE_TRANSLATION_ENGINE_STATUS["Google_Cloud_API"])
        self.assertNotIn(FAKE_KEY, repr(print_log.call_args_list))

    def test_rejected_key_returns_auth_error_and_keeps_old_value(self):
        fake_config, fake_model = self._config(), Mock()
        fake_model.authenticationTranslatorGoogleCloudAuthKey.return_value = False
        controller = self._controller()

        with patch.object(controller_module, "config", fake_config), \
                patch.object(controller_module, "model", fake_model):
            response = controller.setGoogleCloudAuthKey(FAKE_KEY)

        self.assertEqual(response["status"], 400)
        self.assertEqual(response["result"]["error_code"], "AUTH_GOOGLE_CLOUD_FAILED")
        self.assertIsNone(fake_config.AUTH_KEYS["Google_Cloud_API"])

    def test_unchecked_key_says_google_could_not_be_reached(self):
        fake_config, fake_model = self._config(), Mock()
        fake_model.authenticationTranslatorGoogleCloudAuthKey.return_value = None
        controller = self._controller()

        with patch.object(controller_module, "config", fake_config), \
                patch.object(controller_module, "model", fake_model):
            response = controller.setGoogleCloudAuthKey(FAKE_KEY)

        self.assertEqual(response["status"], 400)
        self.assertEqual(response["result"]["error_code"], "CONNECTION_GOOGLE_CLOUD_FAILED")
        self.assertIsNone(fake_config.AUTH_KEYS["Google_Cloud_API"])

    def test_delete_clears_the_key_and_disables_the_engine(self):
        fake_config = self._config()
        fake_config.AUTH_KEYS["Google_Cloud_API"] = FAKE_KEY
        fake_config.SELECTABLE_TRANSLATION_ENGINE_STATUS["Google_Cloud_API"] = True
        controller = self._controller()

        with patch.object(controller_module, "config", fake_config):
            response = controller.delGoogleCloudAuthKey()

        self.assertEqual(response, {"status": 200, "result": None})
        self.assertFalse(fake_config.SELECTABLE_TRANSLATION_ENGINE_STATUS["Google_Cloud_API"])

    def test_key_endpoints_are_mapped_and_redacted(self):
        import mainloop

        for verb in ("get", "set", "delete"):
            self.assertIn(f"/{verb}/data/google_cloud_auth_key", mainloop.mapping)
        self.assertEqual(redact_endpoint_payload("/set/data/google_cloud_auth_key", FAKE_KEY), "[redacted]")


class GoogleCloudConfigTests(unittest.TestCase):
    def test_engine_and_key_slot_exist_and_old_configs_still_load(self):
        instance = object.__new__(config_module.Config)
        instance.init_config()

        self.assertIn("Google_Cloud_API", instance.SELECTABLE_TRANSLATION_ENGINE_LIST)
        self.assertIsNone(instance.AUTH_KEYS["Google_Cloud_API"])
        legacy = {key: None for key in instance.AUTH_KEYS if key != "Google_Cloud_API"}
        self.assertIsNone(config_module._auth_keys_validator(legacy, instance)["Google_Cloud_API"])


if __name__ == "__main__":
    unittest.main()

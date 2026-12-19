"""Whisper Tuning: language-tuned Whisper models (Thai and Chinese).

The engine keeps its saved id "Whisper Thai"; only the label changed.
"""

import copy
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.transcription.transcription_whisper_thai import (
    THAI_WHISPER_MODEL_IDS,
    getWhisperThaiModelCatalog,
    getWhisperThaiModelMeta,
)
import models.transcription.transcription_whisper as whisper
from models.transcription.transcription_language_policy import runtime_language_slots
from models.transcription.transcription_languages import transcription_lang
from models.transcription.transcription_profile import normalize_transcription_profile


CHINESE_IDS = (
    "breeze-asr-25-int8",
    "chinese-belle-large-v3-turbo-int8",
    "chinese-belle-large-v3-punct-int8",
    "chinese-taiwan-small",
    "chinese-breeze-asr-26-taigi-int8",
    "chinese-cantonese-small",
    "chinese-cantonese-large-v3-turbo",
)

SLOTS_WITH_TAIWAN_SECOND = {
    "1": {"language": "English", "country": "United States", "enable": True},
    "2": {"language": "Chinese Traditional", "country": "Taiwan", "enable": True},
    "3": {"language": "Japanese", "country": "Japan", "enable": False},
}

NO_CHINESE_SLOTS = {
    "1": {"language": "English", "country": "United States", "enable": True},
    "2": {"language": "Japanese", "country": "Japan", "enable": False},
    "3": {"language": "Korean", "country": "South Korea", "enable": False},
}


class WhisperTuningCatalogTests(unittest.TestCase):
    def test_chinese_models_follow_the_thai_models(self):
        self.assertEqual(THAI_WHISPER_MODEL_IDS[:6][0], "thai-thonburian-small")
        self.assertEqual(THAI_WHISPER_MODEL_IDS[6:], CHINESE_IDS)

    def test_every_model_declares_its_language(self):
        for model in getWhisperThaiModelCatalog():
            expected = ("chinese", "zh") if model["id"] in CHINESE_IDS else ("thai", "th")
            self.assertEqual(
                (model["language_family"], model["whisper_language"]),
                expected,
                model["id"],
            )

    def test_one_recommended_model_per_language(self):
        recommended = {
            model["language_family"]: model["id"]
            for model in getWhisperThaiModelCatalog()
            if model.get("recommended")
        }
        self.assertEqual(
            recommended,
            {"thai": "thai-thonburian-large-v3-int8", "chinese": "breeze-asr-25-int8"},
        )

    def test_every_download_is_pinned_to_a_full_revision(self):
        for model in getWhisperThaiModelCatalog():
            self.assertRegex(model["revision"], r"^[0-9a-f]{40}$", model["id"])
            if model.get("tokenizer_revision"):
                self.assertRegex(model["tokenizer_revision"], r"^[0-9a-f]{40}$", model["id"])

    def test_128_mel_models_ship_their_preprocessor_config(self):
        # faster-whisper reads the mel size from preprocessor_config.json and
        # silently assumes 80 without it, which garbles large-v3 output.
        for model in getWhisperThaiModelCatalog():
            if "large-v3" in model["architecture"]:
                self.assertIn("preprocessor_config.json", model["required_files"], model["id"])

    def test_taiwan_small_borrows_the_pinned_whisper_small_tokenizer(self):
        metadata = getWhisperThaiModelMeta("chinese-taiwan-small")
        self.assertEqual(metadata["tokenizer_repository"], "openai/whisper-small")
        self.assertEqual(
            metadata["tokenizer_revision"],
            "973afd24965f72e36ca33b3055d56a652f456b4d",
        )
        self.assertTrue(metadata["experimental"])

    def test_breeze_left_the_regular_whisper_list(self):
        self.assertNotIn("breeze-asr-25-int8", whisper._MODELS)

    def test_saved_whisper_breeze_choice_falls_back_instead_of_failing(self):
        fallback = {
            "engine": "Whisper",
            "models": {"Whisper": "base", "Whisper Thai": "breeze-asr-25-int8"},
            "device": {},
            "compute_type": "auto",
            "whisper_decoding_profile": "balanced",
        }
        saved = copy.deepcopy(fallback)
        saved["models"]["Whisper"] = "breeze-asr-25-int8"

        profile = normalize_transcription_profile(
            saved,
            fallback=fallback,
            selectable_engines=("Whisper", "Whisper Thai"),
            selectable_models={
                "Whisper": tuple(whisper._MODELS),
                "Whisper Thai": THAI_WHISPER_MODEL_IDS,
            },
            selectable_devices=(),
        )

        self.assertEqual(profile["models"]["Whisper"], "base")
        self.assertEqual(profile["models"]["Whisper Thai"], "breeze-asr-25-int8")


class WhisperTuningLanguageTests(unittest.TestCase):
    def test_chinese_model_keeps_the_users_chinese_slot(self):
        runtime = runtime_language_slots(
            "Whisper Thai",
            SLOTS_WITH_TAIWAN_SECOND,
            "microphone",
            tuned_model="breeze-asr-25-int8",
        )
        self.assertEqual(
            runtime,
            ({"language": "Chinese Traditional", "country": "Taiwan", "enable": True},),
        )

    def test_chinese_model_without_a_chinese_slot_uses_its_own_default(self):
        cases = {
            "breeze-asr-25-int8": ("Chinese Traditional", "Taiwan"),
            "chinese-belle-large-v3-turbo-int8": ("Chinese Simplified", "China"),
            "chinese-cantonese-small": ("Chinese Traditional", "Hong Kong"),
        }
        for model_id, (language, country) in cases.items():
            runtime = runtime_language_slots(
                "Whisper Thai", NO_CHINESE_SLOTS, "received", tuned_model=model_id
            )
            self.assertEqual(
                runtime,
                ({"language": language, "country": country, "enable": True},),
                model_id,
            )

    def test_thai_model_and_unknown_model_stay_locked_to_thai(self):
        for model_id in ("thai-thonburian-medium", None, "gone"):
            runtime = runtime_language_slots(
                "Whisper Thai", SLOTS_WITH_TAIWAN_SECOND, "microphone", tuned_model=model_id
            )
            self.assertEqual(
                runtime,
                ({"language": "Thai", "country": "Thailand", "enable": True},),
                model_id,
            )

    def test_every_chinese_variant_has_a_tuned_whisper_code(self):
        for language, countries in transcription_lang.items():
            if not language.startswith("Chinese"):
                continue
            for country, codes in countries.items():
                self.assertEqual(codes.get("Whisper Thai"), "zh", (language, country))


if __name__ == "__main__":
    unittest.main()

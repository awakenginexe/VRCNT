"""Breeze-ASR-25 (Taiwan Mandarin) in the regular Whisper model list."""

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from models.transcription import transcription_whisper as whisper

BREEZE = "breeze-asr-25-int8"
BREEZE_REVISION = "94e2fbe7140d7b8094e47352ad0e8a338c4317c6"


class WhisperBreezeModelTests(unittest.TestCase):
    def test_breeze_is_a_selectable_whisper_weight(self):
        self.assertEqual(whisper._MODELS[BREEZE], "phate334/Breeze-ASR-25-int8-CT2")

    def test_breeze_download_is_pinned_to_reviewed_revision(self):
        listed = []
        urls = []

        def list_repo_files(repo, revision=None):
            listed.append((repo, revision))
            return ["config.json", "model.bin", "tokenizer.json", "vocabulary.json", "README.md"]

        def hf_hub_url(repo, filename, revision=None):
            urls.append((repo, filename, revision))
            return f"https://example.test/{filename}"

        with tempfile.TemporaryDirectory() as root, patch.object(
            whisper,
            "huggingface_hub",
            SimpleNamespace(list_repo_files=list_repo_files, hf_hub_url=hf_hub_url),
        ), patch.object(whisper, "downloadFile", return_value=False):
            whisper.downloadWhisperWeight(root, BREEZE)

        self.assertEqual(listed, [("phate334/Breeze-ASR-25-int8-CT2", BREEZE_REVISION)])
        self.assertEqual(
            sorted(filename for _, filename, _ in urls),
            ["config.json", "model.bin", "tokenizer.json", "vocabulary.json"],
        )
        self.assertTrue(all(revision == BREEZE_REVISION for _, _, revision in urls))

    def test_unpinned_models_keep_default_revision(self):
        urls = []
        with tempfile.TemporaryDirectory() as root, patch.object(
            whisper,
            "huggingface_hub",
            SimpleNamespace(
                list_repo_files=lambda repo, revision=None: ["model.bin"],
                hf_hub_url=lambda repo, filename, revision=None: urls.append(revision) or "u",
            ),
        ), patch.object(whisper, "downloadFile", return_value=False):
            whisper.downloadWhisperWeight(root, "tiny")
        self.assertEqual(urls, [None])


if __name__ == "__main__":
    unittest.main()

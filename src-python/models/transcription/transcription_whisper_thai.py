"""Whisper Thai model catalog metadata.

The catalog is intentionally separate from the normal Whisper model map.  It
keeps display metadata and model-specific file requirements close to the Thai
download/validation policy without changing normal Whisper behavior.
"""

from __future__ import annotations

from copy import deepcopy
import os
from os import path as os_path
from threading import Event
from typing import Optional

from huggingface_hub import hf_hub_url, list_repo_files

from .transcription_whisper import _isValidWhisperFile, downloadFile
from .download_control import (
    DownloadCancelled,
    raise_if_download_cancelled,
    remove_incomplete_download,
)


THAI_WHISPER_MODELS = {
    "thai-thonburian-small": {
        "display_name": "Thonburian Thai Small (Experimental)",
        "repository": "Thaweewat/whisper-th-small-ct2",
        "repository_url": "https://huggingface.co/Thaweewat/whisper-th-small-ct2",
        "revision": "fe1f90dcade5fe4f6fa229047c7cf6d939bbb8bb",
        "source_model": "biodatlab/whisper-th-small-combined",
        "family": "BioDataLab / Thonburian Whisper",
        "converter": "Thaweewat",
        "license": "apache-2.0",
        "architecture": "openai/whisper-small",
        "quantization": "CTranslate2",
        "experimental": True,
        "required_files": (
            "config.json",
            "model.bin",
            "vocabulary.json",
            "tokenizer.json",
        ),
        "tokenizer_repository": "biodatlab/whisper-th-small-combined",
        "tokenizer_revision": "956bcd8fbcb69c053b3116e2f21c636db5510a79",
        "tokenizer_file": "tokenizer.json",
    },
    "thai-thonburian-medium": {
        "display_name": "Thonburian Thai Medium",
        "repository": "Vinxscribe/biodatlab-whisper-th-medium-faster",
        "repository_url": "https://huggingface.co/Vinxscribe/biodatlab-whisper-th-medium-faster",
        "revision": "704c0db154f842e8957a386323a69e70a630cb10",
        "source_model": "biodatlab/whisper-th-medium-combined",
        "family": "BioDataLab / Thonburian Whisper",
        "converter": "Vinxscribe",
        "license": "mit",
        "architecture": "openai/whisper-medium",
        "quantization": "CTranslate2",
        "experimental": False,
        "required_files": (
            "config.json",
            "model.bin",
            "preprocessor_config.json",
            "tokenizer.json",
            "vocabulary.json",
        ),
    },
    "thai-thonburian-large-v2": {
        "display_name": "Thonburian Thai Large V2",
        "repository": "mort666/faster-whisper-large-v2-th",
        "repository_url": "https://huggingface.co/mort666/faster-whisper-large-v2-th",
        "revision": "d1be0b5e37d98297946414e1dd25ffdf8174160e",
        "source_model": "biodatlab/whisper-th-large-combined",
        "family": "BioDataLab / Thonburian Whisper",
        "converter": "mort666",
        "license": "mit",
        "architecture": "openai/whisper-large-v2",
        "quantization": "CTranslate2",
        "experimental": False,
        "required_files": (
            "config.json",
            "model.bin",
            "tokenizer.json",
            "vocabulary.json",
        ),
    },
    "thai-thonburian-large-v3-int8": {
        "display_name": "Thonburian Thai Large V3 INT8",
        "repository": "Avocaduu14/whisper-th-large-v3-ct2",
        "repository_url": "https://huggingface.co/Avocaduu14/whisper-th-large-v3-ct2",
        "revision": "4ac21c3d2b48f846cd787272777d3f5e6156571d",
        "source_model": "biodatlab/whisper-th-large-v3-combined",
        "family": "BioDataLab / Thonburian Whisper",
        "converter": "Avocaduu14",
        "license": "apache-2.0",
        "architecture": "openai/whisper-large-v3",
        "quantization": "int8",
        "feature_size": 128,
        "experimental": False,
        "recommended": True,
        "required_files": (
            "config.json",
            "model.bin",
            "preprocessor_config.json",
            "tokenizer.json",
            "vocabulary.json",
        ),
    },
    "thai-thonburian-distilled-large-v3": {
        "display_name": "Thonburian Thai Distilled Large V3",
        "repository": "pariya47/distill-whisper-th-large-v3-ct2",
        "repository_url": "https://huggingface.co/pariya47/distill-whisper-th-large-v3-ct2",
        "revision": "8c2a2e1caf92c41fb01e3a67f99a473e9817edfa",
        "source_model": "biodatlab/distill-whisper-th-large-v3",
        "family": "BioDataLab / Thonburian Whisper",
        "converter": "pariya47",
        "license": "mit",
        "architecture": "openai/whisper-large-v3",
        "quantization": "float16",
        "feature_size": 128,
        "experimental": False,
        "required_files": (
            "config.json",
            "model.bin",
            "preprocessor_config.json",
            "tokenizer.json",
            "vocabulary.json",
        ),
    },
    "thai-mort666-large-v3-fp16": {
        "display_name": "mort666 Thai Large V3 FP16",
        "repository": "mort666/whisper-large-v3-th-f16-faster",
        "repository_url": "https://huggingface.co/mort666/whisper-large-v3-th-f16-faster",
        "revision": "974c34759955a465e7ad24cf9456ec6671b57d47",
        "source_model": "mort666/whisper-large-v3-th-fp16",
        "family": "mort666 Thai Whisper fine-tune",
        "converter": "mort666",
        "license": "mit",
        "architecture": "openai/whisper-large-v3",
        "quantization": "float16",
        "feature_size": 128,
        "experimental": False,
        "required_files": (
            "config.json",
            "model.bin",
            "preprocessor_config.json",
            "tokenizer.json",
            "vocabulary.json",
        ),
    },
}

for _metadata in THAI_WHISPER_MODELS.values():
    _metadata.update(
        language_family="thai",
        whisper_language="th",
        default_language={"language": "Thai", "country": "Thailand"},
    )

_CT2_FILES = (
    "config.json",
    "model.bin",
    "preprocessor_config.json",
    "tokenizer.json",
    "vocabulary.json",
)
_TAIWAN = {"language": "Chinese Traditional", "country": "Taiwan"}
_CHINA = {"language": "Chinese Simplified", "country": "China"}
_HONG_KONG = {"language": "Chinese Traditional", "country": "Hong Kong"}

# Chinese-tuned models. Every one was fine-tuned with the "zh" language token,
# the Cantonese ones included, so "zh" is what they are prompted with.
CHINESE_WHISPER_MODELS = {
    # Keeps its original id so a copy downloaded under the plain Whisper list
    # (same weights/whisper/<id> folder) is reused.
    "breeze-asr-25-int8": {
        "display_name": "Breeze ASR 25 INT8 (Taiwan Mandarin)",
        "repository": "phate334/Breeze-ASR-25-int8-CT2",
        "repository_url": "https://huggingface.co/phate334/Breeze-ASR-25-int8-CT2",
        "revision": "94e2fbe7140d7b8094e47352ad0e8a338c4317c6",
        "source_model": "MediaTek-Research/Breeze-ASR-25",
        "family": "MediaTek Breeze ASR",
        "converter": "phate334",
        "license": "apache-2.0",
        "architecture": "openai/whisper-large-v2",
        "quantization": "int8",
        "experimental": False,
        "recommended": True,
        "default_language": _TAIWAN,
        "required_files": _CT2_FILES,
    },
    "chinese-belle-large-v3-turbo-int8": {
        "display_name": "Belle Large V3 Turbo INT8 (Mandarin)",
        "repository": "wolfofbackstreet/faster-whisper-belle-whisper-large-v3-turbo-zh-ct2-int8",
        "repository_url": "https://huggingface.co/wolfofbackstreet/faster-whisper-belle-whisper-large-v3-turbo-zh-ct2-int8",
        "revision": "ef9ab19499832591c015da632b9848c7edfaea64",
        "source_model": "BELLE-2/Belle-whisper-large-v3-turbo-zh",
        "family": "BELLE Whisper",
        "converter": "wolfofbackstreet",
        "license": "apache-2.0",
        "architecture": "openai/whisper-large-v3-turbo",
        "quantization": "int8",
        "feature_size": 128,
        "experimental": False,
        "default_language": _CHINA,
        "required_files": _CT2_FILES,
    },
    "chinese-belle-large-v3-punct-int8": {
        "display_name": "Belle Large V3 INT8 with punctuation (Mandarin)",
        "repository": "XA9/Belle-faster-whisper-large-v3-zh-punct-int8",
        "repository_url": "https://huggingface.co/XA9/Belle-faster-whisper-large-v3-zh-punct-int8",
        "revision": "a1e0c8839a853c34dacb68df428cd46e04527939",
        "source_model": "BELLE-2/Belle-whisper-large-v3-zh-punct",
        "family": "BELLE Whisper",
        "converter": "XA9",
        "license": "mit",
        "architecture": "openai/whisper-large-v3",
        "quantization": "int8",
        "feature_size": 128,
        "experimental": False,
        "default_language": _CHINA,
        "required_files": _CT2_FILES,
    },
    "chinese-taiwan-small": {
        "display_name": "Taiwan Mandarin Small (Experimental)",
        "repository": "Luigi/whisper-small-zh_tw-ct2",
        "repository_url": "https://huggingface.co/Luigi/whisper-small-zh_tw-ct2",
        "revision": "05b2cc58d4768b719cfb9b7826e3a0662fe539d9",
        "source_model": "Jingmiao/whisper-small-zh_tw",
        "family": "Whisper Small zh-TW fine-tune",
        "converter": "Luigi",
        "license": "apache-2.0",
        "architecture": "openai/whisper-small",
        "quantization": "CTranslate2",
        "experimental": True,
        "default_language": _TAIWAN,
        "required_files": (
            "config.json",
            "model.bin",
            "tokenizer.json",
            "vocabulary.json",
        ),
        # Neither the CT2 copy nor its source ships tokenizer.json. A fine-tune
        # keeps its base vocabulary, so the pinned whisper-small one matches.
        "tokenizer_repository": "openai/whisper-small",
        "tokenizer_revision": "973afd24965f72e36ca33b3055d56a652f456b4d",
        "tokenizer_file": "tokenizer.json",
    },
    "chinese-breeze-asr-26-taigi-int8": {
        "display_name": "Breeze ASR 26 INT8 (Taiwanese Hokkien)",
        "repository": "phate334/Breeze-ASR-26-int8-CT2",
        "repository_url": "https://huggingface.co/phate334/Breeze-ASR-26-int8-CT2",
        "revision": "2bd03c124cc25e9e199401411a916c0b6f022071",
        "source_model": "MediaTek-Research/Breeze-ASR-26",
        "family": "MediaTek Breeze ASR",
        "converter": "phate334",
        "license": "apache-2.0",
        "architecture": "openai/whisper-large-v2",
        "quantization": "int8",
        "experimental": False,
        "default_language": _TAIWAN,
        "required_files": _CT2_FILES,
    },
    "chinese-cantonese-small": {
        "display_name": "Cantonese Small (Cantonese + English)",
        "repository": "JackyHoCL/whisper-small-cantonese-yue-english-ct2",
        "repository_url": "https://huggingface.co/JackyHoCL/whisper-small-cantonese-yue-english-ct2",
        "revision": "412514cdaa89a07232ddb8d5eb3ceb16f4699970",
        "source_model": "JackyHoCL/whisper-small-cantonese-yue-english",
        "family": "JackyHoCL Cantonese Whisper",
        "converter": "JackyHoCL",
        "license": "mit",
        "architecture": "openai/whisper-small",
        "quantization": "CTranslate2",
        "experimental": False,
        "default_language": _HONG_KONG,
        "required_files": _CT2_FILES,
    },
    "chinese-cantonese-large-v3-turbo": {
        "display_name": "Cantonese Large V3 Turbo (Cantonese + English)",
        "repository": "JackyHoCL/whisper-large-v3-turbo-cantonese-yue-english-ct2",
        "repository_url": "https://huggingface.co/JackyHoCL/whisper-large-v3-turbo-cantonese-yue-english-ct2",
        "revision": "9eb002ff5427bdcbddbb661ff652f2d919a07a79",
        "source_model": "JackyHoCL/whisper-large-v3-turbo-cantonese-yue-english",
        "family": "JackyHoCL Cantonese Whisper",
        "converter": "JackyHoCL",
        "license": "mit",
        "architecture": "openai/whisper-large-v3-turbo",
        "quantization": "float16",
        "feature_size": 128,
        "experimental": False,
        "default_language": _HONG_KONG,
        "required_files": _CT2_FILES,
    },
}
for _metadata in CHINESE_WHISPER_MODELS.values():
    _metadata.update(language_family="chinese", whisper_language="zh")

# The engine id "Whisper Thai" is saved in user profiles, so it stays; users
# see it as "Whisper Tuning" and its catalog now covers every tuned language.
THAI_WHISPER_MODELS.update(CHINESE_WHISPER_MODELS)

THAI_WHISPER_MODEL_IDS = tuple(THAI_WHISPER_MODELS)
DEFAULT_WHISPER_THAI_WEIGHT_TYPE = THAI_WHISPER_MODEL_IDS[0]


def getWhisperThaiModelMeta(weight_type: str) -> dict:
    """Return a defensive copy of one approved Thai model record."""

    try:
        return deepcopy(THAI_WHISPER_MODELS[str(weight_type)])
    except KeyError as error:
        raise ValueError(f"unknown Whisper Thai model: {weight_type}") from error


def getWhisperThaiModelCatalog() -> list[dict]:
    """Return the ordered catalog for backend and UI model surfaces."""

    return [
        {"id": model_id, **deepcopy(metadata)}
        for model_id, metadata in THAI_WHISPER_MODELS.items()
    ]


def _whisperThaiModelPath(root: str, weight_type: str) -> str:
    return os_path.join(root, "weights", "whisper", str(weight_type))


def checkWhisperThaiWeight(root: str, weight_type: str) -> bool:
    """Return whether one Thai model directory is locally self-contained."""

    metadata = getWhisperThaiModelMeta(weight_type)
    model_path = _whisperThaiModelPath(root, weight_type)
    if not os_path.isdir(model_path):
        return False
    for filename in metadata["required_files"]:
        if not _isValidWhisperFile(
            os_path.join(model_path, filename),
            filename,
        ):
            return False
    return True


def downloadWhisperThaiWeight(
    root: str,
    weight_type: str,
    callback=None,
    end_callback=None,
    cancel_event: Optional[Event] = None,
) -> bool:
    """Download one explicitly requested Thai model at its catalog revision."""

    metadata = getWhisperThaiModelMeta(weight_type)
    model_path = _whisperThaiModelPath(root, weight_type)
    os.makedirs(model_path, exist_ok=True)
    try:
        raise_if_download_cancelled(cancel_event)
        if not checkWhisperThaiWeight(root, weight_type):
            required_files = tuple(metadata["required_files"])
            try:
                repository_files = list_repo_files(
                    metadata["repository"],
                    revision=metadata["revision"],
                )
                filenames = [
                    filename
                    for filename in repository_files
                    if filename in required_files
                ]
            except Exception:
                filenames = list(required_files)

            tokenizer_repository = metadata.get("tokenizer_repository")
            tokenizer_file = metadata.get("tokenizer_file")
            if tokenizer_repository and tokenizer_file:
                # These CT2 repositories are known not to contain a tokenizer.
                # Keep the fallback path from ever treating a target-repository
                # tokenizer as authoritative for this assembled package.
                filenames = [
                    filename
                    for filename in filenames
                    if filename != tokenizer_file
                ]

            for filename in filenames:
                raise_if_download_cancelled(cancel_event)
                file_path = os_path.join(model_path, filename)
                if _isValidWhisperFile(file_path, filename):
                    continue
                url = hf_hub_url(
                    metadata["repository"],
                    filename,
                    revision=metadata["revision"],
                )
                download_result = downloadFile(
                    url,
                    file_path,
                    func=callback if filename == "model.bin" else None,
                    cancel_event=cancel_event,
                )
                if not download_result:
                    raise_if_download_cancelled(cancel_event)

            # Some approved CT2 conversions do not package a tokenizer. Assemble
            # that one missing runtime artifact only from the pinned repository
            # the catalog names for that model; never guess a tokenizer or mark
            # the package ready without it.
            if tokenizer_repository and tokenizer_file:
                raise_if_download_cancelled(cancel_event)
                tokenizer_path = os_path.join(model_path, tokenizer_file)
                if not _isValidWhisperFile(tokenizer_path, tokenizer_file):
                    tokenizer_revision = metadata.get("tokenizer_revision")
                    try:
                        source_files = list_repo_files(
                            tokenizer_repository,
                            revision=tokenizer_revision,
                        )
                    except Exception:
                        source_files = (tokenizer_file,)
                    if tokenizer_file in source_files:
                        url = hf_hub_url(
                            tokenizer_repository,
                            tokenizer_file,
                            revision=tokenizer_revision,
                        )
                        downloadFile(
                            url,
                            tokenizer_path,
                            cancel_event=cancel_event,
                        )
        raise_if_download_cancelled(cancel_event)
        return checkWhisperThaiWeight(root, weight_type)
    except DownloadCancelled:
        remove_incomplete_download(
            model_path,
            checkWhisperThaiWeight(root, weight_type),
        )
        return False
    finally:
        if callable(end_callback):
            end_callback()

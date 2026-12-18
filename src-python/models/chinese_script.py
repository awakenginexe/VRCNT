"""Convert Simplified Chinese output to the Traditional script users expect.

Speech engines and translators often return Simplified characters even when
"Chinese Traditional" is selected. OpenCC converts them with Taiwan phrasing
(s2twp) or Hong Kong forms (s2hk).
"""

from threading import Lock
from typing import Optional

from utils import errorLogging

_converters: dict = {}
_lock = Lock()
_unavailable = False


def _reset_for_tests() -> None:
    global _unavailable
    with _lock:
        _converters.clear()
        _unavailable = False


def _converter(config: str):
    global _unavailable
    with _lock:
        if _unavailable:
            return None
        converter = _converters.get(config)
        if converter is None:
            try:
                import opencc

                converter = opencc.OpenCC(config)
            except Exception:
                _unavailable = True
                errorLogging()
                return None
            _converters[config] = converter
        return converter


def to_traditional_chinese(
    text: str,
    language: Optional[str],
    country: Optional[str],
) -> str:
    """Return text in Traditional script when language is Chinese Traditional."""
    if not text or language != "Chinese Traditional":
        return text
    converter = _converter("s2hk" if country == "Hong Kong" else "s2twp")
    if converter is None:
        return text
    try:
        return converter.convert(text)
    except Exception:
        errorLogging()
        return text

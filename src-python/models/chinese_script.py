"""Convert Simplified Chinese output to the Traditional script users expect.

Speech engines and translators often return Simplified characters even when
"Chinese Traditional" is selected. OpenCC converts them with Taiwan phrasing
(s2twp) or Hong Kong forms (s2hk).
"""

from threading import Lock
from typing import Optional

from utils import errorLogging

# config -> converter, or None once that config failed (logged once per config).
_converters: dict = {}
_lock = Lock()


def _reset_for_tests() -> None:
    with _lock:
        _converters.clear()


def _converter(config: str):
    with _lock:
        if config not in _converters:
            try:
                import opencc

                _converters[config] = opencc.OpenCC(config)
            except Exception:
                _converters[config] = None
                errorLogging()
        return _converters[config]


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

"""MyMemory (api.mymemory.translated.net): free online translator.

No key is needed. An email (``de``) raises the free daily quota; a key ties
requests to a MyMemory account. Each request takes at most 500 bytes of text,
so longer messages are split at sentence ends or spaces.
"""

import re
from time import monotonic
from typing import Any, List, Optional, Tuple

import requests

MYMEMORY_URL = "https://api.mymemory.translated.net/get"
MYMEMORY_MAX_QUERY_BYTES = 450
_QUOTA_WARNING = "MYMEMORY WARNING"
_SENTENCE_END = re.compile(r"[。！？!?.;；…]")


class MyMemoryError(Exception):
    """Failure; status_code 429 marks the daily quota so it enters cooldown."""

    def __init__(
        self, message: str, status_code: Optional[int] = None, category: Optional[str] = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.category = category


def _byte_prefix(text: str, limit: int) -> int:
    """Longest prefix length (in characters) that fits in ``limit`` UTF-8 bytes."""
    size = 0
    for index, char in enumerate(text):
        size += len(char.encode("utf-8"))
        if size > limit:
            return index
    return len(text)


def split_query(text: str, limit: int = MYMEMORY_MAX_QUERY_BYTES) -> List[Tuple[str, str]]:
    """Returns (piece, separator) pairs; joining piece + separator restores text."""
    parts: List[Tuple[str, str]] = []
    rest = text
    while len(rest.encode("utf-8")) > limit:
        window = rest[: _byte_prefix(rest, limit)]
        ends = [match.end() for match in _SENTENCE_END.finditer(window)]
        space = window.rfind(" ")
        if ends and ends[-1] > space:
            parts.append((rest[: ends[-1]], ""))
            rest = rest[ends[-1]:]
        elif space > 0:
            parts.append((rest[:space], " "))
            rest = rest[space + 1:]
        elif ends:
            parts.append((rest[: ends[-1]], ""))
            rest = rest[ends[-1]:]
        else:
            parts.append((window, ""))
            rest = rest[len(window):]
    parts.append((rest, ""))
    return parts


def _status(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class MyMemoryClient:
    def __init__(
        self,
        email: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 5.0,
        session: Any = None,
    ) -> None:
        self.email = email
        self.api_key = api_key
        self._timeout = timeout
        self._session = session if session is not None else requests.Session()

    def _translate_piece(self, text: str, source: str, target: str, timeout: float) -> str:
        params = {"q": text, "langpair": f"{source}|{target}"}
        if self.email:
            params["de"] = self.email
        if self.api_key:
            params["key"] = self.api_key
        # The URL carries the chat text, email and key: never let it reach logs.
        try:
            response = self._session.get(MYMEMORY_URL, params=params, timeout=timeout)
        except requests.Timeout:
            raise MyMemoryError("MyMemory timed out", category="timeout") from None
        except requests.RequestException as error:
            raise MyMemoryError(f"MyMemory network error ({type(error).__name__})") from None
        if response.status_code != 200:
            raise MyMemoryError(f"MyMemory HTTP {response.status_code}", status_code=response.status_code)
        payload = response.json()
        translated = str((payload.get("responseData") or {}).get("translatedText") or "")
        status = _status(payload.get("responseStatus"))
        if status == 429 or translated.upper().startswith(_QUOTA_WARNING):
            raise MyMemoryError("MyMemory daily quota reached", status_code=429)
        if status != 200:
            raise MyMemoryError(f"MyMemory error {status}: {translated[:200]}", status_code=status)
        return translated

    def translate(self, text: str, source: str, target: str, timeout: Optional[float] = None) -> str:
        # One deadline for the whole message, however many pieces it splits into.
        deadline = monotonic() + (self._timeout if timeout is None else timeout)
        parts = []
        for piece, separator in split_query(text):
            if not (piece or separator):
                continue
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise MyMemoryError("MyMemory timed out", category="timeout")
            parts.append(self._translate_piece(piece, source, target, remaining) + separator)
        return "".join(parts)

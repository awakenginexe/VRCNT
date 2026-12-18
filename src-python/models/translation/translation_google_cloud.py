"""Google Cloud Translation - Basic (v2) REST client using the user's API key."""

from typing import Any, Optional

import requests

GOOGLE_CLOUD_TRANSLATE_URL = "https://translation.googleapis.com/language/translate/v2"
GOOGLE_CLOUD_LANGUAGES_URL = f"{GOOGLE_CLOUD_TRANSLATE_URL}/languages"


class GoogleCloudTranslationError(Exception):
    """HTTP failure; status_code lets the translator classify rate limits."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response: Any = None,
        category: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = response
        self.category = category


class GoogleCloudTranslationClient:
    def __init__(self, api_key: str, timeout: float = 5.0, session: Any = None) -> None:
        self._api_key = api_key
        self._timeout = timeout
        self._session = session if session is not None else requests.Session()

    def _error(self, response: Any) -> GoogleCloudTranslationError:
        try:
            message = response.json().get("error", {}).get("message", "")
        except Exception:
            message = ""
        # Never let the key reach logs.
        message = str(message).replace(self._api_key, "[redacted]")
        return GoogleCloudTranslationError(
            f"Google Cloud Translation HTTP {response.status_code}: {message}",
            status_code=response.status_code,
            response=response,
        )

    def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        """Sends with the key in a header; network errors drop their URL and text."""
        try:
            return getattr(self._session, method)(
                url, headers={"X-goog-api-key": self._api_key}, **kwargs
            )
        except requests.Timeout:
            raise GoogleCloudTranslationError(
                "Google Cloud Translation timed out", category="timeout"
            ) from None
        except requests.RequestException as error:
            raise GoogleCloudTranslationError(
                f"Google Cloud Translation network error ({type(error).__name__})"
            ) from None

    def translate(self, text: str, source: str, target: str, timeout: Optional[float] = None) -> str:
        response = self._request(
            "post",
            GOOGLE_CLOUD_TRANSLATE_URL,
            json={"q": text, "source": source, "target": target, "format": "text"},
            timeout=self._timeout if timeout is None else timeout,
        )
        if response.status_code != 200:
            raise self._error(response)
        return response.json()["data"]["translations"][0]["translatedText"]

    def validate(self) -> bool:
        """True if the key works, False if Google rejects it; raises if it cannot tell."""
        response = self._request("get", GOOGLE_CLOUD_LANGUAGES_URL, timeout=self._timeout)
        if response.status_code == 200:
            return True
        # 403 is billing, API enablement or key restrictions: fixable without a new key.
        if response.status_code in (400, 401):
            return False
        raise self._error(response)

"""Translation helpers to convert non-Chinese tweet text into Simplified Chinese."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from typing import Protocol

from .config import AppConfig

logger = logging.getLogger(__name__)

_GOOGLE_REQUEST_INTERVAL = 1.0
_GOOGLE_RATE_LIMIT_COOLDOWN = 60.0


def _google_retry_after(error: urllib.error.HTTPError) -> float:
    """Honor Retry-After without retrying sooner than the default cooldown."""
    value = error.headers.get("Retry-After", "") if error.headers else ""
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            seconds = 0.0
    return max(_GOOGLE_RATE_LIMIT_COOLDOWN, seconds)


class Translator(Protocol):
    """Callable protocol for translating text into Chinese."""

    def translate_to_zh(self, text: str, source_lang: str = "auto") -> str:
        """Translate `text` to Simplified Chinese, or return fallback on failure."""


def _open_json(
    req: urllib.request.Request,
    proxy_url: str = "",
    timeout: float = 10.0,
) -> object:
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _translate_google(
    text: str,
    source_lang: str = "auto",
    proxy_url: str = "",
    timeout: float = 10.0,
) -> str:
    sl = source_lang if source_lang in {"en", "ja", "ko", "fr", "de", "es"} else "auto"
    query = urllib.parse.urlencode(
        {
            "client": "gtx",
            "sl": sl,
            "tl": "zh-CN",
            "dt": "t",
        }
    )
    url = f"https://translate.googleapis.com/translate_a/single?{query}"
    data = urllib.parse.urlencode({"q": text}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": "Mozilla/5.0"},
        method="POST",
    )
    payload = _open_json(req, proxy_url=proxy_url, timeout=timeout)
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        raise ValueError("Unexpected response shape from Google Translate")

    segments = [
        str(chunk[0])
        for chunk in payload[0]
        if isinstance(chunk, list) and chunk and chunk[0]
    ]
    translated = "".join(segments).strip()
    if not translated:
        raise ValueError("Empty translation returned by Google Translate")
    return translated


def _translate_openai(
    text: str,
    base_url: str,
    api_key: str,
    model: str,
    proxy_url: str = "",
    timeout: float = 20.0,
) -> str:
    endpoint = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps(
        {
            "model": model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a concise translator. Translate the user's social media post "
                        "into natural Simplified Chinese suitable for voice narration. "
                        "Output only the translated Chinese text without explanations."
                    ),
                },
                {"role": "user", "content": text},
            ],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    payload = _open_json(req, proxy_url=proxy_url, timeout=timeout)

    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list) or not choices:
        raise ValueError("Empty choices from OpenAI-compatible endpoint")
    message = choices[0].get("message") or {}
    content = str(message.get("content") or "").strip()
    if not content:
        raise ValueError("Empty message content from OpenAI-compatible endpoint")
    return content


class DefaultTranslator:
    """Translator supporting OpenAI-compatible LLMs and free Google Translate."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._google_next_request_at = 0.0
        self._google_cooldown_until = 0.0

    def _effective_provider(self) -> str:
        provider = self.config.translate_provider
        if provider == "auto":
            if self.config.llm_api_key:
                return "openai"
            return "google"
        return provider

    def translate_to_zh(self, text: str, source_lang: str = "auto") -> str:
        """Translate text into Simplified Chinese, falling back to original text on error."""
        stripped = text.strip()
        if not stripped or not self.config.translate_enabled:
            return text

        provider = self._effective_provider()
        if provider == "none":
            return text

        if provider == "openai" and self.config.llm_api_key:
            try:
                return _translate_openai(
                    stripped,
                    base_url=self.config.llm_base_url,
                    api_key=self.config.llm_api_key,
                    model=self.config.llm_model,
                    proxy_url=self.config.proxy_url,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("OpenAI translation failed, falling back to Google Translate: %s", exc)

        if time.monotonic() < self._google_cooldown_until:
            return text

        for attempt in range(2):
            delay = self._google_next_request_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._google_next_request_at = time.monotonic() + _GOOGLE_REQUEST_INTERVAL
            try:
                return _translate_google(
                    stripped,
                    source_lang=source_lang,
                    proxy_url=self.config.proxy_url,
                )
            except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                    cooldown = _google_retry_after(exc)
                    exc.close()
                    self._google_cooldown_until = time.monotonic() + cooldown
                    logger.warning(
                        "Google Translate rate limited (HTTP 429); pausing Google requests "
                        "for %.0fs and keeping original text during cooldown. "
                        "For Chinese translation, configure X_VOICE_LLM_API_KEY, "
                        "X_VOICE_LLM_BASE_URL and X_VOICE_LLM_MODEL in .env.",
                        cooldown,
                    )
                    return text
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()
                if attempt == 0:
                    time.sleep(1.0)
                    continue
                logger.warning("Google translation failed, keeping original text: %s", exc)
        return text

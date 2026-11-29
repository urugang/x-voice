"""Translation helpers to convert non-Chinese tweet text into Simplified Chinese."""

from __future__ import annotations

import html
import json
import logging
import re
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
_MYMEMORY_REQUEST_INTERVAL = 0.6
_MYMEMORY_RATE_LIMIT_COOLDOWN = 120.0
_MYMEMORY_CHUNK_LIMIT = 400

_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？\n])\s*")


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


def _infer_mymemory_source_lang(text: str, source_lang: str) -> str:
    if source_lang in {"en", "ja", "ko", "fr", "de", "es"}:
        return source_lang
    if _KANA_RE.search(text):
        return "ja"
    if _HANGUL_RE.search(text):
        return "ko"
    return "en"


def _split_chunks(text: str, limit: int = _MYMEMORY_CHUNK_LIMIT) -> list[str]:
    """Split text into chunks within `limit` characters for GET API limits."""
    if len(text) <= limit:
        return [text]

    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(text) if p.strip()]
    chunks: list[str] = []
    current = ""
    for part in parts:
        if len(part) > limit:
            if current:
                chunks.append(current)
                current = ""
            for i in range(0, len(part), limit):
                chunks.append(part[i : i + limit])
            continue
        candidate = f"{current} {part}".strip() if current else part
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = part
    if current:
        chunks.append(current)
    return chunks or [text[:limit]]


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


def _translate_mymemory(
    text: str,
    source_lang: str = "auto",
    proxy_url: str = "",
    email: str = "",
    timeout: float = 10.0,
) -> str:
    sl = _infer_mymemory_source_lang(text, source_lang)
    translated_parts: list[str] = []
    for chunk in _split_chunks(text, limit=_MYMEMORY_CHUNK_LIMIT):
        params = {
            "q": chunk,
            "langpair": f"{sl}|zh-CN",
        }
        if email:
            params["de"] = email
        query = urllib.parse.urlencode(params)
        url = f"https://api.mymemory.translated.net/get?{query}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            method="GET",
        )
        payload = _open_json(req, proxy_url=proxy_url, timeout=timeout)
        if not isinstance(payload, dict):
            raise ValueError("Unexpected response shape from MyMemory")
        if payload.get("quotaFinished"):
            raise RuntimeError("MyMemory daily quota finished")
        status = int(payload.get("responseStatus") or 200)
        if status == 429:
            raise RuntimeError("MyMemory rate limited (429)")
        if status != 200:
            raise ValueError(f"MyMemory returned status {status}")
        response_data = payload.get("responseData") or {}
        translated = html.unescape(str(response_data.get("translatedText") or "")).strip()
        if not translated:
            raise ValueError("Empty translation returned by MyMemory")
        translated_parts.append(translated)
    return " ".join(translated_parts).strip()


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
    """Translator supporting OpenAI-compatible LLMs, Google Translate, and MyMemory fallback."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._google_next_request_at = 0.0
        self._google_cooldown_until = 0.0
        self._mymemory_next_request_at = 0.0
        self._mymemory_email_cooldowns: dict[str, float] = {}
        self._mymemory_email_index = 0

    def _effective_provider(self) -> str:
        return self.config.translate_provider

    def _try_google(self, text: str, source_lang: str) -> str | None:
        if time.monotonic() < self._google_cooldown_until:
            return None

        for attempt in range(2):
            delay = self._google_next_request_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._google_next_request_at = time.monotonic() + _GOOGLE_REQUEST_INTERVAL
            try:
                return _translate_google(
                    text,
                    source_lang=source_lang,
                    proxy_url=self.config.proxy_url,
                )
            except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                    cooldown = _google_retry_after(exc)
                    exc.close()
                    self._google_cooldown_until = time.monotonic() + cooldown
                    logger.warning(
                        "Google Translate rate limited (HTTP 429); cooling down %.0fs "
                        "and falling back to MyMemory.",
                        cooldown,
                    )
                    return None
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()
                if attempt == 0:
                    time.sleep(1.0)
                    continue
                logger.warning("Google translation failed, trying fallback: %s", exc)
        return None

    def _try_mymemory(self, text: str, source_lang: str) -> str | None:
        email_slots = list(self.config.mymemory_emails) or [""]
        total_slots = len(email_slots)
        start_idx = self._mymemory_email_index
        proxy_candidates = [self.config.proxy_url, ""] if self.config.proxy_url else ["", ""]

        for offset in range(total_slots):
            slot_idx = (start_idx + offset) % total_slots
            email = email_slots[slot_idx]
            if time.monotonic() < self._mymemory_email_cooldowns.get(email, 0.0):
                continue

            self._mymemory_email_index = slot_idx
            quota_exhausted = False
            for idx, proxy_url in enumerate(proxy_candidates):
                delay = self._mymemory_next_request_at - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self._mymemory_next_request_at = time.monotonic() + _MYMEMORY_REQUEST_INTERVAL
                try:
                    kwargs = {"source_lang": source_lang, "proxy_url": proxy_url}
                    if email:
                        kwargs["email"] = email
                    return _translate_mymemory(text, **kwargs)
                except Exception as exc:  # noqa: BLE001
                    is_http_429 = isinstance(exc, urllib.error.HTTPError) and exc.code == 429
                    if isinstance(exc, urllib.error.HTTPError):
                        exc.close()
                    msg = str(exc).lower()
                    if is_http_429 or "quota" in msg or "429" in msg:
                        self._mymemory_email_cooldowns[email] = (
                            time.monotonic() + _MYMEMORY_RATE_LIMIT_COOLDOWN
                        )
                        self._mymemory_email_index = (slot_idx + 1) % total_slots
                        if total_slots > 1:
                            logger.warning(
                                "MyMemory quota/rate limit reached for email #%d, switching to next.",
                                slot_idx + 1,
                            )
                        else:
                            logger.warning("MyMemory translation rate limited: %s", exc)
                        quota_exhausted = True
                        break
                    if idx == 0:
                        logger.debug("MyMemory attempt 1 failed (%s), retrying...", exc)
                        continue
                    logger.warning("MyMemory translation failed: %s", exc)

            if not quota_exhausted:
                return None
        return None

    def translate_to_zh(self, text: str, source_lang: str = "auto") -> str:
        """Translate text into Simplified Chinese, falling back across providers."""
        stripped = text.strip()
        if not stripped or not self.config.translate_enabled:
            return text

        provider = self._effective_provider()
        if provider == "none":
            return text

        if provider in {"auto", "openai"} and self.config.llm_api_key:
            try:
                return _translate_openai(
                    stripped,
                    base_url=self.config.llm_base_url,
                    api_key=self.config.llm_api_key,
                    model=self.config.llm_model,
                    proxy_url=self.config.proxy_url,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("OpenAI translation failed, falling back to free translators: %s", exc)
                if provider == "openai":
                    return text

        if provider in {"auto", "google"}:
            google_result = self._try_google(stripped, source_lang)
            if google_result:
                return google_result

        if provider in {"auto", "mymemory"}:
            mymemory_result = self._try_mymemory(stripped, source_lang)
            if mymemory_result:
                return mymemory_result

        return text

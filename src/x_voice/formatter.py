"""Tweet text cleaning, Chinese translation, and speech script formatting."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from .config import AppConfig
from .fetcher import TweetItem
from .translator import Translator

_URL_RE = re.compile(r"https?://\S+")
_MENTION_AT_RE = re.compile(r"(?<!\w)@([A-Za-z0-9_]{1,30})")
_HASHTAG_RE = re.compile(r"(?<!\w)#([^\s#]+)")
_RT_PREFIX_RE = re.compile(r"^RT\s+@[A-Za-z0-9_]+:\s*", re.IGNORECASE)
_LEADING_MENTIONS_RE = re.compile(r"^(?:@[A-Za-z0-9_]{1,30}\s+)+")
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE00-\uFE0F\u200D]+")
_WHITESPACE_RE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff]")
_LATIN_RE = re.compile(r"[A-Za-z]")


@dataclass(frozen=True)
class SpeechItem:
    """Prepared utterance and target voice for TTS."""

    tweet: TweetItem
    lang: str
    voice: str
    speech_text: str
    source_lang: str = ""
    translated: bool = False
    is_reply: bool = False
    reply_index: int = 0
    parent_tweet_id: str = ""


def clean_text(raw_text: str, strip_leading_mentions: bool = False) -> str:
    """Clean URLs, emojis, HTML entities, hashtags, and noisy whitespace for TTS."""
    text = html.unescape(raw_text or "")
    text = _RT_PREFIX_RE.sub("", text)
    if strip_leading_mentions:
        text = _LEADING_MENTIONS_RE.sub("", text)
    text = _URL_RE.sub("", text)
    text = _EMOJI_RE.sub(" ", text)
    text = _HASHTAG_RE.sub(r"\1", text)
    text = _MENTION_AT_RE.sub(r"\1", text)
    lines = [line.strip(" ／＼") for line in text.splitlines() if line.strip(" ／＼")]
    sep = (
        "、"
        if any(_KANA_RE.search(line) for line in lines)
        else ("，" if any(_CJK_RE.search(line) for line in lines) else ". ")
    )
    joined = sep.join(lines)
    return _WHITESPACE_RE.sub(" ", joined).strip(" 、，.")


def detect_language(text: str, declared_lang: str = "") -> str:
    """Detect whether text is Chinese, Japanese, Korean, or other (defaulting to English)."""
    decl = declared_lang.lower()
    kana_chars = len(_KANA_RE.findall(text))
    hangul_chars = len(_HANGUL_RE.findall(text))
    cjk_chars = len(_CJK_RE.findall(text))
    latin_chars = len(_LATIN_RE.findall(text))

    if kana_chars >= 1:
        return "ja"

    if hangul_chars >= 2 or (decl.startswith("ko") and hangul_chars >= 1):
        return "ko"

    total_alpha = cjk_chars + latin_chars + kana_chars + hangul_chars
    if cjk_chars > 0 and total_alpha > 0:
        cjk_ratio = cjk_chars / total_alpha
        if cjk_ratio >= 0.35 or (cjk_chars >= 1 and latin_chars <= 3):
            return "zh"
        if decl.startswith("zh") and cjk_chars >= 2:
            return "zh"
    elif decl.startswith("zh") and cjk_chars > 0:
        return "zh"

    return "en"


def _truncate(text: str, max_chars: int, lang: str) -> str:
    if len(text) <= max_chars:
        return text
    suffix = "……以下略" if lang == "ja" else ("……后略" if lang == "zh" else "... truncated.")
    cutoff = max(1, max_chars - len(suffix))
    return text[:cutoff].rstrip(" 、，,;.") + suffix


def _voice_for_lang(lang: str, config: AppConfig) -> str:
    if lang == "zh":
        return config.voice_zh
    if lang == "ja":
        return config.voice_ja
    return config.voice_en


def _extract_bodies(tweet: TweetItem, is_reply: bool = False) -> tuple[str, str]:
    raw_body = tweet.text.strip()
    if not raw_body and tweet.article_title:
        raw_body = tweet.article_title
        if tweet.article_text:
            raw_body = f"{tweet.article_title}。{tweet.article_text}"

    body = clean_text(raw_body, strip_leading_mentions=is_reply)
    quoted_body = clean_text(tweet.quoted_text or "") if tweet.quoted_text else ""
    return body, quoted_body


def is_speakable_tweet(
    tweet: TweetItem,
    config: AppConfig,
    is_reply: bool = False,
) -> bool:
    """Return True if a tweet has readable content and is not skipped by config."""
    if tweet.is_promoted or (config.skip_retweets and tweet.is_retweet):
        return False
    body, quoted_body = _extract_bodies(tweet, is_reply=is_reply)
    return bool(body or quoted_body)


def _maybe_translate_part(
    text: str,
    declared_lang: str,
    max_chars: int,
    config: AppConfig,
    translator: Translator | None,
) -> tuple[str, str, bool]:
    """Translate a non-Chinese text segment to Chinese if translation is active."""
    if not text:
        return "", "", False

    src_lang = detect_language(text, declared_lang)
    truncated = _truncate(text, max_chars, src_lang)

    if src_lang == "zh" or translator is None or not config.translate_enabled:
        return truncated, src_lang, False

    translated_text = translator.translate_to_zh(truncated, source_lang=src_lang)
    if translated_text and translated_text.strip() != truncated.strip():
        final_text = _truncate(translated_text.strip(), max_chars, "zh")
        return final_text, src_lang, True
    return truncated, src_lang, False


def build_speech_item(
    tweet: TweetItem,
    config: AppConfig,
    translator: Translator | None = None,
    is_reply: bool = False,
    reply_index: int = 0,
    parent_tweet_id: str = "",
) -> SpeechItem | None:
    """Convert a TweetItem into a SpeechItem, translating non-Chinese content to Chinese."""
    if tweet.is_promoted or (config.skip_retweets and tweet.is_retweet):
        return None

    body, quoted_body = _extract_bodies(tweet, is_reply=is_reply)
    if not body and not quoted_body:
        return None

    body_text, body_src_lang, body_translated = _maybe_translate_part(
        body, tweet.lang, config.max_chars_per_tweet, config, translator
    )
    quoted_limit = max(120, config.max_chars_per_tweet // 2)
    quoted_text, quoted_src_lang, quoted_translated = _maybe_translate_part(
        quoted_body, "", quoted_limit, config, translator
    )

    source_lang = body_src_lang or quoted_src_lang
    translated = body_translated or quoted_translated

    combined = f"{body_text} {quoted_text}".strip()
    target_lang = "zh" if translated else detect_language(combined, tweet.lang)
    voice = _voice_for_lang(target_lang, config)

    author = tweet.author_name or tweet.author_screen_name or "Someone"
    if target_lang == "zh":
        if is_reply:
            prefix = f"第 {reply_index} 条跟帖，" if reply_index > 0 else "跟帖，"
            utterance = f"{prefix}{author} 说：{body_text}" if body_text else f"{prefix}{author} 转发引用"
        elif tweet.is_retweet and tweet.retweeted_by:
            utterance = (
                f"{tweet.retweeted_by} 转发了 {author} 的推文：{body_text}"
                if body_text
                else f"{tweet.retweeted_by} 转发了 {author} 的推文"
            )
        else:
            utterance = f"{author} 说：{body_text}" if body_text else f"{author} 转发引用"
        if quoted_text:
            q_author = tweet.quoted_author_name or "他人"
            utterance = f"{utterance}。引用 {q_author} 说：{quoted_text}"
    elif target_lang == "ja":
        if is_reply:
            prefix = f"返信 {reply_index}、" if reply_index > 0 else "返信、"
            utterance = (
                f"{prefix}{author} さんの投稿：{body_text}"
                if body_text
                else f"{prefix}{author} さんの引用投稿"
            )
        elif tweet.is_retweet and tweet.retweeted_by:
            utterance = (
                f"{tweet.retweeted_by} さんが {author} さんの投稿をリポスト：{body_text}"
                if body_text
                else f"{tweet.retweeted_by} さんが {author} さんの投稿をリポスト"
            )
        else:
            utterance = (
                f"{author} さんの投稿：{body_text}" if body_text else f"{author} さんの引用投稿"
            )
        if quoted_text:
            q_author = tweet.quoted_author_name or "他の方"
            utterance = f"{utterance}。引用 {q_author} さん：{quoted_text}"
    else:
        if is_reply:
            prefix = f"Reply {reply_index}, " if reply_index > 0 else "Reply, "
            utterance = f"{prefix}{author} posted: {body_text}" if body_text else f"{prefix}{author} quoted"
        elif tweet.is_retweet and tweet.retweeted_by:
            utterance = (
                f"{tweet.retweeted_by} reposted {author}: {body_text}"
                if body_text
                else f"{tweet.retweeted_by} reposted {author}"
            )
        else:
            utterance = f"{author} posted: {body_text}" if body_text else f"{author} quoted"
        if quoted_text:
            q_author = tweet.quoted_author_name or "someone"
            utterance = f"{utterance}. Quoting {q_author}: {quoted_text}"

    return SpeechItem(
        tweet=tweet,
        lang=target_lang,
        voice=voice,
        speech_text=utterance,
        source_lang=source_lang,
        translated=translated,
        is_reply=is_reply,
        reply_index=reply_index,
        parent_tweet_id=parent_tweet_id,
    )

"""Tests for tweet text cleaning, formatting, and language detection."""

from __future__ import annotations

import unittest
from pathlib import Path

from x_voice.config import AppConfig
from x_voice.fetcher import TweetItem
from x_voice.formatter import build_speech_item, clean_text, detect_language


def _make_config(**overrides) -> AppConfig:
    cfg = AppConfig(
        project_root=Path("/tmp"),
        data_dir=Path("/tmp/data"),
        db_path=Path("/tmp/data/state.db"),
        lock_path=Path("/tmp/data/x-voice.lock"),
        twitter_bin=Path("/tmp/twitter"),
    )
    for k, v in overrides.items():
        setattr(cfg, k, v)
    return cfg


class _StubTranslator:
    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = mapping
        self.calls: list[tuple[str, str]] = []

    def translate_to_zh(self, text: str, source_lang: str = "auto") -> str:
        self.calls.append((text, source_lang))
        return self.mapping.get(text, text)


class FormatterTests(unittest.TestCase):
    def test_clean_text_removes_urls_emojis_and_normalizes_symbols(self) -> None:
        raw = "RT @alice: Check out #AI &amp; @bob here 🚀 https://t.co/abc123\n第二行测试"
        cleaned = clean_text(raw)
        self.assertEqual(cleaned, "Check out AI & bob here，第二行测试")

    def test_detect_language_zh_ja_and_en(self) -> None:
        self.assertEqual(detect_language("今天开源了一个新项目 LLM"), "zh")
        self.assertEqual(detect_language("好評販売中！今年の冬はモスでごほうび"), "ja")
        self.assertEqual(detect_language("新作発表の件"), "ja")
        self.assertEqual(detect_language("反向操作妻子的闺蜜", "ja"), "zh")
        self.assertEqual(
            detect_language("Why 华为 and ByteDance are investing heavily in AI infrastructure today", "en"),
            "en",
        )
        self.assertEqual(detect_language("New open source release today", "en"), "en")
        self.assertEqual(detect_language("OpenAI 发布 ChatGPT Mac 版", "zh-cn"), "zh")
        self.assertEqual(detect_language("Hi", "zh-cn"), "en")

    def test_build_speech_item_skips_empty_url_only_tweet(self) -> None:
        tweet = TweetItem(
            id="1",
            text="https://t.co/onlylink",
            author_name="Alice",
            author_screen_name="alice",
            created_at="",
            created_at_iso="",
        )
        self.assertIsNone(build_speech_item(tweet, _make_config()))

    def test_build_speech_item_respects_skip_retweets(self) -> None:
        tweet = TweetItem(
            id="2",
            text="Hello world",
            author_name="Bob",
            author_screen_name="bob",
            created_at="",
            created_at_iso="",
            is_retweet=True,
            retweeted_by="Alice",
        )
        self.assertIsNone(build_speech_item(tweet, _make_config(skip_retweets=True)))
        item = build_speech_item(tweet, _make_config(skip_retweets=False))
        self.assertIsNotNone(item)
        assert item is not None
        self.assertEqual(item.voice, "en-US-AriaNeural")
        self.assertIn("Alice reposted Bob", item.speech_text)

    def test_build_speech_item_includes_quote_and_truncates(self) -> None:
        tweet = TweetItem(
            id="3",
            text="这是一条很长的中文推文" * 10,
            author_name="张三",
            author_screen_name="zhangsan",
            created_at="",
            created_at_iso="",
            lang="zh",
            quoted_author_name="李四",
            quoted_text="引用内容在这里",
        )
        item = build_speech_item(tweet, _make_config(max_chars_per_tweet=60))
        self.assertIsNotNone(item)
        assert item is not None
        self.assertEqual(item.voice, "zh-CN-XiaoxiaoNeural")
        self.assertIn("……后略", item.speech_text)
        self.assertIn("引用 李四 说：引用内容在这里", item.speech_text)

    def test_build_speech_item_translates_non_chinese_to_chinese(self) -> None:
        tweet = TweetItem(
            id="4",
            text="New open source model released today",
            author_name="Alice",
            author_screen_name="alice",
            created_at="",
            created_at_iso="",
            lang="en",
            quoted_author_name="Bob",
            quoted_text="Benchmark results look solid",
        )
        stub = _StubTranslator(
            {
                "New open source model released today": "今天发布了新的开源模型",
                "Benchmark results look solid": "基准测试结果看起来很扎实",
            }
        )
        item = build_speech_item(tweet, _make_config(translate_enabled=True), translator=stub)
        self.assertIsNotNone(item)
        assert item is not None
        self.assertTrue(item.translated)
        self.assertEqual(item.source_lang, "en")
        self.assertEqual(item.lang, "zh")
        self.assertEqual(item.voice, "zh-CN-XiaoxiaoNeural")
        self.assertEqual(
            item.speech_text,
            "Alice 说：今天发布了新的开源模型。引用 Bob 说：基准测试结果看起来很扎实",
        )

    def test_build_speech_item_skips_translation_for_chinese(self) -> None:
        tweet = TweetItem(
            id="5",
            text="本来就是中文内容，不需要翻译",
            author_name="王五",
            author_screen_name="wangwu",
            created_at="",
            created_at_iso="",
            lang="zh",
        )
        stub = _StubTranslator({})
        item = build_speech_item(tweet, _make_config(translate_enabled=True), translator=stub)
        self.assertIsNotNone(item)
        assert item is not None
        self.assertFalse(item.translated)
        self.assertEqual(stub.calls, [])
        self.assertEqual(item.voice, "zh-CN-XiaoxiaoNeural")

    def test_reply_strips_leading_mentions_and_translates(self) -> None:
        reply = TweetItem(
            id="6",
            text="@alice @bob Totally agree with this point",
            author_name="Charlie",
            author_screen_name="charlie",
            created_at="",
            created_at_iso="",
            lang="en",
        )
        stub = _StubTranslator({"Totally agree with this point": "完全同意这个观点"})
        item = build_speech_item(
            reply,
            _make_config(translate_enabled=True),
            translator=stub,
            is_reply=True,
            reply_index=2,
            parent_tweet_id="1",
        )
        self.assertIsNotNone(item)
        assert item is not None
        self.assertTrue(item.is_reply)
        self.assertEqual(item.reply_index, 2)
        self.assertEqual(item.speech_text, "第 2 条跟帖，Charlie 说：完全同意这个观点")

    def test_empty_mention_only_reply_is_skipped(self) -> None:
        reply = TweetItem(
            id="7",
            text="@alice @bob https://t.co/onlyimg",
            author_name="Dave",
            author_screen_name="dave",
            created_at="",
            created_at_iso="",
        )
        self.assertIsNone(
            build_speech_item(reply, _make_config(), is_reply=True, reply_index=1)
        )


if __name__ == "__main__":
    unittest.main()

"""Integration tests for runner pipeline using fixture JSON and mock speaker."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from x_voice.config import AppConfig
from x_voice.runner import run_once


class _FakeTranslator:
    def translate_to_zh(self, text: str, source_lang: str = "auto") -> str:
        return f"译文：{text}"


class RunnerTests(unittest.TestCase):
    def test_run_once_deduplicates_and_caps_speak_count(self) -> None:
        fixture = [
            {
                "id": "t1",
                "text": "第一条中文测试推文 https://t.co/1",
                "author": {"name": "小明", "screenName": "xiaoming"},
                "createdAt": "Sat Nov 28 04:00:00 +0000 2026",
                "createdAtISO": "2026-11-28T04:00:00Z",
                "isRetweet": False,
                "lang": "zh",
            },
            {
                "id": "t2",
                "text": "Second English tweet for testing",
                "author": {"name": "Bob", "screenName": "bob"},
                "createdAt": "Sat Nov 28 04:01:00 +0000 2026",
                "createdAtISO": "2026-11-28T04:01:00Z",
                "isRetweet": False,
                "lang": "en",
            },
            {
                "id": "t3",
                "text": "Third overflow tweet should be marked seen without speaking",
                "author": {"name": "Carol", "screenName": "carol"},
                "createdAt": "Sat Nov 28 04:02:00 +0000 2026",
                "createdAtISO": "2026-11-28T04:02:00Z",
                "isRetweet": False,
                "lang": "en",
            },
        ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            json_path = root / "feed.json"
            json_path.write_text(json.dumps(fixture), encoding="utf-8")

            cfg = AppConfig(
                project_root=root,
                data_dir=root / "data",
                db_path=root / "data" / "state.db",
                lock_path=root / "data" / "x-voice.lock",
                twitter_bin=root / "twitter",
                max_speak_per_run=2,
            )

            spoken_ids: list[str] = []

            def fake_speaker(items, _cfg, dry_run=False):
                spoken_ids.extend(item.tweet.id for item in items)
                return list(items)

            # First run speaks t1 and t2, marks t3 as seen (overflow).
            translated_calls: list[str] = []

            class _CountingTranslator(_FakeTranslator):
                def translate_to_zh(self, text: str, source_lang: str = "auto") -> str:
                    translated_calls.append(text)
                    return super().translate_to_zh(text, source_lang)

            count1 = run_once(
                cfg,
                input_json=json_path,
                speaker=fake_speaker,
                translator=_CountingTranslator(),
            )
            self.assertEqual(count1, 2)
            self.assertEqual(spoken_ids, ["t1", "t2"])
            # Overflow tweet t3 must not trigger translation calls.
            self.assertEqual(translated_calls, ["Second English tweet for testing"])

            # Second run with same feed speaks 0 tweets.
            spoken_ids.clear()
            count2 = run_once(cfg, input_json=json_path, speaker=fake_speaker)
            self.assertEqual(count2, 0)
            self.assertEqual(spoken_ids, [])

    def test_dry_run_does_not_persist_by_default(self) -> None:
        fixture = [
            {
                "id": "t99",
                "text": "Dry run test tweet",
                "author": {"name": "Dan", "screenName": "dan"},
                "lang": "en",
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            json_path = root / "feed.json"
            json_path.write_text(json.dumps(fixture), encoding="utf-8")
            cfg = AppConfig(
                project_root=root,
                data_dir=root / "data",
                db_path=root / "data" / "state.db",
                lock_path=root / "data" / "x-voice.lock",
                twitter_bin=root / "twitter",
                translate_enabled=False,
            )
            count1 = run_once(cfg, input_json=json_path, dry_run=True)
            count2 = run_once(cfg, input_json=json_path, dry_run=True)
            self.assertEqual(count1, 1)
            self.assertEqual(count2, 1)

    def test_run_once_fetches_and_translates_replies_in_order(self) -> None:
        from x_voice.fetcher import TweetItem

        fixture = [
            {
                "id": "m1",
                "text": "主推文中文测试",
                "author": {"name": "甲", "screenName": "jia"},
                "lang": "zh",
            }
        ]
        fake_replies = [
            TweetItem("r1", "@jia Great point", "Bob", "bob", "", "", lang="en"),
            TweetItem("r2", "@jia 说得对", "乙", "yi", "", "", lang="zh"),
            TweetItem("r3", "@jia Overflow reply", "Cara", "cara", "", "", lang="en"),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            json_path = root / "feed.json"
            json_path.write_text(json.dumps(fixture), encoding="utf-8")
            cfg = AppConfig(
                project_root=root,
                data_dir=root / "data",
                db_path=root / "data" / "state.db",
                lock_path=root / "data" / "x-voice.lock",
                twitter_bin=root / "twitter",
                include_replies=True,
                max_replies_per_tweet=2,
                reply_fetch_delay_seconds=0.0,
            )

            spoken_texts: list[str] = []

            def fake_speaker(items, _cfg, dry_run=False):
                spoken_texts.extend(item.speech_text for item in items)
                return list(items)

            class _StubTranslator:
                def translate_to_zh(self, text: str, source_lang: str = "auto") -> str:
                    return f"中文[{text}]"

            count = run_once(
                cfg,
                input_json=json_path,
                speaker=fake_speaker,
                translator=_StubTranslator(),
                reply_fetcher=lambda _cfg, _tid, count=5: fake_replies,
            )
            self.assertEqual(count, 3)
            self.assertEqual(
                spoken_texts,
                [
                    "甲 说：主推文中文测试",
                    "第 1 条跟帖，Bob 说：中文[Great point]",
                    "第 2 条跟帖，乙 说：说得对",
                ],
            )


if __name__ == "__main__":
    unittest.main()

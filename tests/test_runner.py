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
    def test_official_ads_skip_translation_and_replies_without_using_speak_slots(self) -> None:
        from unittest import mock

        from x_voice.fetcher import TweetItem
        from x_voice.store import SeenStore

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            json_path = root / "feed.json"
            json_path.write_text(json.dumps([
                {"id": "ad", "text": "Sponsored product", "isPromoted": True},
                {"id": "normal", "text": "Thoughts on advertising", "lang": "en"},
            ]), encoding="utf-8")
            config = AppConfig(root, root, root / "state.db", root / "lock", root / "twitter",
                               max_speak_per_run=1, max_replies_per_tweet=1)
            translator = mock.Mock()
            translator.translate_to_zh.side_effect = lambda text, source_lang="auto": f"译文：{text}"
            replies = mock.Mock(return_value=[
                TweetItem("ad-reply", "Promoted reply", "A", "a", "", "", is_promoted=True),
                TweetItem("reply", "A regular reply", "B", "b", "", ""),
            ])
            spoken = []

            def speaker(items, _config, dry_run=False):
                spoken.extend(item.tweet.id for item in items)
                return items

            count = run_once(config, input_json=json_path, speaker=speaker,
                             translator=translator, reply_fetcher=replies)
            self.assertEqual(count, 2)
            self.assertEqual(spoken, ["normal", "reply"])
            replies.assert_called_once_with(config, "normal", count=5)
            self.assertEqual([call.args[0] for call in translator.translate_to_zh.call_args_list],
                             ["Thoughts on advertising", "A regular reply"])
            self.assertEqual(SeenStore(config.db_path).get_seen_ids(["ad", "ad-reply"]), {"ad", "ad-reply"})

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

    def test_streaming_order_and_incremental_persistence_on_interrupt(self) -> None:
        from x_voice.fetcher import TweetItem
        from x_voice.store import SeenStore

        fixture = [
            {"id": "m1", "text": "第一条推文", "author": {"name": "A", "screenName": "a"}, "lang": "zh"},
            {"id": "m2", "text": "第二条推文", "author": {"name": "B", "screenName": "b"}, "lang": "zh"},
        ]
        replies_map = {
            "m1": [TweetItem("r1", "第一条跟帖", "C", "c", "", "", lang="zh")],
            "m2": [TweetItem("r2", "第二条跟帖", "D", "d", "", "", lang="zh")],
        }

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

            events: list[str] = []

            def recording_reply_fetcher(_cfg, tid, count=5):
                events.append(f"fetch_replies:{tid}")
                return replies_map[tid]

            def recording_speaker(items, _cfg, dry_run=False):
                for it in items:
                    events.append(f"speak:{it.tweet.id}")
                return list(items)

            count = run_once(
                cfg,
                input_json=json_path,
                speaker=recording_speaker,
                reply_fetcher=recording_reply_fetcher,
            )
            self.assertEqual(count, 4)
            # Each main tweet and its replies are prepared as a group, then spoken continuously.
            self.assertEqual(
                events,
                [
                    "fetch_replies:m1",
                    "speak:m1",
                    "speak:r1",
                    "fetch_replies:m2",
                    "speak:m2",
                    "speak:r2",
                ],
            )

            # Verify partial progress is persisted immediately if interrupted mid-run.
            db2 = root / "data" / "state2.db"
            cfg2 = AppConfig(
                project_root=root,
                data_dir=root / "data",
                db_path=db2,
                lock_path=root / "data" / "x-voice2.lock",
                twitter_bin=root / "twitter",
                include_replies=True,
                max_replies_per_tweet=2,
                reply_fetch_delay_seconds=0.0,
            )

            def interrupting_speaker(items, _cfg, dry_run=False):
                if items[0].tweet.id == "r1":
                    raise KeyboardInterrupt()
                return list(items)

            with self.assertRaises(KeyboardInterrupt):
                run_once(
                    cfg2,
                    input_json=json_path,
                    speaker=interrupting_speaker,
                    reply_fetcher=lambda _c, tid, count=5: replies_map[tid],
                )

            seen_after_interrupt = SeenStore(db2).get_seen_ids(["m1", "r1", "m2", "r2"])
            self.assertEqual(seen_after_interrupt, {"m1"})

    def test_pipelined_presynthesis_plays_group_continuously(self) -> None:
        from unittest import mock

        from x_voice.fetcher import TweetItem
        from x_voice.store import SeenStore

        fixture = [
            {"id": "m1", "text": "第一条推文", "author": {"name": "A", "screenName": "a"}, "lang": "zh"},
        ]
        replies_map = {
            "m1": [
                TweetItem("r1", "跟帖一", "B", "b", "", "", lang="zh"),
                TweetItem("r2", "跟帖二", "C", "c", "", "", lang="zh"),
            ]
        }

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

            timeline_events: list[str] = []

            def fake_synth(text, voice, rate, out_path, proxy_url=""):
                timeline_events.append(f"synth:{text}")
                out_path.write_bytes(b"mp3")

            def fake_play(audio_path):
                timeline_events.append(f"play:{audio_path.exists()}")

            with (
                mock.patch("x_voice.runner.resolve_player_command", return_value=["ffplay"]),
                mock.patch("x_voice.tts.resolve_player_command", return_value=["ffplay"]),
                mock.patch("x_voice.tts.synthesize_audio", side_effect=fake_synth),
                mock.patch("x_voice.tts.play_audio", side_effect=fake_play),
            ):
                count = run_once(
                    cfg,
                    input_json=json_path,
                    reply_fetcher=lambda _c, tid, count=5: replies_map[tid],
                )

            self.assertEqual(count, 3)
            # All 3 items in group m1 are synthesized BEFORE playback starts for gapless output.
            self.assertEqual(
                timeline_events,
                [
                    "synth:A 说：第一条推文",
                    "synth:第 1 条跟帖，B 说：跟帖一",
                    "synth:第 2 条跟帖，C 说：跟帖二",
                    "play:True",
                    "play:True",
                    "play:True",
                ],
            )
            self.assertEqual(
                SeenStore(cfg.db_path).get_seen_ids(["m1", "r1", "r2"]),
                {"m1", "r1", "r2"},
            )

    def test_format_display_line_appends_tweet_url(self) -> None:
        from x_voice.fetcher import TweetItem
        from x_voice.formatter import SpeechItem
        from x_voice.tts import format_display_line

        main_item = SpeechItem(
            tweet=TweetItem("12345", "hello", "Alice", "alice", "", "", lang="en"),
            lang="zh",
            voice="zh-CN-XiaoxiaoNeural",
            speech_text="Alice 说：你好",
            source_lang="en",
            translated=True,
        )
        reply_item = SpeechItem(
            tweet=TweetItem("67890", "hi", "Bob", "bob", "", "", lang="zh"),
            lang="zh",
            voice="zh-CN-XiaoxiaoNeural",
            speech_text="第 1 条跟帖，Bob 说：嗨",
            is_reply=True,
            reply_index=1,
            parent_tweet_id="12345",
        )
        self.assertEqual(
            format_display_line("1/2", main_item),
            "[1/2] @alice [译自en] Alice 说：你好 https://x.com/alice/status/12345",
        )
        self.assertEqual(
            format_display_line("1.1", reply_item),
            "  ↳ [1.1] @bob 第 1 条跟帖，Bob 说：嗨 https://x.com/bob/status/67890",
        )


if __name__ == "__main__":
    unittest.main()

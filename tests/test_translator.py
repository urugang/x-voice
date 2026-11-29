"""Tests for DefaultTranslator and translation provider selection."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.error
from email.message import Message
from email.utils import formatdate
from pathlib import Path
from unittest import mock

from x_voice.config import AppConfig
from x_voice.translator import (
    DefaultTranslator,
    _google_retry_after,
    _open_json,
    _split_chunks,
    _translate_google,
    _translate_mymemory,
)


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


class _FakeHTTPResp:
    def __init__(self, payload: object) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self) -> bytes:
        return self._raw


class TranslatorTests(unittest.TestCase):
    def test_translate_google_joins_segments(self) -> None:
        fake_payload = [[["你好世界，", "Hello world, "], ["测试成功。", "test ok."]]]
        with mock.patch("x_voice.translator._open_json", return_value=fake_payload):
            result = _translate_google("Hello world, test ok.", source_lang="en")
        self.assertEqual(result, "你好世界，测试成功。")

    def test_open_json_configures_proxy_handler(self) -> None:
        import urllib.request

        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = _FakeHTTPResp({"ok": True})
        with (
            mock.patch("urllib.request.ProxyHandler") as proxy_handler_cls,
            mock.patch("urllib.request.build_opener", return_value=fake_opener),
        ):
            req = urllib.request.Request("https://example.com")
            res = _open_json(req, proxy_url="http://localhost:10809")

        self.assertEqual(res, {"ok": True})
        proxy_handler_cls.assert_called_once_with(
            {"http": "http://localhost:10809", "https": "http://localhost:10809"}
        )

    def test_config_default_proxy_and_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("x_voice.config._is_local_proxy_listening", return_value=True),
            ):
                cfg = AppConfig.from_env(project_root=root)
                self.assertEqual(cfg.proxy_url, "http://localhost:10809")

            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("x_voice.config._is_local_proxy_listening", return_value=False),
            ):
                cfg_no_port = AppConfig.from_env(project_root=root)
                self.assertEqual(cfg_no_port.proxy_url, "")

            with mock.patch.dict(os.environ, {"X_VOICE_PROXY": "none"}, clear=True):
                cfg_off = AppConfig.from_env(project_root=root)
                self.assertEqual(cfg_off.proxy_url, "")

    def test_default_translator_prefers_openai_when_api_key_set(self) -> None:
        cfg = _make_config(translate_provider="auto", llm_api_key="sk-test")
        translator = DefaultTranslator(cfg)
        with (
            mock.patch("x_voice.translator._translate_openai", return_value="中文结果") as openai_mock,
            mock.patch("x_voice.translator._translate_google") as google_mock,
        ):
            result = translator.translate_to_zh("Hello", source_lang="en")
        self.assertEqual(result, "中文结果")
        openai_mock.assert_called_once()
        google_mock.assert_not_called()

    def test_default_translator_falls_back_to_original_on_error(self) -> None:
        cfg = _make_config(translate_provider="google")
        translator = DefaultTranslator(cfg)
        with (
            mock.patch("x_voice.translator._translate_google", side_effect=TimeoutError("timeout")) as google,
            mock.patch("x_voice.translator.time.sleep") as sleep,
        ):
            result = translator.translate_to_zh("Original English text", source_lang="en")
        self.assertEqual(result, "Original English text")
        self.assertEqual(google.call_count, 2)
        sleep.assert_any_call(1.0)

    def test_google_rate_limit_skips_requests_until_cooldown_expires(self) -> None:
        translator = DefaultTranslator(_make_config(translate_provider="google"))
        error = urllib.error.HTTPError("https://example.com", 429, "Too Many Requests", None, None)
        self.addCleanup(error.close)
        with (
            mock.patch("x_voice.translator._translate_google", side_effect=[error, "恢复翻译"]) as google,
            mock.patch("x_voice.translator.time.monotonic", return_value=100.0) as now,
            mock.patch("x_voice.translator.time.sleep") as sleep,
            self.assertLogs("x_voice.translator", level="WARNING") as logs,
        ):
            self.assertEqual(translator.translate_to_zh("First"), "First")
            self.assertEqual(translator.translate_to_zh("Second"), "Second")
            now.return_value = 159.0
            self.assertEqual(translator.translate_to_zh("Third"), "Third")
            google.assert_called_once()
            sleep.assert_not_called()
            now.return_value = 160.0
            self.assertEqual(translator.translate_to_zh("Fourth"), "恢复翻译")
        self.assertEqual(google.call_count, 2)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("429", logs.output[0])

    def test_google_requests_are_spaced(self) -> None:
        translator = DefaultTranslator(_make_config(translate_provider="google"))
        with (
            mock.patch("x_voice.translator._translate_google", return_value="翻译结果"),
            mock.patch("x_voice.translator.time.monotonic", return_value=100.0),
            mock.patch("x_voice.translator.time.sleep") as sleep,
        ):
            translator.translate_to_zh("First")
            sleep.assert_not_called()
            translator.translate_to_zh("Second")
        sleep.assert_called_once_with(1.0)

    def test_google_retry_after_handles_seconds_dates_and_invalid_headers(self) -> None:
        for value, expected in (
            ("120", 120.0),
            (formatdate(1180, usegmt=True), 180.0),
            ("invalid", 60.0),
            ("-1", 60.0),
            ("", 60.0),
        ):
            with self.subTest(value=value):
                headers = Message()
                headers["Retry-After"] = value
                error = urllib.error.HTTPError("https://example.com", 429, "rate limited", headers, None)
                self.addCleanup(error.close)
                with mock.patch("x_voice.translator.time.time", return_value=1000.0):
                    self.assertEqual(_google_retry_after(error), expected)

    def test_openai_still_runs_during_google_cooldown(self) -> None:
        translator = DefaultTranslator(_make_config(translate_provider="auto", llm_api_key="test"))
        translator._google_cooldown_until = float("inf")
        with (
            mock.patch("x_voice.translator._translate_openai", return_value="中文结果") as openai,
            mock.patch("x_voice.translator._translate_google") as google,
        ):
            self.assertEqual(translator.translate_to_zh("Hello"), "中文结果")
        openai.assert_called_once()
        google.assert_not_called()

    def test_auto_mode_falls_back_to_mymemory_on_google_429(self) -> None:
        translator = DefaultTranslator(_make_config(translate_provider="auto"))
        error = urllib.error.HTTPError("https://example.com", 429, "Too Many Requests", None, None)
        self.addCleanup(error.close)
        with (
            mock.patch("x_voice.translator._translate_google", side_effect=error) as google,
            mock.patch("x_voice.translator._translate_mymemory", return_value="备用翻译成功") as mm,
            mock.patch("x_voice.translator.time.monotonic", return_value=100.0),
            mock.patch("x_voice.translator.time.sleep"),
        ):
            self.assertEqual(translator.translate_to_zh("First post", source_lang="en"), "备用翻译成功")
            self.assertEqual(translator.translate_to_zh("Second post", source_lang="en"), "备用翻译成功")
        google.assert_called_once()
        self.assertEqual(mm.call_count, 2)

    def test_mymemory_chunks_long_text_and_unescapes(self) -> None:
        long_text = ("This is a long English sentence. " * 20).strip()
        chunks = _split_chunks(long_text, limit=120)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 120 for c in chunks))

        fake_resp = {"responseStatus": 200, "responseData": {"translatedText": "分段翻译 &amp; 测试"}}
        with mock.patch("x_voice.translator._open_json", return_value=fake_resp):
            out = _translate_mymemory(long_text, source_lang="en")
        self.assertIn("分段翻译 & 测试", out)

    def test_mymemory_retries_direct_when_proxy_times_out(self) -> None:
        translator = DefaultTranslator(_make_config(translate_provider="mymemory"))
        with (
            mock.patch(
                "x_voice.translator._translate_mymemory",
                side_effect=[TimeoutError("handshake timeout"), "直连翻译成功"],
            ) as mm,
            mock.patch("x_voice.translator.time.monotonic", return_value=100.0),
            mock.patch("x_voice.translator.time.sleep"),
        ):
            result = translator.translate_to_zh("Hello world", source_lang="en")
        self.assertEqual(result, "直连翻译成功")
        self.assertEqual(mm.call_count, 2)
        self.assertEqual(mm.call_args_list[0].kwargs["proxy_url"], "http://localhost:10809")
        self.assertEqual(mm.call_args_list[1].kwargs["proxy_url"], "")

    def test_translate_mymemory_passes_de_email_param(self) -> None:
        fake_resp = {"responseStatus": 200, "responseData": {"translatedText": "带邮箱翻译"}}
        captured_urls: list[str] = []

        def fake_open_json(req, proxy_url="", timeout=10.0):
            captured_urls.append(req.full_url)
            return fake_resp

        with mock.patch("x_voice.translator._open_json", side_effect=fake_open_json):
            out = _translate_mymemory("Hello", source_lang="en", email="user1@example.com")
        self.assertEqual(out, "带邮箱翻译")
        self.assertIn("de=user1%40example.com", captured_urls[0])

    def test_mymemory_rotates_to_next_email_when_quota_exhausted(self) -> None:
        translator = DefaultTranslator(
            _make_config(
                translate_provider="mymemory",
                mymemory_emails=("first@example.com", "second@example.com"),
            )
        )
        with (
            mock.patch(
                "x_voice.translator._translate_mymemory",
                side_effect=[
                    RuntimeError("MyMemory daily quota finished"),
                    "第二个邮箱翻译成功",
                    "继续使用第二个邮箱",
                ],
            ) as mm,
            mock.patch("x_voice.translator.time.monotonic", return_value=100.0),
            mock.patch("x_voice.translator.time.sleep"),
        ):
            self.assertEqual(translator.translate_to_zh("First"), "第二个邮箱翻译成功")
            self.assertEqual(translator.translate_to_zh("Second"), "继续使用第二个邮箱")

        self.assertEqual(mm.call_count, 3)
        self.assertEqual(mm.call_args_list[0].kwargs["email"], "first@example.com")
        self.assertEqual(mm.call_args_list[1].kwargs["email"], "second@example.com")
        self.assertEqual(mm.call_args_list[2].kwargs["email"], "second@example.com")


if __name__ == "__main__":
    unittest.main()

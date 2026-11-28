"""Tests for DefaultTranslator and translation provider selection."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from x_voice.config import AppConfig
from x_voice.translator import DefaultTranslator, _open_json, _translate_google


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
            with mock.patch.dict(os.environ, {}, clear=True):
                cfg = AppConfig.from_env(project_root=root)
                self.assertEqual(cfg.proxy_url, "http://localhost:10809")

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
        with mock.patch("x_voice.translator._translate_google", side_effect=TimeoutError("timeout")):
            result = translator.translate_to_zh("Original English text", source_lang="en")
        self.assertEqual(result, "Original English text")


if __name__ == "__main__":
    unittest.main()

"""TOML discovery, validation, and deployment configuration tests."""

from __future__ import annotations

import os
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from x_voice import config as config_mod
from x_voice.runner import main


class ConfigTests(unittest.TestCase):
    def test_discovery_uses_first_file_without_merging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cwd = base / "cwd"
            repo = base / "repo"
            xdg = base / "xdg"
            cwd.mkdir()
            repo.mkdir()
            (xdg / "x-voice").mkdir(parents=True)
            (cwd / "x-voice.toml").write_text("[timeline]\nmax_speak = 3\n")
            (xdg / "x-voice/config.toml").write_text("[timeline]\nmax_speak = 9\nmax_replies = 2\n")
            (repo / "x-voice.toml").write_text("[tts]\nrate = '+25%'\n")
            with (
                mock.patch("pathlib.Path.cwd", return_value=cwd),
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg)}, clear=True),
                mock.patch.object(config_mod, "__file__", str(repo / "src/x_voice/config.py")),
            ):
                cfg = config_mod.AppConfig.load()
                self.assertEqual(cfg.max_speak_per_run, 3)
                self.assertEqual(cfg.max_replies_per_tweet, 5)
                (cwd / "x-voice.toml").unlink()
                cfg = config_mod.AppConfig.load()
                self.assertEqual(cfg.max_speak_per_run, 9)
                (xdg / "x-voice/config.toml").unlink()
                self.assertEqual(config_mod.AppConfig.load().tts_rate, "+25%")

    def test_explicit_file_credentials_paths_and_environment_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "deploy.toml"
            path.write_text(
                '[twitter]\nauth_token = "token"\nct0 = "csrf"\nbinary = "bin/twitter"\n'
                '[storage]\ndata_dir = "state"\n'
                '[translation]\napi_key = "secret"\nmymemory_emails = [" a@b.com ", "a@b.com"]\n'
                '[network]\nproxy = "http://127.0.0.1:10808"\n'
            )
            with mock.patch.dict(os.environ, {"X_VOICE_PROXY": "none"}, clear=True):
                before = dict(os.environ)
                cfg = config_mod.AppConfig.load(path, project_root=root)
                self.assertEqual(dict(os.environ), before)
            self.assertEqual(cfg.auth_token, "token")
            self.assertEqual(cfg.ct0, "csrf")
            self.assertEqual(cfg.proxy_url, "http://127.0.0.1:10808")
            self.assertEqual(cfg.db_path, root / "state/state.db")
            self.assertEqual(cfg.lock_path, root / "state/x-voice.lock")
            self.assertEqual(cfg.twitter_bin, root / "bin/twitter")
            self.assertTrue(cfg.custom_twitter_bin)
            self.assertEqual(cfg.mymemory_emails, ("a@b.com",))
            self.assertNotIn("secret", repr(cfg))

    def test_invalid_config_reports_actionable_error(self) -> None:
        for body, message in (
            ("[timeline", "Cannot load config"),
            ("[unknown]", "section"),
            ("[timeline]\nmax_speaks = 3", "Unknown config option"),
            ('[timeline]\nmax_speak = "3"', "Invalid type"),
            ('[timeline]\nfetch_count = true', "Invalid type"),
            ('[timeline]\nmax_replies = -1', "must be >= 0"),
            ('[timeline]\nfeed_type = "bad"', "timeline.feed_type"),
            ('[timeline]\nreply_fetch_delay_seconds = nan', "Invalid type"),
            ('[schedule]\ninterval_seconds = 0', "must be >= 30"),
            ('[translation]\nmymemory_emails = "a@b.com"', "Invalid type"),
            ('[translation]\nprovider = "bad"', "translation.provider"),
            ('[twitter]\nauth_token = "token"', "configured together"),
        ):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "bad.toml"
                path.write_text(body)
                with self.assertRaisesRegex(config_mod.ConfigError, message):
                    config_mod.AppConfig.load(path)

    def test_cli_missing_explicit_file_fails_before_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch("x_voice.runner.fetch_timeline") as fetch:
            with self.assertLogs("x_voice", level="ERROR") as logs:
                status = main(["--config", str(Path(tmp) / "missing.toml")])
            self.assertEqual(status, 1)
            self.assertIn("Cannot load config", logs.output[0])
            fetch.assert_not_called()

    def test_legacy_dotenv_is_not_loaded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("X_VOICE_MAX_SPEAK=99\nTWITTER_AUTH_TOKEN=legacy\n")
            with mock.patch.dict(os.environ, {}, clear=True):
                cfg = config_mod.AppConfig.load(project_root=root)
                self.assertEqual(cfg.max_speak_per_run, 8)
                self.assertEqual(cfg.auth_token, "")
                self.assertNotIn("TWITTER_AUTH_TOKEN", os.environ)

    def test_cli_offline_preview_loads_config_and_applies_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "config.toml"
            path.write_text(
                '[timeline]\nmax_speak = 1\ninclude_replies = false\n'
                '[tts]\nvoice_zh = "test-voice"\n'
                '[storage]\ndata_dir = "state"\n'
                '[network]\nproxy = ""\n'
            )
            feed = root / "feed.json"
            feed.write_text(json.dumps([
                {"id": "1", "text": "第一条中文内容", "lang": "zh"},
                {"id": "2", "text": "第二条中文内容", "lang": "zh"},
            ]))
            for override, expected in (([], 1), (["--max-speak", "2"], 2)):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    status = main(["--config", str(path), "--input-json", str(feed),
                                   "--dry-run", "--no-translate", *override])
                self.assertEqual(status, 0)
                self.assertEqual(output.getvalue().count("test-voice"), expected)

    def test_example_config_loads(self) -> None:
        cfg = config_mod.AppConfig.load(Path(__file__).resolve().parents[1] / "x-voice.example.toml")
        self.assertEqual(cfg.fetch_count, 20)
        self.assertEqual(cfg.interval_seconds, 600)

    def test_default_data_dir_falls_back_to_xdg_for_non_editable_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "site_packages"
            root.mkdir()
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(base / "xdg_data")}):
                resolved = config_mod._default_data_dir(root, explicit_root=False)
            self.assertEqual(resolved, base / "xdg_data/x-voice")
            (root / "pyproject.toml").touch()
            self.assertEqual(config_mod._default_data_dir(root, False), root / "data")

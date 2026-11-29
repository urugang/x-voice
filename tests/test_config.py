"""Tests for multi-location .env loading priority and XDG data_dir fallback."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from x_voice import config as config_mod


class ConfigTests(unittest.TestCase):
    def test_candidate_env_files_priority_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cwd_dir = base / "cwd"
            xdg_dir = base / "xdg_config"
            repo_dir = base / "repo"
            cwd_dir.mkdir()
            xdg_dir.mkdir()
            repo_dir.mkdir()

            with (
                mock.patch("pathlib.Path.cwd", return_value=cwd_dir),
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg_dir)}),
            ):
                files = config_mod._candidate_env_files(repo_dir, include_user_locations=True)

            self.assertEqual(
                files,
                [
                    (cwd_dir / ".env").resolve(),
                    (xdg_dir / "x-voice" / ".env").resolve(),
                    (repo_dir / ".env").resolve(),
                ],
            )

    def test_from_env_loads_cwd_then_xdg_then_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cwd_dir = base / "cwd"
            xdg_dir = base / "xdg_config"
            repo_dir = base / "repo"
            (xdg_dir / "x-voice").mkdir(parents=True)
            cwd_dir.mkdir()
            repo_dir.mkdir()

            (cwd_dir / ".env").write_text("X_VOICE_MAX_SPEAK=3\n", encoding="utf-8")
            (xdg_dir / "x-voice" / ".env").write_text(
                "X_VOICE_MAX_SPEAK=9\nX_VOICE_MAX_REPLIES=2\n", encoding="utf-8"
            )
            (repo_dir / ".env").write_text(
                "X_VOICE_MAX_REPLIES=7\nX_VOICE_RATE=+25%\n", encoding="utf-8"
            )

            with (
                mock.patch("pathlib.Path.cwd", return_value=cwd_dir),
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg_dir)}, clear=True),
                mock.patch.object(config_mod, "__file__", str(repo_dir / "src" / "x_voice" / "config.py")),
            ):
                cfg = config_mod.AppConfig.from_env()

            self.assertEqual(cfg.max_speak_per_run, 3)
            self.assertEqual(cfg.max_replies_per_tweet, 2)
            self.assertEqual(cfg.tts_rate, "+25%")

    def test_default_data_dir_falls_back_to_xdg_for_non_editable_install(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            site_pkg_root = base / "site_packages"
            site_pkg_root.mkdir()
            xdg_data = base / "xdg_data"

            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg_data)}):
                resolved = config_mod._default_data_dir(site_pkg_root, explicit_root=False)
            self.assertEqual(resolved, (xdg_data / "x-voice").resolve())

            (site_pkg_root / "pyproject.toml").write_text("[project]\nname='x-voice'\n", encoding="utf-8")
            resolved_repo = config_mod._default_data_dir(site_pkg_root, explicit_root=False)
            self.assertEqual(resolved_repo, (site_pkg_root / "data").resolve())

    def test_mymemory_emails_csv_parsing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.dict(
                os.environ,
                {"X_VOICE_MYMEMORY_EMAILS": " a@example.com, b@example.com , a@example.com "},
                clear=True,
            ):
                cfg = config_mod.AppConfig.from_env(project_root=root)
            self.assertEqual(cfg.mymemory_emails, ("a@example.com", "b@example.com"))

            with mock.patch.dict(
                os.environ,
                {"X_VOICE_MYMEMORY_EMAIL": "single@example.com"},
                clear=True,
            ):
                cfg_single = config_mod.AppConfig.from_env(project_root=root)
            self.assertEqual(cfg_single.mymemory_emails, ("single@example.com",))


if __name__ == "__main__":
    unittest.main()

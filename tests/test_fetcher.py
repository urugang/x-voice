"""Tests for XDG Firefox cookie discovery and fetcher environment building."""

from __future__ import annotations

import http.cookiejar
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from x_voice import fetcher


def _make_cookie(domain: str, name: str, value: str) -> http.cookiejar.Cookie:
    return http.cookiejar.Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=True,
        domain_initial_dot=domain.startswith("."),
        path="/",
        path_specified=True,
        secure=True,
        expires=None,
        discard=False,
        comment=None,
        comment_url=None,
        rest={},
    )


class FetcherTests(unittest.TestCase):
    def test_fetch_failure_preserves_error_alongside_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "twitter"
            binary.touch()
            config = fetcher.AppConfig(root, root, root / "state.db", root / "lock", binary)
            proc = subprocess.CompletedProcess(
                [], 1,
                json.dumps({"ok": False, "error": {"message": "Request timed out"}}),
                "WARNING: Failed to init ClientTransaction\n",
            )
            with (
                mock.patch.object(fetcher, "_build_twitter_env", return_value={}),
                mock.patch.object(fetcher.subprocess, "run", return_value=proc),
                self.assertRaises(fetcher.FetchError) as caught,
            ):
                fetcher.fetch_timeline(config)
            self.assertIn("Failed to init ClientTransaction", str(caught.exception))
            self.assertIn("Request timed out", str(caught.exception))

    def test_parse_tweets_json_preserves_promotion_flags(self) -> None:
        tweets = fetcher.parse_tweets_json(json.dumps([
            {"id": "ad1", "text": "Buy now", "isPromoted": True},
            {"id": "ad2", "text": "Buy now", "promotedMetadata": {}},
            {"id": "organic", "text": "My thoughts on ads", "isPromoted": "false"},
        ]))
        self.assertEqual([tweet.is_promoted for tweet in tweets], [True, True, False])

    def test_fetch_uses_filtering_adapter_and_preserves_custom_executable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / "twitter"
            binary.touch()
            config = fetcher.AppConfig(root, root, root / "state.db", root / "lock", binary)
            for custom in (False, True):
                config.custom_twitter_bin = custom
                with (
                    self.subTest(custom=custom),
                    mock.patch.object(fetcher, "_build_twitter_env", return_value={}),
                    mock.patch.object(fetcher.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "[]", "")) as run,
                ):
                    self.assertEqual(fetcher.fetch_timeline(config), [])
                    cmd = run.call_args.args[0]
                    if custom:
                        self.assertEqual(cmd[:2], [str(binary), "feed"])
                    else:
                        self.assertEqual(cmd[:4], [sys.executable, "-m", "x_voice.twitter_cli", "feed"])

    def test_config_credentials_are_forwarded_only_to_child(self) -> None:
        root = Path("/tmp")
        config = fetcher.AppConfig(root, root, root / "state.db", root / "lock", root / "twitter",
                                   auth_token="config-token", ct0="config-csrf")
        with (
            mock.patch.dict(os.environ, {"TWITTER_AUTH_TOKEN": "stale", "TWITTER_CT0": "stale"}, clear=True),
            mock.patch.object(fetcher, "_extract_firefox_xdg_auth") as extract,
        ):
            env = fetcher._build_twitter_env(config)
            self.assertEqual(env["TWITTER_AUTH_TOKEN"], "config-token")
            self.assertEqual(env["TWITTER_CT0"], "config-csrf")
            self.assertEqual(os.environ["TWITTER_AUTH_TOKEN"], "stale")
            extract.assert_not_called()

    def test_candidate_firefox_cookie_files_finds_xdg_profile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xdg_root = Path(tmp) / "xdg_config"
            profile_dir = xdg_root / "mozilla" / "firefox" / "abc123.default-release"
            profile_dir.mkdir(parents=True)
            cookie_file = profile_dir / "cookies.sqlite"
            cookie_file.write_text("", encoding="utf-8")

            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg_root)}):
                found = fetcher._candidate_firefox_cookie_files()

            self.assertIn(cookie_file, found)

    def test_extract_firefox_xdg_auth_returns_tokens(self) -> None:
        jar = http.cookiejar.CookieJar()
        jar.set_cookie(_make_cookie(".x.com", "auth_token", "tok123"))
        jar.set_cookie(_make_cookie(".x.com", "ct0", "csrf456"))

        with tempfile.TemporaryDirectory() as tmp:
            cookie_file = Path(tmp) / "cookies.sqlite"
            cookie_file.write_text("", encoding="utf-8")
            with (
                mock.patch.object(
                    fetcher, "_candidate_firefox_cookie_files", return_value=[cookie_file]
                ),
                mock.patch("browser_cookie3.firefox", return_value=jar),
            ):
                tokens = fetcher._extract_firefox_xdg_auth()

        self.assertEqual(
            tokens,
            {"TWITTER_AUTH_TOKEN": "tok123", "TWITTER_CT0": "csrf456"},
        )

    def test_build_twitter_env_preserves_explicit_env(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"TWITTER_AUTH_TOKEN": "manual_tok", "TWITTER_CT0": "manual_ct0"},
            ),
            mock.patch.object(fetcher, "_extract_firefox_xdg_auth") as extract_mock,
        ):
            env = fetcher._build_twitter_env()

        extract_mock.assert_not_called()
        self.assertEqual(env["TWITTER_AUTH_TOKEN"], "manual_tok")
        self.assertEqual(env["TWITTER_CT0"], "manual_ct0")

    def test_build_twitter_env_applies_and_clears_proxy(self) -> None:
        cfg_with_proxy = fetcher.AppConfig(
            project_root=Path("/tmp"),
            data_dir=Path("/tmp/data"),
            db_path=Path("/tmp/data/state.db"),
            lock_path=Path("/tmp/data/x-voice.lock"),
            twitter_bin=Path("/tmp/twitter"),
            proxy_url="http://localhost:10809",
        )
        with mock.patch.dict(
            os.environ,
            {"TWITTER_AUTH_TOKEN": "tok", "TWITTER_CT0": "ct0"},
        ):
            env = fetcher._build_twitter_env(cfg_with_proxy)
            self.assertEqual(env["TWITTER_PROXY"], "http://localhost:10809")
            self.assertEqual(env["HTTPS_PROXY"], "http://localhost:10809")

            cfg_no_proxy = fetcher.AppConfig(
                project_root=Path("/tmp"),
                data_dir=Path("/tmp/data"),
                db_path=Path("/tmp/data/state.db"),
                lock_path=Path("/tmp/data/x-voice.lock"),
                twitter_bin=Path("/tmp/twitter"),
                proxy_url="",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "TWITTER_AUTH_TOKEN": "tok",
                    "TWITTER_CT0": "ct0",
                    "HTTP_PROXY": "http://stale:9999",
                    "TWITTER_PROXY": "http://stale:9999",
                },
            ):
                env_direct = fetcher._build_twitter_env(cfg_no_proxy)
                self.assertNotIn("HTTP_PROXY", env_direct)
                self.assertNotIn("TWITTER_PROXY", env_direct)

    def test_fetch_tweet_replies_excludes_parent_and_duplicates(self) -> None:
        cfg = fetcher.AppConfig(
            project_root=Path("/tmp"),
            data_dir=Path("/tmp/data"),
            db_path=Path("/tmp/data/state.db"),
            lock_path=Path("/tmp/data/x-voice.lock"),
            twitter_bin=Path("/tmp/twitter"),
            max_replies_per_tweet=3,
        )
        sample = [
            fetcher.TweetItem("p1", "parent", "A", "a", "", ""),
            fetcher.TweetItem("r1", "reply 1", "B", "b", "", ""),
            fetcher.TweetItem("r1", "reply 1 dup", "B", "b", "", ""),
            fetcher.TweetItem("r2", "reply 2", "C", "c", "", ""),
        ]
        with mock.patch.object(fetcher, "_run_twitter_json", return_value=sample):
            replies = fetcher.fetch_tweet_replies(cfg, "p1")

        self.assertEqual([r.id for r in replies], ["r1", "r2"])

    def test_check_auth_status_prints_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "twitter"
            fake_bin.write_text("", encoding="utf-8")
            cfg = fetcher.AppConfig(
                project_root=Path(tmp),
                data_dir=Path(tmp) / "data",
                db_path=Path(tmp) / "data" / "state.db",
                lock_path=Path(tmp) / "data" / "x-voice.lock",
                twitter_bin=fake_bin,
            )
            fake_proc = mock.MagicMock(returncode=0, stdout="ok: true", stderr="")
            with (
                mock.patch.dict(
                    os.environ,
                    {"TWITTER_AUTH_TOKEN": "dummy_auth_tok", "TWITTER_CT0": "dummy_ct0_val"},
                ),
                mock.patch("subprocess.run", return_value=fake_proc),
            ):
                ok, output = fetcher.check_auth_status(cfg)

        self.assertTrue(ok)
        self.assertIn("ok: true", output)
        self.assertIn("TWITTER_AUTH_TOKEN=dummy_auth_tok", output)
        self.assertIn("TWITTER_CT0=dummy_ct0_val", output)


if __name__ == "__main__":
    unittest.main()

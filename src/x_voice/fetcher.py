"""Timeline fetcher backed by twitter-cli."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .ads import is_promoted_content
from .config import AppConfig

logger = logging.getLogger(__name__)


class FetchError(RuntimeError):
    """Raised when fetching timeline tweets fails."""


_TWITTER_DOMAINS = {"x.com", "twitter.com", ".x.com", ".twitter.com"}


def _is_twitter_domain(domain: str) -> bool:
    return domain in _TWITTER_DOMAINS or domain.endswith(".x.com") or domain.endswith(".twitter.com")


def _candidate_firefox_cookie_files() -> list[Path]:
    """Locate Firefox cookies.sqlite files in XDG and Flatpak directories."""
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    roots = [
        xdg_config / "mozilla" / "firefox",
        Path.home() / ".var" / "app" / "org.mozilla.firefox" / "config" / "mozilla" / "firefox",
    ]
    candidates: list[Path] = []
    seen: set[Path] = set()

    for root in roots:
        if not root.is_dir():
            continue
        try:
            import browser_cookie3

            default_dir = Path(browser_cookie3.FirefoxBased.get_default_profile(str(root)))
            default_cookie = default_dir / "cookies.sqlite"
            if default_cookie.is_file():
                candidates.append(default_cookie)
                seen.add(default_cookie)
        except Exception:
            pass

        for cookie_file in sorted(root.glob("*/cookies.sqlite")):
            if cookie_file.is_file() and cookie_file not in seen:
                candidates.append(cookie_file)
                seen.add(cookie_file)

    return candidates


def _extract_firefox_xdg_auth() -> dict[str, str]:
    """Extract auth_token and ct0 from XDG Firefox profiles if present."""
    try:
        import browser_cookie3
    except ImportError:
        return {}

    for cookie_file in _candidate_firefox_cookie_files():
        try:
            jar = browser_cookie3.firefox(cookie_file=str(cookie_file))
        except Exception:
            continue
        tokens: dict[str, str] = {}
        for cookie in jar:
            if not _is_twitter_domain(cookie.domain or ""):
                continue
            if cookie.name == "auth_token" and cookie.value:
                tokens["TWITTER_AUTH_TOKEN"] = cookie.value
            elif cookie.name == "ct0" and cookie.value:
                tokens["TWITTER_CT0"] = cookie.value
        if "TWITTER_AUTH_TOKEN" in tokens and "TWITTER_CT0" in tokens:
            return tokens
    return {}


def _build_twitter_env(config: AppConfig | None = None) -> dict[str, str]:
    """Build subprocess environment with XDG Firefox cookies and proxy settings."""
    env = os.environ.copy()
    if config is not None:
        if config.auth_token and config.ct0:
            env["TWITTER_AUTH_TOKEN"] = config.auth_token
            env["TWITTER_CT0"] = config.ct0
        proxy_keys = ("TWITTER_PROXY", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
        if config.proxy_url:
            for key in proxy_keys:
                env[key] = config.proxy_url
        else:
            for key in proxy_keys:
                env.pop(key, None)

    if env.get("TWITTER_AUTH_TOKEN") and env.get("TWITTER_CT0"):
        return env
    env.update(_extract_firefox_xdg_auth())
    return env


@dataclass(frozen=True)
class TweetItem:
    """Normalized tweet fields needed for filtering, deduplication, and TTS."""

    id: str
    text: str
    author_name: str
    author_screen_name: str
    created_at: str
    created_at_iso: str
    is_retweet: bool = False
    retweeted_by: str | None = None
    lang: str = ""
    quoted_author_name: str | None = None
    quoted_text: str | None = None
    article_title: str | None = None
    article_text: str | None = None
    is_promoted: bool = False

    @property
    def url(self) -> str:
        """Canonical X/Twitter status URL for this tweet."""
        if not self.id:
            return ""
        if self.author_screen_name:
            return f"https://x.com/{self.author_screen_name}/status/{self.id}"
        return f"https://x.com/i/web/status/{self.id}"


def _to_tweet_item(raw: dict[str, Any]) -> TweetItem:
    author = raw.get("author") or {}
    quoted = raw.get("quotedTweet") or {}
    quoted_author = quoted.get("author") or {} if isinstance(quoted, dict) else {}

    author_screen_name = str(author.get("screenName") or "").strip()
    author_name = str(author.get("name") or author_screen_name).strip()

    quoted_author_name = None
    quoted_text = None
    if isinstance(quoted, dict) and quoted.get("text"):
        quoted_author_name = str(
            quoted_author.get("name") or quoted_author.get("screenName") or ""
        ).strip() or None
        quoted_text = str(quoted.get("text") or "").strip() or None

    return TweetItem(
        id=str(raw.get("id") or "").strip(),
        text=str(raw.get("text") or ""),
        author_name=author_name,
        author_screen_name=author_screen_name,
        created_at=str(raw.get("createdAt") or ""),
        created_at_iso=str(raw.get("createdAtISO") or ""),
        is_retweet=bool(raw.get("isRetweet", False)),
        retweeted_by=(str(raw.get("retweetedBy")).strip() if raw.get("retweetedBy") else None),
        lang=str(raw.get("lang") or ""),
        quoted_author_name=quoted_author_name,
        quoted_text=quoted_text,
        article_title=(str(raw.get("articleTitle")).strip() if raw.get("articleTitle") else None),
        article_text=(str(raw.get("articleText")).strip() if raw.get("articleText") else None),
        is_promoted=is_promoted_content(raw),
    )


def parse_tweets_json(raw_json: str) -> list[TweetItem]:
    """Parse JSON output produced by `twitter feed --json`."""
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise FetchError(f"Invalid JSON from twitter-cli: {exc}") from exc

    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        payload = payload["data"]

    if not isinstance(payload, list):
        raise FetchError("Unexpected JSON payload from twitter-cli: expected a list")

    items: list[TweetItem] = []
    for entry in payload:
        if isinstance(entry, dict):
            item = _to_tweet_item(entry)
            if item.id:
                items.append(item)
    return items


def _run_twitter_json(config: AppConfig, subcommand_args: list[str]) -> list[TweetItem]:
    """Execute a twitter-cli subcommand that emits Tweet JSON."""
    if not config.twitter_bin.exists():
        raise FetchError(
            f"twitter-cli binary not found at {config.twitter_bin}. "
            "Run `uv sync` or set twitter.binary in the TOML config."
        )

    if config.custom_twitter_bin:
        # Keep custom executables supported; their JSON must preserve ad markers.
        cmd = [str(config.twitter_bin), *subcommand_args]
    else:
        cmd = [sys.executable, "-m", "x_voice.twitter_cli", *subcommand_args]
    try:
        proc = subprocess.run(
            cmd,
            env=_build_twitter_env(config),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise FetchError("twitter-cli timed out after 60s") from exc
    except OSError as exc:
        raise FetchError(f"Failed to execute twitter-cli: {exc}") from exc

    if proc.returncode != 0:
        detail = "\n".join(
            output.strip() for output in (proc.stderr, proc.stdout) if output and output.strip()
        )
        raise FetchError(
            f"twitter-cli exited with code {proc.returncode}: {detail or 'unknown error'}"
        )

    if proc.stderr.strip():
        logger.warning("twitter-cli: %s", proc.stderr.strip())

    return parse_tweets_json(proc.stdout)


def fetch_timeline(
    config: AppConfig,
    feed_type: str | None = None,
    count: int | None = None,
    input_json: Path | None = None,
) -> list[TweetItem]:
    """Fetch timeline tweets via twitter-cli or a local JSON fixture."""
    if input_json is not None:
        if not input_json.is_file():
            raise FetchError(f"Input JSON file not found: {input_json}")
        return parse_tweets_json(input_json.read_text(encoding="utf-8"))

    target_feed = feed_type or config.feed_type
    target_count = count or config.fetch_count
    return _run_twitter_json(
        config,
        ["feed", "-t", target_feed, "-n", str(target_count), "--json"],
    )


def fetch_tweet_replies(
    config: AppConfig,
    tweet_id: str,
    count: int | None = None,
) -> list[TweetItem]:
    """Fetch replies under a specific tweet ID via `twitter tweet`."""
    target_count = count if count is not None else max(5, config.max_replies_per_tweet + 3)
    items = _run_twitter_json(
        config,
        ["tweet", tweet_id, "-n", str(target_count), "--json"],
    )
    replies: list[TweetItem] = []
    seen_ids: set[str] = {tweet_id}
    for item in items:
        if item.id in seen_ids:
            continue
        seen_ids.add(item.id)
        replies.append(item)
    return replies


def _extract_fallback_browser_tokens() -> dict[str, str]:
    """Try extracting Twitter tokens via twitter_cli when XDG Firefox has none."""
    try:
        from twitter_cli.auth import extract_from_browser

        cookies, _ = extract_from_browser()
        if cookies and cookies.get("auth_token") and cookies.get("ct0"):
            return {
                "TWITTER_AUTH_TOKEN": cookies["auth_token"],
                "TWITTER_CT0": cookies["ct0"],
            }
    except Exception:
        pass
    return {}


def check_auth_status(config: AppConfig) -> tuple[bool, str]:
    """Check whether twitter-cli has valid X session cookies and append tokens."""
    if not config.twitter_bin.exists():
        return False, f"twitter-cli binary not found at {config.twitter_bin}"
    env = _build_twitter_env(config)
    try:
        proc = subprocess.run(
            [str(config.twitter_bin), "status"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Failed to run status check: {exc}"

    ok = proc.returncode == 0
    output = (proc.stdout or proc.stderr or "").strip()

    auth_token = env.get("TWITTER_AUTH_TOKEN", "")
    ct0 = env.get("TWITTER_CT0", "")
    if ok and not (auth_token and ct0):
        fallback = _extract_fallback_browser_tokens()
        auth_token = auth_token or fallback.get("TWITTER_AUTH_TOKEN", "")
        ct0 = ct0 or fallback.get("TWITTER_CT0", "")

    token_lines = []
    if auth_token:
        token_lines.append(f"TWITTER_AUTH_TOKEN={auth_token}")
    if ct0:
        token_lines.append(f"TWITTER_CT0={ct0}")

    if token_lines:
        token_block = "\n".join(token_lines)
        output = f"{output}\n{token_block}" if output else token_block

    return ok, output

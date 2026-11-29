"""Configuration loader for x_voice."""

from __future__ import annotations

import math
import os
import shutil
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


class ConfigError(ValueError):
    """Invalid or unreadable deployment configuration."""


def normalize_proxy_url(value: str | None) -> str:
    """Normalize proxy string; return empty string when disabled."""
    raw = (value or "").strip()
    if raw.lower() in {"", "none", "direct", "off", "false", "0"}:
        return ""
    return raw


def _is_local_proxy_listening(host: str = "127.0.0.1", port: int = 10809) -> bool:
    """Return True if the default local HTTP proxy port accepts connections."""
    try:
        with socket.create_connection((host, port), timeout=0.2):
            return True
    except OSError:
        return False


def _candidate_config_files(root: Path, include_user_locations: bool) -> list[Path]:
    """Return config paths in priority order; only the first existing file is loaded."""
    paths: list[Path] = []
    if include_user_locations:
        paths.append((Path.cwd() / "x-voice.toml").resolve())
        xdg_config = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).resolve()
        paths.append(xdg_config / "x-voice" / "config.toml")
    paths.append((root / "x-voice.toml").resolve())

    unique: list[Path] = []
    seen: set[Path] = set()
    for p in paths:
        if p not in seen:
            seen.add(p)
            unique.append(p)
    return unique


def _default_data_dir(root: Path, explicit_root: bool) -> Path:
    """Resolve default data dir: repo `./data` in editable/repo runs, XDG data dir otherwise."""
    if explicit_root or (root / "pyproject.toml").is_file():
        return (root / "data").resolve()
    xdg_data = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))).resolve()
    return xdg_data / "x-voice"


_SECTIONS = {
    "twitter": {"auth_token": "auth_token", "ct0": "ct0", "binary": "twitter_bin"},
    "timeline": {
        "feed_type": "feed_type", "fetch_count": "fetch_count",
        "max_speak": "max_speak_per_run", "max_chars": "max_chars_per_tweet",
        "skip_retweets": "skip_retweets", "include_replies": "include_replies",
        "max_replies": "max_replies_per_tweet", "reply_fetch_delay_seconds": "reply_fetch_delay_seconds",
    },
    "tts": {"voice_zh": "voice_zh", "voice_en": "voice_en", "voice_ja": "voice_ja", "rate": "tts_rate"},
    "translation": {
        "enabled": "translate_enabled", "provider": "translate_provider",
        "base_url": "llm_base_url", "api_key": "llm_api_key", "model": "llm_model",
        "mymemory_emails": "mymemory_emails",
    },
    "network": {"proxy": "proxy_url"},
    "schedule": {"interval_seconds": "interval_seconds", "jitter_seconds": "jitter_seconds"},
    "storage": {"data_dir": "data_dir"},
}

_MINIMUMS = {
    "fetch_count": 1, "max_speak_per_run": 1, "max_chars_per_tweet": 50,
    "max_replies_per_tweet": 0, "reply_fetch_delay_seconds": 0,
    "interval_seconds": 30, "jitter_seconds": 0,
}


def _valid_type(value: object, default: object) -> bool:
    if isinstance(default, Path):
        return isinstance(value, str)
    if isinstance(default, tuple):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if isinstance(default, float):
        return type(value) in (int, float) and math.isfinite(value)
    return type(value) is type(default)


@dataclass
class AppConfig:
    """Runtime configuration for fetching, formatting, TTS, and scheduling."""

    project_root: Path
    data_dir: Path
    db_path: Path
    lock_path: Path
    twitter_bin: Path
    feed_type: str = "for-you"
    fetch_count: int = 20
    max_speak_per_run: int = 8
    max_chars_per_tweet: int = 500
    skip_retweets: bool = False
    include_replies: bool = True
    max_replies_per_tweet: int = 5
    reply_fetch_delay_seconds: float = 0.8
    voice_zh: str = "zh-CN-XiaoxiaoNeural"
    voice_en: str = "en-US-AriaNeural"
    voice_ja: str = "ja-JP-NanamiNeural"
    tts_rate: str = "+10%"
    translate_enabled: bool = True
    translate_provider: str = "auto"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = field(default="", repr=False)
    llm_model: str = "gpt-4o-mini"
    mymemory_emails: tuple[str, ...] = ()
    proxy_url: str = "http://localhost:10809"
    interval_seconds: int = 600
    jitter_seconds: int = 15
    auth_token: str = field(default="", repr=False)
    ct0: str = field(default="", repr=False)
    custom_twitter_bin: bool = False

    @classmethod
    def load(cls, config_path: Path | None = None, project_root: Path | None = None) -> "AppConfig":
        """Load a TOML file without mutating the process environment."""
        explicit_root = project_root is not None
        root = (project_root or Path(__file__).resolve().parents[2]).resolve()
        sibling_twitter = Path(sys.executable).resolve().parent / "twitter"
        venv_twitter = root / ".venv" / "bin" / "twitter"
        which_twitter = shutil.which("twitter")
        twitter_bin_default = (
            sibling_twitter
            if sibling_twitter.exists()
            else (venv_twitter if venv_twitter.exists() else Path(which_twitter or venv_twitter))
        )
        data_dir = _default_data_dir(root, explicit_root=explicit_root)
        config = cls(
            project_root=root,
            data_dir=data_dir,
            db_path=data_dir / "state.db",
            lock_path=data_dir / "x-voice.lock",
            twitter_bin=twitter_bin_default,
        )
        path = config_path.expanduser().resolve() if config_path is not None else next(
            (p for p in _candidate_config_files(root, not explicit_root) if p.exists()), None
        )
        document = {}
        if path is not None:
            try:
                with path.open("rb") as handle:
                    document = tomllib.load(handle)
            except (OSError, ValueError) as exc:
                raise ConfigError(f"Cannot load config {path}: {exc}") from exc
            for section, values in document.items():
                if section not in _SECTIONS or not isinstance(values, dict):
                    raise ConfigError(f"Invalid config section: {section}")
                for key, value in values.items():
                    name = _SECTIONS[section].get(key)
                    if name is None:
                        raise ConfigError(f"Unknown config option: {section}.{key}")
                    default = getattr(config, name)
                    if not _valid_type(value, default):
                        raise ConfigError(f"Invalid type for {section}.{key}")
                    if name in _MINIMUMS and value < _MINIMUMS[name]:
                        raise ConfigError(f"{section}.{key} must be >= {_MINIMUMS[name]}")
                    if isinstance(default, Path):
                        if not value.strip():
                            raise ConfigError(f"{section}.{key} must not be empty")
                        value = Path(value).expanduser()
                        value = (path.parent / value).resolve()
                    elif isinstance(default, tuple):
                        value = tuple(dict.fromkeys(v.strip() for v in value if v.strip()))
                    elif isinstance(value, str):
                        value = value.strip()
                    setattr(config, name, value)
            config.custom_twitter_bin = "binary" in document.get("twitter", {})
        if config.feed_type not in {"for-you", "following"}:
            raise ConfigError("timeline.feed_type must be for-you or following")
        if config.translate_provider not in {"auto", "google", "mymemory", "openai", "none"}:
            raise ConfigError("Invalid translation.provider")
        if bool(config.auth_token) != bool(config.ct0):
            raise ConfigError("twitter.auth_token and twitter.ct0 must be configured together")
        if path is None or "proxy" not in document.get("network", {}):
            config.proxy_url = "http://localhost:10809" if _is_local_proxy_listening() else ""
        else:
            config.proxy_url = normalize_proxy_url(config.proxy_url)
        config.db_path = config.data_dir / "state.db"
        config.lock_path = config.data_dir / "x-voice.lock"
        return config

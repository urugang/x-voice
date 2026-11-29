"""Configuration loader for x_voice."""

from __future__ import annotations

import os
import shutil
import socket
import sys
from dataclasses import dataclass
from pathlib import Path


def _parse_bool(value: str, default: bool) -> bool:
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(value: str, default: int) -> int:
    try:
        return int(value.strip())
    except (TypeError, ValueError):
        return default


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


def _parse_csv(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    items: list[str] = []
    seen: set[str] = set()
    for part in value.split(","):
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned)
    return tuple(items)


def load_dotenv(env_path: Path) -> None:
    """Load KEY=VALUE pairs from a .env file into os.environ if unset."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _candidate_env_files(root: Path, include_user_locations: bool) -> list[Path]:
    """Return .env paths in descending priority order (first match wins)."""
    paths: list[Path] = []
    if include_user_locations:
        paths.append((Path.cwd() / ".env").resolve())
        xdg_config = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).resolve()
        paths.append(xdg_config / "x-voice" / ".env")
    paths.append((root / ".env").resolve())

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
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    mymemory_emails: tuple[str, ...] = ()
    proxy_url: str = "http://localhost:10809"
    interval_seconds: int = 600
    jitter_seconds: int = 15

    @classmethod
    def from_env(cls, project_root: Path | None = None) -> "AppConfig":
        """Build configuration from .env files and environment variables."""
        explicit_root = project_root is not None
        root = (project_root or Path(__file__).resolve().parents[2]).resolve()
        for env_file in _candidate_env_files(root, include_user_locations=not explicit_root):
            load_dotenv(env_file)

        default_data = _default_data_dir(root, explicit_root=explicit_root)
        data_dir = Path(os.environ.get("X_VOICE_DATA_DIR", str(default_data))).resolve()
        sibling_twitter = Path(sys.executable).resolve().parent / "twitter"
        venv_twitter = root / ".venv" / "bin" / "twitter"
        which_twitter = shutil.which("twitter")
        twitter_bin_default = (
            sibling_twitter
            if sibling_twitter.exists()
            else (venv_twitter if venv_twitter.exists() else Path(which_twitter or venv_twitter))
        )
        twitter_bin = Path(
            os.environ.get("X_VOICE_TWITTER_BIN", str(twitter_bin_default))
        )

        feed_type = os.environ.get("X_VOICE_FEED_TYPE", "for-you").strip()
        if feed_type not in {"for-you", "following"}:
            feed_type = "for-you"

        translate_provider = os.environ.get("X_VOICE_TRANSLATE_PROVIDER", "auto").strip().lower()
        if translate_provider not in {"auto", "google", "mymemory", "openai", "none"}:
            translate_provider = "auto"

        mymemory_emails = _parse_csv(
            os.environ.get("X_VOICE_MYMEMORY_EMAILS")
            or os.environ.get("X_VOICE_MYMEMORY_EMAIL")
        )

        if "X_VOICE_PROXY" in os.environ:
            proxy_url = normalize_proxy_url(os.environ.get("X_VOICE_PROXY"))
        else:
            env_proxy = (
                os.environ.get("TWITTER_PROXY")
                or os.environ.get("HTTPS_PROXY")
                or os.environ.get("https_proxy")
                or os.environ.get("HTTP_PROXY")
                or os.environ.get("http_proxy")
            )
            proxy_url = (
                normalize_proxy_url(env_proxy)
                if env_proxy is not None
                else ("http://localhost:10809" if _is_local_proxy_listening() else "")
            )

        return cls(
            project_root=root,
            data_dir=data_dir,
            db_path=data_dir / "state.db",
            lock_path=data_dir / "x-voice.lock",
            twitter_bin=twitter_bin,
            feed_type=feed_type,
            fetch_count=max(1, _parse_int(os.environ.get("X_VOICE_FETCH_COUNT", ""), 20)),
            max_speak_per_run=max(
                1, _parse_int(os.environ.get("X_VOICE_MAX_SPEAK", ""), 8)
            ),
            max_chars_per_tweet=max(
                50, _parse_int(os.environ.get("X_VOICE_MAX_CHARS", ""), 500)
            ),
            skip_retweets=_parse_bool(
                os.environ.get("X_VOICE_SKIP_RETWEETS", ""), False
            ),
            include_replies=_parse_bool(
                os.environ.get("X_VOICE_INCLUDE_REPLIES", ""), True
            ),
            max_replies_per_tweet=max(
                0, _parse_int(os.environ.get("X_VOICE_MAX_REPLIES", ""), 5)
            ),
            voice_zh=os.environ.get("X_VOICE_VOICE_ZH", "zh-CN-XiaoxiaoNeural").strip()
            or "zh-CN-XiaoxiaoNeural",
            voice_en=os.environ.get("X_VOICE_VOICE_EN", "en-US-AriaNeural").strip()
            or "en-US-AriaNeural",
            voice_ja=os.environ.get("X_VOICE_VOICE_JA", "ja-JP-NanamiNeural").strip()
            or "ja-JP-NanamiNeural",
            tts_rate=os.environ.get("X_VOICE_RATE", "+10%").strip() or "+10%",
            translate_enabled=_parse_bool(
                os.environ.get("X_VOICE_TRANSLATE", ""), True
            ),
            translate_provider=translate_provider,
            llm_base_url=os.environ.get(
                "X_VOICE_LLM_BASE_URL", "https://api.openai.com/v1"
            ).strip()
            or "https://api.openai.com/v1",
            llm_api_key=(
                os.environ.get("X_VOICE_LLM_API_KEY")
                or os.environ.get("OPENAI_API_KEY")
                or ""
            ).strip(),
            llm_model=os.environ.get("X_VOICE_LLM_MODEL", "gpt-4o-mini").strip()
            or "gpt-4o-mini",
            mymemory_emails=mymemory_emails,
            proxy_url=proxy_url,
            interval_seconds=max(
                30, _parse_int(os.environ.get("X_VOICE_INTERVAL_SECONDS", ""), 600)
            ),
            jitter_seconds=max(
                0, _parse_int(os.environ.get("X_VOICE_JITTER_SECONDS", ""), 15)
            ),
        )

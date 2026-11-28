"""Configuration loader for x_voice."""

from __future__ import annotations

import os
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
        if key and value and key not in os.environ:
            os.environ[key] = value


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
    interval_seconds: int = 600
    jitter_seconds: int = 15

    @classmethod
    def from_env(cls, project_root: Path | None = None) -> "AppConfig":
        """Build configuration from .env and environment variables."""
        root = (project_root or Path(__file__).resolve().parents[2]).resolve()
        load_dotenv(root / ".env")

        data_dir = Path(os.environ.get("X_VOICE_DATA_DIR", str(root / "data"))).resolve()
        twitter_bin_default = root / ".venv" / "bin" / "twitter"
        twitter_bin = Path(
            os.environ.get("X_VOICE_TWITTER_BIN", str(twitter_bin_default))
        )

        feed_type = os.environ.get("X_VOICE_FEED_TYPE", "for-you").strip()
        if feed_type not in {"for-you", "following"}:
            feed_type = "for-you"

        translate_provider = os.environ.get("X_VOICE_TRANSLATE_PROVIDER", "auto").strip().lower()
        if translate_provider not in {"auto", "google", "openai", "none"}:
            translate_provider = "auto"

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
            interval_seconds=max(
                30, _parse_int(os.environ.get("X_VOICE_INTERVAL_SECONDS", ""), 600)
            ),
            jitter_seconds=max(
                0, _parse_int(os.environ.get("X_VOICE_JITTER_SECONDS", ""), 15)
            ),
        )

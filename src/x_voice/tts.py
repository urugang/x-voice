"""TTS synthesis (edge-tts) and local audio playback."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence
from uuid import uuid4

import edge_tts

from .config import AppConfig
from .formatter import SpeechItem

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreparedAudio:
    """Pre-synthesized audio file ready for gapless sequential playback."""

    item: SpeechItem
    label: str
    audio_path: Path


class TTSPlaybackError(RuntimeError):
    """Raised when audio player binaries are unavailable."""


def build_audio_env() -> dict[str, str]:
    """Ensure XDG_RUNTIME_DIR is present so PipeWire/PulseAudio works under systemd."""
    env = os.environ.copy()
    if not env.get("XDG_RUNTIME_DIR"):
        uid = os.getuid()
        candidate = f"/run/user/{uid}"
        if Path(candidate).is_dir():
            env["XDG_RUNTIME_DIR"] = candidate
    return env


def resolve_player_command(audio_path: Path) -> list[str]:
    """Choose a synchronous CLI player, including mpv for Android audio output."""
    if shutil.which("ffplay"):
        return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error", str(audio_path)]
    if shutil.which("mpv"):
        return [
            "mpv", "--no-config", "--no-video", "--no-terminal", "--audio-display=no",
            "--", str(audio_path),
        ]
    if shutil.which("mpg123"):
        return ["mpg123", "-q", str(audio_path)]
    raise TTSPlaybackError(
        "No supported audio player found (expected `ffplay`, `mpv` or `mpg123`). "
        "On Termux, install mpv with `pkg install mpv`."
    )


async def _synthesize_once(
    text: str,
    voice: str,
    rate: str,
    out_path: Path,
    proxy_url: str = "",
) -> None:
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=rate,
        proxy=proxy_url or None,
    )
    await communicate.save(str(out_path))


def synthesize_audio(
    text: str,
    voice: str,
    rate: str,
    out_path: Path,
    proxy_url: str = "",
    retries: int = 1,
) -> None:
    """Synthesize speech to an MP3 file with retry on transient errors."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            asyncio.run(
                _synthesize_once(
                    text=text,
                    voice=voice,
                    rate=rate,
                    out_path=out_path,
                    proxy_url=proxy_url,
                )
            )
            if out_path.is_file() and out_path.stat().st_size > 0:
                return
            raise RuntimeError("edge-tts produced an empty audio file")
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < retries:
                logger.warning("TTS synthesis failed (attempt %d), retrying: %s", attempt + 1, exc)
                time.sleep(2.0)
    raise RuntimeError(f"TTS synthesis failed after {retries + 1} attempts: {last_exc}") from last_exc


def play_audio(audio_path: Path) -> None:
    """Play an audio file synchronously through the desktop audio sink."""
    cmd = resolve_player_command(audio_path)
    env = build_audio_env()
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Audio player exited with {proc.returncode}: {detail}")


def format_display_line(label: str, item: SpeechItem, voice_suffix: str = "") -> str:
    """Format a concise status line showing the spoken Chinese text and tweet URL."""
    tag = f"[译自{item.source_lang}] " if item.translated and item.source_lang else ""
    handle = f"@{item.tweet.author_screen_name}" if item.tweet.author_screen_name else ""
    url_part = f" {item.tweet.url}" if item.tweet.url else ""
    voice_part = f" ({voice_suffix})" if voice_suffix else ""
    if item.is_reply:
        prefix = f"  ↳ [{label}] {handle}".strip()
        return f"  {prefix} {tag}{item.speech_text}{voice_part}{url_part}"
    prefix = f"[{label}] {handle}".strip()
    return f"{prefix} {tag}{item.speech_text}{voice_part}{url_part}"


def prepare_audio(
    item: SpeechItem,
    config: AppConfig,
    label: str,
    out_dir: Path,
) -> PreparedAudio | None:
    """Synthesize a SpeechItem to a unique MP3 file in `out_dir`."""
    out_path = out_dir / f"tts_{item.tweet.id or 'item'}_{uuid4().hex[:8]}.mp3"
    try:
        logger.info(
            "Synthesizing [%s] @%s (%s)",
            label,
            item.tweet.author_screen_name,
            item.voice,
        )
        synthesize_audio(
            text=item.speech_text,
            voice=item.voice,
            rate=config.tts_rate,
            out_path=out_path,
            proxy_url=config.proxy_url,
        )
        return PreparedAudio(item=item, label=label, audio_path=out_path)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Failed to synthesize tweet %s (@%s): %s",
            item.tweet.id,
            item.tweet.author_screen_name,
            exc,
        )
        if out_path.exists():
            out_path.unlink(missing_ok=True)
        return None


def play_prepared_audio(prepared: PreparedAudio) -> bool:
    """Print the Chinese line, play the pre-synthesized audio, and remove the temp file."""
    print(format_display_line(prepared.label, prepared.item), flush=True)
    try:
        play_audio(prepared.audio_path)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Failed to play tweet %s (@%s): %s",
            prepared.item.tweet.id,
            prepared.item.tweet.author_screen_name,
            exc,
        )
        return False
    finally:
        if prepared.audio_path.exists():
            prepared.audio_path.unlink(missing_ok=True)


def speak_item(
    item: SpeechItem,
    config: AppConfig,
    label: str = "1/1",
    dry_run: bool = False,
    tmp_dir: Path | None = None,
) -> bool:
    """Synthesize and play a single SpeechItem immediately.

    Always prints the Chinese text to stdout alongside playback.
    Returns True if spoken (or previewed in dry_run) successfully.
    """
    if dry_run:
        print(format_display_line(label, item, voice_suffix=item.voice), flush=True)
        return True

    resolve_player_command(Path("/dev/null"))

    def _run_in_dir(work_dir: Path) -> bool:
        prepared = prepare_audio(item, config, label=label, out_dir=work_dir)
        if prepared is None:
            return False
        return play_prepared_audio(prepared)

    if tmp_dir is not None:
        return _run_in_dir(tmp_dir)

    with tempfile.TemporaryDirectory(prefix="x-voice-") as created_dir:
        return _run_in_dir(Path(created_dir))


def speak_batch(
    items: Sequence[SpeechItem],
    config: AppConfig,
    dry_run: bool = False,
) -> list[SpeechItem]:
    """Synthesize and sequentially play a batch of SpeechItems."""
    if not items:
        return []

    if dry_run:
        return [
            item
            for idx, item in enumerate(items, start=1)
            if speak_item(item, config, label=f"{idx}/{len(items)}", dry_run=True)
        ]

    resolve_player_command(Path("/dev/null"))
    spoken: list[SpeechItem] = []
    with tempfile.TemporaryDirectory(prefix="x-voice-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for idx, item in enumerate(items, start=1):
            if speak_item(
                item,
                config,
                label=f"{idx}/{len(items)}",
                dry_run=False,
                tmp_dir=tmp_root,
            ):
                spoken.append(item)
            if idx < len(items):
                time.sleep(0.5)
    return spoken

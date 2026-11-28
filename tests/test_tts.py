"""Audio player selection and synchronous playback failure handling."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from unittest import mock

from x_voice import tts


class PlaybackTests(unittest.TestCase):
    def test_player_selection_with_available_binaries(self) -> None:
        audio_path = Path("/tmp/voice sample.mp3")
        for available, expected in (
            ({"ffplay", "mpv", "mpg123"}, "ffplay"),
            ({"mpv", "mpg123"}, "mpv"),
            ({"mpg123"}, "mpg123"),
        ):
            with self.subTest(available=available), mock.patch(
                "x_voice.tts.shutil.which",
                side_effect=lambda name: f"/bin/{name}" if name in available else None,
            ):
                cmd = tts.resolve_player_command(audio_path)
                self.assertEqual(cmd[0], expected)
                self.assertEqual(cmd[-1], str(audio_path))

    def test_missing_player_reports_termux_install_command(self) -> None:
        with mock.patch("x_voice.tts.shutil.which", return_value=None):
            with self.assertRaisesRegex(tts.TTSPlaybackError, "pkg install mpv"):
                tts.resolve_player_command(Path("/tmp/test.mp3"))

    def test_failed_playback_reports_driver_error(self) -> None:
        audio_path = Path("/tmp/test.mp3")
        proc = subprocess.CompletedProcess(
            ["mpg123"], 1, stdout="", stderr="out123 error 3: failure loading driver"
        )
        with (
            mock.patch("x_voice.tts.resolve_player_command", return_value=["mpg123", str(audio_path)]),
            mock.patch("x_voice.tts.build_audio_env", return_value={}),
            mock.patch("x_voice.tts.subprocess.run", return_value=proc),
        ):
            with self.assertRaisesRegex(RuntimeError, "out123 error 3"):
                tts.play_audio(audio_path)


if __name__ == "__main__":
    unittest.main()

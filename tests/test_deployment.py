"""Verify generated systemd services with a stub systemctl."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class DeploymentTests(unittest.TestCase):
    def test_installer_creates_private_config_and_preserves_existing_config(self) -> None:
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo with spaces"
            (root / "scripts").mkdir(parents=True)
            (root / "systemd").mkdir()
            for relative in ("scripts/install_systemd.sh", "systemd/x-voice.service",
                             "systemd/x-voice.timer", "x-voice.example.toml"):
                shutil.copyfile(source / relative, root / relative)
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            stub = bin_dir / "systemctl"
            stub.write_text("#!/bin/sh\nexit 0\n")
            stub.chmod(0o700)
            xdg = Path(tmp) / "xdg"
            env = {**os.environ, "XDG_CONFIG_HOME": str(xdg),
                   "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}

            def install(*args: str) -> str:
                proc = subprocess.run(["bash", str(root / "scripts/install_systemd.sh"), *args],
                                      env=env, text=True, capture_output=True, check=True)
                self.assertIn("Configuration:", proc.stdout)
                return (xdg / "systemd/user/x-voice.service").read_text()

            service = install()
            config = xdg / "x-voice/config.toml"
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertEqual(config.read_text(), (root / "x-voice.example.toml").read_text())
            self.assertIn(f'--config "{config}"', service)
            self.assertNotIn("__CONFIG_FILE__", service)
            config.write_text('[network]\nproxy = "none"\n')
            install()
            self.assertIn('proxy = "none"', config.read_text())
            custom = Path(tmp) / "custom config.toml"
            custom.write_text('[timeline]\nmax_speak = 2\n')
            self.assertIn(f'--config "{custom}"', install(str(custom)))

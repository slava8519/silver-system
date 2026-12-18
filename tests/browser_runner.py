"""One disposable Chromium profile per browser test, never a desktop profile."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator


@contextmanager
def chromium() -> Iterator[Browser]:
    if os.environ.get("SECOND_BRAIN_SKIP_BROWSER_TESTS") == "1":
        raise unittest.SkipTest("Browser tests disabled by SECOND_BRAIN_SKIP_BROWSER_TESTS=1")
    executable = (shutil.which("chromium") or shutil.which("google-chrome")
                  or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if not Path(executable).is_file():
        raise unittest.SkipTest("Chromium is required for browser tests.")
    with TemporaryDirectory(prefix="second-brain-chromium-") as directory:
        yield Browser(executable, Path(directory))


class Browser:
    def __init__(self, executable: str, profile: Path) -> None:
        self.port_file = profile / "DevToolsActivePort"
        self.command = [
            executable, "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-sync", "--disable-background-networking",
            "--user-data-dir=" + str(profile),
        ]
        # A separate user-data-dir alone still lets Chrome access macOS Keychain.
        if sys.platform == "darwin":
            self.command.append("--use-mock-keychain")
        elif sys.platform.startswith("linux"):
            self.command.append("--password-store=basic")
            # Keep the pre-existing CI launch mode on the Ubuntu runner, where
            # the non-root test account can also lack user namespace support.
            linux_ci = os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_OS") == "Linux"
            if os.geteuid() == 0 or linux_ci:
                self.command.append("--no-sandbox")

    @contextmanager
    def cdp(self) -> Iterator[Path]:
        self.port_file.unlink(missing_ok=True)
        with subprocess.Popen([*self.command, "--remote-debugging-port=0", "about:blank"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as browser:
            try:
                yield self.port_file
            finally:
                # The driver asks Chromium to close. Reap only the process started here.
                try:
                    browser.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    browser.terminate()
                    try:
                        browser.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        browser.kill()

    def dump_dom(self, url: str) -> str:
        return subprocess.check_output(
            [*self.command, "--virtual-time-budget=5000", "--dump-dom", url],
            text=True, timeout=20, stderr=subprocess.DEVNULL,
        )

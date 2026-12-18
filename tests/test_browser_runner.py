"""Verify browser isolation without starting any browser or reading desktop settings."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


class BrowserRunnerTests(unittest.TestCase):
    def test_explicit_opt_out_stops_before_discovery(self) -> None:
        with patch.dict(os.environ, SECOND_BRAIN_SKIP_BROWSER_TESTS="1"), patch("shutil.which") as find, \
                patch("subprocess.Popen") as launch:
            with self.assertRaises(unittest.SkipTest):
                with chromium():
                    self.fail("Browser tests were disabled")
            find.assert_not_called()
            launch.assert_not_called()

    def test_macos_cdp_and_fallback_use_disposable_profiles_and_mock_keychain(self) -> None:
        with patch.dict(os.environ, SECOND_BRAIN_SKIP_BROWSER_TESTS="0"), patch("sys.platform", "darwin"), \
                patch("shutil.which", return_value=sys.executable), patch("subprocess.Popen") as launch, \
                patch("subprocess.check_output", return_value="document") as dump:
            with chromium() as browser:
                with browser.cdp() as port:
                    self.assertTrue(port.parent.is_dir())
                    self.assertEqual(port.name, "DevToolsActivePort")
                self.assertEqual(browser.dump_dom("http://127.0.0.1/"), "document")
                for command in (launch.call_args.args[0], dump.call_args.args[0]):
                    self.assertIn("--use-mock-keychain", command)
                    self.assertIn("--disable-sync", command)
                    self.assertIn("--disable-background-networking", command)
                    self.assertNotIn("--no-sandbox", command)
                    self.assertEqual([x for x in command if x.startswith("--user-data-dir=")],
                                     ["--user-data-dir=" + str(port.parent)])
            self.assertFalse(port.parent.exists())
            with chromium() as other:
                self.assertNotEqual(other.port_file.parent, port.parent)

    def test_ubuntu_runner_keeps_ci_launch_mode_for_non_root_only_in_ci(self) -> None:
        with patch.dict(os.environ, SECOND_BRAIN_SKIP_BROWSER_TESTS="0", RUNNER_OS="Linux"), \
                patch("sys.platform", "linux"), patch("os.geteuid", return_value=1000, create=True), \
                patch("shutil.which", return_value=sys.executable), patch("subprocess.Popen") as launch:
            for mode in ("true", "false"):
                with patch.dict(os.environ, GITHUB_ACTIONS=mode), chromium() as browser, browser.cdp() as port:
                    flags = launch.call_args.args[0]
                    self.assertEqual("--no-sandbox" in flags, mode == "true")
                    self.assertIn("--password-store=basic", flags)
                    self.assertIn("--user-data-dir=" + str(port.parent), flags)

    def test_linux_test_store_and_driver_failure_cleanup(self) -> None:
        with patch.dict(os.environ, SECOND_BRAIN_SKIP_BROWSER_TESTS="0"), patch("sys.platform", "linux"), \
                patch("os.geteuid", return_value=1000, create=True), patch("shutil.which", return_value=sys.executable), \
                patch("subprocess.Popen") as launch:
            child = launch.return_value.__enter__.return_value
            child.wait.side_effect = subprocess.TimeoutExpired("test browser", 5)
            with self.assertRaisesRegex(RuntimeError, "driver"):
                with chromium() as browser, browser.cdp() as port:
                    raise RuntimeError("driver")
            self.assertIn("--password-store=basic", launch.call_args.args[0])
            self.assertFalse(Path(port.parent).exists())
            child.terminate.assert_called_once_with()
            child.kill.assert_called_once_with()

"""Regression checks for the Overview UI; no live Wi-Fi, system reads or deployment."""
from contextlib import ExitStack
import unittest
from unittest.mock import patch

from test_pidash import FakeWindow, p


class SessionWindow(FakeWindow):
    def __init__(self, keys, height=24, width=80):
        super().__init__(height, width)
        self.keys = iter(keys)
        self.frames = []

    def nodelay(self, *_):
        pass

    def timeout(self, *_):
        pass

    def keypad(self, *_):
        pass

    def getch(self):
        return next(self.keys)

    def refresh(self):
        self.frames.append(self.text())


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.collector = p.PiCollector(demo=True)
        self.ui = p.PiDashTUI(self.collector)
        self.snap = self.collector.collect()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(p.curses, "has_colors", return_value=False))
        self.stack.enter_context(patch.object(p.curses, "curs_set"))
        for name in ("_run", "_read_first"):
            self.stack.enter_context(patch.object(p, name, side_effect=AssertionError(name)))

    def draw(self, width, height):
        win = FakeWindow(height, width)
        self.ui._draw(win, self.snap)
        return win

    def test_overview_is_not_a_process_table_at_supported_sizes(self):
        for width, height in ((50, 12), (80, 24), (120, 35)):
            with self.subTest(width=width, height=height):
                win = self.draw(width, height)
                self.assertIn("PI DASHBOARD", win.lines[0].upper())
                self.assertIn("[DEMO]", win.lines[0])
                overview = win.text().casefold()
                self.assertIn("wi-fi", overview)
                self.assertIn("temp", overview)
                self.assertIn("storage", overview)
                self.assertIn("health", overview)
                self.assertNotIn("/usr/local/bin/pidash", overview)
                self.assertNotRegex(overview, r"(?m)^\s*pid\s+")
                self.assertIn("quit", win.lines[-1].casefold())

    def test_connected_wifi_shows_ssid_and_real_signal_at_each_size(self):
        self.snap.wifi = p.WifiStatus(enabled=True, connected=True, ssid="Lab:Mesh", signal_pct=72)
        for width, height in ((50, 12), (80, 24), (120, 35)):
            with self.subTest(width=width, height=height):
                screen = self.draw(width, height).text()
                self.assertIn("Lab:Mesh", screen)
                self.assertRegex(screen, r"(?i)signal[^\n]{0,8}72%")

    def test_connected_wifi_with_long_name_still_shows_signal(self):
        self.snap.wifi = p.WifiStatus(enabled=True, connected=True, ssid="Lab:MESH-" + "x" * 23, signal_pct=72)
        screen = self.draw(50, 12).text()
        self.assertIn("Lab:MESH-", screen)
        self.assertRegex(screen, r"(?i)signal[^\n]{0,8}72%")

    def test_connected_signal_unavailable_is_not_zero(self):
        self.snap.wifi = p.WifiStatus(enabled=True, connected=True, ssid="Lab:Mesh", signal_pct=None)
        screen = self.draw(50, 12).text()
        self.assertIn("Lab:Mesh", screen)
        self.assertRegex(screen, r"(?i)signal[^\n]{0,8}(unavailable|n/a|unknown)")
        self.assertNotRegex(screen, r"(?i)signal[^\n]{0,8}(?:none|0%)")

    def test_wifi_off_disconnected_and_unknown_are_distinct(self):
        for wifi, label in (
            (p.WifiStatus(enabled=False), r"off"),
            (p.WifiStatus(enabled=True), r"disconnected|not connected"),
            (p.WifiStatus(enabled=None), r"unknown|unavailable|n/a"),
        ):
            with self.subTest(label=label):
                self.snap.wifi = wifi
                screen = self.draw(50, 12).text()
                self.assertRegex(screen, r"(?i)(?:\b" + label + r"\b)")
                self.assertNotRegex(screen, r"(?i)signal[^\n]{0,8}(?:none|0%)")

    def test_overview_details_health_and_quit_keys(self):
        window = SessionWindow([ord(key) for key in "dopsopoq"])
        self.ui.run(window)
        self.assertTrue(any("PI DASHBOARD" in frame.upper() for frame in window.frames))
        self.assertTrue(any("/usr/local/bin/pidash" in frame for frame in window.frames))
        self.assertTrue(any("PIMON HEALTH" in frame.upper() for frame in window.frames))

    def test_legacy_wifi_keys_cannot_scan_toggle_or_connect(self):
        keys = [ord("w"), ord("n"), 10, ord("d"), ord("w"), ord("n"), 10, ord("q")]
        window = SessionWindow(keys)
        for name in ("toggle_wifi", "scan_wifi_networks", "connect_wifi"):
            self.stack.enter_context(patch.object(p, name, side_effect=AssertionError(name)))
        self.ui.run(window)
        self.assertTrue(window.frames)
        for frame in window.frames:
            self.assertNotRegex(frame.casefold(), r"wi-fi (toggle|scan|turn-off|networks detected)|enter: connect")


if __name__ == "__main__":
    unittest.main()

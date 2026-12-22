"""Offline regression tests. All external command/real-system reads are mocked."""
import contextlib
import io
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pidash as p


class FakeWindow:
    def __init__(self, height=24, width=80):
        self.height, self.width = height, width
        self.erase()
    def getmaxyx(self):
        return self.height, self.width
    def erase(self):
        self.lines = [" " * self.width for _ in range(self.height)]
    def addnstr(self, y, x, text, length, attr=0):
        assert 0 <= y < self.height and 0 <= x < self.width
        text = text[:length]
        self.lines[y] = self.lines[y][:x] + text + self.lines[y][x+len(text):]
    def refresh(self):
        pass
    def text(self):
        return "\n".join(self.lines)


class OfflineTest(unittest.TestCase):
    def setUp(self):
        # Fail closed: an accidental unmocked command or host file read is a test failure.
        for name in ('_run', '_read_first'):
            patcher = patch.object(p, name, side_effect=AssertionError('Unexpected host access: ' + name))
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(p.shutil, 'which', return_value=None)
        patcher.start(); self.addCleanup(patcher.stop)

    def cli(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), patch.object(p.time, 'sleep'):
            code = p.main(args)
        return code, out.getvalue(), err.getvalue()

    def test_demo_cli_paths(self):
        for args in (['status'], ['usb'], ['bt', 'status'], ['bt', 'on'], ['bt', 'off'],
                     ['bt', 'toggle'], ['wifi', 'status'], ['wifi', 'scan'], ['wifi', 'on'],
                     ['wifi', 'off'], ['wifi', 'toggle'], ['wifi', 'connect', 'Offline fixture', '--open']):
            with self.subTest(args=args):
                code, out, err = self.cli(['--demo'] + args)
                self.assertEqual(code, 0)
                self.assertIn('[DEMO]', out)
                self.assertEqual(err, '')

    def test_demo_connect_requires_ssid(self):
        self.assertEqual(self.cli(['--demo', 'wifi', 'connect'])[0], 1)

    def test_demo_state_and_no_disabled_traffic(self):
        c = p.PiCollector(demo=True)
        p.toggle_wifi('off', c); p.toggle_bluetooth('off', c)
        snap = c.collect()
        self.assertFalse(snap.wifi.connected)
        self.assertEqual(snap.interfaces[0].rx_kbps, 0)
        self.assertEqual(snap.interfaces[0].tx_kbps, 0)
        self.assertEqual(snap.bluetooth.connected_devices, [])
        self.assertTrue(p.connect_wifi('Fixture network', None, c)[0])
        self.assertEqual(c.collect().wifi.ssid, 'Fixture network')

    def test_demo_sort(self):
        c = p.PiCollector(demo=True)
        for key, attr, reverse in [('cpu', 'cpu_pct', True), ('mem', 'mem_pct', True), ('pid', 'pid', False)]:
            values = [getattr(x, attr) for x in c.collect(key).processes]
            self.assertEqual(values, sorted(values, reverse=reverse))

    def test_nonterminal_is_friendly(self):
        with patch.object(p.sys.stdin, 'isatty', return_value=False):
            code, out, err = self.cli(['--demo'])
        self.assertEqual(code, 2)
        self.assertIn('needs a terminal', err)
        self.assertNotIn('Traceback', err)

    def test_live_macos_rejected_before_collection(self):
        with patch.object(p.sys, 'platform', 'darwin'):
            code, out, err = self.cli(['status'])
        self.assertEqual(code, 2)
        self.assertIn('--demo', err)

    def test_refresh_valid(self):
        for val in ('0.5', '1.5', '10'):
            self.assertEqual(p.refresh_interval(val), float(val))

    def test_refresh_invalid(self):
        for val in ('nan', 'inf', '-inf', '0', '-1', '0.4', '11', 'abc'):
            with self.subTest(val=val), self.assertRaises(p.argparse.ArgumentTypeError):
                p.refresh_interval(val)

    def test_bt_no_tools_is_not_success(self):
        self.assertFalse(p.toggle_bluetooth('on')[0])

    def test_bt_unknown_toggle_is_not_success(self):
        with patch.object(p.shutil, 'which', return_value='/fixture/tool'), patch.object(p, '_run', return_value=(1, '', '')), patch.object(p, '_rfkill_is_unblocked', return_value=None):
            ok, msg = p.toggle_bluetooth()
        self.assertFalse(ok)
        self.assertIn('unavailable', msg)

    def test_bt_empty_error_output_is_still_failure(self):
        with patch.object(p.shutil, 'which', return_value='/fixture/tool'), patch.object(p, '_run', return_value=(1, '', '')), patch.object(p, '_rfkill_is_unblocked', return_value=False):
            ok, msg = p.toggle_bluetooth('on')
        self.assertFalse(ok)
        self.assertIn('failed', msg)

    def test_bt_toggle_uses_powered_state_not_only_rfkill(self):
        calls = []
        def run(cmd, **kwargs):
            calls.append(cmd)
            return (0, 'Powered: no', '') if cmd[-1] == 'show' else (0, '', '')
        with patch.object(p.shutil, 'which', return_value='/fixture/tool'), patch.object(p, '_run', side_effect=run), patch.object(p, '_rfkill_is_unblocked', return_value=True):
            self.assertTrue(p.toggle_bluetooth()[0])
        self.assertIn(['bluetoothctl', 'power', 'on'], calls)

    def test_wifi_toggle_without_rfkill_uses_nmcli_state(self):
        calls = []
        def run(cmd, **kwargs):
            calls.append(cmd)
            return (0, 'enabled', '') if len(cmd) == 3 else (0, '', '')
        with patch.object(p.shutil, 'which', side_effect=lambda tool: '/fixture/nmcli' if tool == 'nmcli' else None), patch.object(p, '_run', side_effect=run):
            self.assertTrue(p.toggle_wifi()[0])
        self.assertIn(['nmcli', 'radio', 'wifi', 'off'], calls)

    def test_wifi_unknown_toggle_does_not_guess(self):
        self.assertFalse(p.toggle_wifi()[0])

    def test_small_help_keeps_exit_instructions(self):
        c = p.PiCollector(demo=True)
        tui = p.PiDashTUI(c)
        tui.show_help = True
        win = FakeWindow(12, 50)
        with patch.object(p.curses, 'has_colors', return_value=False):
            tui._draw(win, c.collect())
        self.assertIn('q/Esc Quit', win.text())
        self.assertIn('Press any key to close', win.text())

    def test_wifi_escaped_ssid_and_cached_status(self):
        calls = []
        def run(cmd, **kwargs):
            calls.append(cmd)
            return (0, r'yes:Lab\:Mesh:82', '')
        with patch.object(p.shutil, 'which', side_effect=lambda tool: '/fixture/nmcli' if tool == 'nmcli' else None), patch.object(p, '_run', side_effect=run):
            wf = p.PiCollector()._collect_wifi()
        self.assertEqual(wf.ssid, 'Lab:Mesh')
        self.assertEqual(wf.signal_pct, 82)
        self.assertTrue(wf.enabled)
        self.assertEqual(calls[0][-2:], ['--rescan', 'no'])

    def test_wifi_no_tools_remains_unknown(self):
        self.assertIsNone(p.PiCollector()._collect_wifi().enabled)

    def test_wifi_enabled_but_disconnected(self):
        def run(cmd, **kwargs):
            return (0, 'enabled' if cmd[1:3] == ['radio', 'wifi'] else '', '')
        with patch.object(p.shutil, 'which', side_effect=lambda tool: '/fixture/nmcli' if tool == 'nmcli' else None), patch.object(p, '_run', side_effect=run):
            wf = p.PiCollector()._collect_wifi()
        self.assertTrue(wf.enabled)
        self.assertFalse(wf.connected)

    def test_unknown_status_does_not_claim_off(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            p.print_status(p.SystemSnapshot())
        self.assertIn('Wi-Fi   : N/A', output.getvalue())
        self.assertIn('BT      : N/A', output.getvalue())

    def test_bluetooth_explicit_power_off_wins(self):
        self.assertFalse(p.bluetooth_state(p.BluetoothStatus(enabled=True, powered=False)))

    def test_status_no_none_signal(self):
        snap = p.SystemSnapshot(wifi=p.WifiStatus(enabled=True, connected=True, ssid='Fixture'))
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            p.print_status(snap)
        self.assertNotIn('None%', output.getvalue())

    def test_cpu_delta_and_steal_accounting(self):
        c = p.PiCollector()
        samples = iter(['cpu 100 0 0 100 0 0 0 0 5 0', 'cpu 110 0 0 120 0 0 0 10 5 0'])
        with patch.object(p, '_read_first', side_effect=lambda path: next(samples) if path == '/proc/stat' else None):
            c._collect_cpu()
            self.assertAlmostEqual(c._collect_cpu().overall_pct, 50.0)

    def test_malformed_cpu_line_skipped(self):
        with patch.object(p, '_read_first', side_effect=lambda path: 'cpu bad\ncpu1 1' if path == '/proc/stat' else None):
            self.assertEqual(p.PiCollector()._collect_cpu().overall_pct, 0)

    def test_memory_blank_line_and_swap(self):
        with patch.object(p, '_read_first', return_value='Blank:\nMemTotal: 2048 kB\nMemAvailable: 1024 kB\nSwapTotal: 512 kB\nSwapFree: 256 kB'):
            mem = p.PiCollector()._collect_mem()
        self.assertEqual(mem.used_mb, 1)
        self.assertEqual(mem.swap_used_mb, .25)

    def test_thermal_past_soft_limit(self):
        with patch.object(p, '_read_first', return_value=None), patch.object(p.shutil, 'which', return_value='/fixture/tool'), patch.object(p, '_run', side_effect=[(0, 'temp=40.0', ''), (0, 'throttled=0x80000', ''), (0, 'volt=0.8400V', '')]):
            self.assertIn('soft-temp-limit past', p.PiCollector()._collect_thermal().throttled_flags)

    def test_mount_path_octal_decoded(self):
        stat = SimpleNamespace(f_blocks=10, f_frsize=1024, f_bavail=5, f_bfree=5)
        with patch.object(p, '_read_first', return_value=r'/dev/sda1 /media/USB\040Drive exfat rw 0 0'), patch.object(p.os, 'statvfs', return_value=stat) as mock:
            mounts = p.PiCollector()._collect_mounts()
        mock.assert_called_once_with('/media/USB Drive')
        self.assertEqual(mounts[0].mountpoint, '/media/USB Drive')

    def draw(self, height, width, offset=0):
        c = p.PiCollector(demo=True)
        tui = p.PiDashTUI(c)
        tui.scroll_offset = offset
        tui.show_details = True
        win = FakeWindow(height, width)
        with patch.object(p.curses, 'has_colors', return_value=False):
            tui._draw(win, c.collect())
        return tui, win

    def test_compact_dimensions_keep_exit_and_processes(self):
        for h,w in ((12,50),(24,80),(20,120)):
            with self.subTest(size=(h,w)):
                tui, win = self.draw(h,w)
                self.assertIn('[DEMO]', win.lines[0])
                self.assertIn('PID', win.text())
                self.assertIn('1024', win.text())
                self.assertIn('q Quit', win.lines[-1])
                self.assertIn('? Help', win.lines[-1])

    def test_80_column_network_rates_visible(self):
        tui,win=self.draw(24,80)
        self.assertIn('RX 142.3 TX 38.7',win.text())

    def test_full_view_network_rates_visible(self):
        tui,win=self.draw(35,120)
        self.assertIn('TX:  38.7',win.text())

    def test_process_scroll_clamped(self):
        for h,w in ((12,50),(24,80),(35,120)):
            tui,win=self.draw(h,w,999)
            self.assertLess(tui.scroll_offset,6)
            self.assertIn('512',win.text())

    def test_too_small_terminal_message(self):
        tui,win=self.draw(8,30)
        self.assertIn('Terminal too small',win.text())

    def test_safe_add_negative_coordinate_is_ignored(self):
        win=FakeWindow()
        p.PiDashTUI(p.PiCollector(demo=True))._safe_add(win,0,-4,'ignored')
        self.assertNotIn('ignored',win.text())

    def test_uptime(self):
        self.assertEqual(p.format_uptime(-1),'0m 00s')
        self.assertEqual(p.format_uptime(90061),'1d 1h 1m 01s')


if __name__ == '__main__':
    unittest.main(verbosity=2)

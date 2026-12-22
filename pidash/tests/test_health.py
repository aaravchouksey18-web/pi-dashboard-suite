"""Native PiMon health integration: fixture-only tests, no network/hardware."""
import contextlib
import io
import math
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pidash as p
from test_pidash import FakeWindow


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.guard = patch.object(p, '_run', side_effect=AssertionError('External commands forbidden in health tests'))
        self.guard.start(); self.addCleanup(self.guard.stop)
        self.snap = p.PiCollector(demo=True).collect()

    def check(self, key):
        return next(item for item in p.evaluate_health(self.snap)[1] if item.key == key)

    def test_demo_health_is_ok(self):
        self.assertEqual(p.evaluate_health(self.snap)[0], 'ok')

    def test_temperature_thresholds(self):
        for value, expected in [(69.9,'ok'),(70,'warn'),(79.9,'warn'),(80,'crit')]:
            self.snap.thermal.cpu_temp_c=value
            self.assertEqual(self.check('temp').status,expected)

    def test_nonfinite_or_missing_temperature_unknown(self):
        for value in [None,math.nan,math.inf,-math.inf]:
            self.snap.thermal.cpu_temp_c=value
            self.assertEqual(self.check('temp').status,'unknown')
            self.assertNotEqual(p.evaluate_health(self.snap)[0],'ok')

    def test_throttle_current_vs_history(self):
        self.snap.thermal.throttled_raw='0x1'
        self.assertEqual(self.check('throttle').status,'crit')
        self.assertIn('NOW: under-voltage',self.check('throttle').note)
        self.snap.thermal.throttled_raw='0x10000'
        self.assertEqual(self.check('throttle').status,'warn')
        self.assertNotIn('NOW:',self.check('throttle').note)
        self.assertIn('SINCE BOOT:',self.check('throttle').note)

    def test_combined_current_and_sticky(self):
        self.snap.thermal.throttled_raw='0x80008'
        item=self.check('throttle')
        self.assertEqual(item.status,'crit')
        self.assertIn('NOW:',item.note)
        self.assertIn('SINCE BOOT:',item.note)

    def test_missing_invalid_throttle_never_ok(self):
        for value in [None,'','bad','0xno','-1']:
            self.snap.thermal.throttled_raw=value
            self.assertEqual(self.check('throttle').status,'unknown')
            self.assertEqual(p.evaluate_health(self.snap)[0],'unknown')

    def test_unknown_bit_is_not_known_historical(self):
        self.snap.thermal.throttled_raw='0x10'
        self.assertEqual(self.check('throttle').status,'warn')
        self.assertIn('unrecognized bits',self.check('throttle').note)
        self.assertNotIn('SINCE BOOT',self.check('throttle').note)

    def test_load_thresholds_per_core(self):
        for total,expected in [(2.9,'ok'),(3,'warn'),(6,'crit')]:
            self.snap.cpu.load_avg=(total,0,0)
            self.assertEqual(self.check('load').status,expected)
        self.snap.cpu.load_known=False
        self.assertEqual(self.check('load').status,'unknown')

    def test_nonfinite_load_unknown(self):
        self.snap.cpu.load_avg=(math.nan,0,0)
        self.assertEqual(self.check('load').status,'unknown')
        self.assertEqual(self.check('volts').status,'unknown')

    def test_idle_voltage_does_not_false_warn(self):
        self.snap.thermal.core_volts=.84
        self.assertEqual(self.check('volts').status,'ok')
        self.snap.cpu.load_avg=(2,0,0)
        self.assertEqual(self.check('volts').status,'warn')
        self.snap.thermal.core_volts=.8
        self.assertEqual(self.check('volts').status,'crit')

    def test_missing_memory_and_swap_are_unknown(self):
        self.snap.mem=p.MemoryStats()
        self.assertEqual(self.check('mem').status,'unknown')
        self.assertEqual(self.check('swap').status,'unknown')

    def test_memory_swap_thresholds(self):
        self.snap.mem.total_mb=100
        for used,expected in [(84,'ok'),(85,'warn'),(95,'crit')]:
            self.snap.mem.used_mb=used
            self.assertEqual(self.check('mem').status,expected)
        self.snap.mem.swap_used_mb=.1
        self.assertEqual(self.check('swap').status,'warn')

    def test_missing_swap_counters_are_not_zero_health(self):
        self.snap.mem.swap_known=False
        self.assertEqual(self.check('swap').status,'unknown')
        self.snap.mem.swap_known=True
        self.snap.mem.swap_used_mb=math.nan
        self.assertEqual(self.check('swap').status,'unknown')

    def test_unreported_disk_usage_is_not_healthy_zero(self):
        self.snap.mounts[0].usage_known=False
        self.assertEqual(self.check('disk:/').status,'unknown')

    def test_nonfinite_total_memory_and_negative_disk_unknown(self):
        self.snap.mem.total_mb=math.inf
        self.assertEqual(self.check('mem').status,'unknown')
        self.snap.mounts[0].pct=-1
        self.assertEqual(self.check('disk:/').status,'unknown')
        self.snap.mem.swap_total_mb=math.inf
        self.assertEqual(self.check('swap').status,'unknown')

    def test_disk_thresholds(self):
        for value,expected in [(79.9,'ok'),(80,'warn'),(90,'crit')]:
            self.snap.mounts[0].pct=value
            self.assertEqual(self.check('disk:/').status,expected)

    def test_absent_expected_drive_unknown(self):
        verdict, checks=p.evaluate_health(self.snap,['/','/mnt/fixture-absent'])
        drive=next(c for c in checks if c.key=='disk:/mnt/fixture-absent')
        self.assertEqual(drive.status,'unknown')
        self.assertIn('not mounted',drive.value)
        self.assertEqual(verdict,'unknown')

    def test_stale_overrides_past_healthy(self):
        self.snap.sampled_at=p.time.monotonic()-60
        self.assertEqual(p.evaluate_health(self.snap)[0],'stale')
        self.assertIn('last-known',self.check('data').note)

    def test_stale_overrides_last_critical_verdict(self):
        self.snap.thermal.cpu_temp_c=85
        self.snap.collection_error='Collection failed'
        verdict,checks=p.evaluate_health(self.snap)
        self.assertEqual(verdict,'stale')
        self.assertEqual(next(x for x in checks if x.key=='temp').status,'crit')
        self.assertIn('not current health',checks[0].note)

    def test_missing_and_nonfinite_timestamp_unknown(self):
        for timestamp in [None,math.nan,math.inf]:
            self.snap.sampled_at=timestamp
            self.assertEqual(p.evaluate_health(self.snap)[0],'unknown')

    def test_future_timestamp_not_fresh(self):
        self.snap.sampled_at=p.time.monotonic()+100
        self.assertEqual(p.evaluate_health(self.snap)[0],'stale')

    def test_all_missing_is_unknown(self):
        self.assertEqual(p.evaluate_health(p.SystemSnapshot())[0],'unknown')

    def test_history_bounded_and_gap_preserved(self):
        history=p.HealthHistory(3)
        for _ in range(4): history.record(self.snap)
        self.snap.collection_error='failed'
        history.record(self.snap)
        for values in history.values.values():
            self.assertEqual(len(values),3)
            self.assertIsNone(values[-1])
        self.assertIn('?',history.lines()[0])

    def test_individual_metric_gap(self):
        history=p.HealthHistory()
        self.snap.thermal.cpu_temp_c=None
        history.record(self.snap)
        self.assertIsNone(history.values['temp'][-1])
        self.assertIsNotNone(history.values['load'][-1])

    def test_health_cli_exit_code(self):
        for temp,code in [(60,0),(70,1),(80,2),(None,3)]:
            self.snap.thermal.cpu_temp_c=temp
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(p.print_health(self.snap),code)

    def test_demo_health_actual_main(self):
        out=io.StringIO()
        with contextlib.redirect_stdout(out):
            code=p.main(['--demo','health'])
        self.assertEqual(code,0)
        self.assertIn('HEALTH: OK',out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(p.main(['--demo','--expect-mount','/absent','health']),3)

    def test_health_collection_failure_returns_unknown(self):
        with patch.object(p.PiCollector,'collect',side_effect=OSError('fixture failure')), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(p.main(['--demo','health']),3)

    def test_health_panel_and_scroll(self):
        for h,w in [(12,50),(24,80),(35,120)]:
            tui=p.PiDashTUI(p.PiCollector(demo=True))
            tui.show_health=True
            tui.health_history.record(self.snap)
            win=FakeWindow(h,w)
            with patch.object(p.curses,'has_colors',return_value=False):
                tui._draw(win,self.snap)
                self.assertIn('PiMon Health [DEMO] | OK',win.lines[0])
                self.assertIn('p/Esc Back',win.lines[-1])
                tui.health_offset=999
                tui._draw(win,self.snap)
                self.assertIn('disk:/',win.text())
                self.assertLess(tui.health_offset,999)

if __name__=='__main__': unittest.main(verbosity=2)

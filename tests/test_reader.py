import datetime
import os
import tempfile
import unittest
from unittest import mock

import ugreen_ups_driver as drv
from tests.packets import stream_report

OL, OB = 0x26, 0x21


def status():
    return drv.process_command("GET VAR ugreen ups.status")


class ProcessReportTest(unittest.TestCase):
    def setUp(self):
        drv.state = drv.UPSState()
        self.debouncer = drv.StatusDebouncer()

    def feed(self, *modes, **fields):
        for mode in modes:
            drv.process_report(stream_report(mode=mode, **fields), self.debouncer)

    def test_first_status_is_published_immediately(self):
        self.feed(OB)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_status_change_needs_three_matching_reports(self):
        self.feed(OL, OB, OB)
        self.assertEqual(status(), 'VAR ugreen ups.status "OL"')
        self.feed(OB)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_interrupted_change_starts_counting_again(self):
        self.feed(OL, OB, OB, OL, OB, OB)
        self.assertEqual(status(), 'VAR ugreen ups.status "OL"')

    def test_report_that_is_not_0x71_does_not_make_data_fresh(self):
        data = bytearray(stream_report())
        data[0] = 0x06
        drv.process_report(bytes(data), self.debouncer)
        self.assertEqual(status(), "ERR DATA-STALE")


class LowBatteryTest(unittest.TestCase):
    def setUp(self):
        drv.state = drv.UPSState()
        self.debouncer = drv.StatusDebouncer()

    def feed(self, mode, *charges):
        for charge in charges:
            drv.process_report(stream_report(mode=mode, charge=charge), self.debouncer)

    def test_on_battery_at_the_default_threshold_becomes_low_battery(self):
        self.feed(OB, 40, 40, 40)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB LB"')

    def test_on_battery_above_the_default_threshold_is_not_low_battery(self):
        self.feed(OB, 41, 41, 41, 41)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_one_bad_charge_reading_does_not_trigger_low_battery(self):
        self.feed(OB, 80, 0, 0, 80, 0, 0, 80)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_low_charge_on_mains_is_not_low_battery(self):
        self.feed(OL, 5, 5, 5, 5)
        self.assertEqual(status(), 'VAR ugreen ups.status "OL"')

    def test_low_battery_stays_set_while_still_on_battery(self):
        self.feed(OB, 20, 20, 20, 21, 22)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB LB"')

    def test_low_battery_clears_when_mains_returns(self):
        self.feed(OB, 20, 20, 20)
        self.feed(OL, 20, 20, 20)
        self.assertEqual(status(), 'VAR ugreen ups.status "OL"')
        self.feed(OB, 60, 60, 60)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_threshold_comes_from_battery_charge_low(self):
        drv.state.vars["battery.charge.low"] = "50"
        self.feed(OB, 45, 45, 45)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB LB"')


class ReplaceBatteryTest(unittest.TestCase):
    def setUp(self):
        drv.state = drv.UPSState()
        self.debouncer = drv.StatusDebouncer()

    def test_flag_adds_rb_to_the_status(self):
        drv.process_report(stream_report(mode=OL, raw={46: 0xB1}), self.debouncer)
        self.assertEqual(status(), 'VAR ugreen ups.status "OL RB"')

    def test_rb_follows_low_battery(self):
        for _ in range(3):
            drv.process_report(stream_report(mode=OB, charge=30, raw={46: 0xB0}), self.debouncer)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB LB RB"')

    def test_no_flag_no_rb(self):
        drv.process_report(stream_report(mode=OL, raw={46: 0x31}), self.debouncer)
        self.assertEqual(status(), 'VAR ugreen ups.status "OL"')
        self.assertEqual(drv.process_command("GET VAR ugreen ups.alarm"), "ERR VAR-NOT-SUPPORTED")


class FeatureReportTest(unittest.TestCase):
    """Feature reports are only read while capturing; the stream has everything published."""

    def run_until_closed(self):
        drv.state = drv.UPSState()
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        os.set_blocking(r, False)
        os.write(w, stream_report(mode=OL))
        os.close(w)
        with mock.patch.object(drv, "get_feature_report", return_value=None) as read:
            with self.assertRaises(OSError):
                drv.read_device(r)
        return [call.args[1] for call in read.call_args_list]

    def test_none_are_read_in_normal_running(self):
        self.assertEqual(self.run_until_closed(), [])

    def test_all_are_read_while_capturing(self):
        with tempfile.TemporaryDirectory() as d:
            drv.capture = drv.CaptureLog(os.path.join(d, "capture.csv"))
            self.addCleanup(setattr, drv, "capture", None)
            self.assertEqual(self.run_until_closed(), [0x01, 0x03, 0x06, 0x07, 0x08, 0x0E, 0x11, 0x18])


class UnknownStatusByteTest(unittest.TestCase):
    def setUp(self):
        drv.state = drv.UPSState()
        drv.unknown_status_bytes.clear()
        self.debouncer = drv.StatusDebouncer()
        self.report = stream_report(mode=0x29)

    def test_warning_carries_the_byte_and_the_whole_report(self):
        with self.assertLogs(level="WARNING") as logs:
            drv.process_report(self.report, self.debouncer)
        self.assertIn("0x29", logs.output[0])
        self.assertIn(self.report.hex(), logs.output[0])

    def test_each_unknown_value_is_only_warned_about_once(self):
        with self.assertLogs(level="WARNING"):
            drv.process_report(self.report, self.debouncer)
        with self.assertNoLogs(level="WARNING"):
            drv.process_report(self.report, self.debouncer)

    def test_report_with_unknown_status_byte_does_not_keep_data_fresh(self):
        with self.assertLogs(level="WARNING"):
            drv.process_report(self.report, self.debouncer)
        self.assertEqual(drv.process_command("GET VAR ugreen battery.charge"), "ERR DATA-STALE")

    def test_known_status_bytes_do_not_warn(self):
        with self.assertNoLogs(level="WARNING"):
            drv.process_report(stream_report(mode=OB), self.debouncer)


class CaptureTest(unittest.TestCase):
    def test_every_raw_stream_report_is_written_as_timestamped_hex(self):
        drv.state = drv.UPSState()
        not_decoded = bytes([0x06]) + bytes(63)
        sent = [stream_report(mode=OB), not_decoded]
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        os.set_blocking(r, False)
        for report in sent:
            os.write(w, report)
        os.close(w)

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "capture.csv")
            drv.capture = drv.CaptureLog(path)
            self.addCleanup(setattr, drv, "capture", None)
            with self.assertRaises(OSError):
                drv.read_device(r)
            with open(path) as f:
                rows = [line.rstrip("\n").split(",") for line in f]

        self.assertEqual([row[1:] for row in rows], [["stream", report.hex()] for report in sent])
        for row in rows:
            self.assertIsNotNone(datetime.datetime.fromisoformat(row[0]).tzinfo)


class ReadReportsTest(unittest.TestCase):
    def setUp(self):
        self.r, self.w = os.pipe()
        self.addCleanup(os.close, self.r)
        os.set_blocking(self.r, False)

    def test_returns_every_queued_report_in_order(self):
        sent = [stream_report(charge=c) for c in (90, 89, 88)]
        for report in sent:
            os.write(self.w, report)
        self.addCleanup(os.close, self.w)
        self.assertEqual(drv.read_reports(self.r, timeout=0), sent)

    def test_returns_nothing_when_no_report_arrives_in_time(self):
        self.addCleanup(os.close, self.w)
        self.assertEqual(drv.read_reports(self.r, timeout=0), [])

    def test_closed_device_is_an_os_error(self):
        os.close(self.w)
        with self.assertRaises(OSError):
            drv.read_reports(self.r, timeout=0)


class DeviceLossTest(unittest.TestCase):
    def setUp(self):
        drv.state = drv.UPSState()

    def test_closed_device_raises_after_processing_what_it_sent(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        os.set_blocking(r, False)
        for mode in (OL, OB, OB, OB):
            os.write(w, stream_report(mode=mode))
        os.close(w)
        with self.assertRaises(OSError):
            drv.read_device(r)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_device_is_detected_again_on_each_connect(self):
        with tempfile.NamedTemporaryFile() as f:
            f.write(stream_report(mode=OB))
            f.flush()
            with mock.patch.object(drv, "find_hidraw", return_value=f.name):
                with self.assertRaises(OSError):
                    drv.connect_and_read(None)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_missing_device_is_an_os_error(self):
        with mock.patch.object(drv, "find_hidraw", return_value=None):
            with self.assertRaises(OSError):
                drv.connect_and_read(None)


if __name__ == "__main__":
    unittest.main()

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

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


class DeviceLossTest(unittest.TestCase):
    def setUp(self):
        drv.state = drv.UPSState()

    def test_closed_device_raises_after_processing_what_it_sent(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        os.set_blocking(r, False)
        os.write(w, stream_report(mode=OB))
        os.close(w)
        with self.assertRaises(OSError):
            drv.read_device(r, poll_interval=0)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_device_is_detected_again_on_each_connect(self):
        with tempfile.NamedTemporaryFile() as f:
            f.write(stream_report(mode=OB))
            f.flush()
            with mock.patch.object(drv, "find_hidraw", return_value=f.name):
                with self.assertRaises(OSError):
                    drv.connect_and_read(None, poll_interval=0)
        self.assertEqual(status(), 'VAR ugreen ups.status "OB"')

    def test_missing_device_is_an_os_error(self):
        with mock.patch.object(drv, "find_hidraw", return_value=None):
            with self.assertRaises(OSError):
                drv.connect_and_read(None, poll_interval=0)


if __name__ == "__main__":
    unittest.main()

import unittest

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


if __name__ == "__main__":
    unittest.main()

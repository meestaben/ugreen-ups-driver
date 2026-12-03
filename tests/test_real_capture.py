import unittest

import ugreen_ups_driver as drv
from tests.capture import stream_reports


class MainsCutReplayTest(unittest.TestCase):
    def setUp(self):
        drv.state = drv.UPSState()

    def test_status_follows_the_real_cut_and_restore(self):
        debouncer = drv.StatusDebouncer()
        changes = []
        for stamp, report in stream_reports():
            drv.process_report(report, debouncer)
            status = drv.state.vars["ups.status"]
            if not changes or changes[-1][1] != status:
                changes.append((stamp[11:19], status))
        # Mains was cut at 14:51:45 and restored at 14:56:59; each change is
        # published on the third report that shows it.
        self.assertEqual(changes, [("14:51:33", "OL"), ("14:51:47", "OB"), ("14:57:01", "OL CHRG")])


if __name__ == "__main__":
    unittest.main()

import unittest

import ugreen_ups_driver as drv
from tests.capture import stream_report_at, stream_reports

# One real report from each state of the 2026-12-03 capture
MAINS, BATTERY, CHARGING = "2026-12-03T14:51:40", "2026-12-03T14:52:15", "2026-12-03T14:57:29"


def decoded(stamp):
    return drv.decode_stream_report(stream_report_at(stamp))


class RealPacketVoltageTest(unittest.TestCase):
    def test_on_mains_input_and_passed_through_output(self):
        got = decoded(MAINS)
        self.assertEqual((got["input.voltage"], got["output.voltage"]), ("18.892", "18.796"))

    def test_on_battery_no_input_and_regulated_output(self):
        got = decoded(BATTERY)
        self.assertEqual((got["input.voltage"], got["output.voltage"]), (None, "12.000"))

    def test_while_charging_input_and_passed_through_output(self):
        got = decoded(CHARGING)
        self.assertEqual((got["input.voltage"], got["output.voltage"]), ("18.853", "18.758"))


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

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

    def test_on_battery_collapsing_input_and_regulated_output(self):
        got = decoded(BATTERY)
        # 30 seconds after the cut the dead input rail had sagged to 1.096V
        self.assertEqual((got["input.voltage"], got["output.voltage"]), ("1.096", "12.000"))

    def test_while_charging_input_and_passed_through_output(self):
        got = decoded(CHARGING)
        self.assertEqual((got["input.voltage"], got["output.voltage"]), ("18.853", "18.758"))


class RealPacketPowerTest(unittest.TestCase):
    # Expected values worked out by hand from the raw fields:
    #   mains     18796 mV x 2437 mA = 45.8 W
    #   battery   12000 mV x 3707 mA = 44.5 W
    #   charging  18758 mV x 2713 mA = 50.9 W
    def test_on_mains(self):
        got = decoded(MAINS)
        self.assertEqual((got["output.current"], got["ups.realpower"], got["ups.load"]), ("2.437", "46", "38"))

    def test_on_battery(self):
        got = decoded(BATTERY)
        self.assertEqual((got["output.current"], got["ups.realpower"], got["ups.load"]), ("3.707", "44", "37"))

    def test_while_charging(self):
        got = decoded(CHARGING)
        self.assertEqual((got["output.current"], got["ups.realpower"], got["ups.load"]), ("2.713", "51", "42"))

    def test_runtime_estimates(self):
        # charge x 26.5 Wh x 3600 / power, by hand:
        #   mains     0.96 x 95400 / 45.806 = 1999
        #   battery   0.95 x 95400 / 44.484 = 2037
        #   charging  0.81 x 95400 / 50.890 = 1518
        self.assertEqual(decoded(MAINS)["battery.runtime"], "1999")
        self.assertEqual(decoded(BATTERY)["battery.runtime"], "2037")
        self.assertEqual(decoded(CHARGING)["battery.runtime"], "1518")

    def test_power_does_not_jump_when_mains_is_cut(self):
        # The NAS draws the same whether the UPS is on mains or battery, so a
        # correct power reading is continuous across the cut at 14:51:45.
        power = {stamp[11:19]: int(drv.decode_stream_report(report)["ups.realpower"])
                 for stamp, report in stream_reports()}
        before = [power[t] for t in ("14:51:40", "14:51:41", "14:51:42", "14:51:43", "14:51:44")]
        after = [power[t] for t in ("14:51:55", "14:51:56", "14:51:57", "14:51:58", "14:51:59")]
        self.assertLessEqual(max(before + after) - min(before + after), 4)


class RealPacketBatteryCurrentTest(unittest.TestCase):
    # Raw fields: mains [29-30]=13, battery [31-32]=3537, charging [29-30]=712
    def test_trickle_at_rest_on_mains(self):
        self.assertEqual(decoded(MAINS)["battery.current"], "0.013")

    def test_discharge_on_battery(self):
        self.assertEqual(decoded(BATTERY)["battery.current"], "-3.537")

    def test_charge_after_mains_returns(self):
        self.assertEqual(decoded(CHARGING)["battery.current"], "0.712")


class RealPacketTemperatureTest(unittest.TestCase):
    # Read straight from bytes [27] and [45] of each packet. The room was at
    # 25-26 degrees C and the UPS sits in a cabinet.
    def test_board_and_battery_temperatures(self):
        for stamp, want in [(MAINS, ("39", "30")), (BATTERY, ("39", "30")), (CHARGING, ("39", "33"))]:
            with self.subTest(stamp=stamp):
                got = decoded(stamp)
                self.assertEqual((got["ups.temperature"], got["battery.temperature"]), want)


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

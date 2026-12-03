import time
import unittest

import ugreen_ups_driver as drv


class ProcessCommandTest(unittest.TestCase):
    def setUp(self):
        drv.state = drv.UPSState()

    def test_lists_the_single_ups(self):
        self.assertEqual(
            drv.process_command("LIST UPS"),
            'BEGIN LIST UPS\nUPS ugreen "UGREEN US3000"\nEND LIST UPS',
        )

    def test_unknown_ups_name_is_rejected(self):
        self.assertEqual(drv.process_command("GET VAR other ups.status"), "ERR UNKNOWN-UPS")
        self.assertEqual(drv.process_command("LIST VAR other"), "ERR UNKNOWN-UPS")

    def test_variables_are_refused_before_any_report_has_arrived(self):
        self.assertEqual(drv.process_command("LIST VAR ugreen"), "ERR DATA-STALE")
        self.assertEqual(drv.process_command("GET VAR ugreen device.mfr"), "ERR DATA-STALE")

    def test_variables_are_served_after_a_report(self):
        drv.state.mark_report_seen()
        self.assertEqual(drv.process_command("GET VAR ugreen device.mfr"), 'VAR ugreen device.mfr "UGREEN"')
        self.assertIn('VAR ugreen device.mfr "UGREEN"', drv.process_command("LIST VAR ugreen"))

    def test_variables_are_refused_once_reports_stop(self):
        drv.state.last_report = time.monotonic() - 11
        self.assertEqual(drv.process_command("LIST VAR ugreen"), "ERR DATA-STALE")
        self.assertEqual(drv.process_command("GET VAR ugreen device.mfr"), "ERR DATA-STALE")

    def test_no_status_or_charge_is_invented_before_the_device_reports_one(self):
        drv.state.mark_report_seen()
        for name in ("ups.status", "battery.charge", "battery.voltage"):
            with self.subTest(name=name):
                self.assertEqual(drv.process_command(f"GET VAR ugreen {name}"), "ERR VAR-NOT-SUPPORTED")

    def test_nominal_power_is_the_120_watt_rating(self):
        drv.state.mark_report_seen()
        self.assertEqual(drv.process_command("GET VAR ugreen ups.realpower.nominal"),
                         'VAR ugreen ups.realpower.nominal "120"')

    def test_battery_capacity_is_in_amp_hours(self):
        # NUT defines battery.capacity in Ah; the pack is 3000mAh at 14.4V
        drv.state.mark_report_seen()
        self.assertEqual(drv.process_command("GET VAR ugreen battery.capacity"), 'VAR ugreen battery.capacity "3"')

    def test_no_instant_commands_are_advertised(self):
        self.assertEqual(
            drv.process_command("LIST CMD ugreen"),
            "BEGIN LIST CMD ugreen\nEND LIST CMD ugreen",
        )

    def test_unknown_command_is_rejected(self):
        self.assertEqual(drv.process_command("FSD ugreen"), "ERR UNKNOWN-COMMAND")


if __name__ == "__main__":
    unittest.main()

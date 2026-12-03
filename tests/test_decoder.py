import unittest

import ugreen_ups_driver as drv
from tests.packets import stream_report


class DecodeStreamReportTest(unittest.TestCase):
    def test_status_follows_mode_byte(self):
        for mode, want in [(0x26, "OL"), (0x36, "OL CHRG"), (0x21, "OB")]:
            with self.subTest(mode=hex(mode)):
                self.assertEqual(drv.decode_stream_report(stream_report(mode=mode))["ups.status"], want)

    def test_battery_fields_are_decoded_in_every_mode(self):
        for mode in (0x26, 0x36, 0x21):
            with self.subTest(mode=hex(mode)):
                got = drv.decode_stream_report(stream_report(mode=mode, charge=87))
                self.assertEqual(got["battery.voltage"], "16.432")
                self.assertEqual(got["battery.charge"], "87")
                self.assertEqual(got["battery.cell.1.voltage"], "4.108")
                self.assertEqual(got["battery.cell.3.voltage"], "4.109")
                self.assertEqual(got["battery.cell.4.voltage"], "4.107")

    def test_output_voltage_is_published_in_every_mode(self):
        for mode, output_mv, want in [(0x26, 18797, "18.797"), (0x36, 18758, "18.758"), (0x21, 12000, "12.000")]:
            with self.subTest(mode=hex(mode)):
                got = drv.decode_stream_report(stream_report(mode=mode, output_mv=output_mv))
                self.assertEqual(got["output.voltage"], want)

    def test_input_voltage_is_published_on_mains(self):
        got = drv.decode_stream_report(stream_report(mode=0x26, input_mv=18892))
        self.assertEqual(got["input.voltage"], "18.892")

    def test_input_voltage_is_withdrawn_on_battery(self):
        # After a cut the field shows the dead input rail discharging, e.g. 393 mV
        for input_mv in (14223, 393):
            with self.subTest(input_mv=input_mv):
                got = drv.decode_stream_report(stream_report(mode=0x21, input_mv=input_mv, output_mv=12000))
                self.assertIn("input.voltage", got)
                self.assertIsNone(got["input.voltage"])

    def test_implausible_voltages_are_withdrawn(self):
        got = drv.decode_stream_report(stream_report(mode=0x26, input_mv=300, output_mv=65000))
        self.assertIsNone(got["input.voltage"])
        self.assertIsNone(got["output.voltage"])

    def test_on_mains_the_battery_discharge_current_is_withdrawn(self):
        got = drv.decode_stream_report(stream_report(mode=0x26))
        self.assertIn("battery.current", got)
        self.assertIsNone(got["battery.current"])

    def test_on_mains_an_out_of_range_load_byte_withdraws_the_load(self):
        got = drv.decode_stream_report(stream_report(mode=0x36, raw={30: 196}))
        self.assertIn("ups.load", got)
        self.assertIsNone(got["ups.load"])

    def test_on_battery_values_that_fail_their_checks_are_withdrawn(self):
        got = drv.decode_stream_report(stream_report(mode=0x21, input_mv=0, raw={31: 200}))
        for name in ("battery.current", "battery.runtime", "ups.load"):
            with self.subTest(name=name):
                self.assertIn(name, got)
                self.assertIsNone(got[name])

    def test_other_report_ids_are_ignored(self):
        data = bytearray(stream_report())
        data[0] = 0x06
        self.assertEqual(drv.decode_stream_report(bytes(data)), {})

    def test_truncated_report_is_ignored(self):
        self.assertEqual(drv.decode_stream_report(stream_report()[:40]), {})


if __name__ == "__main__":
    unittest.main()

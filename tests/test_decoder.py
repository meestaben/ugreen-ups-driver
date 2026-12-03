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

    def test_on_mains_bus_voltage_is_published_as_input(self):
        got = drv.decode_stream_report(stream_report(mode=0x26, bus_mv=18797))
        self.assertEqual(got["input.voltage"], "18.797")
        self.assertIsNone(got["output.voltage"])

    def test_on_battery_bus_voltage_is_published_as_output(self):
        got = drv.decode_stream_report(stream_report(mode=0x21, bus_mv=12000))
        self.assertEqual(got["output.voltage"], "12.000")
        self.assertIsNone(got["input.voltage"])

    def test_other_report_ids_are_ignored(self):
        data = bytearray(stream_report())
        data[0] = 0x06
        self.assertEqual(drv.decode_stream_report(bytes(data)), {})

    def test_truncated_report_is_ignored(self):
        self.assertEqual(drv.decode_stream_report(stream_report()[:40]), {})


if __name__ == "__main__":
    unittest.main()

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

    def test_low_battery_and_cell_voltages_are_still_published(self):
        # A deeply discharged 4S pack: 11.2V, cells around 2.8V. Readings like
        # these matter most and must not be dropped as implausible.
        got = drv.decode_stream_report(stream_report(mode=0x21, battery_mv=11200, cells_mv=(2810, 2800, 2795, 2790)))
        self.assertEqual(got["battery.voltage"], "11.200")
        self.assertEqual(got["battery.cell.4.voltage"], "2.790")

    def test_impossible_battery_and_cell_voltages_are_withdrawn(self):
        got = drv.decode_stream_report(stream_report(battery_mv=30000, cells_mv=(4100, 4100, 9000, 4100)))
        self.assertIn("battery.voltage", got)
        self.assertIsNone(got["battery.voltage"])
        self.assertIsNone(got["battery.cell.3.voltage"])

    def test_one_bad_cell_reading_does_not_hide_the_others(self):
        got = drv.decode_stream_report(stream_report(cells_mv=(4100, 4090, 9000, 4080)))
        self.assertEqual([got[f"battery.cell.{i}.voltage"] for i in (1, 2, 3, 4)], ["4.100", "4.090", None, "4.080"])

    def test_output_voltage_is_published_in_every_mode(self):
        for mode, output_mv, want in [(0x26, 18797, "18.797"), (0x36, 18758, "18.758"), (0x21, 12000, "12.000")]:
            with self.subTest(mode=hex(mode)):
                got = drv.decode_stream_report(stream_report(mode=mode, output_mv=output_mv))
                self.assertEqual(got["output.voltage"], want)

    def test_input_voltage_is_published_on_mains(self):
        got = drv.decode_stream_report(stream_report(mode=0x26, input_mv=18892))
        self.assertEqual(got["input.voltage"], "18.892")

    def test_input_voltage_keeps_reporting_on_battery(self):
        # dummy-ups (NUT 2.8.0) keeps the last value of a variable that is
        # withdrawn, so a dead input must be reported as a low voltage, not
        # removed: otherwise NUT goes on showing 18.9V through an outage.
        for input_mv, want in [(14223, "14.223"), (393, "0.393"), (0, "0.000")]:
            with self.subTest(input_mv=input_mv):
                got = drv.decode_stream_report(stream_report(mode=0x21, input_mv=input_mv, output_mv=12000))
                self.assertEqual(got["input.voltage"], want)

    def test_implausible_voltages_are_withdrawn(self):
        got = drv.decode_stream_report(stream_report(mode=0x26, input_mv=40000, output_mv=65000))
        self.assertIsNone(got["input.voltage"])
        self.assertIsNone(got["output.voltage"])

    def test_output_current_power_and_load_come_from_output_voltage_and_current(self):
        for mode in (0x26, 0x36, 0x21):
            with self.subTest(mode=hex(mode)):
                got = drv.decode_stream_report(stream_report(mode=mode, output_mv=12000, output_ma=5000))
                self.assertEqual(got["output.current"], "5.000")
                self.assertEqual(got["ups.realpower"], "60")   # 12 V x 5 A
                self.assertEqual(got["ups.load"], "50")        # 60 W of the 120 W rating

    def test_load_ignores_the_bytes_once_mistaken_for_it(self):
        plain = drv.decode_stream_report(stream_report(mode=0x26))
        other = drv.decode_stream_report(stream_report(mode=0x26, raw={30: 196, 31: 14}))
        self.assertEqual(other["ups.load"], plain["ups.load"])

    def test_power_readings_are_withdrawn_without_a_valid_current(self):
        got = drv.decode_stream_report(stream_report(mode=0x21, output_mv=12000, output_ma=0))
        for name in ("output.current", "ups.realpower", "ups.load"):
            with self.subTest(name=name):
                self.assertIn(name, got)
                self.assertIsNone(got[name])

    def test_field_24_25_is_no_longer_published_as_input_current(self):
        for mode in (0x26, 0x21):
            with self.subTest(mode=hex(mode)):
                got = drv.decode_stream_report(stream_report(mode=mode))
                self.assertIsNone(got.get("input.current"))

    def test_runtime_is_remaining_usable_energy_over_present_power(self):
        # 12 V x 5 A = 60 W. A full battery delivers 26.5 Wh: 26.5 * 3600 / 60 = 1590 s
        for charge, want in [(100, "1590"), (50, "795"), (0, "0")]:
            with self.subTest(charge=charge):
                got = drv.decode_stream_report(stream_report(mode=0x21, output_mv=12000, output_ma=5000, charge=charge))
                self.assertEqual(got["battery.runtime"], want)

    def test_runtime_is_also_estimated_on_mains(self):
        got = drv.decode_stream_report(stream_report(mode=0x26, output_mv=12000, output_ma=5000, charge=100))
        self.assertEqual(got["battery.runtime"], "1590")

    def test_runtime_ignores_the_input_voltage_field_once_mistaken_for_it(self):
        early = drv.decode_stream_report(stream_report(mode=0x21, input_mv=11345, output_mv=12000))
        settled = drv.decode_stream_report(stream_report(mode=0x21, input_mv=383, output_mv=12000))
        self.assertEqual(early["battery.runtime"], settled["battery.runtime"])

    def test_runtime_is_withdrawn_when_there_is_no_power_reading(self):
        got = drv.decode_stream_report(stream_report(mode=0x21, output_mv=12000, output_ma=0))
        self.assertIn("battery.runtime", got)
        self.assertIsNone(got["battery.runtime"])

    def test_temperatures_come_from_bytes_27_and_45(self):
        got = drv.decode_stream_report(stream_report(raw={27: 39, 45: 30}))
        self.assertEqual(got["ups.temperature"], "39")
        self.assertEqual(got["battery.temperature"], "30")

    def test_implausible_temperatures_are_withdrawn(self):
        got = drv.decode_stream_report(stream_report(raw={27: 0, 45: 200}))
        self.assertIsNone(got["ups.temperature"])
        self.assertIsNone(got["battery.temperature"])

    def test_battery_current_is_positive_while_charging(self):
        # [29-30] = 0x02C6 = 710 mA into the battery
        got = drv.decode_stream_report(stream_report(mode=0x36, raw={29: 0x02, 30: 0xC6}))
        self.assertEqual(got["battery.current"], "0.710")

    def test_battery_current_is_negative_on_battery(self):
        # [31-32] = 0x0E7B = 3707 mA out of the battery
        got = drv.decode_stream_report(stream_report(mode=0x21, raw={31: 0x0E, 32: 0x7B}))
        self.assertEqual(got["battery.current"], "-3.707")

    def test_battery_current_is_about_zero_at_rest(self):
        got = drv.decode_stream_report(stream_report(mode=0x26, raw={30: 12}))
        self.assertEqual(got["battery.current"], "0.012")

    def test_replace_battery_flag_in_byte_46_raises_the_alarm(self):
        # Byte [46] carries the device's status flags; bit 7 is NeedReplacement
        flagged = drv.decode_stream_report(stream_report(raw={46: 0xB1}))
        normal = drv.decode_stream_report(stream_report(raw={46: 0x31}))
        self.assertEqual(flagged["ups.alarm"], "REPLACE BATTERY")
        self.assertIsNone(normal["ups.alarm"])

    def test_other_report_ids_are_ignored(self):
        data = bytearray(stream_report())
        data[0] = 0x06
        self.assertEqual(drv.decode_stream_report(bytes(data)), {})

    def test_truncated_report_is_ignored(self):
        self.assertEqual(drv.decode_stream_report(stream_report()[:40]), {})


if __name__ == "__main__":
    unittest.main()

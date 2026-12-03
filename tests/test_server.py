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

    def test_unknown_command_is_rejected(self):
        self.assertEqual(drv.process_command("FSD ugreen"), "ERR UNKNOWN-COMMAND")


if __name__ == "__main__":
    unittest.main()

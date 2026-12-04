import unittest

import ugreen_ups_driver as drv


class DeviceMatchTest(unittest.TestCase):
    """is_us3000() reads a hidraw device's sysfs uevent text."""

    def test_matches_the_ups(self):
        self.assertTrue(drv.is_us3000("DRIVER=hid-generic\nHID_ID=0003:00002B89:0000FFFF\nHID_NAME=UGREEN US3000\n"))

    def test_matches_whatever_the_padding_or_case(self):
        self.assertTrue(drv.is_us3000("HID_ID=0003:2b89:ffff\n"))

    def test_rejects_another_product_from_the_same_vendor(self):
        # The old substring test accepted this: 2B89 and FFFF both appear somewhere
        self.assertFalse(drv.is_us3000("HID_ID=0003:00002B89:00000001\nHID_UNIQ=FFFF\n"))

    def test_rejects_vendor_and_product_swapped(self):
        self.assertFalse(drv.is_us3000("HID_ID=0003:0000FFFF:00002B89\n"))

    def test_rejects_text_without_a_usable_id(self):
        for text in ("", "HID_NAME=UGREEN US3000\n", "HID_ID=garbage\n"):
            with self.subTest(text=text):
                self.assertFalse(drv.is_us3000(text))


if __name__ == "__main__":
    unittest.main()

import os
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "install-ugreen-ups.sh")


def run(function_call, install_path="/mnt/tank/system/ugreen-ups"):
    """Source the installer for an uninstall of install_path and call one of its functions."""
    return subprocess.run(
        ["bash", "-c", f'source "$1" uninstall "$2"; {function_call}', "test", SCRIPT, install_path],
        capture_output=True, text=True,
    )


class UninstallPathTest(unittest.TestCase):
    def test_directory_inside_a_pool_is_accepted(self):
        for path in ("/mnt/tank/system/ugreen-ups", "/mnt/tank/system/ugreen-ups/", "/mnt/tank/ups"):
            with self.subTest(path=path):
                self.assertEqual(run("check_uninstall_path", path).returncode, 0)

    def test_anything_else_is_refused(self):
        for path in ("/", "/etc", "/mnt", "/mnt/", "/mnt/tank", "/mnt/tank/",
                     "/mnt/tank/../../etc", "/mnt/tank/system/..", "/mnt/tank/./x/..",
                     "/mnt//tank/ups", "mnt/tank/ups", "/home/mnt/tank/ups"):
            with self.subTest(path=path):
                result = run("check_uninstall_path", path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Refusing to uninstall", result.stderr)


class RemoveInstalledFilesTest(unittest.TestCase):
    INSTALLED = ["ugreen_ups_driver.py", "find-and-bind-ups.sh", "ugreen-ups-driver.service",
                 "ugreen-ups-init.sh", ".upsmon-password"]

    def setUp(self):
        self.parent = tempfile.TemporaryDirectory()
        self.addCleanup(self.parent.cleanup)
        self.dir = os.path.join(self.parent.name, "ugreen-ups")
        os.mkdir(self.dir)
        for name in self.INSTALLED:
            open(os.path.join(self.dir, name), "w").close()

    def test_directory_holding_only_installed_files_is_removed(self):
        result = run(f'remove_installed_files "{self.dir}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.exists(self.dir))

    def test_files_the_installer_did_not_create_are_kept(self):
        open(os.path.join(self.dir, "capture.csv"), "w").close()
        result = run(f'remove_installed_files "{self.dir}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.listdir(self.dir), ["capture.csv"])


class DriverListTest(unittest.TestCase):
    ENTRY = '"UGREEN"\t"ups"\t"1"\t"US3000"\t""\t"dummy-ups"\n'

    def driver_list(self, content, mode):
        f = tempfile.NamedTemporaryFile("w", delete=False)
        self.addCleanup(os.unlink, f.name)
        f.write(content)
        f.close()
        os.chmod(f.name, mode)
        return f.name

    def can_register(self, content, mode):
        path = self.driver_list(content, mode)
        return run(f'NUT_DRIVER_LIST="{path}"; can_register_driver').returncode == 0

    def test_writable_list_can_take_the_entry(self):
        self.assertTrue(self.can_register('"APC"\t"ups"\t"1"\t"Back-UPS"\t""\t"usbhid-ups"\n', 0o644))

    def test_read_only_list_already_holding_the_entry_is_enough(self):
        self.assertTrue(self.can_register(self.ENTRY, 0o444))

    def test_read_only_list_without_the_entry_cannot_register(self):
        self.assertFalse(self.can_register('"APC"\t"ups"\t"1"\t"Back-UPS"\t""\t"usbhid-ups"\n', 0o444))


class ExistingConfigTest(unittest.TestCase):
    def is_ours(self, config_json):
        return subprocess.run(
            ["bash", "-c", 'source "$1" install; ups_config_is_ours', "test", SCRIPT],
            input=config_json, capture_output=True, text=True,
        ).returncode == 0

    def test_config_pointing_at_this_driver_is_ours(self):
        self.assertTrue(self.is_ours('{"driver": "dummy-ups$US3000", "port": "ugreen@localhost:3494"}'))

    def test_config_for_another_driver_is_not_ours(self):
        self.assertFalse(self.is_ours('{"driver": "usbhid-ups$Back-UPS", "port": "auto"}'))

    def test_unreadable_config_is_not_ours(self):
        self.assertFalse(self.is_ours(""))


if __name__ == "__main__":
    unittest.main()

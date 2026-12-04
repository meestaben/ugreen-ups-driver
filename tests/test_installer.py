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
    INSTALLED = ["ugreen_ups_driver.py", "find-and-bind-ups.sh", "patch-driver-list.sh", "driver.list",
                 "ugreen-ups-driver.service", "ugreen-ups-init.sh", ".upsmon-password"]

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


class PatchDriverListTest(unittest.TestCase):
    """Runs the generated patch-driver-list.sh with findmnt/umount/mount stubbed out."""
    STOCK_ROW = '"APC"\t"ups"\t"1"\t"Back-UPS"\t""\t"usbhid-ups"\n'
    OUR_ROW = '"UGREEN"\t"ups"\t"1"\t"US3000"\t""\t"dummy-ups"\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.install = os.path.join(tmp.name, "install")
        self.bin = os.path.join(tmp.name, "bin")
        self.stock = os.path.join(tmp.name, "driver.list")
        self.calls = os.path.join(tmp.name, "calls")
        self.overlays = os.path.join(tmp.name, "overlays")
        os.mkdir(self.install)
        os.mkdir(self.bin)
        self.set_mounted_overlays(0)
        # findmnt succeeds while overlays remain; umount removes one
        self.stub("findmnt", f'[ "$(cat "{self.overlays}")" -gt 0 ]')
        self.stub("umount", f'echo "umount $*" >> "{self.calls}"; '
                            f'echo $(( $(cat "{self.overlays}") - 1 )) > "{self.overlays}"')
        self.stub("mount", f'echo "mount $*" >> "{self.calls}"')

    def stub(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(f"#!/bin/bash\n{body}\n")
        os.chmod(path, 0o755)

    def set_mounted_overlays(self, count):
        with open(self.overlays, "w") as f:
            f.write(str(count))

    def patch(self, stock_content):
        with open(self.stock, "w") as f:
            f.write(stock_content)
        result = run(f'NUT_DRIVER_LIST="{self.stock}"; write_list_script; '
                     f'PATH="{self.bin}:$PATH" "{self.install}/patch-driver-list.sh"', self.install)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(os.path.join(self.install, "driver.list")) as f:
            patched = f.read()
        calls = open(self.calls).read().splitlines() if os.path.exists(self.calls) else []
        return patched, calls

    def test_copy_gains_the_row_and_is_mounted_over_the_stock_list(self):
        patched, calls = self.patch(self.STOCK_ROW)
        self.assertEqual(patched, self.STOCK_ROW + self.OUR_ROW)
        self.assertEqual(calls, [f"mount --bind {self.install}/driver.list {self.stock}"])

    def test_stock_list_itself_is_never_modified(self):
        self.patch(self.STOCK_ROW)
        with open(self.stock) as f:
            self.assertEqual(f.read(), self.STOCK_ROW)

    def test_row_is_not_duplicated_when_the_stock_list_already_has_it(self):
        patched, _ = self.patch(self.STOCK_ROW + self.OUR_ROW)
        self.assertEqual(patched, self.STOCK_ROW + self.OUR_ROW)

    def test_earlier_overlays_are_unmounted_first(self):
        self.set_mounted_overlays(2)
        _, calls = self.patch(self.STOCK_ROW)
        self.assertEqual(calls, [f"umount {self.stock}", f"umount {self.stock}",
                                 f"mount --bind {self.install}/driver.list {self.stock}"])


class EncryptedDatasetTest(unittest.TestCase):
    def check(self, zfs_stub_body):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stub = os.path.join(tmp.name, "zfs")
        with open(stub, "w") as f:
            f.write(f"#!/bin/bash\n{zfs_stub_body}\n")
        os.chmod(stub, 0o755)
        return run(f'PATH="{tmp.name}:$PATH"; check_dataset_unlocked_at_boot')

    def test_passphrase_encrypted_dataset_is_refused(self):
        result = self.check("echo passphrase")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("passphrase-encrypted", result.stderr)

    def test_unencrypted_and_key_file_datasets_are_accepted(self):
        for keyformat in ("none", "hex", "raw"):
            with self.subTest(keyformat=keyformat):
                self.assertEqual(self.check(f"echo {keyformat}").returncode, 0)

    def test_path_zfs_cannot_describe_is_accepted(self):
        self.assertEqual(self.check("exit 1").returncode, 0)


@unittest.skipIf(os.geteuid() == 0, "needs directories that root does not own")
class RootOnlyPathTest(unittest.TestCase):
    def test_root_owned_path_nobody_else_can_write_is_accepted(self):
        result = run("check_path_root_only /usr/bin")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_path_owned_by_another_user_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run(f'check_path_root_only "{os.path.realpath(tmp)}"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to install", result.stderr)
        self.assertIn("not owned by root", result.stderr)

    def test_path_writable_by_others_is_refused(self):
        result = run(f'check_path_root_only "{os.path.realpath("/tmp")}"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to install", result.stderr)
        self.assertIn("writable by group or others", result.stderr)

    def test_directories_above_the_path_are_checked_too(self):
        # The temporary directory is ours, so the fault is always above the leaf
        with tempfile.TemporaryDirectory() as tmp:
            leaf = os.path.join(os.path.realpath(tmp), "a", "b")
            os.makedirs(leaf)
            result = run(f'check_path_root_only "{leaf}"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to install", result.stderr)
        self.assertNotIn(leaf, result.stderr)

    def test_path_through_a_symlink_is_refused(self):
        # The link could be pointed somewhere else after the check
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(os.path.realpath(tmp), "link")
            os.symlink("/usr/bin", link)
            result = run(f'check_path_root_only "{link}"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to install", result.stderr)
        self.assertIn("resolves to /usr/bin", result.stderr)


@unittest.skipIf(os.geteuid() == 0, "would write real system files as root")
class StepOrderTest(unittest.TestCase):
    """Runs a whole install or uninstall with every system command stubbed and records the calls."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.install, self.bin, self.calls = (os.path.join(tmp.name, n) for n in ("install", "bin", "calls"))
        os.mkdir(self.bin)
        for name in ("systemctl", "udevadm", "logger", "findmnt", "umount", "mount"):
            self.stub(name, "exit 1" if name == "findmnt" else f'echo "{name} $*" >> "{self.calls}"')
        # An unconfigured system: no UPS settings of ours, no init script yet
        self.stub("midclt", f'echo "midclt $2 $3" >> "{self.calls}"\n'
                            'case "$2" in ups.config) echo "{}" ;; *.query) echo "[]" ;; esac')

    def stub(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(f"#!/bin/bash\n{body}\n")
        os.chmod(path, 0o755)

    def recorded_calls(self, action, overrides):
        result = subprocess.run(
            ["bash", "-c", f'source "$1" {action} "$2"; PATH="$3:$PATH"; {overrides}; do_{action} <<< y',
             # $0 sits beside the installer so it finds the driver, without being the installer
             os.path.join(os.path.dirname(SCRIPT), "test"), SCRIPT, self.install, self.bin],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(self.calls) as f:
            return f.read().splitlines()

    def test_install_writes_nut_config_then_starts_the_driver_then_the_ups_service(self):
        order = self.recorded_calls(
            "install", 'NUT_DRIVER_LIST="$2/stock.list"; '
                       'check_install_path() { mkdir -p "$INSTALL_PATH"; touch "$NUT_DRIVER_LIST"; }; '
                       'generate_password() { echo test; }')
        write_config = order.index("midclt etc.generate ups")
        start_driver = order.index("systemctl restart ugreen-ups-driver")
        start_service = order.index('midclt service.start "ups"')
        self.assertLess(write_config, start_driver)
        self.assertLess(start_driver, start_service)

    def test_init_script_at_boot_does_not_restart_a_driver_that_is_already_running(self):
        self.recorded_calls(
            "install", 'NUT_DRIVER_LIST="$2/stock.list"; '
                       'check_install_path() { mkdir -p "$INSTALL_PATH"; touch "$NUT_DRIVER_LIST"; }; '
                       'generate_password() { echo test; }')
        os.remove(self.calls)
        # TrueNAS runs the init script at boot with no arguments
        subprocess.run(["bash", os.path.join(self.install, "ugreen-ups-init.sh")],
                       env={**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"]},
                       capture_output=True, text=True)
        with open(self.calls) as f:
            at_boot = f.read().splitlines()
        self.assertIn("systemctl start ugreen-ups-driver", at_boot)
        self.assertNotIn("systemctl restart ugreen-ups-driver", at_boot)

    def test_uninstall_stops_the_ups_service_before_resetting_its_settings(self):
        # Point the system paths it deletes at names that do not exist
        order = self.recorded_calls(
            "uninstall", 'SERVICE_NAME=ugreen-ups-test-absent; UDEV_RULE="$2/absent.rules"; '
                         'check_uninstall_path() { :; }; find_usb_dev() { return 1; }')
        stop_service = order.index('midclt service.stop "ups"')
        reset_settings = next(i for i, call in enumerate(order) if call.startswith("midclt ups.update"))
        self.assertLess(stop_service, reset_settings)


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

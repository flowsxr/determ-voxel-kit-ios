import os
import subprocess
import tempfile
import unittest

from kit.agent import btreset


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class AdapterWatchTest(unittest.TestCase):
    def test_waits_before_the_first_reset_then_spaces_them_out(self):
        clock = Clock()
        w = btreset.AdapterWatch(clock, missing_for=30, between=120)
        self.assertFalse(w.seen(False))
        clock.t = 29
        self.assertFalse(w.seen(False))
        clock.t = 30
        self.assertTrue(w.seen(False))
        clock.t = 100
        self.assertFalse(w.seen(False))
        clock.t = 150
        self.assertTrue(w.seen(False))

    def test_adapter_coming_back_starts_the_wait_again(self):
        clock = Clock()
        w = btreset.AdapterWatch(clock, missing_for=30, between=120)
        w.seen(False)
        clock.t = 25
        self.assertFalse(w.seen(True))
        clock.t = 40
        self.assertFalse(w.seen(False))
        clock.t = 69
        self.assertFalse(w.seen(False))
        clock.t = 70
        self.assertTrue(w.seen(False))


class DriverModuleTest(unittest.TestCase):
    def test_follows_hci0_to_its_module(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "module/rtk_btusb"))
            os.makedirs(os.path.join(root, "bus/usb/drivers/rtk_btusb"))
            os.symlink(os.path.join(root, "module/rtk_btusb"), os.path.join(root, "bus/usb/drivers/rtk_btusb/module"))
            os.makedirs(os.path.join(root, "devices/usb1/1-2:1.0"))
            os.symlink(os.path.join(root, "bus/usb/drivers/rtk_btusb"), os.path.join(root, "devices/usb1/1-2:1.0/driver"))
            os.makedirs(os.path.join(root, "class/bluetooth/hci0"))
            os.symlink(os.path.join(root, "devices/usb1/1-2:1.0"), os.path.join(root, "class/bluetooth/hci0/device"))
            self.assertEqual(btreset.driver_module(root), "rtk_btusb")

    def test_falls_back_to_a_loaded_known_module(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "module/btusb"))
            self.assertEqual(btreset.driver_module(root), "btusb")

    def test_none_when_nothing_is_loaded(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(btreset.driver_module(root))


class ResetTest(unittest.TestCase):
    def test_reloads_a_loaded_driver_then_restarts_bluetoothd_and_keeps_going_on_failure(self):
        ran, said = [], []

        def run(argv, **kw):
            ran.append(argv)
            if argv[0] == "hciconfig":
                raise OSError("no hciconfig")
            return subprocess.CompletedProcess(argv, 1 if argv[:2] == ["modprobe", "-r"] else 0, stdout="busy")

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "module/rtk_btusb"))
            btreset.reset(lambda *a: said.append(" ".join(map(str, a))), run=run, sleep=lambda s: None, sys_root=root)
        self.assertEqual(ran, [["modprobe", "-r", "rtk_btusb"], ["modprobe", "rtk_btusb"],
                               ["hciconfig", "hci0", "up"], ["systemctl", "restart", "bluetooth"]])
        self.assertTrue(any("modprobe -r rtk_btusb failed" in s for s in said))
        self.assertTrue(any("hciconfig hci0 up failed" in s for s in said))

    def test_loads_the_remembered_driver_when_none_is_loaded(self):
        ran = []

        def run(argv, **kw):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="")

        with tempfile.TemporaryDirectory() as root:
            btreset.reset(lambda *a: None, module="rtk_btusb", run=run, sleep=lambda s: None, sys_root=root)
        self.assertEqual(ran[0], ["modprobe", "rtk_btusb"])

    def test_finds_an_installed_driver_when_nothing_is_known(self):
        ran = []

        def run(argv, **kw):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0 if argv == ["modinfo", "-n", "rtk_btusb"] else 1, stdout="")

        with tempfile.TemporaryDirectory() as root:
            btreset.reset(lambda *a: None, run=run, sleep=lambda s: None, sys_root=root)
        self.assertEqual(ran[:2], [["modinfo", "-n", "rtk_btusb"], ["modprobe", "rtk_btusb"]])

    def test_without_a_driver_still_restarts_bluetoothd(self):
        self.assertEqual(btreset.reset_steps(None, False), [["hciconfig", "hci0", "up"], ["systemctl", "restart", "bluetooth"]])


if __name__ == "__main__":
    unittest.main()

"""Starting a run: the first vehicle state may not be written yet, and a failed start says why."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/car"), str(ROOT / "tools")]

import urban_car  # noqa: E402
import urban_mobility  # noqa: E402


class FirstStateTest(unittest.TestCase):
    def transport(self, *reads):
        transport = object.__new__(urban_car.HakoniwaPollingTransport)
        transport._written = set()
        transport.read = mock.Mock(side_effect=reads)
        return transport

    def test_the_first_read_waits_until_the_plant_has_written(self):
        written = bytearray(b"\x01\x00")
        transport = self.transport(bytearray(2), bytearray(2), written, bytearray(2))
        self.assertEqual(transport.read_written("Fleet", "states"), written)
        self.assertEqual(transport.read.call_count, 3)
        transport.read_written("Fleet", "states")  # later reads do not wait
        self.assertEqual(transport.read.call_count, 4)

    def test_a_plant_that_never_writes_is_named(self):
        transport = self.transport(*[bytearray(2)] * 50)
        with self.assertRaisesRegex(urban_car.AckermannClientError, "Fleet/states was not written within 0.02s"):
            transport.read_written("Fleet", "states", timeout_sec=0.02)

    def test_an_unknown_pdu_does_not_wait(self):
        self.assertIsNone(self.transport(None).read_written("Fleet", "states"))


class LauncherFailureTest(unittest.TestCase):
    def test_the_process_that_ended_with_an_error_is_named(self):
        session = {"failure_report": {
            "trigger": "unexpected_asset_exit",
            "reason": "asset people-plant exited unexpectedly (signal 15)",
            "cleanup": {"processes": [
                {"asset": "people-plant", "exit_code": None, "signal": 15},
                {"asset": "cart-api", "exit_code": 2, "signal": None},
            ]},
        }}
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "cart-api.out").write_text("LOADED\nerror: no state\n", encoding="utf-8")
            text = urban_mobility.launcher_failure(session, Path(folder))
        self.assertIn("cart-api ended with exit code 2: error: no state", text)
        self.assertNotIn("recover", text)

    def test_a_broken_runtime_says_how_to_recover(self):
        for trigger in ("startup_runtime_integrity_abort", "runtime_integrity_abort"):
            text = urban_mobility.launcher_failure(
                {"failure_report": {"trigger": trigger, "reason": "owner died"}}, Path("logs"))
            self.assertIn("owner died", text)
            self.assertIn("recover --composition", text)


if __name__ == "__main__":
    unittest.main()

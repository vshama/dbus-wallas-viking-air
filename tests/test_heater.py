import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import unittest
from heater import HeaterCommandError, HeaterMode, HeaterStatus, WallasHeater


class TestWallasHeater(unittest.TestCase):
    def setUp(self):
        self.heater = WallasHeater()

    def test_initial_state_blocks_all_commands(self):
        # Not connected yet
        self.assertFalse(self.heater.state.connected)
        with self.assertRaises(HeaterCommandError):
            self.heater.build_stop()
        with self.assertRaises(HeaterCommandError):
            self.heater.build_start_heat()

    def test_connected_but_unknown_mode_blocks_commands(self):
        self.heater.set_connected(True)
        self.assertTrue(self.heater.state.connected)
        self.assertEqual(self.heater.state.mode, HeaterMode.UNKNOWN)
        with self.assertRaises(HeaterCommandError):
            self.heater.build_start_heat()

    def test_telemetry_parsing(self):
        self.heater.set_connected(True)
        self.heater.parse_notification("0:2\n1:33\n4:29309\n5:29315\n13:4\n14:1\n16:2175\n17:Viking AIR")
        self.assertEqual(self.heater.state.mode, HeaterMode.ROOM_THERMO)
        self.assertEqual(self.heater.state.status, HeaterStatus.HEATING)
        self.assertAlmostEqual(self.heater.state.room_temp_c, 19.94)
        self.assertAlmostEqual(self.heater.state.target_temp_c, 20.00)
        self.assertEqual(self.heater.state.vent_level, 4)
        self.assertTrue(self.heater.state.boost)
        self.assertEqual(self.heater.state.serial_number, "2175")
        self.assertEqual(self.heater.state.model_name, "Viking AIR")

    def test_unknown_mode_and_status(self):
        self.heater.set_connected(True)
        self.heater.parse_notification("0:99\n1:250")
        self.assertEqual(self.heater.state.mode, HeaterMode.UNKNOWN)
        self.assertEqual(self.heater.state.status, HeaterStatus.UNKNOWN)
        with self.assertRaises(HeaterCommandError):
            self.heater.build_stop()

    def test_mode_stopped_rules(self):
        self.heater.set_connected(True)
        self.heater.parse_notification("0:0")
        self.assertEqual(self.heater.build_start_heat(), "HEATSTART=2")
        self.assertEqual(self.heater.build_set_target_temp(21.0), "SET RTT=29415")
        self.assertEqual(self.heater.build_set_boost(True), "SET VBS=1")
        self.assertEqual(self.heater.build_start_vent(), "VENT")
        self.assertEqual(self.heater.build_set_vent_level(5), "SET VL=5")

        with self.assertRaises(HeaterCommandError):
            self.heater.build_stop()

    def test_mode_room_thermo_rules(self):
        self.heater.set_connected(True)
        self.heater.parse_notification("0:2")
        self.assertEqual(self.heater.build_stop(), "STOP")
        self.assertEqual(self.heater.build_set_target_temp(20.0), "SET RTT=29315")
        self.assertEqual(self.heater.build_set_boost(False), "SET VBS=0")

        for forbidden in (
            lambda: self.heater.build_start_heat(),
            lambda: self.heater.build_start_vent(),
            lambda: self.heater.build_set_vent_level(3),
        ):
            with self.assertRaises(HeaterCommandError):
                forbidden()

    def test_mode_vent_rules(self):
        self.heater.set_connected(True)
        self.heater.parse_notification("0:5")
        self.assertEqual(self.heater.build_stop(), "STOP")
        self.assertEqual(self.heater.build_set_vent_level(2), "SET VL=2")

        for forbidden in (
            lambda: self.heater.build_start_heat(),
            lambda: self.heater.build_start_vent(),
            lambda: self.heater.build_set_target_temp(20.0),
            lambda: self.heater.build_set_boost(True),
        ):
            with self.assertRaises(HeaterCommandError):
                forbidden()

    def test_disconnected_state_blocks_commands_and_resets_telemetry(self):
        self.heater.set_connected(True)
        self.heater.parse_notification("0:0\n4:29315")
        self.assertEqual(self.heater.build_start_heat(), "HEATSTART=2")

        self.heater.set_connected(False)
        self.assertFalse(self.heater.state.connected)
        self.assertEqual(self.heater.state.mode, HeaterMode.UNKNOWN)
        self.assertIsNone(self.heater.state.room_temp_c)

        with self.assertRaises(HeaterCommandError):
            self.heater.build_start_heat()


if __name__ == "__main__":
    unittest.main()


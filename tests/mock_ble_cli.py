#!/usr/bin/env python3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import asyncio
import configparser
import logging
import sys
from pathlib import Path

from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from dbus_wallas import DbusWallasService
from heater import HeaterState, WallasHeater

logger = logging.getLogger("MockWallas")


class MockWallasController:
    """Drop-in replacement for WallasController driven via interactive CLI."""

    def __init__(self, config):
        self.heater = WallasHeater(
            min_temp_c=config["HEATER"].getfloat("min_temp", fallback=5.0) if "HEATER" in config else 5.0,
            max_temp_c=config["HEATER"].getfloat("max_temp", fallback=35.0) if "HEATER" in config else 35.0,
        )
        # Default simulated telemetry values
        self._sim_mode = 0          # 0=Stopped, 2=RoomThermo, 5=Vent, 99=~ Unknow
        self._sim_status = 0        # 0=Off, 33=Heating, 80=Ventilation
        self._sim_room_temp = 19.5
        self._sim_target_temp = 20.0
        self._sim_vent_level = 3
        self._sim_boost = 0

    @property
    def state(self) -> HeaterState:
        return self.heater.state

    def push_telemetry(self) -> None:
        """Simulate an incoming BLE notification packet to WallasHeater."""
        if not self.heater.state.connected:
            return
        payload = (
            f"0:{self._sim_mode}\n"
            f"1:{self._sim_status}\n"
            f"4:{WallasHeater.celsius_to_k100(self._sim_room_temp)}\n"
            f"5:{WallasHeater.celsius_to_k100(self._sim_target_temp)}\n"
            f"13:{self._sim_vent_level}\n"
            f"14:{self._sim_boost}\n"
            f"16:2175\n"
            f"17:Viking AIR (MOCK)"
        )
        self.heater.parse_notification(payload)

    def sim_connect(self) -> None:
        self.heater.set_connected(True)
        self.push_telemetry()
        logger.info(f"[MOCK BLE] Connected -> {self.state}")

    def sim_disconnect(self) -> None:
        self.heater.set_connected(False)
        logger.info("[MOCK BLE] Disconnected.")

    def sim_set_mode(self, mode_name: str) -> None:
        m = mode_name.upper()
        if m == "OFF":
            self._sim_mode, self._sim_status = 0, 0
        elif m == "HEAT":
            self._sim_mode, self._sim_status = 2, 33
        elif m == "VENT":
            self._sim_mode, self._sim_status = 5, 80
        elif m == "OTHER":
            self._sim_mode, self._sim_status = 99, 0
        else:
            print("Unknown mode. Use: off | heat | vent | other")
            return
        self.push_telemetry()
        logger.info(f"[MOCK BLE] Mode changed -> {self.state}")

    # --- Async methods expected by DbusWallasService ---

    async def refresh_state(self) -> HeaterState:
        if not self.heater.state.connected:
            self.sim_connect()
        else:
            self.push_telemetry()
        return self.heater.state

    async def disconnect(self) -> None:
        self.sim_disconnect()

    async def start_heat(self) -> None:
        cmd = self.heater.build_start_heat()
        logger.info(f"[MOCK TX] '{cmd}'")
        self._sim_mode, self._sim_status = 2, 33
        self.push_telemetry()

    async def stop(self) -> None:
        cmd = self.heater.build_stop()
        logger.info(f"[MOCK TX] '{cmd}'")
        self._sim_mode, self._sim_status = 0, 0
        self.push_telemetry()

    async def start_vent(self) -> None:
        cmd = self.heater.build_start_vent()
        logger.info(f"[MOCK TX] '{cmd}'")
        self._sim_mode, self._sim_status = 5, 80
        self.push_telemetry()

    async def set_target_temp(self, temp_c: float) -> None:
        cmd = self.heater.build_set_target_temp(temp_c)
        logger.info(f"[MOCK TX] '{cmd}'")
        self._sim_target_temp = temp_c
        self.push_telemetry()

    async def set_boost(self, enabled: bool) -> None:
        cmd = self.heater.build_set_boost(enabled)
        logger.info(f"[MOCK TX] '{cmd}'")
        self._sim_boost = 1 if enabled else 0
        self.push_telemetry()

    async def set_vent_level(self, level: int) -> None:
        cmd = self.heater.build_set_vent_level(level)
        logger.info(f"[MOCK TX] '{cmd}'")
        self._sim_vent_level = level
        self.push_telemetry()


def _on_stdin_command(source, condition, mock_ctrl: MockWallasController, loop: GLib.MainLoop) -> bool:
    line = sys.stdin.readline()
    if not line:
        loop.quit()
        return False

    parts = line.strip().split()
    if not parts:
        print("mock> ", end="", flush=True)
        return True

    cmd = parts[0].lower()
    arg = parts[1] if len(parts) > 1 else None

    try:
        if cmd in ("ble", "conn"):
            if arg == "on":
                mock_ctrl.sim_connect()
            elif arg == "off":
                mock_ctrl.sim_disconnect()
            else:
                print("Usage: ble on | ble off")
        elif cmd == "mode":
            if arg:
                mock_ctrl.sim_set_mode(arg)
            else:
                print("Usage: mode off | heat | vent")
        elif cmd == "room" and arg is not None:
            mock_ctrl._sim_room_temp = float(arg)
            mock_ctrl.push_telemetry()
        elif cmd == "status":
            print(mock_ctrl.state)
        elif cmd in ("quit", "exit"):
            loop.quit()
            return False
        else:
            print("Commands: ble on | ble off | mode off|heat|vent | room <temp> | status | quit")
    except Exception as e:
        print(f"Error: {e}")

    print("mock> ", end="", flush=True)
    return True


def main():
    DBusGMainLoop(set_as_default=True)
    config_path = Path(__file__).resolve().parent.parent / "config.ini"
    config = configparser.ConfigParser()
    config.read(config_path, encoding="utf-8")

    # Instantiate DbusWallasService and swap controller with MockWallasController
    svc = DbusWallasService(config)
    mock_ctrl = MockWallasController(config)
    svc.controller = mock_ctrl

    loop = GLib.MainLoop()
    GLib.io_add_watch(sys.stdin, GLib.IO_IN, _on_stdin_command, mock_ctrl, loop)

    print("\n=== Interactive Wallas BLE Simulator ===")
    print("Commands: ble on | ble off | mode off | mode heat | mode vent | mode other | room 21.5 | status | quit")
    print("mock> ", end="", flush=True)

    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    finally:
        print("\nExiting simulator.")


if __name__ == "__main__":
    main()


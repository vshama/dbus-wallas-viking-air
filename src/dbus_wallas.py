#!/usr/bin/env python3
import asyncio
import configparser
import logging
import sys
import threading
from pathlib import Path

from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

# Use Victron's built-in velib_python on Venus OS
sys.path.insert(1, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")
from vedbus import VeDbusService

from heater import HeaterMode, HeaterStatus
from wallas_controller import WallasController

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("dbus-wallas")

HOLD_SECONDS = 5
TEMP_MIN = 5.0
TEMP_MAX = 35.0
VENT_MIN = 1
VENT_MAX = 6


class AsyncBridge:
    """Runs an asyncio event loop in a background thread for BLE operations."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)


class DbusWallasService:
    def __init__(self, config):
        self.bridge = AsyncBridge()
        self.controller = WallasController(config)

        # UI state
        self._selected_mode_idx = 0  # 0 = "Heat", 1 = "Vent"
        self._local_target_temp = 20.0
        self._local_vent_level = 3
        self._local_boost = False

        # Long-press timers state
        self._hold_timers: dict[str, int] = {}
        self._hold_remaining: dict[str, int] = {}
        self._hold_feedback_lock: set[str] = set()

        self.service = VeDbusService("com.victronenergy.switch.wallas_ble", register=False)

        # Mandatory Victron paths (clean metadata without forcing prefix on controls)
        self.service.add_path("/Mgmt/ProcessName", __file__)
        self.service.add_path("/Mgmt/ProcessVersion", "1.0.0")
        self.service.add_path("/Mgmt/Connection", "Bluetooth LE")
        self.service.add_path("/DeviceInstance", config["DBUS"].getint("device_instance", fallback=100))
        self.service.add_path("/ProductId", 0xFFFF)
        self.service.add_path("/ProductName", "BLE Heater")
        self.service.add_path(
            "/CustomName",
            config["DBUS"].get("custom_name", fallback="Heater"),
            writeable=True,
        )
        self.service.add_path("/FirmwareVersion", "1.0")
        self.service.add_path("/Serial", config["BLE"]["device_address"].strip())
        self.service.add_path("/Connected", 1)
        self.service.add_path("/State", 0x100)

        # 0: BLE Connect push button (hidden once connected, shown again when disconnected)
        self._add_push_button(0, "1. Connect BLE", self._on_ble_connect_push, show_ui=1)

        # 1: STOP Push Button 5s (visible only when mode != 0)
        self._add_push_button(1, "1. STOP (Hold 5s)", self._on_stop_push, show_ui=0)

        # 2: START Push Button 5s (visible only when connected & mode == 0)
        self._add_push_button(2, "1. START (Hold 5s)", self._on_start_push, show_ui=0)

        # 3: Mode Dropdown (always visible when connected; disabled when mode != 0)
        self._add_dropdown(3, "2. Mode", labels=["Heat", "Vent"], callback=self._on_mode_dropdown, show_ui=0)

        # --- HEAT CONTROLS ---
        self._add_push_button(4, "3. Temp +1°C", self._on_temp_plus, show_ui=0)
        self._add_generic_gauge(
            idx=0,
            name="4. T° consigne",
            rmin=TEMP_MIN,
            rmax=TEMP_MAX,
            initial=self._local_target_temp,
            show_ui=0,
        )
        self._add_push_button(6, "5. Temp -1°C", self._on_temp_minus, show_ui=0)
        self._add_toggle(7, "6. Boost", self._on_boost_toggle, show_ui=0)

        # --- VENT CONTROLS ---
        self._add_push_button(8, "3. Vent +1", self._on_vent_plus, show_ui=0)
        self._add_generic_gauge(
            idx=1,
            name="4. Ventilation",
            rmin=VENT_MIN,
            rmax=VENT_MAX,
            initial=self._local_vent_level,
            show_ui=0,
        )
        self._add_push_button(10, "5. Vent -1", self._on_vent_minus, show_ui=0)

        # Telemetry paths for dbus-spy / Node-RED
        self.service.add_path("/BleConnected", 0)
        self.service.add_path("/HeaterMode", HeaterMode.UNKNOWN.value)
        self.service.add_path("/HeaterStatus", HeaterStatus.UNKNOWN.value)
        self.service.add_path("/Temperature", None)
        self.service.add_path("/TargetTemperature", self._local_target_temp)
        self.service.add_path("/Boost", 0)
        self.service.add_path("/VentLevel", self._local_vent_level)

        self.service.register()
        GLib.timeout_add(500, self._sync_ui)

    def _add_push_button(self, idx: int, name: str, callback, show_ui: int = 1) -> None:
        """Momentary push button (Type = 0, ValidTypes = 1)."""
        prefix = f"/SwitchableOutput/{idx}"
        self.service.add_path(f"{prefix}/Name", name)
        self.service.add_path(f"{prefix}/Status", 0x00)
        self.service.add_path(f"{prefix}/State", 0, writeable=True, onchangecallback=callback)
        self.service.add_path(f"{prefix}/Settings/Type", 0)
        self.service.add_path(f"{prefix}/Settings/ValidTypes", 1)
        self.service.add_path(f"{prefix}/Settings/CustomName", "", writeable=True)
        self.service.add_path(f"{prefix}/Settings/Group", "", writeable=True)
        self.service.add_path(f"{prefix}/Settings/ShowUIControl", show_ui, writeable=True)

    def _add_toggle(self, idx: int, name: str, callback, show_ui: int = 1) -> None:
        """Toggle switch (Type = 1, ValidTypes = 2)."""
        prefix = f"/SwitchableOutput/{idx}"
        self.service.add_path(f"{prefix}/Name", name)
        self.service.add_path(f"{prefix}/Status", 0x00)
        self.service.add_path(f"{prefix}/State", 0, writeable=True, onchangecallback=callback)
        self.service.add_path(f"{prefix}/Settings/Type", 1)
        self.service.add_path(f"{prefix}/Settings/ValidTypes", 2)
        self.service.add_path(f"{prefix}/Settings/CustomName", "", writeable=True)
        self.service.add_path(f"{prefix}/Settings/Group", "", writeable=True)
        self.service.add_path(f"{prefix}/Settings/ShowUIControl", show_ui, writeable=True)

    def _add_dropdown(self, idx: int, name: str, labels: list[str], callback, show_ui: int = 1) -> None:
        """Dropdown selector (Type = 6, ValidTypes = 64, index in /Dimming)."""
        prefix = f"/SwitchableOutput/{idx}"
        self.service.add_path(f"{prefix}/Name", name)
        self.service.add_path(f"{prefix}/Status", 0x00)
        self.service.add_path(f"{prefix}/State", 1, writeable=True)
        self.service.add_path(f"{prefix}/Dimming", 0, writeable=True, onchangecallback=callback)
        self.service.add_path(f"{prefix}/Settings/Type", 6)
        self.service.add_path(f"{prefix}/Settings/ValidTypes", 64)
        self.service.add_path(f"{prefix}/Settings/Labels", labels, writeable=False)
        self.service.add_path(f"{prefix}/Settings/CustomName", "", writeable=True)
        self.service.add_path(f"{prefix}/Settings/Group", "", writeable=True)
        self.service.add_path(f"{prefix}/Settings/ShowUIControl", show_ui, writeable=True)

    def _add_generic_gauge(
        self, idx: int, name: str, rmin: float, rmax: float, initial: float, show_ui: int = 1
    ) -> None:
        """Read-only bar gauge via GenericInput (Type = 2, ValidTypes = 4, RangeMin/RangeMax)."""
        prefix = f"/GenericInput/{idx}"
        self.service.add_path(f"{prefix}/Name", name)
        self.service.add_path(f"{prefix}/Status", 0)
        self.service.add_path(f"{prefix}/Value", initial)
        self.service.add_path(f"{prefix}/Settings/Type", 2)
        self.service.add_path(f"{prefix}/Settings/ValidTypes", 4)
        self.service.add_path(f"{prefix}/Settings/RangeMin", rmin)
        self.service.add_path(f"{prefix}/Settings/RangeMax", rmax)
        self.service.add_path(f"{prefix}/Settings/CustomName", "", writeable=True)
        self.service.add_path(f"{prefix}/Settings/Group", "", writeable=True)
        self.service.add_path(f"{prefix}/Settings/ShowUIInput", show_ui, writeable=True)
    def _set_output_visible(self, idx: int, visible: bool) -> None:
        val = 1 if visible else 0
        path = f"/SwitchableOutput/{idx}/Settings/ShowUIControl"
        if self.service[path] != val:
            self.service[path] = val

    def _set_input_visible(self, idx: int, visible: bool) -> None:
        val = 1 if visible else 0
        path = f"/GenericInput/{idx}/Settings/ShowUIInput"
        if self.service[path] != val:
            self.service[path] = val

    def _sync_ui(self) -> bool:
        st = self.controller.state

        if st.target_temp_c is not None:
            self._local_target_temp = st.target_temp_c
        if st.vent_level is not None:
            self._local_vent_level = st.vent_level
        if st.boost is not None:
            self._local_boost = st.boost

        if st.connected and st.mode == HeaterMode.ROOM_THERMO:
            self._selected_mode_idx = 0
        elif st.connected and st.mode == HeaterMode.VENT:
            self._selected_mode_idx = 1

        selected_mode_name = "Heat" if self._selected_mode_idx == 0 else "Vent"

        # 0: BLE Connect push button -> visible only while disconnected; disappears on connect
        ble_connected = bool(st.connected)
        self.service["/BleConnected"] = 1 if ble_connected else 0
        self._set_output_visible(0, not ble_connected)
        if not ble_connected:
            self.service["/SwitchableOutput/0/State"] = 0
            self.service["/SwitchableOutput/0/Status"] = 0x00

        # Telemetry paths
        self.service["/HeaterMode"] = st.mode.value
        self.service["/HeaterStatus"] = st.status.value
        self.service["/Temperature"] = st.room_temp_c
        self.service["/TargetTemperature"] = self._local_target_temp
        self.service["/Boost"] = 1 if self._local_boost else 0
        self.service["/VentLevel"] = self._local_vent_level

        is_ready = ble_connected and st.mode != HeaterMode.UNKNOWN
        is_running = ble_connected and st.mode != HeaterMode.STOPPED
        is_stopped = is_ready and st.mode == HeaterMode.STOPPED

        # 1: STOP button -> visible ONLY when running (mode != 0)
        self._set_output_visible(1, is_running)
        if "STOP" not in self._hold_timers and "STOP" not in self._hold_feedback_lock:
            status_lbl = f" [{st.status.name}]" if st.status != HeaterStatus.UNKNOWN else ""
            self.service["/SwitchableOutput/1/Name"] = f"1. STOP{status_lbl} (Hold 5s)"

        # 2: START button -> visible ONLY when stopped (mode == 0)
        self._set_output_visible(2, is_stopped)
        if "START" not in self._hold_timers and "START" not in self._hold_feedback_lock:
            self.service["/SwitchableOutput/2/Name"] = f"1. START {selected_mode_name} (Hold 5s)"

        # 3: Mode Dropdown -> kept visible once connected; disabled (Status=0x10) when running
        self._set_output_visible(3, is_ready)
        self.service["/SwitchableOutput/3/Dimming"] = self._selected_mode_idx
        if is_running:
            self.service["/SwitchableOutput/3/Status"] = 0x10
            self.service["/SwitchableOutput/3/Name"] = f"2. Mode ({selected_mode_name} - Stop first)"
        else:
            self.service["/SwitchableOutput/3/Status"] = 0x00
            self.service["/SwitchableOutput/3/Name"] = "2. Mode"

        # HEAT vs VENT group visibility
        show_heat = is_ready and (self._selected_mode_idx == 0)
        show_vent = is_ready and (self._selected_mode_idx == 1)

        self._set_output_visible(4, show_heat)
        self._set_input_visible(0, show_heat)
        self._set_output_visible(6, show_heat)
        self._set_output_visible(7, show_heat)

        self._set_output_visible(8, show_vent)
        self._set_input_visible(1, show_vent)
        self._set_output_visible(10, show_vent)

        # Update Heat gauge (5..35 °C) & Boost
        room_info = f" (Room {st.room_temp_c:.1f}°C)" if st.room_temp_c is not None else ""
        self.service["/GenericInput/0/Name"] = f"4. T° consigne{room_info}"
        self.service["/GenericInput/0/Value"] = self._local_target_temp
        self.service["/SwitchableOutput/7/State"] = 1 if self._local_boost else 0
        self.service["/SwitchableOutput/7/Status"] = 0x09 if self._local_boost else 0x00

        # Update Vent gauge (1..6)
        self.service["/GenericInput/1/Name"] = f"4. Ventilation ({self._local_vent_level}/6)"
        self.service["/GenericInput/1/Value"] = self._local_vent_level

        return True

    def _run_ble(self, coro) -> None:
        future = self.bridge.submit(coro)

        def _done(fut):
            exc = fut.exception()
            if exc:
                logger.error(f"BLE action error: {exc}")

        future.add_done_callback(_done)

    # --- 5-second Long-Press Engine ---

    def _handle_long_press(self, key: str, out_idx: int, value: int, default_label: str, action_fn) -> None:
        if int(value) == 1:
            if key not in self._hold_timers:
                self._hold_remaining[key] = HOLD_SECONDS
                self.service[f"/SwitchableOutput/{out_idx}/Name"] = f"1. {key} in {HOLD_SECONDS}s..."
                self._hold_timers[key] = GLib.timeout_add(
                    1000, self._tick_long_press, key, out_idx, default_label, action_fn
                )
        elif int(value) == 0:
            timer_id = self._hold_timers.pop(key, None)
            if timer_id is not None:
                GLib.source_remove(timer_id)
                self._hold_remaining.pop(key, None)
                self.service[f"/SwitchableOutput/{out_idx}/Name"] = default_label

    def _tick_long_press(self, key: str, out_idx: int, default_label: str, action_fn) -> bool:
        self._hold_remaining[key] -= 1
        rem = self._hold_remaining[key]

        if rem > 0:
            self.service[f"/SwitchableOutput/{out_idx}/Name"] = f"1. {key} in {rem}s..."
            return True

        self._hold_timers.pop(key, None)
        self._hold_remaining.pop(key, None)
        self._hold_feedback_lock.add(key)
        self.service[f"/SwitchableOutput/{out_idx}/Name"] = f"1. {key} SENT!"
        action_fn()

        def _clear_lock():
            self._hold_feedback_lock.discard(key)
            return False

        GLib.timeout_add(1500, _clear_lock)
        return False

    # --- Callbacks ---

    def _on_ble_connect_push(self, path, value) -> bool:
        if int(value) == 1:
            logger.info("Connect BLE pushed -> Connecting...")
            self._run_ble(self.controller.refresh_state())
        return True

    def _on_stop_push(self, path, value) -> bool:
        self._handle_long_press(
            "STOP", 1, value, "1. STOP (Hold 5s)", lambda: self._run_ble(self.controller.stop())
        )
        return True

    def _on_start_push(self, path, value) -> bool:
        mode_lbl = "Heat" if self._selected_mode_idx == 0 else "Vent"

        def _do_start():
            if self._selected_mode_idx == 0:
                self._run_ble(self.controller.start_heat())
            else:
                self._run_ble(self.controller.start_vent())

        self._handle_long_press("START", 2, value, f"1. START {mode_lbl} (Hold 5s)", _do_start)
        return True

    def _on_mode_dropdown(self, path, value) -> bool:
        st = self.controller.state
        if st.connected and st.mode != HeaterMode.STOPPED:
            logger.warning("Mode change rejected: heater is not stopped.")
            self.service["/SwitchableOutput/3/Dimming"] = self._selected_mode_idx
            return False

        idx = int(value)
        if idx in (0, 1):
            self._selected_mode_idx = idx
            logger.info(f"Mode dropdown set to: {'Heat' if idx == 0 else 'Vent'}")
            self._sync_ui()
            return True
        return False

    def _on_temp_plus(self, path, value) -> bool:
        if int(value) == 1:
            new_temp = min(TEMP_MAX, round(self._local_target_temp + 1.0, 1))
            self._local_target_temp = new_temp
            self._run_ble(self.controller.set_target_temp(new_temp))
            self._sync_ui()
        return True

    def _on_temp_minus(self, path, value) -> bool:
        if int(value) == 1:
            new_temp = max(TEMP_MIN, round(self._local_target_temp - 1.0, 1))
            self._local_target_temp = new_temp
            self._run_ble(self.controller.set_target_temp(new_temp))
            self._sync_ui()
        return True

    def _on_boost_toggle(self, path, value) -> bool:
        enabled = bool(int(value))
        self._local_boost = enabled
        self._run_ble(self.controller.set_boost(enabled))
        self._sync_ui()
        return True

    def _on_vent_plus(self, path, value) -> bool:
        if int(value) == 1:
            new_lvl = min(VENT_MAX, self._local_vent_level + 1)
            self._local_vent_level = new_lvl
            self._run_ble(self.controller.set_vent_level(new_lvl))
            self._sync_ui()
        return True

    def _on_vent_minus(self, path, value) -> bool:
        if int(value) == 1:
            new_lvl = max(VENT_MIN, self._local_vent_level - 1)
            self._local_vent_level = new_lvl
            self._run_ble(self.controller.set_vent_level(new_lvl))
            self._sync_ui()
        return True

    def shutdown(self) -> None:
        future = self.bridge.submit(self.controller.disconnect())
        try:
            future.result(timeout=3.0)
        except Exception:
            pass


def main():
    DBusGMainLoop(set_as_default=True)
    config_path = Path(__file__).resolve().parent.parent / "config.ini"
    config = configparser.ConfigParser()
    config.read(config_path, encoding="utf-8")

    svc = DbusWallasService(config)
    logger.info("Wallas D-Bus service started.")
    try:
        GLib.MainLoop().run()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        svc.shutdown()


if __name__ == "__main__":
    main()


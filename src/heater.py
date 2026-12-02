from dataclasses import dataclass
from enum import Enum
import logging
from typing import Optional

logger = logging.getLogger("WallasHeater")

KELVIN_OFFSET = 273.15


class HeaterCommandError(Exception):
    """Raised when a command is invalid or not allowed in the current heater state."""


class HeaterMode(Enum):
    STOPPED = 0
    ROOM_THERMO = 2
    VENT = 5
    UNKNOWN = -1

    @classmethod
    def from_raw(cls, value: int) -> "HeaterMode":
        try:
            return cls(value)
        except ValueError:
            return cls.UNKNOWN


class HeaterStatus(Enum):
    OFF = 0
    STARTING = 17
    HEATING = 33
    STOPPING = 49
    VENTILATION = 80
    PAUSING = 129
    UNKNOWN = -1

    @classmethod
    def from_raw(cls, value: int) -> "HeaterStatus":
        try:
            return cls(value)
        except ValueError:
            return cls.UNKNOWN


@dataclass
class HeaterState:
    connected: bool = False
    mode: HeaterMode = HeaterMode.UNKNOWN
    status: HeaterStatus = HeaterStatus.UNKNOWN
    room_temp_c: Optional[float] = None
    target_temp_c: Optional[float] = None
    vent_level: Optional[int] = None
    boost: Optional[bool] = None
    serial_number: Optional[str] = None
    model_name: Optional[str] = None

class WallasHeater:
    """Pure state machine and command validator for Wallas Viking Air (no BLE dependency)."""

    # Allowed command prefixes per mode
    ALLOWED_COMMANDS = {
        HeaterMode.STOPPED: {"HEATSTART=2", "SET RTT=", "SET VBS=", "VENT", "SET VL="},
        HeaterMode.ROOM_THERMO: {"STOP", "SET RTT=", "SET VBS="},
        HeaterMode.VENT: {"STOP", "SET VL="},
    }

    def __init__(self, min_temp_c: float = 5.0, max_temp_c: float = 35.0):
        self.state = HeaterState()
        self.min_temp_c = min_temp_c
        self.max_temp_c = max_temp_c

    @staticmethod
    def celsius_to_k100(temp_c: float) -> int:
        """Convert Celsius temperature to Kelvin * 100 integer."""
        return round((temp_c + KELVIN_OFFSET) * 100)

    @staticmethod
    def k100_to_celsius(temp_k100: int) -> float:
        """Convert Kelvin * 100 integer to Celsius rounded to 2 decimals."""
        return round((temp_k100 / 100.0) - KELVIN_OFFSET, 2)

    def reset_state(self) -> None:
        """Reset all telemetry fields (e.g., upon BLE disconnection)."""
        self.state = HeaterState()

    def parse_notification(self, raw_payload: bytes | str) -> None:
        """Parse incoming BLE notification(s) formatted as 'key:value'."""
        if isinstance(raw_payload, bytes):
            text = raw_payload.decode("utf-8", errors="replace")
        else:
            text = raw_payload

        for line in text.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue

            key_str, val_str = line.split(":", 1)
            key_str = key_str.strip()
            val_str = val_str.strip()

            try:
                key = int(key_str)
            except ValueError:
                logger.warning(f"Ignoring non-numeric telemetry key: '{line}'")
                continue

            self._apply_telemetry(key, val_str)

    def _apply_telemetry(self, key: int, val_str: str) -> None:
        try:
            if key == 0:
                self.state.mode = HeaterMode.from_raw(int(val_str))
            elif key == 1:
                self.state.status = HeaterStatus.from_raw(int(val_str))
            elif key == 4:
                self.state.room_temp_c = self.k100_to_celsius(int(val_str))
            elif key == 5:
                self.state.target_temp_c = self.k100_to_celsius(int(val_str))
            elif key == 13:
                self.state.vent_level = int(val_str)
            elif key == 14:
                self.state.boost = bool(int(val_str))
            elif key == 16:
                self.state.serial_number = val_str
            elif key == 17:
                self.state.model_name = val_str
            else:
                logger.debug(f"Unhandled telemetry key {key}: {val_str}")
        except ValueError:
            logger.warning(f"Invalid value '{val_str}' for telemetry key {key}")

    def set_connected(self, connected: bool) -> None:
        """Update BLE connection state. Resets telemetry when disconnected."""
        if not connected:
            self.state = HeaterState(connected=False)
        else:
            self.state.connected = True

    def is_command_allowed(self, command: str) -> bool:
        """Check whether an outgoing command string is permitted in the current state."""
        if not self.state.connected:
            return False

        if self.state.mode == HeaterMode.UNKNOWN:
            return False

        # Rule: Mode != 0 -> STOP is always allowed
        if self.state.mode != HeaterMode.STOPPED and command == "STOP":
            return True

        allowed_prefixes = self.ALLOWED_COMMANDS.get(self.state.mode, set())
        return any(command == prefix or command.startswith(prefix) for prefix in allowed_prefixes)

    def _validate_and_return(self, command: str) -> str:
        if not self.state.connected:
            raise HeaterCommandError(
                f"Command '{command}' rejected: heater is not connected."
            )
        if not self.is_command_allowed(command):
            raise HeaterCommandError(
                f"Command '{command}' is not allowed while heater mode is {self.state.mode.name}."
            )
        return command

    # --- High-level command builders ---

    def build_stop(self) -> str:
        return self._validate_and_return("STOP")

    def build_start_heat(self) -> str:
        return self._validate_and_return("HEATSTART=2")

    def build_start_vent(self) -> str:
        return self._validate_and_return("VENT")

    def build_set_target_temp(self, temp_c: float) -> str:
        if not (self.min_temp_c <= temp_c <= self.max_temp_c):
            raise HeaterCommandError(
                f"Target temperature {temp_c}°C out of range [{self.min_temp_c}, {self.max_temp_c}]."
            )
        k100 = self.celsius_to_k100(temp_c)
        return self._validate_and_return(f"SET RTT={k100}")

    def build_set_boost(self, enabled: bool) -> str:
        val = 1 if enabled else 0
        return self._validate_and_return(f"SET VBS={val}")

    def build_set_vent_level(self, level: int) -> str:
        if not isinstance(level, int) or not (1 <= level <= 6):
            raise HeaterCommandError(f"Ventilation level must be an integer between 1 and 6 (got {level}).")
        return self._validate_and_return(f"SET VL={level}")


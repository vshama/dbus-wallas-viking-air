import asyncio
import logging
from ble_manager import BLEManager, WallasConnectionError
from heater import HeaterCommandError, HeaterMode, HeaterState, WallasHeater

logger = logging.getLogger("WallasController")


class WallasController:
    """Orchestrates BLE transport and WallasHeater state/command validation."""

    def __init__(self, config, line_ending: str = ""):
        self.line_ending = line_ending
        self.heater = WallasHeater(
            min_temp_c=config["HEATER"].getfloat("min_temp", fallback=5.0) if "HEATER" in config else 5.0,
            max_temp_c=config["HEATER"].getfloat("max_temp", fallback=35.0) if "HEATER" in config else 35.0,
        )
        self.ble = BLEManager(
            config,
            on_connection_change=self._handle_connection_change,
            on_notification=self._handle_notification,
        )
        self._state_ready_event = asyncio.Event()

    @property
    def state(self) -> HeaterState:
        return self.heater.state

    def _handle_connection_change(self, connected: bool) -> None:
        self.heater.set_connected(connected)
        if not connected:
            self._state_ready_event.clear()

    def _handle_notification(self, raw_bytes: bytes) -> None:
        self.heater.parse_notification(raw_bytes)
        if self.heater.state.connected and self.heater.state.mode != HeaterMode.UNKNOWN:
            self._state_ready_event.set()

    async def ensure_ready(self, state_timeout: float = 5.0) -> None:
        """Connect if needed and wait until initial heater mode telemetry is received."""
        if not self.heater.state.connected:
            ok = await self.ble.connect_with_retry(max_retries=3, retry_delay=5.0)
            if not ok:
                raise WallasConnectionError("Could not connect to Wallas heater.")

        if not self._state_ready_event.is_set():
            try:
                await asyncio.wait_for(self._state_ready_event.wait(), timeout=state_timeout)
            except asyncio.TimeoutError as e:
                await self.ble.disconnect()
                raise WallasConnectionError("Connected, but initial heater mode was not received.") from e

    async def _execute(self, command_str: str) -> None:
        await self.ble.send_text(command_str, line_ending=self.line_ending)

    # --- Public high-level actions ---

    async def refresh_state(self) -> HeaterState:
        """Connect (if needed), wait for fresh telemetry, and return current state."""
        await self.ensure_ready()
        return self.heater.state

    async def start_heat(self) -> None:
        await self.ensure_ready()
        cmd = self.heater.build_start_heat()
        await self._execute(cmd)

    async def stop(self) -> None:
        await self.ensure_ready()
        cmd = self.heater.build_stop()
        await self._execute(cmd)

    async def start_vent(self) -> None:
        await self.ensure_ready()
        cmd = self.heater.build_start_vent()
        await self._execute(cmd)

    async def set_target_temp(self, temp_c: float) -> None:
        await self.ensure_ready()
        cmd = self.heater.build_set_target_temp(temp_c)
        await self._execute(cmd)

    async def set_boost(self, enabled: bool) -> None:
        await self.ensure_ready()
        cmd = self.heater.build_set_boost(enabled)
        await self._execute(cmd)

    async def set_vent_level(self, level: int) -> None:
        await self.ensure_ready()
        cmd = self.heater.build_set_vent_level(level)
        await self._execute(cmd)

    async def disconnect(self) -> None:
        await self.ble.disconnect()

async def main():
    import configparser
    from pathlib import Path

    logging.basicConfig(level=logging.INFO)
    config = configparser.ConfigParser()
    config.read(Path(__file__).resolve().parent.parent / "config.ini", encoding="utf-8")

    controller = WallasController(config)
    try:
        state = await controller.refresh_state()
        logger.info(f"Heater ready: {state}")

        # Example test:
        await asyncio.sleep(3)
        await controller.set_boost(True)
        state = await controller.refresh_state()
        await asyncio.sleep(1)
        logger.info(f"Heater ready: {state}")
        await asyncio.sleep(2)
        await controller.set_boost(False)
        await asyncio.sleep(1)
        state = await controller.refresh_state()
        logger.info(f"Heater ready: {state}")
        await asyncio.sleep(3)

        state = await controller.refresh_state()
        logger.info(f"Heater ready: {state}")

    except (WallasConnectionError, HeaterCommandError) as e:
        logger.error(f"Operation failed: {e}")
    finally:
        await controller.disconnect()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


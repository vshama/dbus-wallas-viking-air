import asyncio
import logging
from dbus_fast import BusType, Variant
from dbus_fast.aio import MessageBus
from typing import Callable, Optional

logger = logging.getLogger("BLEManager")

NOTIFY_UUID = "d769facf-a4da-47ba-9253-65359ee480fb"
COMMAND_UUID = "b88e098b-e464-4b54-b827-79eb2b150a9f"


class WallasConnectionError(Exception):
    """Recoverable error when connecting to the Wallas heater (busy, out of range, timeout)."""


class BLEManager:
    def __init__(
            self, 
            config, 
            on_connection_change: Optional[Callable[[bool], None]] = None,
            on_notification: Optional[Callable[[bytes], None]] = None,
        ):
        self.mac = config["BLE"]["device_address"].strip().upper()
        self.idle_timeout = config["BLE"].getint("timeout", fallback=30)
        self.notify_timeout = 3
        self.adapter_path = "/org/bluez/hci0"
        self.dev_path = f"{self.adapter_path}/dev_{self.mac.replace(':', '_')}"

        self.bus = None
        self.dev_iface = None
        self.cmd_char = None
        self.notify_char = None
        self._write_lock = asyncio.Lock()
        self._idle_task = None
        self._watchdog_task = None
        self._disconnect_event = asyncio.Event()
        self.on_connection_change = on_connection_change
        self.on_notification = on_notification

    async def _get_object_manager(self):
        om_intro = await self.bus.introspect("org.bluez", "/")
        om_obj = self.bus.get_proxy_object("org.bluez", "/", om_intro)
        return om_obj.get_interface("org.freedesktop.DBus.ObjectManager")

    async def _ensure_device_discovered(self, om, timeout: float = 10.0):
        objects = await om.call_get_managed_objects()
        if self.dev_path in objects:
            return

        logger.info(f"Scanning for {self.mac}...")
        adapter_intro = await self.bus.introspect("org.bluez", self.adapter_path)
        adapter_obj = self.bus.get_proxy_object("org.bluez", self.adapter_path, adapter_intro)
        adapter = adapter_obj.get_interface("org.bluez.Adapter1")

        await adapter.call_start_discovery()
        try:
            deadline = asyncio.get_running_loop().time() + timeout
            while asyncio.get_running_loop().time() < deadline:
                objects = await om.call_get_managed_objects()
                if self.dev_path in objects:
                    logger.info("Device discovered.")
                    return
                await asyncio.sleep(0.5)
            raise TimeoutError(f"Device {self.mac} not found during scan.")
        finally:
            try:
                await adapter.call_stop_discovery()
            except Exception:
                pass

    async def connect(self):
        self._disconnect_event.clear()
        try:
            self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
            om = await self._get_object_manager()

            # If another device is already connected to the Wallas, it stops advertising:
            # the scan will time out unless the device is already cached in BlueZ.
            await self._ensure_device_discovered(om, timeout=8.0)

            dev_intro = await self.bus.introspect("org.bluez", self.dev_path)
            dev_obj = self.bus.get_proxy_object("org.bluez", self.dev_path, dev_intro)
            self.dev_iface = dev_obj.get_interface("org.bluez.Device1")
            dev_props = dev_obj.get_interface("org.freedesktop.DBus.Properties")
            dev_props.on_properties_changed(self._on_device_changed)

            is_conn = (await dev_props.call_get("org.bluez.Device1", "Connected")).value
            if not is_conn:
                logger.info(f"Connecting to {self.mac}...")
                await asyncio.wait_for(self.dev_iface.call_connect(), timeout=8.0)

            for _ in range(30):
                resolved = (await dev_props.call_get("org.bluez.Device1", "ServicesResolved")).value
                if resolved:
                    break
                await asyncio.sleep(0.2)
            else:
                raise WallasConnectionError("GATT services not resolved (Wallas busy or weak signal).")

            await asyncio.sleep(0.3)

            objects = await om.call_get_managed_objects()
            for path, interfaces in objects.items():
                if path.startswith(self.dev_path) and "org.bluez.GattCharacteristic1" in interfaces:
                    uuid = interfaces["org.bluez.GattCharacteristic1"]["UUID"].value.lower()
                    char_intro = await self.bus.introspect("org.bluez", path)
                    char_obj = self.bus.get_proxy_object("org.bluez", path, char_intro)

                    if uuid == COMMAND_UUID.lower():
                        self.cmd_char = char_obj.get_interface("org.bluez.GattCharacteristic1")
                    elif uuid == NOTIFY_UUID.lower():
                        self.notify_char = char_obj.get_interface("org.bluez.GattCharacteristic1")
                        char_props = char_obj.get_interface("org.freedesktop.DBus.Properties")
                        char_props.on_properties_changed(self._on_notification)

            if not self.cmd_char or not self.notify_char:
                raise WallasConnectionError("GATT characteristics not found.")

            await self.notify_char.call_start_notify()
            logger.info("Connected and notifications active!")
            if self.on_connection_change:
                self.on_connection_change(True)
            self._reset_idle_timer()
            self._reset_watchdog_timer()

        except Exception as e:
            # Always clean up on partial failure so BlueZ does not stay stuck
            await self.disconnect()
            raise WallasConnectionError(f"Connection failed ({e})") from e

    async def connect_with_retry(self, max_retries: int = 5, retry_delay: float = 10.0) -> bool:
        for attempt in range(1, max_retries + 1):
            try:
                await self.connect()
                return True
            except WallasConnectionError as e:
                logger.warning(f"Attempt {attempt}/{max_retries} failed: {e}")
                if attempt < max_retries:
                    logger.info(f"Retrying in {retry_delay}s (another device might be connected)...")
                    await asyncio.sleep(retry_delay)
        logger.error("Unable to reach Wallas heater after multiple attempts.")
        return False

    def _on_device_changed(self, interface_name, changed_properties, invalidated_properties):
        if interface_name == "org.bluez.Device1" and "Connected" in changed_properties:
            if not changed_properties["Connected"].value:
                logger.warning("BLE device disconnected remotely.")
                self._disconnect_event.set()

    def _on_notification(self, interface_name, changed_properties, invalidated_properties):
        if "Value" in changed_properties:
            self._reset_watchdog_timer()
            raw_bytes = bytes(changed_properties["Value"].value)
            logger.debug(f"[NOTIFICATION] Hex: {raw_bytes.hex(' ')}")
            if self.on_notification:
                self.on_notification(raw_bytes)

    def _reset_watchdog_timer(self):
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()
        self._watchdog_task = asyncio.create_task(self._watchdog_countdown())

    async def _watchdog_countdown(self):
        try:
            await asyncio.sleep(self.notify_timeout)
            logger.warning(f"No notification received for {self.notify_timeout}s -> Disconnecting.")
            await self.disconnect()
        except asyncio.CancelledError:
            pass
 
    async def send_command(self, payload: bytes, without_response: bool = False):
        if not self.cmd_char:
            raise WallasConnectionError("BLE client is not connected.")

        write_type = "command" if without_response else "request"
        options = {"type": Variant("s", write_type)}

        async with self._write_lock:
            logger.debug(f"[TX RAW] Hex: {payload.hex(' ')} (type={write_type})")
            try:
                await self.cmd_char.call_write_value(payload, options)
            except Exception as e:
                logger.error(f"Failed to write command: {e}")
                await self.disconnect()
                raise WallasConnectionError(f"Command write failed: {e}") from e
            self._reset_idle_timer()

    async def send_hex(self, hex_string: str, without_response: bool = False):
        payload = bytes.fromhex(hex_string)
        await self.send_command(payload, without_response=without_response)

    async def send_text(self, command: str, line_ending: str = "", without_response: bool = False):
        full_cmd = f"{command}{line_ending}"
        logger.info(f"[TX UTF-8] '{command}' (ending={repr(line_ending)})")
        await self.send_command(full_cmd.encode("utf-8"), without_response=without_response)

    def _reset_idle_timer(self):
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = asyncio.create_task(self._idle_countdown())

    async def _idle_countdown(self):
        try:
            await asyncio.sleep(self.idle_timeout)
            logger.info(f"{self.idle_timeout}s inactivity -> Auto disconnect.")
            await self.disconnect()
        except asyncio.CancelledError:
            pass

    async def wait_until_disconnected(self):
        await self._disconnect_event.wait()

    async def disconnect(self):
        # Prevent re-entrant or concurrent disconnect calls
        if not self.bus and not self.dev_iface and not self.notify_char:
            self._disconnect_event.set()
            return

        current_task = asyncio.current_task()

        if self.on_connection_change:
            self.on_connection_change(False)

        # Only cancel background tasks if they are NOT the task currently executing disconnect()
        if self._idle_task and not self._idle_task.done() and self._idle_task is not current_task:
            self._idle_task.cancel()
        self._idle_task = None

        if self._watchdog_task and not self._watchdog_task.done() and self._watchdog_task is not current_task:
            self._watchdog_task.cancel()
        self._watchdog_task = None

        if self.notify_char:
            char = self.notify_char
            self.notify_char = None
            try:
                await asyncio.wait_for(char.call_stop_notify(), timeout=2.0)
            except Exception:
                pass

        if self.dev_iface:
            dev = self.dev_iface
            self.dev_iface = None
            try:
                await asyncio.wait_for(dev.call_disconnect(), timeout=3.0)
            except Exception:
                pass

        self.cmd_char = None

        if self.bus:
            bus = self.bus
            self.bus = None
            try:
                bus.disconnect()
            except Exception:
                pass

        self._disconnect_event.set()
        logger.info("BLE disconnected cleanly.")


# Example usage
async def main():
    import configparser
    from pathlib import Path

    logging.basicConfig(level=logging.INFO)

    config_path = Path(__file__).resolve().parent.parent / "config.ini"
    config = configparser.ConfigParser()
    config.read(config_path, encoding="utf-8")

    logger.info("Creating BLEManager")
    wallas = BLEManager(config)
    logger.info(f'mac: "{wallas.mac}"')
    logger.info(f"idle_timeout: {wallas.idle_timeout}")

    try:
        if await wallas.connect_with_retry(max_retries=3, retry_delay=5.0):
            # Time to receive initial notifications
            await asyncio.sleep(1)

            await asyncio.sleep(3)
            await wallas.send_text("SET VBS=1")
            await asyncio.sleep(2)
            await wallas.send_text("SET VBS=0")

            await wallas.wait_until_disconnected()
        else:
            logger.info("Clean exit: Wallas heater is unavailable.")
    except asyncio.CancelledError:
        logger.info("Manual stop requested.")
    finally:
        await wallas.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


# dbus-wallas-viking-air

A D-Bus service for **Victron Venus OS (GUI v2)** that allows controlling a **Wallas Viking Air** heater over Bluetooth Low Energy (BLE) directly from the **Switch** pane (GX Touch screen, Remote Console, Marine MFD).

## Features

- Full control of the Wallas Viking Air heater over BLE (`com.victronenergy.switch`).
- On-demand BLE connection management with automatic inactivity timeout disconnect.
- Safety hold-to-trigger actions with real-time countdown feedback.
- BLE protocol documentation available in [`docs/WALLAS-VIKING-AIR_BLE.md`](docs/WALLAS-VIKING-AIR_BLE.md).

## Screenshots
## Screenshots

| BLE Disconnected | Console Heating | VRM Heating |
| :---: | :---: | :---: |
| ![GUI v2 BLE connection](images/console-ble-connect.png) | ![GUI v2 Heating](images/console-heat.png) | ![VRM Heating](images/vrm.png)

## Prerequisites

- **Victron Venus OS >= 3.60** (required for the **GUI v2** Switch pane).
- Bluetooth adapter supported by Venus OS (built-in on Cerbo GX / Ekrano GX or compatible USB dongle).
- **Root / SSH** access to your GX device.

---

## 1. Mandatory Prerequisite: Bluetooth Pairing (`bluetoothctl`)

Before installing or starting the service, the Wallas heater **must be paired and trusted** in BlueZ on Venus OS to prevent interactive PIN prompts during automated connections.

1. Connect to your GX device via SSH and launch `bluetoothctl`:
   ```bash
   bluetoothctl
   ```
2. Power on Bluetooth and scan for your Wallas heater's MAC address:
   ```text
   power on
   scan on
   ```
   *(Note the displayed MAC address, e.g., `AA:BB:CC:DD:EE:FF`, then stop scanning with `scan off`).*
3. Pair and trust the device:
   ```text
   pair AA:BB:CC:DD:EE:FF
   trust AA:BB:CC:DD:EE:FF
   quit
   ```

---

## 2. Installation on Venus OS

1. Navigate to `/data` and clone the repository (or copy the files to `/data/dbus-wallas-viking-air`):
   ```bash
   cd /data
   git clone https://github.com<your-username>/dbus-wallas-viking-air.git
   cd dbus-wallas-viking-air
   ```
2. Run the installation script (installs `dbus-fast` if missing, creates `config.ini`, and sets up `daemontools` autostart):
   ```bash
   chmod +x scripts/install.sh scripts/uninstall.sh
   ./scripts/install.sh
   ```
3. Edit `config.ini` and set your Wallas heater's BLE MAC address:
   ```bash
   nano /data/dbus-wallas-viking-air/config.ini
   ```
4. Restart the service to apply your configuration:
   ```bash
   svc -t /service/dbus-wallas
   ```

---

## Useful Commands (Maintenance & Logs)

- **Follow live logs:**
  ```bash
  tail -f /var/log/dbus-wallas/current | tai64nlocal
  ```
- **Stop / Start / Restart the service:**
  ```bash
  svc -d /service/dbus-wallas   # Stop
  svc -u /service/dbus-wallas   # Start
  svc -t /service/dbus-wallas   # Restart
  ```
- **Uninstall:**
  ```bash
  /data/dbus-wallas-viking-air/scripts/uninstall.sh
  ```

## Disclaimer

This is an independent, community-developed project and is not affiliated with, endorsed by, or supported by **Wallas-Marin Oy** or **Victron Energy B.V.** All product names and trademarks are the property of their respective owners.

This software is provided "as is" under the MIT License. Always ensure safe operating conditions when controlling fuel-burning heating equipment.


# BLE Communication

**Don't exposing manual mode (remote safety)**

## BLE State
- If no notification is received for 3 seconds, consider the device disconnected.
- After 30 seconds without any commands being sent, trigger an automatic disconnection.
- The system must track the connection status and, in the event of a disconnection, determine whether it was caused by a timeout.

## Data Format
- **Temperatures:** Encoded as an integer: `(Temp_Celsius + 273.15) * 100` (Kelvin × 100). - Example: `20.0°C` -> `29315`.

## GATT UUIDs
- **Primary Service UUID:** `c6fbdd3c-7123-4c9e-86ab-005f1a7eda01`
- **Notifications Characteristic UUID:** `d769facf-a4da-47ba-9253-65359ee480fb`
- **Commands Characteristic UUID:** `b88e098b-e464-4b54-b827-79eb2b150a9f`

### Incoming Notifications (`key:value` format)
- `0` -> **Mode**: `0` = Stopped, `2` = RoomThermo, `5` = Vent (Other value must be an UNKNWON state)
- `1` -> **Status**: `0` = Off, `17` = Starting, `33` = Heating, `49` = Stopping, `80` = Ventilation, `64` = Paused, `129` = Pausing  (Other value must be an UNKNOW info).
- `4` -> **Room Temperature** (Kelvin × 100, e.g., `29309` = 19.94°C).
- `5` -> **Target / Requested Temperature** (Kelvin × 100, e.g., `29315` = 20.00°C).
- `13` -> **Ventilation Level**: Integer `1` to `6`.
- `14` -> **Boost Mode**: `0` = Off, `1` = On.
- `16` -> **Serial Number**: e.g., `2175`.
- `17` -> **Model Name**: e.g., `Viking AIR`.

### Outgoing Commands (ASCII / UTF-8 strings)
- `STOP` -> Stop current operation (heating, ventilation, etc.).
- `HEATSTART=2` -> Start heating in RoomThermo mode.
- `SET RTT=<temp_k100>` -> Set target room temperature in Kelvin × 100 (e.g., `SET RTT=29415` for 21.0°C).
- `SET VBS=<0|1>` -> Enable Boost mode 0=off, 1=on.
- `VENT` -> Start Ventilation-only mode.
- `SET VL=<1-6>` -> Set ventilation speed level from `1` to `6` (e.g., `SET VL=5`).

## Rules for accepted commands (after -> is accepted commands)
- Mode != 0 -> STOP
- Mode == 0 -> HEATSTART=2, SET RTT, SET VBS, VENT, SET VL
- Mode == 2 -> STOP, SET RTT, SET VBS
- Mode == 5 -> STOP, SET VL

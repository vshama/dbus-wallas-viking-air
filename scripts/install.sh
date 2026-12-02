#!/bin/bash
set -e

INSTALL_DIR="/data/dbus-wallas-viking-air"
SERVICE_NAME="dbus-wallas"
SERVICE_LINK="/service/$SERVICE_NAME"
RC_LOCAL="/data/rc.local"

echo "=== Installing $SERVICE_NAME ==="

# 1. Check Python dependencies (dbus-fast)
if ! python3 -c "import dbus_fast" 2>/dev/null; then
    echo "Installing dbus-fast via pip..."
    pip3 install -r "$INSTALL_DIR/requirements.txt"
else
    echo "Dependency 'dbus-fast' is already installed."
fi

# 2. Create config.ini from config.ini.sample if it does not exist
if [ ! -f "$INSTALL_DIR/config.ini" ]; then
    cp "$INSTALL_DIR/config.ini.sample" "$INSTALL_DIR/config.ini"
    echo "Created config.ini. Please update it with your BLE MAC address!"
fi

# 3. Set executable permissions on scripts
chmod +x "$INSTALL_DIR/src/dbus_wallas.py"
chmod +x "$INSTALL_DIR/scripts/service/run"
chmod +x "$INSTALL_DIR/scripts/service/log/run"

# 4. Create symlink in /service (starts the service immediately via daemontools)
ln -sfn "$INSTALL_DIR/scripts/service" "$SERVICE_LINK"

# 5. Ensure persistence across Venus OS firmware updates via /data/rc.local
if [ ! -f "$RC_LOCAL" ]; then
    echo "#!/bin/bash" > "$RC_LOCAL"
    chmod +x "$RC_LOCAL"
fi

CMD="ln -sfn $INSTALL_DIR/scripts/service $SERVICE_LINK"
if ! grep -Fq "$CMD" "$RC_LOCAL"; then
    echo "$CMD" >> "$RC_LOCAL"
    echo "Added service symlink to $RC_LOCAL for firmware update persistence."
fi

echo "=== Installation complete ==="
echo "Remember to pair & trust your heater via 'bluetoothctl' and edit $INSTALL_DIR/config.ini."


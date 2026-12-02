#!/bin/bash
SERVICE_NAME="dbus-wallas"
SERVICE_LINK="/service/$SERVICE_NAME"
RC_LOCAL="/data/rc.local"

echo "=== Uninstalling $SERVICE_NAME ==="

# Stop service and remove daemontools symlink
if [ -L "$SERVICE_LINK" ]; then
    svc -d "$SERVICE_LINK" 2>/dev/null || true
    rm -f "$SERVICE_LINK"
fi

# Clean up /data/rc.local
if [ -f "$RC_LOCAL" ]; then
    sed -i "\|$SERVICE_NAME|d" "$RC_LOCAL"
fi

echo "Service stopped and removed from /service. Files in /data/dbus-wallas-viking-air were kept."


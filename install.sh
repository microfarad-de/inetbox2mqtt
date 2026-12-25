#!/bin/bash

# KHr
# Apply all the changes required for running inetbox2mqtt to a fresh Venus OS installation
#
# This script only changes what is missing, thus it is safe to run it repeatedly.
# It is called from /data/rcS.local upon every boot in order to restore the changes
# following a Venus OS firmware update, which replaces the root file system.

VICTRON_DIR="/opt/victronenergy"
SERVICE_DIR="$VICTRON_DIR/service"
INSTALL_SCRIPT="/data/inetbox2mqtt/install.sh"
INSTALL_LOG="/data/log/inetbox2mqtt-install.log"
BOOT_SCRIPT="/data/rcS.local"


# Create or correct a symbolic link, return 0 only if something has been changed
# $1: target, $2: link name
function link {
  local target="$1"
  local name="$2"

  if [[ ! -e "$target" ]]; then
    echo "[WARNING] $target not found, skipping $name"
    return 1
  fi
  [[ "$(readlink "$name")" == "$target" ]] && return 1
  ln -sfn "$target" "$name" || return 1
  echo "Linked $name -> $target"
}

# Link all the services found within a directory
# /service is a copy of $SERVICE_DIR created during early boot, before /data/rcS.local
# is called. Link to both, such that the services start without an additional reboot.
# $1: directory containing the services
function linkServices {
  local service
  for service in "$1"/*; do
    link "$service" "$SERVICE_DIR/$(basename "$service")"
    link "$service" "/service/$(basename "$service")"
  done
}

# Call this script from /data/rcS.local upon every boot
# The call is inserted at the top in order to complete before any other commands,
# e.g. SetupHelper, start modifying the root file system.
function addBootHook {
  local first=""

  if ! grep -qsF "$INSTALL_SCRIPT" "$BOOT_SCRIPT"; then
    [[ -f "$BOOT_SCRIPT" ]] && IFS= read -r first < "$BOOT_SCRIPT"
    {
      if [[ "$first" == "#!"* ]]; then echo "$first"; else echo "#!/bin/bash"; fi
      echo
      echo "# Restore the inetbox2mqtt and nastia-server system changes (e.g. after a firmware update)"
      echo "if [ -x $INSTALL_SCRIPT ]; then"
      echo "	$INSTALL_SCRIPT > $INSTALL_LOG 2>&1"
      echo "fi"
      if [[ "$first" == "#!"* ]]; then
        tail -n +2 "$BOOT_SCRIPT"
      elif [[ -f "$BOOT_SCRIPT" ]]; then
        cat "$BOOT_SCRIPT"
      fi
    } > "$BOOT_SCRIPT.tmp" && mv "$BOOT_SCRIPT.tmp" "$BOOT_SCRIPT" || return 1
    echo "Added $INSTALL_SCRIPT to $BOOT_SCRIPT"
  fi
  [[ -x "$BOOT_SCRIPT" ]] || chmod 755 "$BOOT_SCRIPT"
}


# Restore the changes automatically following a firmware update
addBootHook

# The root file system is mounted read-only following a firmware update
"$VICTRON_DIR/swupdate-scripts/remount-rw.sh"

# Enable classic Bluetooth
BLE_CONF="/etc/bluetooth/ble.conf"
if grep -q '^[[:space:]]*ControllerMode[[:space:]]*=[[:space:]]*le[[:space:]]*$' "$BLE_CONF"; then
  sed -i 's|^[[:space:]]*ControllerMode[[:space:]]*=[[:space:]]*le[[:space:]]*$|ControllerMode = dual|' "$BLE_CONF"
  echo "Enabled classic Bluetooth in $BLE_CONF"
fi

# Attach the onboard Bluetooth chip at 460800 baud, as done by Raspberry Pi OS (/usr/bin/btuart)
# The default of 921600 baud is too fast for the mini UART (ttyS0) without flow control,
# which causes data loss and sporadic failures to detect the Bluetooth adapter upon boot.
MACHINE_RULES="/etc/udev/rules.d/machine.rules"
if grep -q '/dev/ttyS0 bcm43xx 921600 ' "$MACHINE_RULES"; then
  sed -i 's|/dev/ttyS0 bcm43xx 921600 |/dev/ttyS0 bcm43xx 460800 |' "$MACHINE_RULES"
  echo "Reduced Bluetooth baud rate in $MACHINE_RULES"
fi

# Disable redundant time stamp in Node-RED log
for file in "$SERVICE_DIR/node-red-venus/log/run" "/service/node-red-venus/log/run"; do
  if grep -q 'multilog t ' "$file"; then
    sed -i 's/multilog t /multilog /' "$file"
    echo "Disabled time stamp in $file"
  fi
done

# Disable the vesmart-server service
VESMART_DOWN="$VICTRON_DIR/service-templates/vesmart-server/down"
if [[ ! -e "$VESMART_DOWN" ]]; then
  touch "$VESMART_DOWN" && echo "Disabled vesmart-server"
fi

# Create symbolic links for inetbox2mqtt components
linkServices /data/inetbox2mqtt/service
link /data/inetbox2mqtt/etc/inetbox2mqtt /etc/inetbox2mqtt
link /data/inetbox2mqtt/node-red/settings-user.js /data/home/nodered/.node-red/settings-user.js
if link /data/inetbox2mqtt/etc/udev/rules.d/zz-serial-starter-override.rules /etc/udev/rules.d/zz-serial-starter-override.rules; then
  # USB devices have been detected before the rule was in place, thus apply it now
  udevadm control --reload
  udevadm trigger --action=add --subsystem-match=tty --property-match=ID_MODEL=FT232R_USB_UART
  udevadm settle --timeout=10
fi

# Create symbolic links for nastia-server components
linkServices /data/nastia-server/service
mkdir -p /usr/local/etc
link /data/nastia-server/opt/logrotate-3.21.0/logrotate /usr/sbin/logrotate
link /data/nastia-server/opt/msmtp-1.8.24/src/msmtp /usr/bin/msmtp
link /data/nastia-server/opt/lynx2.9.0/lynx /usr/bin/lynx
link /data/nastia-server/opt/lynx2.9.0/lynx.cfg /usr/local/etc/lynx.cfg
link /data/nastia-server/etc/nastia-server.conf /etc/nastia-server.conf
link /data/nastia-server/etc/cron.d/nastia-server /etc/cron.d/nastia-server
link /data/nastia-server/etc/logrotate.conf /etc/logrotate.conf

exit 0

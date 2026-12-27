#!/bin/bash

# Install inetbox2mqtt and truma-gui on Venus OS
#
# This repository must be located in /data/inetbox2mqtt, which may be a symbolic link.
#
# This script only changes what is missing, thus it is safe to run it repeatedly.
# It adds itself to /data/rcS.local in order to restore the changes upon boot following
# a Venus OS firmware update, which replaces the root file system.
#
# Options:
#   --no-boot-hook   don't add this script to /data/rcS.local, e.g. if it is called by another
#                    installation script, which is already called upon boot

PROJECT_DIR="/data/inetbox2mqtt"
VICTRON_DIR="/opt/victronenergy"
SERVICE_DIR="$VICTRON_DIR/service"
INSTALL_SCRIPT="$PROJECT_DIR/install.sh"
INSTALL_LOG="/data/log/inetbox2mqtt-install.log"
BOOT_SCRIPT="/data/rcS.local"

# Installation script of nastia-server, which calls this script
PARENT_SCRIPT="/data/nastia-server/install.sh"

# Web page of the Victron GUI v2 and the script to be added to it
GUI_PAGE="/var/www/venus/gui-v2/index.html"
GUI_PATCH="$PROJECT_DIR/etc/gui-v2-keyboard.html"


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

# Link a service
# /service is a copy of $SERVICE_DIR created during early boot, before /data/rcS.local
# is called. Link to both, such that the service starts without an additional reboot.
# $1: service name
function linkService {
  link "$PROJECT_DIR/service/$1" "$SERVICE_DIR/$1"
  link "$PROJECT_DIR/service/$1" "/service/$1"
}

# Call this script from /data/rcS.local upon every boot
# The call is inserted at the top in order to complete before any other commands
# start modifying the root file system.
function addBootHook {
  local first=""

  if grep -qsF "$PARENT_SCRIPT" "$BOOT_SCRIPT"; then
    return 0
  fi
  if ! grep -qsF "$INSTALL_SCRIPT" "$BOOT_SCRIPT"; then
    [[ -f "$BOOT_SCRIPT" ]] && IFS= read -r first < "$BOOT_SCRIPT"
    {
      if [[ "$first" == "#!"* ]]; then echo "$first"; else echo "#!/bin/bash"; fi
      echo
      echo "# Restore the inetbox2mqtt system changes (e.g. after a firmware update)"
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

# Insert our script into the web page of the Victron GUI v2, replace a previous version of it
# The page is only changed if it looks as expected, i.e. it still handles the virtual keyboard
function patchGui {
  local original="$GUI_PAGE.original"
  local patched="$GUI_PAGE.patched"
  local result=1

  if [[ ! -f "$GUI_PAGE" ]]; then
    echo "[WARNING] $GUI_PAGE not found"
    return 1
  fi

  # Remove the previous version of the script
  sed '/<!-- [a-z0-9-]* keyboard begin -->/,/<!-- [a-z0-9-]* keyboard end -->/d' "$GUI_PAGE" > "$original"

  if [[ ! -s "$GUI_PATCH" ]]; then
    echo "[WARNING] $GUI_PATCH not found, skipping $GUI_PAGE"
  elif ! grep -q 'data-qinputcontext' "$original" || [[ "$(grep -c '^[[:space:]]*</body>' "$original")" != 1 ]]; then
    echo "[WARNING] $GUI_PAGE has an unknown format, not adding $GUI_PATCH"
  else
    # Insert the script in front of the closing tag
    awk -v patch="$GUI_PATCH" '
      /^[[:space:]]*<\/body>/ { while ((getline line < patch) > 0) print line }
      { print }' "$original" > "$patched"
    if ! cmp -s "$patched" "$GUI_PAGE"; then
      chmod 644 "$patched" && mv "$patched" "$GUI_PAGE" && echo "Added $GUI_PATCH to $GUI_PAGE" && result=0
    fi
  fi
  rm -f "$original" "$patched"
  return $result
}


if [[ "$(readlink -f "$0")" != "$(readlink -f "$INSTALL_SCRIPT")" ]]; then
  echo "[ERROR] This repository must be located in $PROJECT_DIR"
  exit 1
fi

if [[ "$1" != "--no-boot-hook" ]]; then
  mkdir -p "$(dirname "$INSTALL_LOG")"
  addBootHook
fi

# The root file system is mounted read-only following a firmware update
"$VICTRON_DIR/swupdate-scripts/remount-rw.sh"

# Prevent Venus OS from using the LIN bus adapter, as this may hang the CP Plus
if link "$PROJECT_DIR/etc/udev/rules.d/zz-serial-starter-override.rules" /etc/udev/rules.d/zz-serial-starter-override.rules; then
  # USB devices have been detected before the rule was in place, thus apply it now
  udevadm control --reload
  udevadm trigger --action=add --subsystem-match=tty --property-match=ID_MODEL=FT232R_USB_UART
  udevadm settle --timeout=10
fi

# Also prevent Venus OS from probing any unknown serial devices
# This link is not removed by a firmware update, thus it protects the LIN bus in case
# the above udev rule is missing. It takes effect upon the next reboot.
mkdir -p /data/conf/serial-starter.d
link "$PROJECT_DIR/etc/serial-starter.d/ignore-unknown.conf" /data/conf/serial-starter.d/ignore-unknown.conf

# Create symbolic links for the configuration file and the services
link "$PROJECT_DIR/etc/inetbox2mqtt" /etc/inetbox2mqtt
linkService inetbox2mqtt
linkService truma-gui

# Don't open the virtual keyboard when tapping the temperature in the Victron GUI v2
patchGui

exit 0

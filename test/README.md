# Tests

Regression tests for inetbox2mqtt and truma-gui. No heater, CP Plus or Venus OS is required, as the CP Plus, the MQTT broker, the D-Bus and the file system of Venus OS are simulated.

Run them on a Linux computer, not on the Venus OS device. They also run on macOS, except for the ones requiring Linux, `test_system.py` and `test_install.py`:

```bash
test/run                  # All tests, takes about a minute
test/run -k test_lin      # Only one file, takes a few seconds
test/run -v               # Print the name of each test
```

The first call installs the Python packages listed in `requirements.txt` in a virtual environment, located in `~/.cache/inetbox2mqtt-test`. This requires an internet connection and the Debian package `python3-venv`. All options are passed to `pytest`.

Tests are skipped if one of the following optional packages is missing (Debian names): `python3-dbus`, `python3-gi` and `dbus-daemon` for the Victron GUI, `bubblewrap` and `busybox` for the installation script.

## Contents

| File | Tested part |
|------|-------------|
| `test_conversions.py` | Conversion between the codes of the CP Plus and the MQTT values |
| `test_lin.py` | LIN protocol: recorded traffic, status values, damaged and missing data |
| `test_commands.py` | Commands: transmission, confirmation, simultaneous changes at the CP Plus, invalid values, aircon |
| `test_clock.py` | Setting the clock of the CP Plus, by a command and automatically |
| `test_mqtt.py` | Real `main.py` with an MQTT broker: retained values, topic, login, restarts, last will |
| `test_reconnect.py` | Reconnection of the MQTT library after different kinds of failures |
| `test_truma_gui.py` | Control logic of `truma_gui.py` |
| `test_system.py` | Whole chain: Victron GUI, `truma_gui.py`, broker, `main.py`, CP Plus, including the alarms |
| `test_install.py` | `install.sh` in a sandbox, with GNU and BusyBox tools |

- `cp_plus.py` is the simulated CP Plus. Its frames and timing correspond to `traces/combi_idle.txt`, which has been recorded on a CP Plus with a Truma Combi. It doesn't use any code of inetbox2mqtt and reports each violation of the protocol.
- `conftest.py` connects it directly to the LIN code using a virtual time, so an hour of operation takes less than a second.
- `system.py` starts the real programs and connects them via a virtual serial port.
- `velib/` is a copy of [velib_python](https://github.com/victronenergy/velib_python) by Victron Energy (MIT License), as supplied with Venus OS v3.87.

## Known Faults

Tests of known faults are marked with `xfail` and the reason, use `test/run -rx` to list them. Currently, there are none. Once a fault has been fixed, its test is reported as failed until the mark is removed.

## Limitations

The following parts of the simulated CP Plus are based on the protocol documentation and not on a recording: the registration of the iNet box, the transmission of settings to the CP Plus, the timer, and the Aventa aircon.

Use `tools/record_lin.py` to record further traffic. All files within `traces/` are replayed automatically, and the answers have to be the same as the recorded ones.

## Testing Another Version

```bash
git worktree add /tmp/old <commit>
INETBOX_ROOT=/tmp/old test/run -k "test_lin or test_commands"
```

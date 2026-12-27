"""Runs the real main.py with shorter waiting times
Call: run_main.py <configuration file> <directory for the values>"""
import os
import sys

ROOT = os.path.abspath(os.environ.get('INETBOX_ROOT', os.path.join(os.path.dirname(os.path.abspath(__file__)), '../..')))
sys.dont_write_bytecode = True
sys.path[:0] = [os.path.join(ROOT, 'src'), os.path.join(ROOT, 'lib')]
config, values = sys.argv[1:]

import connect  # noqa: E402
import lin  # noqa: E402
import main  # noqa: E402

main.UPDATE_INTERVAL   = 0.3
main.CONNECT_DELAY     = 0.5
main.CONNECT_INTERVAL  = 0.5
main.VALUE_DIR         = values
lin.Lin.ALIVE_INTERVAL = 1

# Same as in main.py
w = connect.Connect(fn=os.path.relpath(config, connect.PROJECT_ROOT))
w.rel_no = main.REL_NO
# The port setting may be ignored, see test_port_setting. Each test needs its own port.
w.mqtt_config.port = w.read_config().getint('mqtt', 'port')
w.connect()
main.run(w)

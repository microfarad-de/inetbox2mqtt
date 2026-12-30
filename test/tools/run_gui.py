"""Runs the real truma_gui.py with shorter waiting times. Call: run_gui.py <configuration file>"""
import os
import sys

TEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
ROOT = os.path.abspath(os.environ.get('INETBOX_ROOT', os.path.join(TEST, '..')))
sys.dont_write_bytecode = True
sys.path[:0] = [os.path.join(ROOT, 'src'), os.path.join(TEST, 'velib')]

import clock      # noqa: E402
import truma_gui  # noqa: E402

clock.VICTRON_SETTINGS    = os.path.join(os.path.dirname(sys.argv[1]), 'settings.xml')

truma_gui.CONFIG_FILE     = sys.argv[1]
truma_gui.SELECT_DELAY    = 1
truma_gui.CONFIRM_TIMEOUT = 3
truma_gui.SENSOR_TIMEOUT  = 4
truma_gui.main()

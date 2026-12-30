"""Whole chain: Victron GUI - truma_gui.py - MQTT broker - main.py - simulated CP Plus"""
import os
import re
import shutil
import subprocess

import pytest

pytest.importorskip('amqtt')
dbus = pytest.importorskip('dbus')
pytest.importorskip('gi')

from conftest import ROOT  # noqa: E402
from system import TOOLS, System, until  # noqa: E402

if not shutil.which('dbus-daemon') or not os.path.exists(os.path.join(ROOT, 'src/truma_gui.py')):
    pytest.skip('dbus-daemon and truma-gui are required', allow_module_level=True)

COLORS = {'#F0962E': 'orange', '#72B84C': 'green', '#F35C58': 'red'}


class Gui:
    """Access to the D-Bus values in the same way as the Victron GUI"""
    def __init__(self, system, address):
        self.system, self.env = system, dict(DBUS_SYSTEM_BUS_ADDRESS=address, DBUS_SESSION_BUS_ADDRESS=address)
        self.bus = dbus.bus.BusConnection(address)

    def start(self):
        self.system.start('gui', os.path.join(TOOLS, 'run_gui.py'), self.system.config, **self.env)

    def item(self, path, service='switch.truma'):
        return dbus.Interface(self.bus.get_object('com.victronenergy.' + service, path, introspect=False), 'com.victronenergy.BusItem')

    def get(self, path, service='switch.truma'):
        """Value, None if it is invalid or doesn't exist"""
        try:
            value = self.item(path, service).GetValue()
        except dbus.DBusException:
            return None
        return None if isinstance(value, dbus.Array) and not value else value

    def level(self, name):
        return self.get(f'/SwitchableOutput/{name}/Dimming')

    def select(self, name, value, item='Dimming'):
        return self.item(f'/SwitchableOutput/{name}/{item}').SetValue(value)

    def color(self, name):
        match = re.search(r'<font color="(#\w+)">', self.get(f'/SwitchableOutput/{name}/Settings/CustomName') or '')
        return COLORS.get(match[1]) if match else None

    def status(self):
        index = self.get('/GenericInput/status/Value')
        return None if index is None else str(self.get('/GenericInput/status/Settings/Labels')[int(index)])

    def sensor(self, name):
        service = 'temperature.' + name
        return self.get('/Temperature', service), self.get('/Connected', service)

    def notification(self, index):
        return tuple(self.get(f'/Notifications/{index}/{key}', 'platform') for key in ('Description', 'Type', 'Active', 'Acknowledged'))


@pytest.fixture
def bus():
    """Private D-Bus"""
    process = subprocess.Popen(['dbus-daemon', '--session', '--nofork', '--print-address=1'], stdout=subprocess.PIPE, text=True)
    yield process.stdout.readline().strip()
    process.terminate()
    process.wait()


@pytest.fixture
def system(tmp_path, bus):
    s = System(tmp_path)
    s.gui = Gui(s, bus)
    s.start('platform', os.path.join(TOOLS, 'venus_platform.py'), **s.gui.env)
    yield s
    s.close()
    s.gui.bus.close()
    assert s.cp.errors == [], 'protocol violations'
    assert 'Traceback' not in open(s.log('gui')).read()


@pytest.fixture
def running(system):
    system.start_broker()
    system.start_service()
    system.gui.start()
    until(lambda: system.gui.level('room') == 21, 20, 'room temperature shown')
    return system


def test_values_are_shown(running):
    gui = running.gui
    until(lambda: gui.sensor('indoor') == (21.0, 1) and gui.sensor('water') == (50.0, 1))
    assert [gui.get('/TemperatureType', f'temperature.{s}') for s in ('indoor', 'water')] == [3, 5], 'room, water heater'
    until(lambda: gui.status() == 'OK')
    assert (gui.level('heating'), gui.level('water'), gui.level('energy')) == (1, 0, 0)
    assert running.cp.requests == 0


def test_selections_reach_the_heater(running):
    gui, heater = running.gui, running.cp.heater
    assert gui.select('room', dbus.Double(23.0)) == 0
    until(lambda: gui.color('room') == 'orange')
    until(lambda: heater['room'] == 23)
    until(lambda: gui.color('room') == 'green')
    for level in (1, 2, 1, 2):                              # Quick taps
        gui.select('water', dbus.Int32(level))
    until(lambda: heater['water'] == 60)
    gui.select('energy', dbus.Int32(4))
    until(lambda: (heater['energy'], heater['power']) == ('mix', 1800))
    gui.select('heating', dbus.Int32(0), 'State')
    until(lambda: (heater['room'], heater['mode']) == (0, 'off'))
    until(lambda: gui.color('heating') == 'green')
    gui.select('heating', dbus.Int32(1), 'State')
    until(lambda: (heater['room'], heater['mode']) == (23, 'eco'))
    assert (heater['water'], heater['energy'], heater['power']) == (60, 'mix', 1800)


def test_change_at_the_panel(running):
    running.cp.set_panel(room=18.0, mode='high', water=40)
    until(lambda: (running.gui.level('room'), running.gui.level('heating'), running.gui.level('water')) == (18, 2, 1))
    assert running.cp.requests == 0


def test_ignored_by_the_heater(running):
    running.cp.behavior = 'ignore'
    running.gui.select('room', dbus.Double(25.0))
    until(lambda: running.gui.color('room') == 'red')
    until(lambda: running.gui.level('room') == 21)
    # Sent twice by truma-gui, main.py transmits each command up to two times
    assert 3 <= len(running.cp.uploads) <= 4 and {u['room'] for u in running.cp.uploads} == {25.0}


def test_accepted_without_report(running):
    """Seen on a real heater: the second attempt triggers the report"""
    running.cp.behavior = 'silent'
    running.gui.select('room', dbus.Double(25.0))
    until(lambda: running.cp.heater['room'] == 25)
    running.cp.behavior = 'confirm'
    until(lambda: running.gui.color('room') == 'green')
    assert running.gui.level('room') == 25


def test_heater_error_becomes_an_alarm(running):
    gui, active, cleared = running.gui, (1, 1, 0), (1, 0, 1)
    running.cp.set_panel(error=0x0511)      # 517, the CP Plus transmits 5 and 17 as separate bytes
    until(lambda: gui.status() == 'Gas interrupted!')
    until(lambda: gui.notification(0) == ('Gas interrupted!', *active))
    running.cp.set_panel(error=0x0407)      # Confirmed by a real heater without shore power
    until(lambda: gui.notification(0) == ('Gas interrupted!', *cleared) and gui.notification(1) == ('230V disconnect!', *active))
    # Resolved while truma-gui is not running
    running.stop('gui')
    running.cp.set_panel(error=0)
    gui.start()
    until(lambda: gui.notification(1) == ('230V disconnect!', *cleared), 20)
    until(lambda: gui.status() == 'OK')


def test_language(running):
    """Selected in the GUI while truma-gui is running"""
    gui, count = running.gui, 0

    def labels():
        output = '/SwitchableOutput/'
        return [str(gui.get(p)) for p in ('/CustomName', f'{output}heating/Settings/Group', f'{output}water/Name',
                                          '/GenericInput/status/Settings/Group')] \
            + [re.sub(r'\u200b| <.*', '', gui.get(f'{output}room/Settings/CustomName'))] \
            + [str(x) for x in gui.get(f'{output}energy/Settings/Labels')]

    def select(language):
        nonlocal count
        count += 1
        path = os.path.join(running.dir, 'settings.xml')
        with open(path + '.new', 'w') as f:
            f.write(f'<Settings><Gui>\n<Language type="s" default="en" silent="False">{language}</Language>\n</Gui></Settings>')
        os.utime(path + '.new', (count, count))
        os.rename(path + '.new', path)

    english = ['Heater', 'Heater', 'Water (1 Eco, 2 Hot)', 'Heater', 'Room temperature',
               'Gas', 'Electric 1', 'Electric 2', 'Mix 1', 'Mix 2']
    assert labels() == english
    select('de')
    until(lambda: labels() == ['Heizung', 'Heizung', 'Warmwasser (1 Eco, 2 Hot)', 'Heizung', 'Raumtemperatur',
                               'Gas', 'Elektro 1', 'Elektro 2', 'Mix 1', 'Mix 2'], what='German')
    gui.select('energy', dbus.Int32(3))
    until(lambda: (running.cp.heater['energy'], running.cp.heater['power']) == ('mix', 900))
    select('fr')
    until(lambda: labels() == english, what='English')
    with open(running.log('gui')) as f:
        assert f.read().count('Language of the GUI') == 2


def test_heater_offline(running):
    running.cp.online = False
    until(lambda: running.gui.level('room') is None and running.gui.level('water') is None)
    until(lambda: running.gui.sensor('indoor') == (None, 0))
    running.cp.online = True
    until(lambda: running.gui.level('room') == 21 and running.gui.sensor('indoor') == (21.0, 1))


def test_broker_restarted(running):
    running.stop_broker()
    until(lambda: running.gui.level('room') is None)
    running.cp.set_panel(room=19.0)
    running.start_broker()
    until(lambda: running.gui.level('room') == 19, 40)
    running.gui.select('room', dbus.Double(22.0))
    until(lambda: running.cp.heater['room'] == 22)


def test_gui_started_first(system):
    system.gui.start()
    until(lambda: system.gui.get('/Connected') == 1)
    assert system.gui.level('room') is None
    system.start_broker()
    system.start_service()
    until(lambda: system.gui.level('room') == 21, 40)

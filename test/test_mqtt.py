"""The real main.py, connected to an MQTT broker and to a simulated CP Plus"""
import os
import signal
import time

import pytest

pytest.importorskip('amqtt')
pytest.importorskip('paho.mqtt')

from conftest import fresh  # noqa: E402
from cp_plus import ID_CLOCK  # noqa: E402
from system import System, until  # noqa: E402


@pytest.fixture
def system(tmp_path):
    s = System(tmp_path)
    yield s
    s.close()
    assert s.cp.errors == [], 'protocol violations'


@pytest.fixture
def running(system):
    system.start_broker()
    system.start_service()
    system.mqtt = system.client()
    system.mqtt.wait(alive='ON', target_temp_room='21.0')
    return system


def test_port_setting(system):
    connect, = fresh('connect')
    w = connect.Connect(fn=os.path.relpath(system.config, connect.PROJECT_ROOT))
    w.connect()
    assert w.client._c.port == system.proxy.port


def test_status_is_retained(running):
    running.mqtt.wait(heating_mode='eco', target_temp_water='0', current_temp_water='50.0', energy_mix='gas', error_code='0')
    running.cp.online = False       # No further reports
    running.mqtt.wait(alive='OFF')
    late = running.client()
    late.wait(alive='OFF', heating_mode='eco', target_temp_room='21.0', current_temp_room='21.0')
    assert late.retained['heating_mode'] and late.retained['target_temp_room']


def test_command(running):
    running.mqtt.set('target_temp_room', '18')
    running.mqtt.wait(target_temp_room='18.0')
    assert running.cp.heater['room'] == 18 and len(running.cp.uploads) >= 1
    assert all(u == running.cp.uploads[0] for u in running.cp.uploads)
    # The old value must not be reported after the new one
    values = [v for k, v in running.mqtt.history if k == 'target_temp_room']
    assert values == sorted(values, reverse=True)


def test_change_at_the_panel(running):
    running.cp.set_panel(room=24.5, mode='high')
    running.mqtt.wait(target_temp_room='24.5', heating_mode='high')
    assert running.cp.requests == 0


def test_set_clock(running):
    """Uses the time zone of the configuration file"""
    running.cp.reports.append((0, ID_CLOCK))
    running.mqtt.wait(clock='20:29', clock_mode='24h')
    before = time.gmtime()
    running.mqtt.set('clock', 'now')
    until(lambda: running.cp.clock_uploads)
    hour, minute, _ = running.cp.clock_uploads[0]
    deviation = (hour * 60 + minute - before.tm_hour * 60 - before.tm_min) % 1440
    assert deviation in (330, 331), 'India: 5:30 h, no daylight saving time'
    running.cp.reports.append((0, ID_CLOCK))
    running.mqtt.wait(clock=f'{hour:02}:{minute:02}')


def test_invalid_clock_configuration(system):
    with open(system.config) as f:
        config = f.read().replace('Asia/Kolkata\nsync = 0', 'Asia/Atlantis\nsync = 1')
    with open(system.config, 'w') as f:
        f.write(config)
    system.start_broker()
    system.start_service()
    system.client().wait(alive='ON', target_temp_room='21.0')
    assert 'Unknown time zone: Asia/Atlantis' in open(system.log('main')).read()


def test_configuration_without_clock(system):
    """Existing configuration files don't contain this section"""
    with open(system.config) as f:
        config = f.read()
    with open(system.config, 'w') as f:
        f.write(config.replace('[clock]\ntime_zone = Asia/Kolkata\nsync = 0\n', ''))
    system.start_broker()
    system.start_service()
    system.client().wait(alive='ON', target_temp_room='21.0')
    assert 'ERROR' not in open(system.log('main')).read()


def test_invalid_commands_do_not_stop_the_service(running):
    for key, value in (('target_temp_room', 'x'), ('target_temp_room', b'\xff\xfe'), ('unknown', '1'), ('a/b/c', '1'), ('', '1'), ('alive', 'ON')):
        running.mqtt.set(key, value)
    running.mqtt.set('target_temp_water', '60')
    running.mqtt.wait(target_temp_water='60.0')
    assert open(running.log('main')).read().count('Command failed') == 6


def test_own_topic(system):
    system.configure(topic='caravan')
    system.start_broker()
    system.start_service()
    client, default = system.client(topic='caravan'), system.client()
    client.wait(alive='ON', target_temp_room='21.0')
    default.set('target_temp_room', '25')
    client.set('target_temp_room', '18')
    client.wait(target_temp_room='18.0')
    assert default.values == {} and system.cp.heater['room'] == 18


def test_login(system):
    hasher = pytest.importorskip('argon2').PasswordHasher(time_cost=1, memory_cost=1024)
    with open(os.path.join(system.dir, 'passwords'), 'w') as f:
        f.write(f"truma:{hasher.hash('p%ss w=rd')}\n")
    # Percent signs have to be doubled within the configuration file
    system.configure(user='truma', password='p%%ss w=rd')
    system.start_broker(os.path.join(system.dir, 'passwords'))
    system.start_service()
    stranger = system.client(user='truma', password='wrong')
    client = system.client(user='truma', password='p%ss w=rd')
    client.wait(alive='ON', target_temp_room='21.0')
    assert stranger.values == {}, 'the broker accepts any password'


def test_broker_started_later(system):
    """As may happen upon boot"""
    system.start_service()
    time.sleep(3)
    system.start_broker()
    client = system.client()
    client.wait(alive='ON', target_temp_room='21.0', heating_mode='eco')
    client.set('target_temp_room', '18')
    client.wait(target_temp_room='18.0')
    # Several attempts, but only a single message
    assert open(system.log('main')).read().count('MQTT connection failed') == 1


def test_broker_restarted(running):
    """The broker forgets the retained values, thus they must be published again without waiting for the next report"""
    running.mqtt.wait(error_code='0', energy_mix='gas')
    running.regular_reports = False
    time.sleep(1)
    running.stop_broker()
    running.start_broker()
    client = running.client()
    client.wait(alive='ON', target_temp_room='21.0', heating_mode='eco', energy_mix='gas', error_code='0')
    assert 'clock' not in client.values, 'never received'


def test_changes_while_the_broker_is_stopped(running):
    running.stop_broker()
    running.cp.set_panel(room=17.0)
    running.start_broker()
    client = running.client()
    client.wait(alive='ON', target_temp_room='17.0')
    client.set('target_temp_room', '20')
    client.wait(target_temp_room='20.0')


def test_last_will(running):
    running.stop('main', signal.SIGKILL)
    running.mqtt.wait(alive='OFF')
    late = running.client()
    late.wait(5, alive='OFF', target_temp_room='21.0')


def test_service_restarted(running):
    """Nothing must be sent to the heater, no matter which settings have been changed meanwhile"""
    running.stop('main')
    running.mqtt.wait(alive='OFF')
    running.cp.heater.update(room=16.0, mode='high')
    running.start_service()
    running.mqtt.wait(30, alive='ON', target_temp_room='16.0', heating_mode='high')
    assert running.cp.uploads == []


def test_cp_plus_disconnected(running):
    running.cp.online = False
    running.mqtt.wait(alive='OFF')
    running.mqtt.set('target_temp_room', '18')
    time.sleep(1)
    assert running.cp.uploads == []
    running.cp.online = True
    running.mqtt.wait(alive='ON', target_temp_room='18.0')


def test_value_files(system):
    """Outdated files are deleted, as there are scripts which use them"""
    os.mkdir(system.values)
    read = lambda name: open(os.path.join(system.values, name)).read()
    for name in ('target_temp_room', 'current_temp_room', 'other'):
        with open(os.path.join(system.values, name), 'w') as f:
            f.write('old\n')
    system.cp.online = False
    system.start_broker()
    system.start_service()
    until(lambda: not os.path.exists(os.path.join(system.values, 'target_temp_room')))
    assert not os.path.exists(os.path.join(system.values, 'current_temp_room')) and read('other') == 'old\n'
    system.cp.online = True
    until(lambda: os.path.exists(os.path.join(system.values, 'target_temp_room')))
    until(lambda: read('target_temp_room') == '21.0\n' and read('alive') == 'ON\n')

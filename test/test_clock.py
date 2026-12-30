"""Setting the clock of the CP Plus by a command and automatically"""
import asyncio
import calendar
import logging
import os
import socket
import struct
import threading
import time

import pytest

from conftest import ROOT, fresh
from cp_plus import ID_CLOCK

if not os.path.exists(os.path.join(ROOT, 'src/clock.py')):
    pytest.skip('this version cannot set the clock', allow_module_level=True)


def start(box, clock=(20, 29, 0), **heater):
    box.start(**heater)
    box.cp.start_clock(box.clock.monotonic, *clock)
    assert box.cp.report(ID_CLOCK)
    box.publish()
    return box


def messages(caplog, text):
    return [r.levelname for r in caplog.records if text in r.getMessage()]


# ---- By a command

@pytest.mark.parametrize('value, sent, shown', [
    ('22:30', (22, 30, 0), '22:31'), ('7:05:42', (7, 5, 42), '07:06'), ('00:00', (0, 0, 0), '00:01'), ('23:59:20', (23, 59, 20), '00:00')])
def test_set_time(box, caplog, value, sent, shown):
    """Confirmed by the next report upon the change of the minute"""
    start(box, room=24, water=60)
    with caplog.at_level(logging.INFO):
        box.set('clock', value)
        box.run(66)
    assert box.cp.clock_uploads == [sent], 'must be sent exactly once'
    assert box.status['clock'] == shown and messages(caplog, 'Clock set') == ['INFO']
    assert box.cp.uploads == [] and box.cp.heater['room'] == 24, 'the heater must not be affected'
    box.run(600)
    assert len(box.cp.clock_uploads) == 1


def test_set_current_time(box):
    """The time is determined when it is sent, not when the command is received"""
    start(box)
    box.app.local_time = lambda: time.gmtime(box.clock.now)
    box.set('clock', 'now')
    received = box.clock.now
    box.run(20)
    (h, m, s), = box.cp.clock_uploads
    sent = h * 3600 + m * 60 + s
    assert 0.5 < sent - received % 86400 < 10


def test_display_mode_is_preserved(box):
    """The simulated CP Plus complains if the mode is changed"""
    box.cp.clock_mode = 1
    start(box)
    assert box.status['clock_mode'] == '12h'
    box.set('clock', '15:00')
    box.run(20)
    assert box.cp.clock_uploads == [(15, 0, 0)]


def test_waits_for_the_first_clock_report(box):
    box.start()
    box.set('clock', '15:00')
    box.run(30)
    assert box.cp.clock_uploads == []
    box.cp.report(ID_CLOCK)
    box.run(10)
    assert box.cp.clock_uploads == [(15, 0, 0)]


@pytest.mark.parametrize('first', ['clock', 'heater'])
def test_together_with_a_heater_command(box, first):
    start(box)
    if first == 'clock':
        box.set('clock', '15:00')
    box.set('target_temp_room', 18)
    if first == 'heater':
        box.set('clock', '15:00')
    box.run(80)
    assert box.cp.clock_uploads == [(15, 0, 0)] and [u['room'] for u in box.cp.uploads] == [18, 18]
    assert (box.status['clock'], box.status['target_temp_room']) == ('15:01', '18.0')


@pytest.mark.parametrize('cycles', range(10))
def test_heater_command_at_any_moment(box, cycles):
    start(box)
    box.set('clock', '15:00')
    box.cp.cycle(cycles)
    box.set('target_temp_room', 18)
    box.run(30)
    assert box.cp.clock_uploads == [(15, 0, 0)] and box.cp.heater['room'] == 18


def test_not_accepted(box, caplog):
    start(box)
    box.cp.behavior = 'ignore'
    with caplog.at_level(logging.INFO):
        box.set('clock', '15:00')
        box.run(66)
    assert len(box.cp.clock_uploads) == 1 and box.status['clock'] == '20:30'
    assert messages(caplog, 'did not accept the time') == ['WARNING'] and messages(caplog, 'Clock set') == []


@pytest.mark.parametrize('value', ['', '24:00', '12:60', '12', '12:00:60', '1200', 'NOW', '-1:00', '12:0x', '１2:00', b'\xff'])
def test_invalid_time(box, caplog, value):
    start(box)
    with caplog.at_level(logging.INFO):
        box.set('clock', value)
    assert messages(caplog, 'Command failed') == ['ERROR']
    box.run(20)
    assert box.cp.requests == 0


@pytest.mark.parametrize('key', ['clock_mode', 'timer_active', 'timer_start_hours'])
def test_read_only(box, caplog, key):
    start(box)
    box.set(key, '1')
    assert messages(caplog, 'Command failed') == ['ERROR'] and box.cp.requests == 0


# ---- Local time

clock, = fresh('clock')


def test_time_zone(monkeypatch):
    """Including daylight saving time, the time zone of the process must not change"""
    now, before = clock.local_clock('Europe/Berlin'), time.localtime().tm_zone
    real = time.localtime
    for utc, expected in (((2027, 1, 15, 12, 0), (13, 0)), ((2027, 7, 15, 12, 0), (14, 0)),
                          ((2027, 3, 28, 0, 59), (1, 59)), ((2027, 3, 28, 1, 0), (3, 0))):
        monkeypatch.setattr(clock.time, 'localtime', lambda: real(calendar.timegm((*utc, 0, 0, 0))))
        assert now()[3:5] == expected
    monkeypatch.undo()
    assert time.localtime().tm_zone == before
    with pytest.raises(ValueError):
        clock.local_clock('Europe/Atlantis')


def test_victron_time_zone(monkeypatch, tmp_path):
    """The format has been taken from Venus OS v3.87"""
    settings = tmp_path / 'settings.xml'
    monkeypatch.setattr(clock, 'VICTRON_SETTINGS', str(settings))

    def select(zone):
        settings.write_text('<Settings><System><Units/>\n    <TimeZone type="s" default="/UTC" silent="False">'
                            f'{zone}</TimeZone>\n<TimeZoneX type="s">Asia/Tokyo</TimeZoneX></System></Settings>')
        os.utime(settings, ns=(select.count, select.count))
        select.count += 1
    select.count = 1
    get, now, fixed = clock.VictronSetting('TimeZone'), clock.local_clock(''), clock.local_clock('Asia/Kolkata')
    assert get() is None and now().tm_zone == time.localtime().tm_zone, 'other systems'
    select('Europe/Berlin')
    assert get() == 'Europe/Berlin' and now().tm_zone in ('CET', 'CEST')
    select('Europe/London')
    assert now().tm_zone in ('GMT', 'BST'), 'takes effect without a restart'
    assert fixed().tm_zone == 'IST', 'the configuration file has priority'
    select('/UTC')
    assert now().tm_zone == 'UTC'
    select('Europe/Atlantis')
    with pytest.raises(ValueError):
        now()
    settings.write_text('damaged')
    with pytest.raises(ValueError):
        now()


def test_time_difference():
    assert [clock.time_difference(*x) for x in ((10, 5), (5, 10), (86399, 0), (0, 86399), (43200, 0))] == [5, -5, -1, 1, -43200]


# ---- NTP

@pytest.fixture
def ntp():
    """Simulated server, the answer can be changed"""
    class Server:
        offset, stratum = 0, 2
    server = Server()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(('127.0.0.1', 0))
    server.address = s.getsockname()

    def run():
        while True:
            try:
                data, address = s.recvfrom(100)
            except OSError:
                return
            assert len(data) == 48 and data[0] == 0x1b
            now = time.time() + server.offset + 2208988800
            s.sendto(bytes([0x1c, server.stratum]) + bytes(38) + struct.pack('!II', int(now), int(now % 1 * 2**32)), address)
    threading.Thread(target=run, daemon=True).start()
    yield server
    s.close()


def test_ntp(ntp):
    assert abs(clock.ntp_offset(ntp.address)) < 0.5
    ntp.offset = 3600
    assert abs(clock.ntp_offset(ntp.address) - 3600) < 0.5
    ntp.stratum = 0     # Not synchronized
    with pytest.raises(OSError):
        clock.ntp_offset(ntp.address)


# ---- Automatic correction

class Sync:
    def __init__(self, box, monkeypatch):
        self.box, self.offset, self.queries = box, 0, 0
        self.clock = fresh('clock')[0]
        self.clock.time = type('T', (), {'monotonic': staticmethod(box.clock.monotonic)})
        self.clock.ntp_offset = self.query
        self.noon = box.clock.now

        def now():
            days, seconds = divmod(int(12 * 3600 + box.clock.now - self.noon), 86400)
            return time.struct_time((2027, 1, 1 + days, seconds // 3600, seconds // 60 % 60, seconds % 60, 0, 1 + days, 0))
        box.app.local_time = now
        self.sync = self.clock.ClockSync(box.app, now, 'server')

    def query(self, server):
        self.queries += 1
        if isinstance(self.offset, Exception):
            raise self.offset
        return self.offset

    def run(self, minutes):
        for _ in range(minutes * 2):
            self.box.run(30)
            self.check()
        self.box.run(20)

    def check(self):
        """Same as ClockSync.run()"""
        try:
            asyncio.run(self.sync.check())
        except Exception as e:
            self.failure = str(e)

    def deviate(self, seconds):
        """Set the clock of the CP Plus manually"""
        value = int(12 * 3600 + self.box.clock.now - self.noon + seconds) % 86400
        self.box.cp.start_clock(self.box.clock.monotonic, value // 3600, value // 60 % 60, value % 60)

    def deviation(self):
        value = self.box.cp.seconds() - 12 * 3600 - (self.box.clock.now - self.noon)
        return (value + 43200) % 86400 - 43200


@pytest.fixture
def sync(box, monkeypatch):
    return Sync(start(box, (12, 0, 0)), monkeypatch)


@pytest.mark.parametrize('deviation, is_set', [
    (0, False), (25, False), (-25, False), (35, True), (-35, True), (59, True), (-60, True), (3600, True), (-3600, True), (40000, True)])
def test_automatic_correction(sync, deviation, is_set):
    sync.deviate(deviation)
    sync.run(5)
    assert len(sync.box.cp.clock_uploads) == int(is_set)
    assert sync.queries == int(is_set), 'the server is only asked before setting the clock'
    assert abs(sync.deviation() - (0 if is_set else deviation)) < 5


@pytest.mark.parametrize('start', range(0, 60, 7))
def test_no_false_alarm(sync, start):
    """Independently of the second at which the service is started"""
    sync.box.run(start)
    sync.run(10)
    assert sync.queries == 0


def test_around_midnight(sync):
    sync.noon -= 12 * 3600 - 90     # 23:58:30
    sync.deviate(-20)
    sync.box.run(66)                # Until the next report
    sync.run(4)
    assert sync.queries == 0
    sync.deviate(-40)
    sync.run(2)
    assert len(sync.box.cp.clock_uploads) == 1 and abs(sync.deviation()) < 5


def test_drift(sync):
    """A clock losing 20 s per hour is corrected every two hours"""
    sync.box.cp.rate = 1 - 20 / 3600
    sync.deviate(0)
    worst = 0
    for _ in range(24):
        sync.run(20)
        worst = max(worst, abs(sync.deviation()))
    assert 3 <= len(sync.box.cp.clock_uploads) <= 6 and worst < 45


def at(sync, hour, minute, deviation=0):
    """Continue at this time of day"""
    sync.noon -= (hour - 12) * 3600 + minute * 60
    sync.deviate(deviation)
    sync.box.run(66)                # Until the next report


@pytest.mark.parametrize('deviation', [0, 10, -10])
def test_nightly_correction(sync, deviation):
    """Once per night, regardless of the deviation"""
    at(sync, 3, 20, deviation)
    sync.run(8)
    assert sync.box.cp.clock_uploads == [], 'not before 3:30'
    sync.run(5)
    assert len(sync.box.cp.clock_uploads) == 1 and abs(sync.deviation()) < 5
    sync.run(90)
    assert len(sync.box.cp.clock_uploads) == 1
    sync.noon -= 22 * 3600 + 30 * 60    # Next night
    sync.deviate(deviation)
    sync.run(75)
    assert len(sync.box.cp.clock_uploads) == 2 and abs(sync.deviation()) < 5


def test_nightly_correction_without_internet(sync):
    """Repeated until the connection is back, but not during the day"""
    at(sync, 3, 25, 10)
    sync.offset = OSError('no route')
    sync.run(20)
    assert sync.box.cp.clock_uploads == [] and sync.queries > 1
    sync.offset = 0
    sync.run(2)
    assert len(sync.box.cp.clock_uploads) == 1


def test_no_nightly_correction_during_the_day(sync):
    """E.g. if the service is started after the period"""
    at(sync, 4, 31, 10)
    sync.run(60)
    assert sync.queries == 0


def test_nightly_correction_not_accepted(sync):
    at(sync, 3, 25, 10)
    sync.box.cp.behavior = 'ignore'
    sync.run(120)
    assert len(sync.box.cp.clock_uploads) == 1


def test_wrong_system_time(sync):
    """After booting without an internet connection"""
    sync.deviate(10000)
    sync.offset = 7200
    sync.run(5)
    assert sync.box.cp.clock_uploads == [] and 'system time' in sync.failure
    sync.offset = 6
    sync.run(2)
    assert sync.box.cp.clock_uploads == []
    sync.offset = 0
    sync.run(2)
    assert len(sync.box.cp.clock_uploads) == 1 and abs(sync.deviation()) < 5


def test_no_internet_connection(sync):
    sync.deviate(10000)
    sync.offset = OSError('no route')
    sync.run(5)
    assert sync.box.cp.clock_uploads == []


def test_not_repeated_if_not_accepted(sync):
    sync.deviate(10000)
    sync.box.cp.behavior = 'ignore'
    sync.run(50)
    assert len(sync.box.cp.clock_uploads) == 1
    sync.run(20)
    assert len(sync.box.cp.clock_uploads) == 2, 'next attempt after one hour'


def test_time_zone_changed_repeatedly(sync):
    """Each change takes effect shortly, regardless of the preceding ones"""
    for hours in (1, -1, 1, 0):
        sync.noon -= hours * 3600
        sync.run(2)
        assert abs(sync.deviation()) < 5
        sync.run(1)
    assert len(sync.box.cp.clock_uploads) == 3


@pytest.mark.parametrize('delay', range(0, 130, 10))
def test_time_zone_changed_twice(sync, delay):
    """The second change used to be ignored for one hour if it followed right after the confirmation"""
    sync.noon -= 3600
    sync.box.run(30)
    sync.check()
    assert len(sync.box.cp.clock_uploads) == 0 or abs(sync.deviation()) < 5
    for _ in range(delay // 10):
        sync.box.run(10)
    sync.noon += 4 * 3600
    sync.run(4)
    assert abs(sync.deviation()) < 5


def test_outdated_report(sync):
    """E.g. the CP Plus has been turned off"""
    sync.deviate(10000)
    sync.box.cp.report(ID_CLOCK)
    sync.box.cp.online = False
    sync.box.run(300)
    asyncio.run(sync.sync.check())
    assert sync.queries == 0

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


def start(box, **heater):
    box.start(**heater)
    assert box.cp.report(ID_CLOCK)
    box.publish()
    return box


def messages(caplog, text):
    return [r.levelname for r in caplog.records if text in r.getMessage()]


# ---- By a command

@pytest.mark.parametrize('value, sent, shown', [
    ('22:30', (22, 30, 0), '22:30'), ('7:05:42', (7, 5, 42), '07:05'), ('00:00', (0, 0, 0), '00:00'), ('23:59:59', (23, 59, 59), '23:59')])
def test_set_time(box, caplog, value, sent, shown):
    start(box, room=24, water=60)
    with caplog.at_level(logging.INFO):
        box.set('clock', value)
        box.run(20)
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
    box.run(30)
    assert box.cp.clock_uploads == [(15, 0, 0)] and [u['room'] for u in box.cp.uploads] == [18, 18]
    assert (box.status['clock'], box.status['target_temp_room']) == ('15:00', '18.0')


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
        box.run(60)
    assert len(box.cp.clock_uploads) == 1 and box.status['clock'] == '20:29'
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


def test_minute_difference():
    assert [clock.minute_difference(*x) for x in ((10, 5), (5, 10), (1439, 0), (0, 1439), (720, 0))] == [5, -5, -1, 1, -720]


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
            s.sendto(bytes([0x1c, server.stratum]) + bytes(38) + struct.pack('!II', int(time.time() + server.offset) + 2208988800, 0), address)
    threading.Thread(target=run, daemon=True).start()
    yield server
    s.close()


def test_ntp(ntp):
    assert abs(clock.ntp_offset(ntp.address)) < 2
    ntp.offset = 3600
    assert abs(clock.ntp_offset(ntp.address) - 3600) < 2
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
        self.local = (12, 0)
        now = lambda: time.struct_time((2027, 1, 1, *self.local, 0, 0, 1, 0))
        box.app.local_time = now
        self.sync = self.clock.ClockSync(box.app, now, 'server')

    def query(self, server):
        self.queries += 1
        if isinstance(self.offset, Exception):
            raise self.offset
        return self.offset

    def run(self, minutes):
        """Same as ClockSync.run(), the CP Plus reports its clock every minute"""
        async def check():
            try:
                await self.sync.check()
            except Exception as e:
                self.failure = str(e)
        for _ in range(minutes):
            self.box.cp.report(ID_CLOCK)
            for _ in range(2):
                self.box.run(30)
                asyncio.run(check())
        self.box.run(20)


@pytest.fixture
def sync(box, monkeypatch):
    return Sync(start(box), monkeypatch)


@pytest.mark.parametrize('shown, is_set', [
    ((12, 0), False), ((12, 1), False), ((11, 59), False), ((12, 4), True), ((11, 56), True), ((13, 0), True), ((0, 0), True)])
def test_automatic_correction(sync, shown, is_set):
    sync.box.cp.time = shown
    sync.run(5)
    assert sync.box.cp.clock_uploads == ([(12, 0, 0)] if is_set else [])
    assert sync.queries == int(is_set), 'the server is only asked before setting the clock'


def test_around_midnight(sync):
    sync.local, sync.box.cp.time = (0, 0), (23, 59)
    sync.run(3)
    assert sync.box.cp.clock_uploads == []


def test_wrong_system_time(sync):
    """After booting without an internet connection"""
    sync.box.cp.time, sync.offset = (15, 0), 7200
    sync.run(5)
    assert sync.box.cp.clock_uploads == [] and 'system time' in sync.failure
    sync.offset = 0
    sync.run(2)
    assert sync.box.cp.clock_uploads == [(12, 0, 0)]


def test_no_internet_connection(sync):
    sync.box.cp.time, sync.offset = (15, 0), OSError('no route')
    sync.run(5)
    assert sync.box.cp.clock_uploads == []


def test_not_repeated_if_not_accepted(sync):
    sync.box.cp.time, sync.box.cp.behavior = (15, 0), 'ignore'
    sync.run(50)
    assert len(sync.box.cp.clock_uploads) == 1
    sync.run(20)
    assert len(sync.box.cp.clock_uploads) == 2, 'next attempt after one hour'


def test_outdated_report(sync):
    """E.g. the CP Plus has been turned off"""
    sync.box.cp.time = (15, 0)
    sync.box.cp.report(ID_CLOCK)
    sync.box.cp.online = False
    sync.box.run(300)
    asyncio.run(sync.sync.check())
    assert sync.queries == 0

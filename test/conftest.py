"""Common parts of the tests, see README.md in this directory"""
import asyncio
import importlib
import logging
import os
import signal
import sys
import types

import pytest

TEST = os.path.dirname(os.path.abspath(__file__))
# Allows testing another version, e.g. in order to verify that the tests detect an old bug
ROOT = os.path.abspath(os.environ.get('INETBOX_ROOT', os.path.join(TEST, '..')))
sys.dont_write_bytecode = True
sys.path[:0] = [TEST, os.path.join(ROOT, 'src'), os.path.join(ROOT, 'lib')]

from cp_plus import SLOT_TIME, CpPlus  # noqa: E402

TIME_LIMIT = 90  # Seconds per test, a blocked service must not block the tests


@pytest.fixture(autouse=True)
def time_limit(request):
    def expired(*_):
        pytest.fail('time limit exceeded, the service is probably blocked', pytrace=False)
    marker = request.node.get_closest_marker('time_limit')
    signal.signal(signal.SIGALRM, expired)
    signal.alarm(marker.args[0] if marker else TIME_LIMIT)
    yield
    signal.alarm(0)


class Clock:
    """Virtual time, thus waiting takes no time"""
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    time = monotonic


class FakeSerial:
    """Serial port with virtual time. Reading more bytes than available waits for the timeout."""
    def __init__(self, clock):
        self.clock, self.timeout = clock, 3
        self.received, self.sent = bytearray(), bytearray()
        self.longest_wait = 0

    @property
    def in_waiting(self):
        return len(self.received)

    def read(self, size=1):
        data = bytes(self.received[:size])
        del self.received[:size]
        if len(data) < size:
            wait = 1e9 if self.timeout is None else self.timeout
            self.longest_wait = max(self.longest_wait, wait)
            self.clock.now += wait
        return data

    def write(self, data):
        self.sent += data
        return len(data)

    def flush(self):
        pass


def fresh(*names):
    """Import modules again, since they keep their state in class attributes"""
    for name in ('main', 'lin', 'inetboxapp', 'clock','conversions', 'tools', 'connect', 'mqtt_async2'):
        sys.modules.pop(name, None)
    return [importlib.import_module(name) for name in names]


class Pins:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class Box:
    """inetbox2mqtt without the MQTT connection, connected to a simulated CP Plus"""
    def __init__(self):
        self.clock = Clock()
        self.main, self.lin_module, self.app_module = fresh('main', 'lin', 'inetboxapp')
        for module in (self.lin_module, self.app_module):
            module.time = types.SimpleNamespace(monotonic=self.clock.monotonic, time=self.clock.time, sleep=self.wait)
        self.serial = FakeSerial(self.clock)
        self.lin    = self.lin_module.Lin(self.serial, Pins(), False, False)
        self.app    = self.lin.app
        self.main.lin        = self.lin
        self.main.SET_PREFIX = 'service/truma/set/'
        self.status = {}       # Last published values
        self.history = []      # All published values
        self.cp     = CpPlus(self)

    # ---- Bus of the simulated CP Plus

    def wait(self, seconds):
        self.clock.now += seconds
        self.pump()

    def pump(self):
        while True:
            coroutine = self.lin.loop_serial()
            try:
                coroutine.send(None)
            except StopIteration:
                pass
            coroutine.close()
            if not self.serial.in_waiting:
                break

    def exchange(self, data, duration=SLOT_TIME):
        self.serial.received += data
        self.clock.now += duration
        self.pump()
        answer = bytes(self.serial.sent)
        self.serial.sent.clear()
        return answer

    # ---- MQTT

    def set(self, key, value, topic=None):
        """Command received via MQTT"""
        value = value if isinstance(value, bytes) else str(value).encode()
        asyncio.run(self.main.callback((topic or 'service/truma/set/' + key).encode(), value, False, 1))

    def publish(self):
        """Values which would be published now"""
        new = self.app.get_all(True)
        self.status.update(new)
        self.history += new.items()
        return new

    # ---- Combined steps

    def start(self, **heater):
        """Until the first status report has been received and published"""
        self.cp.heater.update(heater)
        self.cp.cycle(2)
        assert self.cp.report()
        self.publish()
        self.history.clear()
        return self

    def run(self, seconds):
        """Regular operation, publish the changed values every 10 s"""
        end, due = self.clock.now + seconds, self.clock.now + 10
        while self.clock.now < end:
            self.cp.cycle()
            if self.clock.now >= due:
                self.publish()
                due += 10
        self.publish()


@pytest.fixture
def box():
    logging.disable(logging.NOTSET)
    box = Box()
    yield box
    assert box.cp.errors == [], 'protocol violations'

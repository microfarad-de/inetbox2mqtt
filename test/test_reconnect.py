"""Reconnection of the MQTT library after different kinds of failures, using a minimal broker

Can also be called directly without pytest, e.g. on Venus OS: python3 test_reconnect.py
"""
import asyncio
import logging
import os
import socket
import struct
import sys

try:
    import pytest
    from conftest import fresh
    xfail = lambda reason: pytest.mark.xfail(strict=True, reason=reason)
except ImportError:  # Called directly
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../lib'))
    fresh = lambda name: [__import__(name)]
    xfail = lambda reason: lambda function: function


class Broker:
    """Accepts connections, answers pings and can fail in different ways"""
    def __init__(self):
        self.connections, self.writers, self.silent, self.pings = 0, [], False, 0

    async def handle(self, reader, writer):
        self.connections += 1
        self.writers.append(writer)
        try:
            while True:
                kind, length = await reader.readexactly(2)
                await reader.readexactly(length)
                if self.silent:
                    continue
                if kind == 0x10:
                    writer.write(b'\x20\x02\x00\x00')
                elif kind == 0xc0:
                    self.pings += 1
                    writer.write(b'\xd0\x00')
                elif kind == 0xe0:
                    break
        except (asyncio.IncompleteReadError, OSError):
            pass
        writer.close()

    def fail(self, how):
        if how == 'silent':
            self.silent = True
        elif how == 'close':
            self.writers[-1].close()
        elif how == 'reset':
            self.writers[-1].get_extra_info('socket').setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
            self.writers[-1].transport.abort()


async def reconnects(how, timeout):
    """Return whether the client connects again after a failure"""
    mqtt, = fresh('mqtt_async2')
    broker = Broker()
    server = await asyncio.start_server(broker.handle, '127.0.0.1', 0)
    config = mqtt.MQTTConfig()
    config.server, config.port = server.sockets[0].getsockname()
    config.response_time = 1
    client = mqtt.MQTTClient(config)
    await client.connect()
    await asyncio.sleep(0.5)
    before = broker.connections
    broker.fail(how)
    for _ in range(timeout * 10):
        await asyncio.sleep(0.1)
        broker.silent = broker.silent and broker.connections == before
        if broker.connections > before:
            return True
    return False


def run(how, timeout=6):
    logging.getLogger('asyncio').setLevel(logging.CRITICAL)
    return asyncio.run(reconnects(how, timeout))


def test_connection_closed():
    """The broker has been stopped properly"""
    assert run('close')


@xfail(reason='mqtt_async2.py: disconnect() fails if the connection has been reset, thus it never connects again')
def test_connection_reset():
    """The broker has crashed"""
    assert run('reset')


@xfail(reason='mqtt_async2.py: isconnected() returns nothing, thus no pings are sent')
def test_no_answer():
    """E.g. the network connection has been lost, only detected by means of pings"""
    assert run('silent')


if __name__ == '__main__':
    print('Python', sys.version.split()[0])
    for how in ('close', 'reset', 'silent'):
        print(f'{how}: connects again: {run(how)}')

"""MQTT broker for the tests. Call: broker.py <port> [<password file>]"""
import asyncio
import logging
import sys

from amqtt.broker import Broker

logging.basicConfig(level=logging.WARNING)
auth = {'allow-anonymous': len(sys.argv) < 3}
plugins = ['auth_anonymous']
if len(sys.argv) > 2:
    auth['password-file'] = sys.argv[2]
    plugins = ['auth_file']
auth['plugins'] = plugins
config = {'listeners': {'default': {'type': 'tcp', 'bind': f'127.0.0.1:{sys.argv[1]}'}}, 'auth': auth,
          'topic-check': {'enabled': False}}


async def run():
    broker = Broker(config)
    await broker.start()
    await asyncio.Event().wait()

asyncio.run(run())

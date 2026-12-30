"""Complete system: real programs, MQTT broker and simulated CP Plus on a virtual serial port"""
import os
import pty
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import tty

import paho.mqtt.client as mqtt

import cp_plus

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tools')
CONFIG = """[mqtt]
server   = 127.0.0.1
port     = {port}
user     = {user}
password = {password}
topic    = {topic}
[serial]
device = {device}
[clock]
time_zone = Asia/Kolkata
sync = 0
[gui]
switch_instance = 40
indoor_instance = 30
water_instance  = 31
[logging]
lin_debug  = 0
inet_debug = 0
mqtt_debug = 0
"""


def until(condition, timeout=15, what=''):
    """Wait until the condition is met, return its value"""
    end = time.time() + timeout
    while True:
        value = condition()
        if value:
            return value
        assert time.time() < end, f'timeout: {what or condition}'
        time.sleep(0.02)


class Port:
    """Virtual serial port, side of the CP Plus"""
    def __init__(self):
        self.master, self.slave = pty.openpty()
        tty.setraw(self.master)
        tty.setraw(self.slave)
        self.name = os.ttyname(self.slave)

    def exchange(self, data, duration=None):
        os.write(self.master, data)
        # A quick answer is only relevant for these, wait longer in case of a busy computer
        wait = {bytes.fromhex(cp_plus.POLL): 2, bytes.fromhex(cp_plus.RESPONSE): 0.5}.get(bytes(data), 0)
        answer = b''
        while len(answer) < 9 and select.select([self.master], [], [], wait if not answer else 0.5)[0]:
            answer += os.read(self.master, 9 - len(answer))
        return answer

    def wait(self, seconds):
        time.sleep(seconds)


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class Proxy:
    """TCP connection between the programs under test and the broker, allows to interrupt it in a defined way"""
    def __init__(self, broker_port):
        self.broker_port, self.port = broker_port, free_port()
        self.listening, self.thread, self.connections = False, None, []

    def open(self):
        listener = socket.create_server(('127.0.0.1', self.port))
        listener.settimeout(0.05)   # Only Linux allows interrupting accept() from another thread
        self.listening = True
        self.thread = threading.Thread(target=self.accept, args=(listener,), daemon=True)
        self.thread.start()

    def accept(self, listener):
        while self.listening:
            try:
                client = listener.accept()[0]
            except TimeoutError:
                continue
            try:
                broker = socket.create_connection(('127.0.0.1', self.broker_port))
            except OSError:
                client.close()      # The broker has been stopped in the meantime, e.g. at the end of a test
                continue
            self.connections.append((client, broker))
            for pair in ((client, broker), (broker, client)):
                threading.Thread(target=self.forward, args=pair, daemon=True).start()
        listener.close()

    @staticmethod
    def forward(source, target):
        try:
            while data := source.recv(4096):
                target.sendall(data)
        except OSError:
            pass    # Reset, e.g. because the program has been killed
        try:
            target.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def stop_listening(self):
        self.listening = False
        if self.thread:
            self.thread.join(10)

    def close(self):
        """Refuse new connections and close the existing ones properly
        Killing the broker would sometimes cause a reset instead, see test_reconnect.py"""
        self.stop_listening()
        for client, _ in self.connections:
            try:
                client.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        time.sleep(0.3)
        for client, broker in self.connections:
            client.close()
            broker.close()
        self.connections.clear()


class System:
    def __init__(self, directory):
        self.dir = str(directory)
        self.port  = free_port()
        self.proxy = Proxy(self.port)
        self.serial  = Port()
        self.cp      = cp_plus.CpPlus(self.serial)
        self.running, self.regular_reports = True, True
        self.paused, self.pause_done = False, threading.Event()
        self.thread = threading.Thread(target=self.run_cp, daemon=True)
        self.processes, self.clients = {}, []
        self.values  = os.path.join(self.dir, 'values')
        self.config  = os.path.join(self.dir, 'config')
        self.configure()

    def configure(self, user='', password='', topic=''):
        with open(self.config, 'w') as f:
            f.write(CONFIG.format(port=self.proxy.port,user=user, password=password, topic=topic, device=self.serial.name))

    def run_cp(self):
        """Faster than the real one. Frequent reports as after a change, otherwise there is one about every minute"""
        count = 0
        while self.running:
            if self.paused:
                self.pause_done.set()
                time.sleep(0.01)
                continue
            count += 1
            if count % 25 == 0 and self.regular_reports and not self.cp.reports and self.cp.behavior != 'silent':
                self.cp.reports.append((0, cp_plus.ID_HEATER))
            self.cp.cycle()
            time.sleep(0.005)

    # ---- Processes

    def start(self, name, *command, **env):
        log = open(self.log(name), 'a')
        self.processes[name] = subprocess.Popen([sys.executable, '-B', *command], stdout=log, stderr=log, env={**os.environ, **env})
        log.close()

    def stop(self, name, sig=signal.SIGTERM):
        if name == 'main' and self.thread.is_alive():
            # The simulated CP Plus would complain about missing answers
            self.pause_done.clear()
            self.paused = True
            self.pause_done.wait(10)
        process = self.processes.pop(name)
        process.send_signal(sig)
        process.wait(10)

    def log(self, name):
        return os.path.join(self.dir, name + '.log')

    def start_broker(self, *arguments):
        def is_ready():
            with socket.socket() as s:
                return s.connect_ex(('127.0.0.1', self.port)) == 0
        self.start('broker', os.path.join(TOOLS, 'broker.py'), str(self.port), *arguments)
        until(is_ready, what='broker')
        self.proxy.open()

    def stop_broker(self):
        self.proxy.close()
        self.stop('broker')

    def start_service(self):
        def starts():
            with open(self.log('main'), 'a+') as f:
                f.seek(0)
                return f.read().count('lin-loop is running')
        before = starts()
        self.start('main', os.path.join(TOOLS, 'run_main.py'), self.config, self.values)
        until(lambda: starts() > before, what='service')
        self.paused = False
        if not self.thread.is_alive():
            self.thread.start()

    def client(self, **options):
        client = Client(self.port, **options)
        self.clients.append(client)
        return client

    def close(self):
        self.running = False
        if self.thread.is_alive():
            self.thread.join(10)
        for client in self.clients:
            client.mqtt.disconnect()
            client.mqtt.loop_stop()
        for name in list(self.processes):
            self.stop(name, signal.SIGKILL)
        self.proxy.close()
        os.close(self.serial.master)
        os.close(self.serial.slave)


class Client:
    """MQTT client, stores all received values"""
    def __init__(self, port, topic='truma', user=None, password=None):
        self.topic = topic
        self.values, self.retained, self.history = {}, {}, []
        self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if user:
            self.mqtt.username_pw_set(user, password)
        self.mqtt.on_connect = lambda *_: self.mqtt.subscribe(f'service/{topic}/control_status/#', 1)
        self.mqtt.on_message = self.received
        self.mqtt.reconnect_delay_set(1, 1)
        self.mqtt.connect('127.0.0.1', port)
        self.mqtt.loop_start()

    def received(self, client, userdata, message):
        key, value = message.topic.rsplit('/', 1)[1], message.payload.decode()
        self.values[key], self.retained[key] = value, message.retain
        self.history.append((key, value))

    def set(self, key, value):
        self.mqtt.publish(f'service/{self.topic}/set/{key}', value, 1).wait_for_publish(5)

    def wait(self, timeout=15, **values):
        until(lambda: all(self.values.get(k) == v for k, v in values.items()), timeout, f'{values}, received: {self.values}')

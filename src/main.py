# MIT License
#
# Copyright (c) 2022  Dr. Magnus Christ (mc0110)
# Copyright (c) 2023  Dr. Magnus Christ (mc0110)
# Copyright (c) 2025  Karim Hraibi
#
# TRUMA-inetbox-simulation
#
# Credentials and MQTT-server-adress must be filled
# If the mqtt-server needs authentification, this can also filled
#
# The communication with the CPplus uses a FT232RL USB to serial converter
#
#
#
# Version: 3.0.0
#
# change_log:
# 0.8.2 HA_autoConfig für den status error_code, clock ergänzt
# 0.8.3 encrypted credentials, including duo_control, improve the MQTT-detection
# 0.8.4 Tested with RP pico w R2040 - only UART-definition must be changed
# 0.8.5 Added support for MPU6050 implementing a 2D-spiritlevel, added board-based autoconfig for UART,
#       added config variables for activating duoControl and spirit-level features
# 0.8.6 added board-based autoconfig for I2C bus definition
# 1.0.0 web-frontend implementation
# 1.0.1 using mqtt-commands for reboot, ota, OS-run
# 1.5.x chance browser behavior
# 2.0.x chance connect and integrate mqtt-logic
# 3.0.x Simplified version ported to CPython for running on a Venus OS enabled Raspberry Pi (by Karim Hraibi)
#

import os
import sys
import logging
import asyncio
from lin import Lin
from clock import ClockSync, local_clock
import serial as pyserial

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB_PATH = os.path.join(PROJECT_ROOT, "lib")
sys.path.insert(0, os.path.abspath(LIB_PATH))


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(name)s] %(levelname)s: %(message)s',
    stream=sys.stdout  # Direct logs to stdout
)

log = logging.getLogger(__name__)


# Global objects
connect = None
lin     = None
retained = set()  # Status keys which have been published as retained messages


# Release number
REL_NO = "3.0.0"


# Interval for publishing the changed values in seconds
UPDATE_INTERVAL = 10

# Delay before connecting to the MQTT broker in seconds, ensures a successful connection after boot
CONNECT_DELAY = 20

# Interval between the attempts to establish the first connection to the MQTT broker in seconds
CONNECT_INTERVAL = 5

# Directory containing the current values for use by other scripts
VALUE_DIR = "/tmp/truma"


# MQTT topic prefixes, set in run() according to the topic parameter in the configuration file
SET_PREFIX = ""
STA_PREFIX = ""



# Universal callback function for all subscriptions
async def callback(topic, msg, retained, qos):
    global connect

    log.debug(f"received: {topic}: {msg}")
    topic = topic.decode(errors="replace")
    msg = msg.decode(errors="replace")
    # Command received from broker
    if topic.startswith(SET_PREFIX):
        topic = topic[len(SET_PREFIX):]
        if topic in lin.app.status.keys():
            log.info("inet-key:"+str(topic)+" value:"+str(msg))
            try:
                lin.app.set_status(topic, msg)
            except Exception as e:
                log.error(f"Command failed: {topic}={msg!r}: {e}")
        else:
            log.error(f"Command failed: {topic}={msg!r}: unknown key")


# Initialze the subscripted topics
async def conn_callback(client):
    log.debug("Set subscription")
    # inetbox_set_commands
    await connect.client.subscribe(SET_PREFIX+"#", 1)
    # Publish the known values again, as the broker loses the retained messages upon restart
    for key in retained:
        if key == "alive" or lin.app.confirmed(key):
            lin.app.status[key][1] = True



# Write a key-value pair to a file in the tmp folder for use by other scripts
def write_to_file(key, value):
    os.makedirs(VALUE_DIR, exist_ok=True)
    file_path = os.path.join(VALUE_DIR, key)
    with open(file_path, 'w') as f:
        f.write(str(value) + '\n')



# Delete the files written by a previous run, as their values may be outdated
def delete_files():
    for key in lin.app.STATUS_CONVERSION_FUNCTIONS.keys():
        try:
            os.remove(os.path.join(VALUE_DIR, key))
        except FileNotFoundError:
            pass



# main publisher-loop
async def main():
    global connect

    log.debug("main-loop is running")

    i = 0
    wd = False
    while True:
        await asyncio.sleep(UPDATE_INTERVAL)
        s = lin.app.get_all(True)

        for key in s.keys():
            log.debug(f'publish {key}:{s[key]}')
            write_to_file(key, s[key])
            try:
                # Retain the status, such that new subscribers immediately receive the current values
                # Don't retain values which have been set via MQTT but never received from the CP Plus
                retain = key == "alive" or key in lin.app.received
                await connect.client.publish(STA_PREFIX+key, str(s[key]), retain=retain, qos=1)
                if retain:
                    retained.add(key)
            except:
                log.debug("Error in LIN status publishing")
        if lin.app.status["alive"][0]=="OFF":
            if not(wd):
                log.info("LIN disconnected!")
                #asyncio.create_task(lin.watchdog())
                wd = True
        else:
            if wd:
                log.info("LIN connected")
                wd = False

        i += 1
        if not(i % 6):
            i = 0
            lin.app.status["alive"][1] = True # publish alive-heartbeat every min


# major ctrl loop for inetbox-communication
async def lin_loop():
    global lin
    await asyncio.sleep(1) # Delay at begin
    log.info("lin-loop is running")
    while True:
        await lin.loop_serial()
        await lin.wait_for_data(1) # The timeout ensures that the alive status gets updated


# Establish the first connection to the MQTT broker, which might not be running yet
# Afterwards, the MQTT client restores the connection by itself
async def connect_mqtt():
    error = None
    while True:
        try:
            await connect.client.connect()
            return
        except OSError as e:
            if str(e) != error:
                error = str(e)
                log.warning(f"MQTT connection failed, trying again: {error}")
        await asyncio.sleep(CONNECT_INTERVAL)


# Read the configuration of the CP Plus clock, return the task for setting it automatically if enabled
# The section might be missing in existing configuration files
def init_clock():
    get = lambda key, default: connect.config.get("clock", key, fallback="").strip() or default
    try:
        lin.app.local_time = local_clock(get("time_zone", ""))
        if connect.config.getboolean("clock", "sync", fallback=False):
            log.info("The clock of the CP Plus is set automatically")
            return ClockSync(lin.app, lin.app.local_time, get("ntp_server", "pool.ntp.org"))
    except ValueError as e:
        log.error(f"Invalid clock configuration, not setting it automatically: {e}")
    return None


async def ctrl_loop():
    delete_files()

    a=asyncio.create_task(main())
    b=asyncio.create_task(lin_loop())
    clock_sync=init_clock()
    if clock_sync:
        d=asyncio.create_task(clock_sync.run())

    await asyncio.sleep(CONNECT_DELAY)
    c=asyncio.create_task(connect_mqtt())

    while True:
        await asyncio.sleep(10)
        if a.done():
            log.info("Restart main_loop")
            a=asyncio.create_task(main())
        if b.done():
            log.info("Restart lin_loop")
            b=asyncio.create_task(lin_loop())


def run(w, lin_debug=False, inet_debug=False, mqtt_debug=False):
    global SET_PREFIX
    global STA_PREFIX
    global connect
    global lin
    connect = w

    lin_debug  = connect.config.getboolean("logging", "lin_debug")
    inet_debug = connect.config.getboolean("logging", "inet_debug")
    mqtt_debug = connect.config.getboolean("logging", "mqtt_debug")

    if mqtt_debug:
        log.setLevel(logging.DEBUG)
        log.info("MQTT debug log enabled")

    log.info(f"HW-Check {w.platform_name}")

    port = connect.config["serial"]["device"]
    log.info(f"device = {port}")

    if port == "dummy":
        serial = pyserial.serial_for_url('loop://', baudrate=9600)
    else:
        serial = pyserial.Serial(
            port=port,
            baudrate=9600,
            bytesize=pyserial.EIGHTBITS,
            parity=pyserial.PARITY_NONE,
            stopbits=pyserial.STOPBITS_ONE,
            timeout=3
        )

    # Initialize the lin-object
    lin = Lin(serial, w.p, lin_debug, inet_debug)

    SET_PREFIX = f"service/{connect.topic_root}/set/"
    STA_PREFIX = f"service/{connect.topic_root}/control_status/"
    log.info(f"prefix: '{connect.topic_root}' set: '{SET_PREFIX}' status: '{STA_PREFIX}'")

    connect.set_proc(connect=conn_callback, subscript=callback)

    asyncio.run(ctrl_loop())


if __name__ == "__main__":

    import connect
    w = connect.Connect()
    w.rel_no = REL_NO
    w.connect()
    run(w)

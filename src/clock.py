# MIT License
#
# Copyright (c) 2026 Karim Hraibi
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

# Local time and automatic correction of the CP Plus clock

import asyncio
import logging
import os
import socket
import struct
import time

log = logging.getLogger(__name__)

ZONE_DIR = "/usr/share/zoneinfo"


# Return a function providing the local time, an empty time zone selects the one of the system
# The zoneinfo module is not available on Venus OS
def local_clock(time_zone):
    if not time_zone:
        return time.localtime
    if not os.path.isfile(os.path.join(ZONE_DIR, time_zone)):
        raise ValueError(f"Unknown time zone: {time_zone}")

    def now():
        # Only change the time zone temporarily, as it also affects the log
        previous = os.environ.get("TZ")
        os.environ["TZ"] = time_zone
        time.tzset()
        try:
            return time.localtime()
        finally:
            if previous is None:
                del os.environ["TZ"]
            else:
                os.environ["TZ"] = previous
            time.tzset()
    return now


# Difference between two times of day in minutes, -720 to 719
def minute_difference(a, b):
    return (a - b + 720) % 1440 - 720


# Ask an NTP server for the deviation of the system time in seconds
def ntp_offset(server, timeout=5):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.connect((server, 123) if isinstance(server, str) else server)
        s.send(b"\x1b" + 47 * b"\0")
        data = s.recv(48)
    seconds = struct.unpack("!I", data[40:44])[0] if len(data) == 48 else 0
    if not 1 <= data[1] <= 15 or not seconds:
        raise OSError("invalid answer")
    return seconds - 2208988800 - time.time()


# Sets the clock of the CP Plus if it deviates from the local time
class ClockSync:

    CHECK_INTERVAL = 30    # Seconds
    MIN_DEVIATION  = 2     # Minutes
    RETRY_TIME     = 3600  # Wait after an attempt in seconds, the CP Plus might not accept the time
    MAX_REPORT_AGE = 60    # Seconds
    MAX_OFFSET     = 30    # Maximum deviation of the system time in seconds

    def __init__(self, app, now, server):
        self.app, self.now, self.server = app, now, server
        self.next_attempt = 0
        self.error = None

    async def run(self):
        while True:
            await asyncio.sleep(self.CHECK_INTERVAL)
            try:
                await self.check()
            except Exception as e:
                # Only log an error if it is not the same as before
                if str(e) != self.error:
                    log.warning(f"Clock not checked: {e}")
                self.error = str(e)

    # Return the deviation of the CP Plus in minutes, None if unknown
    def deviation(self):
        value = self.app.received.get("clock")
        if value is None or time.monotonic() - self.app.clock_time > self.MAX_REPORT_AGE:
            return None
        # The report is up to one minute old, thus a deviation of one minute is normal
        now = self.now()
        return minute_difference((value & 0xFF) * 60 + (value >> 8), now.tm_hour * 60 + now.tm_min)

    async def check(self):
        deviation = self.deviation()
        if deviation is None or abs(deviation) < self.MIN_DEVIATION or time.monotonic() < self.next_attempt:
            return
        # A Raspberry Pi doesn't have a battery-backed clock, thus its time might be wrong after booting
        offset = await asyncio.get_running_loop().run_in_executor(None, ntp_offset, self.server)
        if abs(offset) > self.MAX_OFFSET:
            raise ValueError(f"the system time deviates by {round(-offset)} s")
        self.error = None
        self.next_attempt = time.monotonic() + self.RETRY_TIME
        log.info(f"The clock deviates by {deviation} min, setting it")
        self.app.set_clock("now")

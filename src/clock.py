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
import re
import socket
import struct
import time

log = logging.getLogger(__name__)

ZONE_DIR = "/usr/share/zoneinfo"

# Settings of Venus OS, contain the time zone selected in the Victron GUI. The system itself always uses UTC.
VICTRON_SETTINGS = "/data/conf/settings.xml"


# Return a setting of the Victron GUI, e.g. TimeZone, None if this is not a Venus OS system
class VictronSetting:
    def __init__(self, name):
        self.name = name
        self.modified, self.value = None, None

    def __call__(self):
        try:
            modified = os.stat(VICTRON_SETTINGS).st_mtime_ns
        except FileNotFoundError:
            return None
        if modified != self.modified:
            with open(VICTRON_SETTINGS, encoding="utf-8") as f:
                match = re.search(rf"<{self.name}\b[^>]*>([^<]+)</{self.name}>", f.read())
            if not match:
                raise ValueError(f"No {self.name} found in {VICTRON_SETTINGS}")
            self.modified, self.value = modified, match[1].strip().strip("/")  # UTC is stored as /UTC
        return self.value


# Return a function providing the local time
# time_zone: default is the one selected in the Victron GUI, on other systems the one of the system
# The zoneinfo module is not available on Venus OS
def local_clock(time_zone):
    if time_zone:
        check_time_zone(time_zone)
    get_victron_zone = VictronSetting("TimeZone")

    def now():
        zone = time_zone or get_victron_zone()
        if not zone:
            return time.localtime()
        check_time_zone(zone)
        # Only change the time zone temporarily, as it also affects the log
        previous = os.environ.get("TZ")
        os.environ["TZ"] = zone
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


# An unknown time zone would silently be treated as UTC
def check_time_zone(zone):
    if not os.path.isfile(os.path.join(ZONE_DIR, zone)):
        raise ValueError(f"Unknown time zone: {zone}")


# Difference between two times of day in seconds, up to 12 hours
def time_difference(a, b):
    return (a - b + 43200) % 86400 - 43200


# Ask an NTP server for the deviation of the system time in seconds
def ntp_offset(server, timeout=5):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.connect((server, 123) if isinstance(server, str) else server)
        s.send(b"\x1b" + 47 * b"\0")
        data = s.recv(48)
    seconds, fraction = struct.unpack("!II", data[40:48]) if len(data) == 48 else (0, 0)
    if not seconds or not 1 <= data[1] <= 15:
        raise OSError("invalid answer")
    return seconds + fraction / 2**32 - 2208988800 - time.time()


# Sets the clock of the CP Plus every night, otherwise only if it deviates from the local time
class ClockSync:

    CHECK_INTERVAL = 30    # Seconds
    MIN_DEVIATION  = 30    # Seconds
    NIGHTLY_START  = 12600 # 3:30 in seconds since midnight, follows the changes of daylight saving time
    NIGHTLY_PERIOD = 3600  # Try for that many seconds, e.g. without an internet connection
    RETRY_TIME     = 3600  # Wait in seconds if the CP Plus didn't accept the time
    MAX_REPORT_AGE = 65    # Seconds, the CP Plus reports its clock upon each change of the minute
    MAX_OFFSET     = 5     # Maximum deviation of the system time in seconds

    def __init__(self, app, now, server):
        self.app, self.now, self.server = app, now, server
        self.next_attempt = 0
        self.nightly_done = None # Date of the last nightly correction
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

    # Return the deviation of the CP Plus in seconds, None if unknown
    def deviation(self):
        if self.app.clock_report is None:
            return None
        reported, received = self.app.clock_report
        age = time.monotonic() - received
        if age > self.MAX_REPORT_AGE:
            return None
        now = self.now()
        return round(time_difference(reported + age, now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec))

    async def check(self):
        deviation = self.deviation()
        if deviation is None:
            return
        if self.app.clock_accepted:
            self.next_attempt = 0 # E.g. allow changing the time zone right afterwards
        now = self.now()
        date = now.tm_year, now.tm_yday
        elapsed = now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec - self.NIGHTLY_START
        nightly = 0 <= elapsed < self.NIGHTLY_PERIOD and date != self.nightly_done
        if not nightly and abs(deviation) < self.MIN_DEVIATION or time.monotonic() < self.next_attempt:
            return
        # A Raspberry Pi doesn't have a battery-backed clock, thus its time might be wrong after booting
        offset = await asyncio.get_running_loop().run_in_executor(None, ntp_offset, self.server)
        if abs(offset) > self.MAX_OFFSET:
            raise ValueError(f"the system time deviates by {round(-offset)} s")
        self.error = None
        self.next_attempt = time.monotonic() + self.RETRY_TIME
        if nightly:
            self.nightly_done = date
        log.info(f"{'Nightly correction: ' if nightly else ''}The clock deviates by {deviation} s, setting it")
        self.app.set_clock("now")

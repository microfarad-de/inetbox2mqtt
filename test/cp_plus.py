"""Simulated Truma CP Plus including a Combi heater and an Aventa aircon.

The frames, their order and the timing are taken from a recording of a real CP Plus, see
traces/combi_idle.txt. This file deliberately doesn't use any code of inetbox2mqtt, otherwise
errors in the protocol implementation would remain undetected.

Not covered by the recording and thus only based on the protocol documentation: registration,
upload of settings, aircon, timer. The format for setting the clock and the timer fields correspond to
https://github.com/Fabian-Schmidt/esphome-truma_inetbox.
"""
import struct

BYTE_TIME  = 0.00104   # 9600 baud
SLOT_TIME  = 0.052     # Each frame starts 52 ms after the previous one
PREAMBLE   = bytes.fromhex('000022ffffff5401')

# Identifiers of the status buffers
ID_HEATER, ID_TIMER, ID_CLOCK, ID_COUNTER, ID_AIRCON = (
    bytes.fromhex(x) for x in ('1433', '183d', '0a15', '020d', '1235'))
ID_WRITE_HEATER, ID_WRITE_AIRCON, ID_WRITE_CLOCK = (bytes.fromhex(x) for x in ('0c32', '0c34', '0a14'))

POLL        = '0055d8'
RESPONSE    = '00557d'                               # Another device is supposed to answer
SCAN        = '00553c7f06b2001746001f4b'            # Looking for the iNet box
HEARTBEAT   = '00553c0305b9001f0000ff1f'
STATUS      = '00553c031029bb001f001eca'             # Status buffer follows
FETCH       = '00553c03100bba001f001ee9'             # Ask for the settings to be uploaded
SLEEP       = '00553cffffffffffffffff00'
IDENTIFY    = '00553c0306b2201746001fa7'
INITIALIZE  = '00553c0306b2221746001fa5'
FINALIZE    = '00553c7f06b01746001f034a'
ACKNOWLEDGE = '005503aa0affffffffffff48'

ANSWER_IDLE      = bytes.fromhex('feffffffffffffff28')
ANSWER_REQUEST   = bytes.fromhex('ffffffffffffffff27')
ANSWER_SCAN      = bytes.fromhex('0306f21746001f0087')
ANSWER_FINALIZED = bytes.fromhex('0301f0ffffffffff0b')
ANSWER_HEARTBEAT = bytes.fromhex('0302f900ffffffff01')
ANSWER_STATUS    = bytes.fromhex('0301fbffffffffff00')

# Traffic of the other devices during each cycle
BROADCAST = ['0055207cabaafa00b1e00f70', '0055617ccbc8281201f00f52', '0055e283501004ffffffff35']
OTHERS    = [('00553c7f06b2231746400304', '00557d0106f2020000000004'),
             ('00553c0106b840030100fffb', '00557d0106f8010200ff05f7'),
             ('00553c7f06b2001746400327', '00557d0106f2174640032a3b')]


def frame(text):
    return bytes.fromhex(text.replace(' ', ''))


def checksum(data):
    """LIN checksum: inverted sum with carry"""
    total = 0
    for byte in data:
        total += byte
        if total > 0xff:
            total -= 0xff
    return ~total & 0xff


def temp(celsius):
    """Temperature code: 0.1 K, 0 = off"""
    return round((celsius + 273) * 10) if celsius else 0


def celsius(code):
    return round(code / 10 - 273, 1) if code else 0


MODES    = {'off': 0, 'eco': 1, 'high': 10}
ENERGY   = {'none': 0, 'gas': 1, 'electricity': 2, 'mix': 3}
AC_MODES = {'off': 0, 'vent': 4, 'cool': 5, 'hot': 6, 'auto': 7}
AC_FANS  = {'low': 0x71, 'mid': 0x72, 'high': 0x73, 'night': 0x74, 'auto': 0x77}


def name_of(table, code):
    return next((name for name, value in table.items() if value == code), code)


class CpPlus:
    """bus: exchange(data[, duration]) sends data and returns the bytes answered by inetbox2mqtt,
         wait(seconds) keeps the bus silent
    echo:  the LIN adapter returns everything it sends, like the real one"""

    def __init__(self, bus, echo=True):
        self.bus, self.echo = bus, echo
        # Current settings and values of the heater, as they are reported
        self.heater = dict(room=21.0, mode='eco', water=0, energy='gas', power=0,
                           measured_room=21.0, measured_water=50.0, status=5, error=0)
        self.aircon = dict(mode='off', fan='mid', temp=22.0)
        self.time   = (20, 29)   # Doesn't advance by itself unless start_clock() is called
        self.timer  = None       # Function providing the elapsed seconds
        self.start, self.rate = 0, 1  # Time when the timer was 0, speed of the clock
        self.clock_mode, self.clock_source = 0, 1    # 24h, set by the user
        self.uploads, self.aircon_uploads, self.clock_uploads = [], [], []   # Everything received from inetbox2mqtt
        self.answers  = 0        # Number of answered polls
        self.requests = 0        # Number of upload requests
        self.errors   = []       # Protocol violations by inetbox2mqtt
        self.behavior = 'confirm'  # What happens with an upload: confirm, late, ignore or silent
        self.delay    = 3        # Cycles until the new settings are reported
        self.reports  = []       # [(cycles, buffer identifier)] to be sent
        self.fetch    = False
        self.count    = 0
        self.online   = True

    # ---- Clock

    def start_clock(self, timer, hour, minute, second=0):
        """Let the clock run, it is reported whenever the minute changes, same as in the recording"""
        self.timer = timer
        self.start = hour * 3600 + minute * 60 + second - timer() * self.rate
        self.time  = hour, minute

    def seconds(self):
        return (self.start + self.timer() * self.rate) % 86400

    def update_clock(self):
        seconds = int(self.seconds())
        now = seconds // 3600, seconds // 60 % 60
        if now != self.time:
            self.time = now
            self.reports.append((0, ID_CLOCK))

    # ---- LIN frames

    def send(self, data):
        """Send a frame, return the answer of inetbox2mqtt"""
        data   = frame(data) if isinstance(data, str) else data
        answer = self.bus.exchange(data)
        if answer and self.echo:
            extra = self.bus.exchange(answer, len(answer) * BYTE_TIME)
            if extra:
                self.errors.append(f'answered its own echo: {extra.hex()}')
        return answer

    def transfer(self, identifier, payload, damage=lambda frames: frames):
        """Send a status buffer, return whether it has been acknowledged"""
        assert len(payload) == 26
        buffer = bytearray(PREAMBLE + identifier + payload)
        buffer[11] = 0
        buffer[11] = checksum(buffer[6:])
        frames = [frame(STATUS)]
        for i in range(6):
            data = bytes([0x03, 0x21 + i]) + buffer[i * 6:i * 6 + 6]
            frames.append(bytes.fromhex('00553c') + data + bytes([checksum(data)]))
        for f in damage(frames):
            if self.send(f):
                self.errors.append('unexpected answer during a status transfer')
        return self.send(RESPONSE) == ANSWER_STATUS

    # ---- Status buffers

    def payload(self, identifier):
        if identifier == ID_HEATER:
            h, energy = self.heater, ENERGY[self.heater['energy']]
            return struct.pack('<BBHBBHHHBBHHBH5x', 0, 0, temp(h['room']), MODES[h['mode']], 0, h['power'], temp(h['water']),
                               h['power'], energy, energy, temp(h['measured_water']), temp(h['measured_room']),
                               h['status'], h['error'])
        if identifier == ID_CLOCK:
            return bytes([0, 0, *self.time, 0, 1, 1, 0, self.clock_mode, self.clock_source]) + bytes(16)
        if identifier == ID_AIRCON:
            a = self.aircon
            return struct.pack('<BBBBBBH18x', 0, 0, AC_MODES[a['mode']], 0, AC_FANS[a['fan']], 0, temp(a['temp']))
        return bytes(26)

    def report(self, identifier=ID_HEATER, damage=lambda frames: frames):
        return self.transfer(identifier, self.payload(identifier), damage)

    def set_panel(self, **settings):
        """Change settings by using the buttons of the CP Plus"""
        self.heater.update(settings)
        self.reports.append((1, ID_HEATER))

    # ---- Upload of settings by inetbox2mqtt

    def fetch_settings(self):
        if self.send(FETCH):
            self.errors.append('unexpected answer to the upload request')
        frames = []
        for _ in range(8):
            answer = self.send(RESPONSE)
            if not answer:
                break
            frames.append(answer)
        if not frames:
            return None
        return self.check_upload(frames)

    def check_upload(self, frames):
        """Verify an upload as strictly as possible, return the settings"""
        def error(text):
            self.errors.append(f'{text}: {[f.hex() for f in frames]}')
        if len(frames) != 7 or any(len(f) != 9 for f in frames):
            return error('wrong number of frames or wrong length')
        if any(checksum(f[:8]) != f[8] for f in frames):
            return error('wrong frame checksum')
        if frames[0][:8] != bytes.fromhex('031029fa001f001e') or [f[:2] for f in frames[1:]] != [bytes([3, 0x21 + i]) for i in range(6)]:
            return error('wrong header or order')
        buffer = b''.join(f[2:8] for f in frames[1:])
        if buffer[:8] != PREAMBLE or checksum(buffer[6:11] + b'\0' + buffer[12:]) != buffer[11]:
            return error('wrong preamble or buffer checksum')
        identifier, data = buffer[8:10], buffer[10:]
        if identifier == ID_WRITE_HEATER:
            _, _, room, mode, _, power, water, power2, energy, energy2 = struct.unpack_from('<BBHBBHHHBB', data)
            if (power, energy) != (power2, energy2):
                return error('contradicting energy settings')
            new = dict(room=celsius(room), mode=name_of(MODES, mode), water=celsius(water),
                       energy=name_of(ENERGY, energy), power=power)
            self.uploads.append(new)
            return self.apply(self.heater, new, ID_HEATER)
        if identifier == ID_WRITE_AIRCON:
            mode, _, fan, _, temperature = struct.unpack_from('<BBBBH', data, 2)
            new = dict(mode=name_of(AC_MODES, mode), fan=name_of(AC_FANS, fan), temp=celsius(temperature))
            self.aircon_uploads.append(new)
            return self.apply(self.aircon, new, ID_AIRCON)
        if identifier == ID_WRITE_CLOCK:
            hour, minute, second, one, one2, zero, mode = data[2:9]
            if hour > 23 or minute > 59 or second > 59 or (one, one2, zero) != (1, 1, 0) or any(data[9:]):
                return error('invalid clock message')
            if mode != self.clock_mode:
                return error('the display mode of the clock would be changed')
            self.clock_uploads.append((hour, minute, second))
            if self.behavior != 'ignore':
                self.time, self.clock_source = (hour, minute), 2
                if self.timer:
                    self.start_clock(self.timer, hour, minute, second)
            return hour, minute, second
        return error('unknown buffer')

    def apply(self, target, new, identifier):
        if self.behavior in ('confirm', 'late', 'silent'):
            target.update(new)
        # silent: accepted, but not reported until something else happens, ignore: the old settings are reported
        if self.behavior != 'silent':
            delay = 30 if self.behavior == 'late' else self.delay
            self.reports = [r for r in self.reports if r[1] != identifier] + [(delay, identifier)]
        return new

    # ---- Regular operation

    def cycle(self, count=1):
        """One cycle takes about 0.42 s and consists of 8 frames"""
        for _ in range(count):
            self.count += 1
            if not self.online:
                self.bus.wait(8 * SLOT_TIME)
                continue
            if self.timer:
                self.update_clock()
            self.reports = [(n - 1, i) for n, i in self.reports]
            due = next((r for r in self.reports if r[0] <= 0), None)
            if self.fetch:
                self.fetch = False
                self.fetch_settings()
            elif due:
                self.reports.remove(due)
                if not self.report(due[1]):
                    self.errors.append('status not acknowledged')
            elif self.count % 60 == 0:
                self.expect(HEARTBEAT, ANSWER_HEARTBEAT)
            else:
                self.expect(SCAN, ANSWER_SCAN)
            for data in BROADCAST:
                self.send(data)
            for data in OTHERS[self.count % len(OTHERS)]:
                if self.send(data):
                    self.errors.append(f'answered instead of another device: {data}')
            answer = self.send(POLL)
            if answer == ANSWER_REQUEST:
                self.requests += 1
                self.fetch = True
            elif answer != ANSWER_IDLE:
                self.errors.append(f'wrong answer to a poll: {answer.hex()}')
            self.answers += bool(answer)

    def expect(self, request, wanted):
        self.send(request)
        answer = self.send(RESPONSE)
        if answer != wanted:
            self.errors.append(f'wrong answer to {request}: {answer.hex()}')

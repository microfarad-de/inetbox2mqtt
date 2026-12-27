"""LIN protocol, including the replay of recorded traffic"""
import glob
import os

import pytest

import cp_plus
from conftest import TEST
from cp_plus import (ANSWER_FINALIZED, ANSWER_HEARTBEAT, ANSWER_IDLE, ANSWER_SCAN, FINALIZE, HEARTBEAT, ID_AIRCON, ID_CLOCK,
                     ID_COUNTER, ID_HEATER, ID_TIMER, IDENTIFY, INITIALIZE, POLL, RESPONSE, SCAN, frame)


# ---- Recorded traffic

def read_trace(name):
    """Return [(direction, data)], '<' has been received and '>' sent by inetbox2mqtt"""
    with open(name) as f:
        return [(line[0], frame(line[1:])) for line in f if line[0] in '<>']


TRACES = sorted(glob.glob(os.path.join(TEST, 'traces/*.txt')))


@pytest.mark.parametrize('name', TRACES, ids=[os.path.basename(n) for n in TRACES])
def test_replay(box, name):
    """The answers must be the same as those which have been accepted by the real CP Plus"""
    trace, answers = read_trace(name), 0
    for i, (direction, data) in enumerate(trace):
        if direction == '<':
            answer = box.exchange(data)
            expected = trace[i + 1][1] if i + 1 < len(trace) and trace[i + 1][0] == '>' else b''
            assert answer == expected, f'frame {i}: {data.hex(" ")}'
            answers += bool(answer)
    assert answers > 100
    box.publish()
    assert box.status['alive'] == 'ON'
    assert (box.status['target_temp_room'], box.status['heating_mode'], box.status['energy_mix']) == ('21.0', 'eco', 'gas')
    assert 15 < float(box.status['current_temp_room']) < 25 and 30 < float(box.status['current_temp_water']) < 70


def test_simulator_matches_recording(box):
    """The simulated CP Plus must send exactly the same status frames as the real one"""
    recorded = {data for name in TRACES for direction, data in read_trace(name) if direction == '<'}
    sent, exchange = [], box.exchange
    box.exchange = lambda data, *duration: (sent.append(data), exchange(data, *duration))[1]
    values = set()
    # Decode the recorded buffers independently of inetbox2mqtt
    for name in TRACES:
        part = []
        for direction, data in read_trace(name):
            if direction == '<' and data[:4] == frame('00553c03') and 0x21 <= data[4] <= 0x26:
                part = [] if data[4] == 0x21 else part
                part.append(data[5:11])
                if data[4] == 0x26:
                    values.add(b''.join(part))
    heater = [v for v in values if v[8:10] == ID_HEATER]
    clock  = [v for v in values if v[8:10] == ID_CLOCK]
    assert heater and clock
    for v in heater:
        number = lambda i: int.from_bytes(v[i:i + 2], 'little')
        box.cp.heater.update(room=cp_plus.celsius(number(12)), water=cp_plus.celsius(number(18)),
                             measured_water=cp_plus.celsius(number(24)), measured_room=cp_plus.celsius(number(26)), status=v[28])
        assert box.cp.report(ID_HEATER)
    for v in clock:
        box.cp.time = v[12], v[13]
        assert box.cp.report(ID_CLOCK)
    box.cp.cycle(9)
    unknown = {d.hex(' ') for d in sent} - {d.hex(' ') for d in recorded}
    assert unknown == set()


# ---- Regular operation

def test_registration(box):
    assert (box.cp.send(IDENTIFY), box.cp.send(RESPONSE)) == (b'', ANSWER_SCAN)
    assert (box.cp.send(INITIALIZE), box.cp.send(RESPONSE)) == (b'', ANSWER_SCAN)
    assert (box.cp.send(FINALIZE), box.cp.send(RESPONSE)) == (b'', ANSWER_FINALIZED)


def test_regular_cycles(box):
    box.cp.cycle(200)
    assert box.cp.answers == 200 and box.cp.requests == 0 and box.cp.uploads == []


def test_never_answers_without_request(box):
    """Two devices answering at the same time would disturb the bus"""
    for data in (*cp_plus.BROADCAST, *(f for pair in cp_plus.OTHERS for f in pair), RESPONSE, cp_plus.SLEEP):
        assert box.cp.send(data) == b''


def test_all_heater_values(box):
    box.start(room=19.5, mode='high', water=60, energy='mix', power=1800, measured_room=18.3, measured_water=41.2, status=1, error=7)
    assert {k: v for k, v in box.status.items() if k != 'alive'} == {
        'target_temp_room': '19.5', 'heating_mode': 'high', 'target_temp_water': '60.0', 'energy_mix': 'mix',
        'el_power_level': '1800', 'current_temp_room': '18.3', 'current_temp_water': '41.2', 'operating_status': 'WARNING',
        'error_code': '7'}


def test_clock_and_other_buffers(box):
    box.cp.time = 7, 5
    assert box.cp.report(ID_CLOCK)
    assert box.publish()['clock'] == '07:05'
    assert box.cp.report(ID_COUNTER) and box.cp.report(b'\x99\x99')
    box.publish()


def test_only_changed_values_are_published_again(box):
    box.start()
    assert box.publish() == {}
    assert box.cp.report()
    assert 'target_temp_room' in box.publish()  # Published upon each report


def test_alive(box):
    assert 'alive' not in box.publish()
    box.cp.cycle(30)
    assert box.publish()['alive'] == 'ON'
    box.cp.online = False
    box.run(9)
    box.run(10)
    assert box.status['alive'] == 'OFF'
    box.cp.online = True
    box.run(1)
    assert box.status['alive'] == 'ON'


# ---- Faults

@pytest.mark.time_limit(10)
@pytest.mark.parametrize('length', range(1, 12))
def test_truncated_frame(box, length):
    """An incomplete frame used to block the complete service"""
    box.exchange(frame(HEARTBEAT)[:length])
    box.wait(1)
    assert box.serial.longest_wait <= 0.2, 'blocked for too long'
    box.cp.expect(HEARTBEAT, ANSWER_HEARTBEAT)
    assert box.cp.send(POLL) == ANSWER_IDLE


@pytest.mark.time_limit(10)
def test_noise(box):
    for noise in ('ff', '00', '0000', '55', '0055', '005500', 'ffffffffffffffffffffffff', '005555', '00ff0055ff'):
        box.exchange(frame(noise))
        box.wait(1)
        box.cp.expect(HEARTBEAT, ANSWER_HEARTBEAT)
    assert box.cp.send(POLL) == ANSWER_IDLE and box.publish().get('alive') == 'ON'


def test_frame_arriving_byte_by_byte(box):
    """The timeout must be long enough for the remaining bytes, simulated by data arriving while reading"""
    data, read = frame(HEARTBEAT), box.serial.read

    def slow(size=1):
        while box.serial.in_waiting < size and rest:
            box.serial.received.append(rest.pop(0))
            box.clock.now += cp_plus.BYTE_TIME
        return read(size)
    rest = list(data[2:])
    box.serial.read = slow
    box.exchange(data[:2])
    box.serial.read = read
    assert box.cp.send(RESPONSE) == ANSWER_HEARTBEAT


def test_sync_bytes_within_the_data(box):
    """Seen on a real CP Plus: the checksum of a status buffer was 55, preceded by 00"""
    box.start()
    for minute in range(60):
        box.cp.time = 20, minute
        assert box.cp.report(ID_CLOCK)
        assert box.publish()['clock'] == f'20:{minute:02}'
        box.cp.expect(SCAN, ANSWER_SCAN)


def test_echo_is_ignored(box):
    """Same behavior with and without the echo of the LIN adapter"""
    box.cp.echo = False
    box.start()
    box.cp.cycle(20)
    box.set('target_temp_room', 18)
    box.run(20)
    assert box.status['target_temp_room'] == '18.0' and len(box.cp.uploads) == 2


def test_wrong_preamble_is_ignored(box):
    box.start(room=20)
    box.cp.heater['room'] = 25

    def damage(frames):
        return [frames[0], bytes.fromhex('00553c0321010022ffffffb8'), *frames[2:]]
    assert not box.cp.report(damage=damage)
    assert box.publish() == {}


def damaged(number, position):
    """Change a single byte of a frame"""
    def damage(frames):
        bad = bytearray(frames[number])
        bad[position] ^= 0x10
        return [*frames[:number], bytes(bad), *frames[number + 1:]]
    return damage


@pytest.mark.parametrize('position', range(4, 12))
@pytest.mark.parametrize('number', range(1, 7))
def test_damaged_status_is_ignored(box, number, position):
    box.start()
    before = dict(box.status)
    assert not box.cp.report(damage=damaged(number, position)), 'must not be acknowledged'
    box.publish()
    assert box.status == before
    box.cp.heater['room'] = 23
    assert box.cp.report() and box.publish()['target_temp_room'] == '23.0'


@pytest.mark.parametrize('number', range(1, 7))
def test_status_with_missing_frame_is_ignored(box, number):
    """The frame used to be taken from the preceding heater status"""
    box.start(room=20)
    box.cp.time = 9, 30
    assert not box.cp.report(ID_CLOCK, damage=lambda frames: [f for i, f in enumerate(frames) if i != number])
    assert 'clock' not in box.publish()
    assert box.cp.report(ID_CLOCK) and box.publish()['clock'] == '09:30'


def test_damaged_values_are_not_sent_to_the_heater(box):
    """Each command contains all settings, they are taken from the last report"""
    box.start(room=20, water=60)
    box.cp.report(damage=damaged(4, 5))     # Target temperature of the water
    box.set('heating_mode', 'high')
    box.run(20)
    assert box.cp.uploads and all((u['room'], u['mode'], u['water']) == (20, 'high', 60) for u in box.cp.uploads)


@pytest.mark.parametrize('error, text', [(0x0207, '207'), (0x0511, '517'), (0x0100, '100'), (0x0011, '17')])
def test_error_codes_with_two_bytes(box, error, text):
    """The upper byte is located within the last frame, which used to be ignored"""
    box.start(error=error)
    assert box.status['error_code'] == text


def test_timer(box):
    """Example from the documentation of esphome-truma_inetbox: 8:00 to 9:00, 11 °C"""
    data = frame('00 13 180b 0b00 0000 0000 0000 01 01 0000000000 0000 01 00 08 00 09')
    assert cp_plus.checksum(cp_plus.PREAMBLE[6:] + ID_TIMER + b'\0\0' + data[2:]) == 0x13, 'typo in the example'
    assert box.cp.transfer(ID_TIMER, data)
    assert {k: v for k, v in box.publish().items() if k.startswith('timer')} == {
        'timer_target_temp_room': '11.0', 'timer_target_temp_water': '0', 'timer_active': 1, 'timer_start_hours': 8,
        'timer_start_minutes': 0, 'timer_stop_hours': 9, 'timer_stop_minutes': 0}


@pytest.mark.parametrize('identifier', [ID_HEATER, ID_CLOCK, ID_COUNTER, ID_AIRCON, ID_TIMER],
                         ids=['heater', 'clock', 'counter', 'aircon', 'timer'])
def test_all_fields_are_transmitted(box, identifier):
    """A status buffer contains 26 bytes of data"""
    end = 0
    for name, length, is_used, *_ in (v for _, v in sorted(box.app.STATUS_BUFFER_TYPES[identifier].items())):
        end += length
        assert not is_used or end <= 26, name

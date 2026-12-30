"""Control logic of truma-gui with a simulated GUI, heater and clock"""
import os
import re
import tempfile

import pytest

from conftest import ROOT, fresh

if not os.path.exists(os.path.join(ROOT, 'src/truma_gui.py')):
    pytest.skip('this version does not contain truma-gui', allow_module_level=True)
import truma_gui as hd  # noqa: E402

DELAY = hd.SELECT_DELAY
GIVE_UP = DELAY + 2 * hd.CONFIRM_TIMEOUT
COLORS = {hd.COLOR_PENDING: 'orange', hd.COLOR_CONFIRMED: 'green', hd.COLOR_FAILED: 'red'}


class Sim:
    def __init__(self):
        self.now, self.sent, self.gui, self.ok = 1000.0, [], {}, True
        self.field, self.notes = None, []
        self.h = hd.Heater(self.send, self.gui.update, lambda m: setattr(self, 'field', m), self.notes.append,
                           lambda: self.now)

    def notified(self):
        notes, self.notes[:] = list(self.notes), []
        return notes

    def send(self, key, value):
        if self.ok:
            self.sent.append((key, value))
        return self.ok

    def start(self, temp='20.0', water='0', fan='eco', mix='gas', power='0'):
        self.status(current_temp_room='19.4', target_temp_room=temp, target_temp_water=water,
                    heating_mode=fan, energy_mix=mix, el_power_level=power, alive='ON')
        return self

    def status(self, **values):
        for k, v in values.items():
            self.h.on_status(k, v)

    # Input by the user, like velib: ignored if equal, stored if accepted
    def set(self, path, value):
        if self.gui.get(path) == value:
            return True
        ok = self.h.on_input(path, value)
        if ok:
            self.gui[path] = value
        self.h.refresh()
        return ok

    def slide(self, temp):
        return self.set('room/Dimming', float(temp))

    # Press the numbered or the on/off button of a step selector
    def level(self, name, level):
        return self.set(f'{name}/Dimming', level)

    def switch(self, name, on):
        return self.set(f'{name}/State', on)

    # The heater confirms the given commands
    def confirm(self, commands):
        for k, v in commands:
            self.h.on_status(k, str(float(v)) if 'temp' in k else str(v))

    # Commands sent after the delay
    def take(self, wait=DELAY):
        self.wait(wait)
        sent, self.sent = self.sent, []
        return sent

    def wait(self, seconds, alive=True):
        for _ in range(seconds):
            self.now += 1
            if alive and self.now % 10 == 0:
                self.h.on_status('alive', 'ON')
            self.h.on_timer()

    def shown(self, name):
        if name in ('room', 'energy'):
            return self.gui[f'{name}/Dimming']
        assert self.gui[f'{name}/State'] == int(self.gui[f'{name}/Dimming'] > 0), self.gui
        return self.gui[f'{name}/Dimming']

    # Measured temperature shown behind the title
    def suffix(self, name):
        temp = {'room': self.h.measured, 'water': self.h.water_temp}.get(name)
        text = None if temp is None else f'{temp:.1f}' if name == 'room' else f'{round(temp)}'
        return f' <font color="#949494">{text} °C</font>' if text else ''

    # Color of a title, None: normal
    def color(self, name):
        title = self.gui[f'{name}/Settings/CustomName'].lstrip('\u200b')
        assert title.endswith(self.suffix(name)), title
        title = title[:len(title) - len(self.suffix(name))]
        m = re.fullmatch(r'<font color="(#\w{6})">(.*)</font>', title)
        text = m[2] if m else title
        color = COLORS[m[1]] if m else None
        assert text == hd.OUTPUTS[name][0] + (': not applied' if color == 'red' else ''), title
        return color

    def colors(self):
        return {n: self.color(n) for n in hd.OUTPUTS if self.color(n)}


def test_config():
    def params(text=None):
        with tempfile.NamedTemporaryFile('w', suffix='.conf') as f, pytest.MonkeyPatch.context() as patch:
            f.write(text or '')
            f.flush()
            patch.setattr(hd, 'CONFIG_FILE', f.name if text is not None else '/nonexistent')
            c = hd.read_config()
        return [hd.read_parameter(c, *p) for p in (('mqtt', 'server', 'localhost'), ('mqtt', 'port', 1883),
                                                   ('mqtt', 'topic', 'truma'), ('mqtt', 'password', ''),
                                                   ('gui', 'switch_instance', 40), ('gui', 'indoor_instance', 30))]

    default = ['localhost', 1883, 'truma', '', 40, 30]
    assert params(open(os.path.join(ROOT, 'etc/inetbox2mqtt')).read()) == default
    assert params() == params('') == params('garbage') == params('[mqtt]\nport =\n') == default
    assert params('[mqtt]\nserver=a\nport=1884\ntopic=t\npassword=p%s\n[gui]\nswitch_instance=x\nindoor_instance=5\n') \
        == ['a', 1884, 't', 'p%s', 40, 5]


def test_sensors():
    now, shown = [1000], {}
    s = hd.Sensors(shown.__setitem__, lambda: now[0])

    def wait(seconds, alive):
        for _ in range(seconds):
            now[0] += 1
            if alive and now[0] % 10 == 0:
                s.on_status('alive', 'ON')
            s.on_timer()

    s.on_status('current_temp_room', '19.4')           # Before the connection is known
    assert shown == {}
    s.on_status('alive', 'ON')
    assert shown == {'indoor': 19.4}
    s.on_status('current_temp_water', '55.0')
    s.on_status('target_temp_room', '20.0')
    wait(1000, True)                                   # Values are only sent upon a change
    assert shown == {'indoor': 19.4, 'water': 55.0}
    s.on_status('alive', 'OFF')
    wait(hd.SENSOR_TIMEOUT - 20, False)
    assert shown == {'indoor': 19.4, 'water': 55.0}    # Short interruption
    wait(20, False)
    assert shown == {'indoor': None, 'water': None}
    s.on_status('current_temp_room', '18.0')
    assert shown == {'indoor': None, 'water': None}
    s.on_status('alive', 'ON')
    assert shown == {'indoor': 18.0, 'water': 55.0}
    s.on_status('current_temp_room', 'x')
    assert shown['indoor'] == 18.0
    wait(hd.SENSOR_TIMEOUT, False)                     # MQTT connection lost, no alive message at all
    assert shown == {'indoor': None, 'water': None}


def test_startup_sends_nothing():
    s = Sim().start()
    s.wait(300)
    assert s.sent == [] and (s.gui['room/State'], s.colors()) == (1, {})
    assert s.gui['room/Settings/CustomName'].endswith('>19.4 °C</font>')
    assert [s.shown(n) for n in hd.OUTPUTS] == [1, 20, 0, 0]


def test_external_changes_send_nothing():
    s = Sim().start()
    for t in ('21.0', '5.0', '0', '30.0'):
        s.status(target_temp_room=t)
    s.status(target_temp_water='60.0', heating_mode='high', energy_mix='mix', el_power_level='1800')
    assert s.colors() == {}
    s.wait(100)
    assert s.sent == [] and [s.shown(n) for n in hd.OUTPUTS] == [2, 30, 2, 4]


def test_measured_temperature_updates():
    s = Sim().start()
    for t in ('19.5', '20.1', '18.9'):
        s.status(current_temp_room=t)
        assert f'>{t} °C<' in s.gui['room/Settings/CustomName'] and s.color('room') is None
    title = 'water/Settings/CustomName'
    assert s.gui[title].endswith('Hot)')               # Not known yet
    for t, text in (('55.0', '55 °C'), ('0', '0 °C'), ('61.2', '61 °C')):
        s.status(current_temp_water=t)
        assert f'>{text}<' in s.gui[title] and s.color('water') is None
    s.level('water', 1)
    assert s.color('water') == 'orange' and '61 °C' in s.gui[title]
    names = [s.gui[f'{n}/Settings/CustomName'] for n in hd.OUTPUTS]
    assert sorted(names) == names
    s.h.on_mqtt_lost()
    assert '°C' not in s.gui[title] or s.h.water_temp is None


def test_order_of_names():
    assert list(hd.OUTPUTS) == ['heating', 'room', 'water', 'energy']
    variants = [(None, ''), (hd.COLOR_PENDING, ''), (hd.COLOR_FAILED, ': not applied')]
    for a in variants:
        for b in variants:
            names = [hd.gui_name(n, *(a if i % 2 else b)) for i, n in enumerate(hd.OUTPUTS)]
            assert sorted(names) == names and sorted(names, key=lambda n: n.encode()) == names


def test_slider():
    s = Sim().start()
    for t in (21, 22, 23):                             # Drag for 6 seconds
        assert s.slide(t) and s.take(2) == []
    assert s.shown('room') == 23 and s.color('room') == 'orange'
    assert s.take(DELAY - 2) == [('target_temp_room', 23)] and s.color('room') == 'orange'
    s.wait(10)
    s.status(target_temp_room='23.0')
    assert s.colors() == {'room': 'green'}
    s.wait(hd.CONFIRMED_TIME)
    assert s.colors() == {} and s.shown('room') == 23 and s.take(200) == []


def test_slider_while_off():
    s = Sim().start(temp='0', fan='off')
    assert s.slide(18)
    assert s.take(200) == [] and s.shown('room') == 18 and s.shown('heating') == 0 and s.colors() == {}
    s.level('heating', 2)
    assert s.take() == [('target_temp_room', 18), ('heating_mode', 'high')]


def test_slider_range():
    s = Sim().start()
    for bad in (4.0, 31.0, -1.0, None):
        assert not s.set('room/Dimming', bad), bad
    assert s.shown('room') == 20 and s.take() == [] and s.colors() == {}


def test_slider_ignores_old_status():
    s = Sim().start()
    s.slide(25)
    s.status(target_temp_room='20.0', current_temp_room='19.5')
    assert s.shown('room') == 25 and s.color('room') == 'orange'
    s.take()
    s.status(target_temp_room='20.0')
    assert s.shown('room') == 25 and s.color('room') == 'orange'


def test_slider_then_heating_off():
    s = Sim().start()
    s.slide(25)
    s.switch('heating', 0)
    off = s.take()
    assert off == [('target_temp_room', 0), ('heating_mode', 'off')] and s.colors() == {'heating': 'orange'}
    s.confirm(off)
    s.wait(100)
    assert s.shown('room') == 25
    s.switch('heating', 1)
    assert s.take()[0] == ('target_temp_room', 25)


def test_heating_selector():
    s = Sim().start(temp='22.0', fan='high')
    s.switch('heating', 0)
    off = s.take()
    assert off == [('target_temp_room', 0), ('heating_mode', 'off')]
    s.confirm(off[:1])
    assert s.color('heating') == 'orange'              # Fan still missing
    s.confirm(off[1:])
    assert s.colors() == {'heating': 'green'}
    s.wait(100)
    assert (s.shown('heating'), s.shown('room'), s.gui['room/State'], s.colors()) == (0, 22, 0, {})
    s.switch('heating', 1)                             # Same fan setting as before
    on = s.take()
    assert on == [('target_temp_room', 22), ('heating_mode', 'high')]
    s.confirm(on)
    s.level('heating', 1)
    assert s.take() == [('heating_mode', 'eco')]       # The temperature stays
    s.status(heating_mode='eco')
    s.switch('heating', 0)
    s.confirm(s.take())
    s.level('heating', 1)                              # Turn on by pressing a number
    assert s.take() == [('target_temp_room', 22), ('heating_mode', 'eco')]


def test_quick_taps_send_only_the_last():
    s = Sim().start()
    for level in (1, 2, 1, 0, 1, 2, 1, 2, 0, 2):       # As tapped by the user on 2026-12-26
        s.level('water', level) if level else s.switch('water', 0)
        s.wait(1)
    assert s.sent == [] and s.shown('water') == 2
    assert s.take() == [('target_temp_water', 60)]
    s.switch('heating', 0)
    s.level('heating', 2)
    assert s.take() == [('target_temp_room', 20), ('heating_mode', 'high')]


def test_status_during_delay_does_not_confirm():
    s = Sim().start()
    s.level('water', 1)
    s.switch('water', 0)
    s.status(target_temp_water='0')
    assert s.color('water') == 'orange'
    assert s.take() == [('target_temp_water', 0)]
    s.status(target_temp_water='0')
    assert s.color('water') == 'green'


def test_water():
    s = Sim().start(temp='0', fan='off')
    s.level('water', 1)
    assert s.shown('water') == 1 and s.take() == [('target_temp_water', 40)]
    s.level('water', 2)
    assert s.take() == [('target_temp_water', 60)]
    s.switch('water', 0)
    assert s.take() == [('target_temp_water', 0)] and s.shown('water') == 0
    s.switch('water', 1)
    assert s.take() == [('target_temp_water', 60)] and s.shown('water') == 2
    for bad in (0, 3, -1):
        assert not s.level('water', bad)
    assert s.take() == [] and s.shown('heating') == 0


def test_water_boost():
    s = Sim().start(water='200.0')
    assert s.shown('water') == 2 and s.sent == []


def test_energy():
    s = Sim().start()
    for i, (mix, power) in list(enumerate(hd.ENERGY.values()))[1:]:
        s.level('energy', i)
        assert s.take() == [('energy_mix', mix), ('el_power_level', power)] and s.shown('energy') == i
        s.status(energy_mix=mix)
        assert s.shown('energy') == i and s.color('energy') == 'orange'
        s.status(el_power_level=str(power))
        assert s.shown('energy') == i and s.color('energy') == 'green'
    s.status(el_power_level='0')                       # Mix without power, no such option
    assert s.shown('energy') == 4
    s.level('energy', 2)
    s.level('energy', 0)                               # Quick change
    assert s.take() == [('energy_mix', 'gas'), ('el_power_level', 0)] and s.shown('energy') == 0
    for bad in (-1, 5):
        assert not s.level('energy', bad)


def test_not_confirmed_is_sent_again():
    s = Sim().start()
    s.level('water', 2)
    assert s.take() == [('target_temp_water', 60)]
    assert s.take(hd.CONFIRM_TIMEOUT) == [('target_temp_water', 60)] and s.shown('water') == 2
    assert s.color('water') == 'orange'
    s.status(target_temp_water='60.0')
    assert s.color('water') == 'green'
    s.wait(200)
    assert s.shown('water') == 2 and s.sent == [] and s.colors() == {}


def test_gives_up_after_second_time():
    s = Sim().start()
    s.level('water', 2)
    s.wait(GIVE_UP - 1)
    assert s.shown('water') == 2 and s.color('water') == 'orange'
    s.wait(1)
    assert s.shown('water') == 0 and s.colors() == {'water': 'red'}
    s.wait(hd.FAILED_TIME)
    assert s.colors() == {} and s.take(300) == [('target_temp_water', 60)] * 2
    s.switch('heating', 0)
    s.wait(GIVE_UP + 1)
    assert s.shown('heating') == 1 and s.shown('room') == 20 and s.colors() == {'heating': 'red'}
    assert len(s.take(300)) == 4
    s.slide(25)
    s.wait(GIVE_UP)
    assert s.shown('room') == 20 and s.colors() == {'room': 'red'}


def test_partial_failure_is_a_failure():
    s = Sim().start()
    s.level('energy', 1)
    s.take()
    s.status(energy_mix='electricity')
    s.wait(GIVE_UP)
    assert s.color('energy') == 'red'
    s = Sim().start()
    s.level('energy', 1)
    s.take()
    s.status(el_power_level='900')
    s.wait(GIVE_UP)
    assert s.color('energy') == 'red'


def test_already_set_is_a_success():
    s = Sim().start()
    s.slide(21)
    s.slide(20)
    assert s.take() == [('target_temp_room', 20)]
    s.wait(hd.CONFIRM_TIMEOUT)
    assert s.color('room') == 'green' and s.take(200) == []


def test_new_selection_clears_result_and_retry():
    s = Sim().start()
    s.level('water', 2)
    s.wait(GIVE_UP)
    assert s.color('water') == 'red'
    s.sent.clear()
    s.level('water', 1)
    assert s.color('water') == 'orange' and s.take(20) == [('target_temp_water', 40)]
    s.level('water', 2)
    assert s.take(20) == [('target_temp_water', 60)]
    s.status(target_temp_water='60.0')
    assert s.color('water') == 'green' and s.take(200) == []


def test_commands_are_accepted_by_inetbox2mqtt():
    cnv, = fresh('conversions')
    for t in range(hd.TEMP_MIN, hd.TEMP_MAX + 1):
        assert float(cnv.temp_code_to_decimal(cnv.string_to_room_temp_code(str(t)))) == t
    for t in [0] + hd.WATER_LEVELS:
        assert float(cnv.temp_code_to_decimal(cnv.string_to_water_temp_code(str(t)))) == t
    for f in ['off'] + hd.FAN_LEVELS:
        assert cnv.heating_mode_to_string(cnv.string_to_heating_mode(f)) == f
    for mix, power in hd.ENERGY.values():
        assert cnv.energy_mix_code_to_string(cnv.string_to_energy_mix_code(mix)) == mix
        assert int(cnv.el_power_code_to_string(cnv.string_to_el_power_code(str(power)))) == power


def test_errors():
    s = Sim().start()
    assert s.field is None                             # Not known yet
    s.status(error_code='0')
    assert s.field == 'OK' and s.notified() == []
    for code, text in (('517', 'Gas interrupted!'), ('407', '230V disconnect!'), ('408', 'Gas interrupted!'),
                       ('112', 'Error code: 112'), ('207', 'Error code: 207')):
        for _ in range(3):                             # Reported repeatedly
            s.status(error_code=code)
            s.wait(20)
        assert s.field == text and s.notified() == [text]
    s.status(error_code='0')
    assert s.field == 'OK' and s.notified() == [None]  # Cleared
    s.wait(100)
    assert s.notified() == []
    s.status(error_code='517')                          # Occurs again
    assert s.notified() == ['Gas interrupted!']
    s.status(error_code='x')
    assert s.field == 'Gas interrupted!' and s.sent == []


@pytest.fixture
def german():
    assert hd.set_language('de')
    yield
    hd.set_language('en')


def test_language():
    assert not hd.set_language('en') and not hd.set_language(None) and not hd.set_language('fr'), 'still English'
    assert hd.set_language('de') and not hd.set_language('de')
    assert hd.set_language('fr') and hd.tr('Room temperature') == 'Room temperature'


def test_translations_are_complete():
    """Apart from the texts which are the same in both languages"""
    texts = {label for label, *_ in hd.OUTPUTS.values()} | set(hd.ENERGY) | set(hd.ERRORS.values()) \
        | {hd.GROUP_TITLE, hd.STATUS_TITLE, hd.NOT_APPLIED, hd.ERROR_DISCONNECTED, hd.ERROR_UNKNOWN.split(':')[0]}
    for language, translations in hd.TRANSLATIONS.items():
        assert texts - set(translations) == {'Gas', 'Mix 1', 'Mix 2', 'Status'}, language
        assert set(translations) <= texts, 'unused translation'


def test_german(german):
    s = Sim().start()
    title = 'room/Settings/CustomName'
    assert s.gui[title] == '\u200bRaumtemperatur <font color="#949494">19.4 °C</font>'
    names = [s.gui[f'{n}/Settings/CustomName'] for n in hd.OUTPUTS]
    assert [len(n) - len(n.lstrip('\u200b')) for n in names] == [0, 1, 2, 3], 'same order'
    s.slide(25)
    s.wait(GIVE_UP)
    assert '>Raumtemperatur: nicht übernommen<' in s.gui[title]
    for code, text in (('517', 'Gas unterbrochen!'), ('407', 'Keine 230V!'), ('112', 'Fehlercode: 112')):
        s.status(error_code=code)
        assert s.field == text and s.notified() == [text]
    s.status(error_code='0')
    assert s.field == 'OK' and s.notified() == [None]
    s.wait(hd.ALIVE_TIMEOUT + hd.DISCONNECT_TIME + 1, alive=False)
    assert s.field == 'Keine Verbindung!' and s.notified() == ['Keine Verbindung!']
    s.status(alive='ON')
    assert s.notified() == [None]


def test_language_changed_during_an_alarm(german):
    s = Sim().start()
    s.status(error_code='517')
    assert s.notified() == ['Gas unterbrochen!']
    hd.set_language('en')
    s.h.refresh()
    s.wait(100)
    assert s.field == 'Gas interrupted!' and s.notified() == [], 'the buzzer must not be activated again'
    s.status(error_code='0')
    assert s.notified() == [None]


def test_error_present_at_startup():
    s = Sim()
    s.status(error_code='517')
    s.start()
    assert s.field == 'Gas interrupted!' and s.notified() == ['Gas interrupted!']


def test_connection_lost():
    s = Sim().start()
    s.status(error_code='517')
    s.notified()
    s.status(alive='OFF')                              # Short interruption
    assert s.field == 'Connection lost!'
    s.wait(hd.DISCONNECT_TIME - 1, alive=False)
    s.status(alive='ON', error_code='517')
    s.wait(100)
    assert s.field == 'Gas interrupted!' and s.notified() == []
    s.wait(hd.ALIVE_TIMEOUT + hd.DISCONNECT_TIME + 1, alive=False)
    assert s.field == 'Connection lost!' and s.notified() == ['Connection lost!']
    s.wait(1000, alive=False)
    assert s.notified() == []
    s.h.on_mqtt_lost()                                 # Already disconnected
    s.wait(1000, alive=False)
    assert s.notified() == []
    s.status(alive='ON', error_code='0')
    assert s.field == 'OK' and s.notified() == [None]
    s.wait(hd.ALIVE_TIMEOUT + hd.DISCONNECT_TIME + 1, alive=False)
    s.status(alive='ON', error_code='407')             # Back with an error
    assert s.notified() == ['Connection lost!', None, '230V disconnect!']


def test_connection_lost_during_error():
    s = Sim().start()
    s.status(error_code='517')
    s.h.on_mqtt_lost()
    s.wait(10, alive=False)
    s.status(alive='ON')
    assert s.notified() == ['Gas interrupted!']        # Kept until the code is known again
    s.status(error_code='0')
    assert s.notified() == [None]


# Simulated venus-platform, replies are delivered by reply()
class Bus:
    def __init__(self):
        self.slots, self.waiting, self.log = {}, [], []

    def call_async(self, _dest, path, _iface, method, _sig, args, on_reply, on_error):
        self.waiting.append((path[len('/Notifications'):].lstrip('/'), method, args, on_reply, on_error))

    def reply(self, inject=None):
        while self.waiting:
            path, method, args, on_reply, on_error = self.waiting.pop(0)
            if path == '':
                on_reply({f'{i}/{k}': v for i, s in self.slots.items() for k, v in s.items()} | {'Alarm': 0})
                continue
            if path == 'Inject':
                self.log.append(args[0].split('\t'))
                if inject == 'error':
                    on_error('no platform')
                    return
                index = len(self.slots) if inject is None else inject
                if index >= 0:
                    self.slots[index] = {'Active': 1, 'Acknowledged': 0, 'Trigger': args[0].split('\t')[4],
                                         'text': args[0].split('\t')[2]}
                on_reply(index)
                return
            slot, item = path.split('/')
            if method == 'GetValue':
                on_reply(self.slots[int(slot)][item])
            else:
                self.slots[int(slot)][item] = args[0]
                on_reply(0)

    def active(self):
        return [s['text'] for s in self.slots.values() if s['Active'] or not s['Acknowledged']]


def notifier():
    bus, now = Bus(), [1000]
    n = hd.Notifier(bus, lambda: now[0])
    bus.reply()
    return bus, now, n


def test_notifier_clears_old_alarms():
    bus = Bus()
    bus.slots = {0: {'Active': 1, 'Acknowledged': 0, 'Trigger': '/Alarms/LowBattery', 'text': 'Ruuvi'},
                 1: {'Active': 1, 'Acknowledged': 0, 'Trigger': '/Alarms/Truma/123-1', 'text': 'old'}}
    n = hd.Notifier(bus, lambda: 1000)
    n.set('A')                                         # Error is still present, before the reply
    bus.reply()
    assert bus.active() == ['Ruuvi', 'A']
    bus.waiting.clear()
    n = hd.Notifier(bus, lambda: 1000)
    bus.waiting.pop(0)[4]('no platform')               # Venus is still starting
    n.set('B')
    assert len(bus.waiting) == 1


def test_notifier_create_and_clear():
    bus, now, n = notifier()
    n.set('A')
    bus.reply()
    assert bus.active() == ['A'] and bus.log[0][:4] == ['1', 'Truma', 'A', 'com.victronenergy.platform']
    for _ in range(100):
        now[0] += 1
        n.update()
    assert len(bus.log) == 1 and not bus.waiting
    n.set(None)
    bus.reply()
    assert bus.active() == []
    n.set('A')                                         # Again: new entry
    bus.reply()
    assert bus.active() == ['A'] and len(bus.slots) == 2 and bus.log[0][4] != bus.log[1][4]
    n.set('B')                                         # Different error
    bus.reply()
    bus.reply()
    assert bus.active() == ['B']


def test_notifier_retries():
    bus, now, n = notifier()
    n.set('A')
    bus.reply('error')                                 # Venus not ready yet
    n.update()
    assert not bus.waiting
    now[0] += hd.NOTIFICATION_RETRY
    n.update()
    bus.reply(-4)                                      # Our service not known yet
    now[0] += hd.NOTIFICATION_RETRY
    n.update()
    bus.reply()
    assert bus.active() == ['A'] and len(bus.log) == 3
    n.set(None)
    bus.reply()
    bus2, now, n = notifier()
    n.set('A')
    bus2.reply('error')
    n.set(None)                                        # Resolved before it could be created
    now[0] += 100
    n.update()
    assert not bus2.waiting and bus2.active() == []


def test_notifier_change_while_waiting():
    bus, now, n = notifier()
    n.set('A')
    n.set(None)                                        # Resolved before the reply
    bus.reply()
    bus.reply()
    assert bus.active() == []
    n.set('A')
    n.set('B')
    bus.reply()
    now[0] += hd.NOTIFICATION_RETRY
    n.update()
    bus.reply()
    bus.reply()
    n.update()
    bus.reply()
    assert bus.active() == ['B'], (bus.active(), bus.log)


def test_notifier_leaves_others_alone():
    bus, now, n = notifier()
    n.set('A')
    bus.reply()
    bus.slots[0] = {'Active': 1, 'Acknowledged': 0, 'Trigger': '/Alarms/LowBattery', 'text': 'Ruuvi'}  # Reused
    n.set(None)
    bus.reply()
    assert bus.active() == ['Ruuvi']


def test_heater_off_at_startup():
    s = Sim()
    s.status(alive='OFF')
    s.wait(1000, alive=False)
    assert s.field == 'Connection lost!' and s.notified() == []


def all_hidden(s):
    return all(v is None for k, v in s.gui.items() if k.endswith(('State', 'Dimming')))


def test_offline_hides_and_rejects():
    s = Sim().start()
    s.level('water', 1)
    s.slide(25)
    s.status(alive='OFF')                              # Within the delay
    assert all_hidden(s) and s.colors() == {}
    for path in ('heating/State', 'heating/Dimming', 'water/State', 'water/Dimming', 'energy/Dimming'):
        assert not s.set(path, 1), path
    assert not s.slide(21)
    s.wait(100, alive=False)
    s.status(alive='ON')
    s.wait(100)
    assert s.shown('water') == 0 and s.shown('room') == 20 and s.sent == []


def test_alive_timeout_and_mqtt_lost():
    s = Sim().start()
    s.wait(300)
    assert s.h.online
    s.wait(hd.ALIVE_TIMEOUT + 1, alive=False)
    assert not s.h.online and all_hidden(s)
    s = Sim().start()
    s.h.on_mqtt_lost()
    s.status(alive='ON')
    assert all_hidden(s) and not s.switch('heating', 1)   # Values not known yet
    s.status(target_temp_room='19.0', heating_mode='eco')
    assert s.shown('room') == 19 and s.gui['water/State'] is None and s.sent == []


def test_send_failure_and_garbage():
    s = Sim().start()
    s.ok = False
    s.switch('heating', 0)
    s.wait(DELAY)
    assert s.shown('heating') == 1 and s.colors() == {'heating': 'red'}
    s.ok = True
    s.status(target_temp_room='garbage', el_power_level='x', current_temp_room='', unknown='1')
    assert s.shown('room') == 20 and s.take(200) == []

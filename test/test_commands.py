"""Commands received via MQTT, their transmission to the CP Plus and the confirmation"""
import logging

import pytest

DEFAULT = dict(room=21.0, mode='eco', water=0, energy='gas', power=0)


@pytest.mark.parametrize('key, value, setting, sent, published', [
    ('target_temp_room', '18', 'room', 18.0, '18.0'),
    ('target_temp_room', '5', 'room', 5.0, '5.0'),
    ('target_temp_room', '30', 'room', 30.0, '30.0'),
    ('target_temp_room', '19.5', 'room', 19.5, '19.5'),
    ('target_temp_room', '0', 'room', 0, '0'),
    ('heating_mode', 'high', 'mode', 'high', 'high'),
    ('heating_mode', 'off', 'mode', 'off', 'off'),
    ('target_temp_water', '40', 'water', 40.0, '40.0'),
    ('target_temp_water', '60', 'water', 60.0, '60.0'),
    ('target_temp_water', '200', 'water', 200.0, '200.0'),
    ('energy_mix', 'mix', 'energy', 'mix', 'mix'),
    ('energy_mix', 'electricity', 'energy', 'electricity', 'electricity'),
    ('el_power_level', '900', 'power', 900, '900'),
    ('el_power_level', '1800', 'power', 1800, '1800'),
])
def test_single_command(box, key, value, setting, sent, published):
    """The command is sent twice, all other settings are preserved"""
    box.start()
    box.set(key, value)
    box.run(20)
    assert box.cp.uploads == [{**DEFAULT, setting: sent}] * 2
    assert box.status[key] == published
    # Never publish the old value after the command
    assert [v for k, v in box.history if k == key] == [published] * len([k for k, _ in box.history if k == key])


def test_preserves_other_settings(box):
    box.start(room=24, mode='high', water=60, energy='mix', power=1800)
    box.set('target_temp_room', 18)
    box.run(20)
    assert box.cp.uploads[-1] == dict(room=18.0, mode='high', water=60.0, energy='mix', power=1800)


def test_commands_are_collected(box):
    """E.g. a selection of the energy consists of two commands"""
    box.start()
    box.set('energy_mix', 'mix')
    box.set('el_power_level', 1800)
    box.run(20)
    assert box.cp.uploads == [{**DEFAULT, 'energy': 'mix', 'power': 1800}] * 2


def test_last_command_wins(box):
    box.start()
    for value in (18, 19, 20, 17):
        box.set('target_temp_room', value)
        box.cp.cycle()
    box.run(20)
    assert box.cp.uploads[-1]['room'] == 17 and box.status['target_temp_room'] == '17.0'


def test_second_command_while_the_first_is_sent(box):
    box.start()
    box.set('target_temp_room', 18)
    while not box.cp.uploads:
        box.cp.cycle()
    box.set('target_temp_water', 60)
    box.run(30)
    assert box.cp.heater['room'] == 18 and box.cp.heater['water'] == 60
    assert (box.status['target_temp_room'], box.status['target_temp_water']) == ('18.0', '60.0')


@pytest.mark.parametrize('cycles', range(12))
def test_every_moment(box, cycles):
    """A command and a status report may coincide at any time"""
    box.start()
    box.set('target_temp_room', 18)
    box.cp.cycle(cycles)
    box.cp.report()
    box.run(30)
    assert box.cp.heater['room'] == 18 and box.status['target_temp_room'] == '18.0'


# ---- Confirmation

def test_not_published_before_confirmation(box):
    box.start()
    box.cp.behavior = 'late'
    box.set('target_temp_room', 18)
    box.run(8)
    assert len(box.cp.uploads) == 2 and 'target_temp_room' not in dict(box.history)
    box.run(10)
    assert box.status['target_temp_room'] == '18.0'


def test_ignored_by_the_heater(box):
    """The old value is published, such that the sender notices the failure"""
    box.start()
    box.cp.behavior = 'ignore'
    box.set('target_temp_room', 18)
    box.run(20)
    assert [v for k, v in box.history if k == 'target_temp_room'] == ['21.0'] * len([k for k, _ in box.history if k == 'target_temp_room'])
    assert 'target_temp_room' in dict(box.history)
    box.cp.behavior = 'confirm'
    box.set('target_temp_room', 18)
    box.run(20)
    assert box.status['target_temp_room'] == '18.0'


def test_accepted_without_report(box):
    """The real heater sometimes doesn't report a new setting until it receives another command"""
    box.start()
    box.cp.behavior = 'silent'
    box.set('target_temp_room', 18)
    box.run(60)
    assert box.cp.heater['room'] == 18 and 'target_temp_room' not in dict(box.history)
    assert len(box.cp.uploads) == 2, 'must not be repeated endlessly'
    box.cp.behavior = 'confirm'
    box.set('target_temp_room', 18)     # Repeated by truma-gui or Node-RED
    box.run(20)
    assert box.status['target_temp_room'] == '18.0'


def test_already_set(box):
    box.start()
    box.set('target_temp_room', 21)
    assert box.publish() == {'target_temp_room': '21.0'}
    box.run(20)
    assert box.cp.requests == 0


def test_back_to_the_old_value_before_confirmation(box):
    box.start()
    box.cp.behavior = 'late'
    box.set('target_temp_room', 18)
    box.run(6)
    box.set('target_temp_room', 21)
    box.cp.behavior = 'confirm'
    box.run(30)
    assert box.cp.heater['room'] == 21 and box.status['target_temp_room'] == '21.0'


# ---- Changes at the CP Plus

def test_change_at_the_panel(box):
    box.start()
    box.cp.set_panel(room=23.0, mode='high')
    box.run(20)
    assert (box.status['target_temp_room'], box.status['heating_mode']) == ('23.0', 'high')
    assert box.cp.requests == 0, 'must never send anything by itself'


def test_change_at_the_panel_is_preserved_by_a_command(box):
    box.start()
    box.cp.set_panel(water=60)
    box.run(10)
    box.set('target_temp_room', 18)
    box.run(20)
    assert box.cp.heater['water'] == 60 and box.cp.heater['room'] == 18


def test_change_at_the_panel_during_a_command(box):
    """Concerning another setting: both must survive"""
    box.start()
    box.set('target_temp_room', 18)
    box.cp.cycle()
    box.cp.set_panel(water=60)
    box.run(30)
    assert box.cp.heater['water'] == 60 and box.cp.heater['room'] == 18


# ---- Start of the service

def test_nothing_published_before_the_first_report(box):
    box.run(30)
    assert set(dict(box.history)) == {'alive'}


def test_command_before_the_first_report(box):
    """Otherwise the other settings would be overwritten by default values"""
    box.cp.heater.update(room=24.0, mode='high', water=60, energy='mix', power=900)
    box.set('target_temp_room', 18)
    box.run(30)
    assert box.cp.uploads == []
    box.cp.report()
    box.run(20)
    assert box.cp.uploads == [dict(room=18.0, mode='high', water=60.0, energy='mix', power=900)] * 2


def test_early_command_equal_to_a_default_value(box):
    box.cp.heater.update(water=60)
    box.set('target_temp_water', 0)
    box.run(5)
    box.cp.report()
    box.run(20)
    assert box.cp.heater['water'] == 0


def test_no_report_at_all(box):
    """After two minutes the command is sent anyway"""
    box.set('target_temp_room', 18)
    box.run(110)
    assert box.cp.uploads == []
    box.run(20)
    assert [u['room'] for u in box.cp.uploads] == [18.0, 18.0]


# ---- Invalid commands

@pytest.mark.parametrize('key, value', [
    ('target_temp_room', '31'), ('target_temp_room', '4'), ('target_temp_room', 'nan'), ('target_temp_room', ''),
    ('target_temp_water', '50'), ('energy_mix', 'wood'), ('el_power_level', '1000'), ('heating_mode', 'max'),
    ('current_temp_room', '20'), ('error_code', '0'), ('alive', 'ON'), ('unknown', '1'), ('target_temp_room', b'\xff\xfe'),
])
def test_invalid_command(box, key, value, caplog):
    box.start()
    with caplog.at_level(logging.INFO):
        box.set(key, value)
    assert [r.levelname for r in caplog.records if 'Command failed' in r.getMessage()] == ['ERROR']
    box.run(20)
    assert box.cp.requests == 0
    box.set('target_temp_room', 18)
    box.run(20)
    assert box.cp.uploads == [{**DEFAULT, 'room': 18.0}] * 2, 'later commands must still work'


def test_other_topics_are_ignored(box):
    box.start()
    box.set('', 18, topic='service/other/set/target_temp_room')
    box.set('', 18, topic='service/truma/control_status/target_temp_room')
    box.run(10)
    assert box.cp.requests == 0


# ---- Connection

def test_command_while_the_cp_plus_is_offline(box):
    box.start()
    box.cp.online = False
    box.set('target_temp_room', 18)
    box.run(30)
    assert box.status['alive'] == 'OFF' and box.cp.uploads == []
    box.cp.online = True
    box.run(30)
    assert box.cp.heater['room'] == 18 and box.status['target_temp_room'] == '18.0'


def test_long_operation(box):
    """One hour with many commands and changes at the panel"""
    box.start()
    for i in range(60):
        temp = 15 + i % 10
        if i % 3:
            box.set('target_temp_room', temp)
        else:
            box.cp.set_panel(room=float(temp))
        box.run(60)
        assert box.cp.heater['room'] == temp and box.status['target_temp_room'] == f'{temp}.0', f'step {i}'


# ---- Aventa aircon, only based on the documentation

@pytest.mark.parametrize('key, value, setting, sent', [
    ('aircon_operating_mode', 'cool', 'mode', 'cool'), ('aircon_operating_mode', 'auto', 'mode', 'auto'),
    ('aircon_vent_mode', 'night', 'fan', 'night'), ('target_temp_aircon', '18', 'temp', 18.0),
])
def test_aircon(box, key, value, setting, sent):
    from cp_plus import ID_AIRCON
    box.start()
    box.cp.aircon.update(mode='hot', fan='low', temp=25.0)
    assert box.cp.report(ID_AIRCON)
    box.publish()
    assert [box.status[k] for k in ('aircon_operating_mode', 'aircon_vent_mode', 'target_temp_aircon')] == ['hot', 'low', '25.0']
    box.set(key, value)
    box.run(20)
    assert box.cp.aircon_uploads == [{'mode': 'hot', 'fan': 'low', 'temp': 25.0, setting: sent}] * 2
    assert box.cp.uploads == [] and box.status[key] == (f'{value}.0' if setting == 'temp' else value)

"""Conversion between the codes used by the CP Plus and the MQTT values"""
import pytest

from conftest import fresh

cnv, = fresh('conversions')


@pytest.mark.parametrize('to_text, to_code, table', [
    ('heating_mode_to_string', 'string_to_heating_mode', {0: 'off', 1: 'eco', 10: 'high'}),
    ('energy_mix_code_to_string', 'string_to_energy_mix_code', {0: 'none', 1: 'gas', 2: 'electricity', 3: 'mix'}),
    ('el_power_code_to_string', 'string_to_el_power_code', {0: '0', 900: '900', 1800: '1800'}),
    ('aircon_operating_mode_to_string', 'string_to_aircon_operating_mode',
     {0: 'off', 4: 'vent', 5: 'cool', 6: 'hot', 7: 'auto'}),
    ('aircon_vent_mode_to_string', 'string_to_aircon_vent_mode',
     {0x71: 'low', 0x72: 'mid', 0x73: 'high', 0x74: 'night', 0x77: 'auto'}),
], ids=['heating_mode', 'energy_mix', 'el_power_level', 'aircon_operating_mode', 'aircon_vent_mode'])
def test_selections(to_text, to_code, table):
    to_text, to_code = getattr(cnv, to_text), getattr(cnv, to_code)
    for code, text in table.items():
        assert to_text(code) == text and to_code(text) == code
    for invalid in ('', 'x', '7', '-1', 'ECO'):
        with pytest.raises(ValueError):
            to_code(invalid)


def test_temperatures_survive_both_directions():
    for tenth in range(50, 301):
        text = str(tenth / 10)
        assert cnv.temp_code_to_string(cnv.string_to_room_temp_code(text)) == text


@pytest.mark.parametrize('code, text', [(0, '0'), (0xAAA, '0'), (0xAAAA, '0'), (2940, '21.0'), (3230, '50.0'), (2630, '-10.0')])
def test_measured_temperatures(code, text):
    assert cnv.temp_code_to_string(code) == text


@pytest.mark.parametrize('function, valid, invalid', [
    ('string_to_room_temp_code', ['0', '5', '21.5', '30'], ['4.9', '30.1', '-1', 'nan', 'inf', '', 'warm']),
    ('string_to_water_temp_code', ['0', '40', '60', '200'], ['1', '41', '-40', 'nan', '', 'hot']),
    ('string_to_aircon_temp_code', ['16', '22.5', '30'], ['0', '15.9', '31', 'nan', '']),
], ids=['room', 'water', 'aircon'])
def test_temperature_ranges(function, valid, invalid):
    function = getattr(cnv, function)
    for text in valid:
        assert function(text) == (round((float(text) + 273) * 10) if float(text) else 0)
    for text in invalid:
        with pytest.raises(ValueError):
            function(text)


@pytest.mark.parametrize('code, text', [(0, '0'), (7, '7'), (17, '17'), (0x0207, '207'), (0x0511, '517')])
def test_error_codes(code, text):
    assert cnv.error_code_to_string(code) == text


def test_clock():
    assert cnv.clock_to_string(0x1D14) == '20:29' and cnv.clock_to_string(0) == '00:00'


def test_unknown_values_are_visible():
    assert cnv.operating_status_to_string(9) == 'On(9)'
    assert cnv.heating_mode_to_string(5) == 'UNKNOWN (5)'

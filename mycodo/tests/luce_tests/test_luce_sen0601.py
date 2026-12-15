# coding=utf-8
"""Tests for inputs/luce_sen0601.py. No Pi, probe or RS485 adapter needed.

The Modbus read (_read_once) is replaced by a fake that returns register values,
so these tests check what the input does with them: scaling, sign, units, retry.

Run: python -m pytest -q mycodo/tests/luce_tests
"""
import pytest

# The input locks the shared serial port with fcntl, which exists on Linux (the Pi) only.
pytest.importorskip('fcntl')

from mycodo.inputs import luce_sen0601  # noqa: E402


class Channel:
    """Stands in for a Mycodo DeviceMeasurements row: only is_enabled is read."""
    def __init__(self, is_enabled=True):
        self.is_enabled = is_enabled


def make_input(tmp_path, monkeypatch, replies, enabled=(0, 1, 2)):
    """An input on Modbus address 2 whose reads return `replies` in order.

    A reply that is an Exception is raised, like a probe that does not answer.
    """
    monkeypatch.setattr(luce_sen0601, 'LOCK_FILE', str(tmp_path / 'rs485.lock'))
    monkeypatch.setattr(luce_sen0601.time, 'sleep', lambda seconds: None)

    inp = luce_sen0601.InputModule(None, testing=True)
    inp.modbus_address = 2
    inp.channels_measurement = {ch: Channel(ch in enabled) for ch in (0, 1, 2)}

    queue = list(replies)
    inp.reads = 0

    def fake_read_once():
        inp.reads += 1
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    inp._read_once = fake_read_once
    return inp


# What the input declares (the hub's device profile depends on these)

def test_declares_moisture_in_percent_temperature_in_c_and_ec_in_us_cm():
    units = {ch: (m['measurement'], m['unit'])
             for ch, m in luce_sen0601.measurements_dict.items()}
    assert units == {
        0: ('moisture', 'percent'),
        1: ('temperature', 'C'),
        2: ('electrical_conductivity', 'uS_cm'),
    }


def test_pins_minimalmodbus_to_the_version_running_on_leaf04():
    deps = luce_sen0601.INPUT_INFORMATION['dependencies_module']
    assert ('pip-pypi', 'minimalmodbus', 'minimalmodbus==2.1.1') in deps


def test_the_modbus_address_is_an_option_of_each_input():
    ids = [opt['id'] for opt in luce_sen0601.INPUT_INFORMATION['custom_options']]
    assert 'modbus_address' in ids


# Converting registers to readings

def test_scales_moisture_and_temperature_by_ten_and_keeps_ec_as_is(tmp_path, monkeypatch):
    inp = make_input(tmp_path, monkeypatch, replies=[[523, 245, 1394]])
    result = inp.get_measurement()
    assert result[0]['value'] == pytest.approx(52.3)
    assert result[1]['value'] == pytest.approx(24.5)
    assert result[2]['value'] == pytest.approx(1394.0)


def test_reads_a_temperature_below_zero(tmp_path, monkeypatch):
    # 0xFFEC is -20 as a signed 16-bit register, so -2.0 C
    inp = make_input(tmp_path, monkeypatch, replies=[[300, 0xFFEC, 500]])
    result = inp.get_measurement()
    assert result[1]['value'] == pytest.approx(-2.0)


def test_a_disabled_channel_gets_no_value(tmp_path, monkeypatch):
    inp = make_input(tmp_path, monkeypatch, replies=[[523, 245, 1394]], enabled=(1, 2))
    result = inp.get_measurement()
    assert 'value' not in result[0]
    assert result[1]['value'] == pytest.approx(24.5)


# A probe that misses a reply

def test_retries_once_when_the_first_read_fails(tmp_path, monkeypatch):
    inp = make_input(tmp_path, monkeypatch, replies=[IOError('no answer'), [400, 230, 800]])
    result = inp.get_measurement()
    assert inp.reads == 2
    assert result[0]['value'] == pytest.approx(40.0)


def test_returns_nothing_and_logs_when_the_probe_never_answers(tmp_path, monkeypatch, caplog):
    inp = make_input(tmp_path, monkeypatch, replies=[IOError('no answer'), IOError('no answer')])
    assert inp.get_measurement() is None
    assert inp.reads == 2
    assert 'SEN0601 address 2: no reply' in caplog.text

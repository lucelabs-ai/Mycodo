# coding=utf-8
"""Tests for inputs/luce_sen0641.py (DFRobot SEN0641 PAR). No Pi, sensor or RS485 adapter needed.

The Modbus read (_read_once) is replaced by a fake that returns the register value,
so these tests check what the input does with it: units, value, retry.

Run: python -m pytest -q mycodo/tests/luce_tests
"""
import pytest

# The input locks the shared serial port with fcntl, which exists on Linux (the Pi) only.
pytest.importorskip('fcntl')

from mycodo.config_devices_units import MEASUREMENTS, UNITS  # noqa: E402
from mycodo.inputs import luce_sen0641  # noqa: E402


class Channel:
    """Stands in for a Mycodo DeviceMeasurements row: only is_enabled is read."""
    def __init__(self, is_enabled=True):
        self.is_enabled = is_enabled


def make_input(tmp_path, monkeypatch, replies, enabled=(0,)):
    """An input on Modbus address 4 whose reads return `replies` in order.

    A reply that is an Exception is raised, like a sensor that does not answer.
    """
    monkeypatch.setattr(luce_sen0641, 'LOCK_FILE', str(tmp_path / 'rs485.lock'))
    monkeypatch.setattr(luce_sen0641.time, 'sleep', lambda seconds: None)

    inp = luce_sen0641.InputModule(None, testing=True)
    inp.modbus_address = 4
    inp.channels_measurement = {0: Channel(0 in enabled)}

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


# What the input declares (the hub's device profile and the bridge depend on these)

def test_declares_ppfd_in_umol_m2_s():
    units = {ch: (m['measurement'], m['unit']) for ch, m in luce_sen0641.measurements_dict.items()}
    assert units == {0: ('ppfd', 'umol_m2_s')}



def test_mycodo_knows_the_measurement_and_unit():
    # Mycodo's pages look units up by id; an id missing here is a KeyError in the UI.
    assert 'umol_m2_s' in MEASUREMENTS['ppfd']['units']
    assert UNITS['umol_m2_s']['unit'] == 'µmol/m²/s'


def test_defaults_to_the_factory_baud_and_address():
    info = luce_sen0641.INPUT_INFORMATION
    assert info['uart_baud_rate'] == 4800
    address = next(o for o in info['custom_options'] if o['id'] == 'modbus_address')
    assert address['default_value'] == 1


def test_pins_minimalmodbus_like_the_sen0601_input():
    deps = luce_sen0641.INPUT_INFORMATION['dependencies_module']
    assert ('pip-pypi', 'minimalmodbus', 'minimalmodbus==2.1.1') in deps


def test_shares_the_rs485_lock_with_the_sen0601_input():
    # Same file, so inputs on one bus never talk at once.
    assert luce_sen0641.LOCK_FILE == '/tmp/sen0601_rs485.lock'


# Converting the register to a reading

def test_the_register_is_the_ppfd_with_no_scaling(tmp_path, monkeypatch):
    # 0x0064 = 100 umol/m2/s, the example on DFRobot's Reference page
    inp = make_input(tmp_path, monkeypatch, replies=[0x0064])
    result = inp.get_measurement()
    assert result[0]['value'] == pytest.approx(100.0)


def test_reads_zero_in_the_dark(tmp_path, monkeypatch):
    inp = make_input(tmp_path, monkeypatch, replies=[0])
    assert inp.get_measurement()[0]['value'] == pytest.approx(0.0)


def test_a_disabled_channel_gets_no_value(tmp_path, monkeypatch):
    inp = make_input(tmp_path, monkeypatch, replies=[250], enabled=())
    result = inp.get_measurement()
    assert 'value' not in result[0]


# A sensor that misses a reply

def test_retries_once_when_the_first_read_fails(tmp_path, monkeypatch):
    inp = make_input(tmp_path, monkeypatch, replies=[IOError('no answer'), 83])
    result = inp.get_measurement()
    assert inp.reads == 2
    assert result[0]['value'] == pytest.approx(83.0)


def test_returns_nothing_and_logs_when_the_sensor_never_answers(tmp_path, monkeypatch, caplog):
    inp = make_input(tmp_path, monkeypatch, replies=[IOError('no answer'), IOError('no answer')])
    assert inp.get_measurement() is None
    assert inp.reads == 2
    assert 'SEN0641 address 4: no reply' in caplog.text

# coding=utf-8
"""Tests for inputs/luce_leaf_gantry_sht41.py. No gantry or network needed.

Run: python -m pytest -q mycodo/tests/luce_tests
"""
import datetime
import json
import types

import pytest
import requests

from mycodo.devices.luce_leaf_gantry_rgb import LeafGantryError
from mycodo.inputs import luce_leaf_gantry_sht41 as mod
from mycodo.inputs.luce_leaf_gantry_sht41 import leaf_gantry_fetch_reading

NOW = datetime.datetime(2026, 12, 3, 21, 0, 0, tzinfo=datetime.timezone.utc)
READING = {"temperature_c": 23.41, "humidity_pct": 55.12, "samples": 5, "model": "SHT4x",
           "serial": "0x12345678", "address": "0x44"}


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None, raw=None):
        self.status_code = status
        self._body = body
        self.text = raw if raw is not None else (json.dumps(body) if body is not None else '')
        self.content = self.text.encode()
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


class FakeGet:
    def __init__(self, response=None, raises=None):
        self.response, self.raises, self.calls = response, raises, []

    def __call__(self, url, headers=None, timeout=None):
        self.calls.append({'url': url, 'headers': headers, 'timeout': timeout})
        if self.raises:
            raise self.raises
        return self.response


def reading(age_s=90.0, body=None, **headers):
    h = {'Content-Type': 'application/json', 'X-Capture-Id': 'r000042_20261203-145800_s01-h_climate',
         'X-Captured-At': '2026-12-03T14:58:00.000-06:00'}
    if age_s is not None:
        h['X-Photo-Age-S'] = f"{age_s:.1f}"
    h.update(headers)
    return FakeResponse(200, READING if body is None else body, h)


def test_fetch_returns_only_temperature_and_humidity():
    get = FakeGet(reading())
    values, info = leaf_gantry_fetch_reading('192.168.1.50', 's01-h', 'tok', 15, get=get, now=NOW)
    assert values == {'temperature_c': 23.41, 'humidity_pct': 55.12}
    assert info['age_min'] == 1.5 and info['capture_id'].endswith('_s01-h_climate')
    call = get.calls[0]
    assert call['url'] == 'http://192.168.1.50:8080/api/v1/stops/s01-h/latest'
    assert call['headers']['Authorization'] == 'Bearer tok'
    assert call['headers']['Accept'] == 'application/json'


def test_fetch_refuses_old_readings_by_the_gantrys_clock():
    with pytest.raises(LeafGantryError, match=r"16 min old \(limit 15 min\)"):
        leaf_gantry_fetch_reading('g:8080', 's01-h', '', 15, get=FakeGet(reading(age_s=16 * 60)), now=NOW)
    # without X-Photo-Age-S the capture time is used: 14:58 -06:00 is 2 min before NOW
    values, info = leaf_gantry_fetch_reading('g', 's01-h', '', 15, get=FakeGet(reading(age_s=None)), now=NOW)
    assert info['age_min'] == 2.0


@pytest.mark.parametrize("response, message", [
    (FakeResponse(404, {"error": "no_photo", "message": "No photo yet"}), "no reading yet for stop s01-h"),
    (FakeResponse(404, {"error": "not_found", "message": "No stop"}), "not registered on the gantry"),
    (FakeResponse(401, {"error": "unauthorized"}), "rejected the access token"),
    (FakeResponse(200, None, {'Content-Type': 'image/jpeg', 'X-Photo-Age-S': '5'}, raw='\xff\xd8'), "is it a camera stop"),
    (FakeResponse(200, {"humidity_pct": 50}, {'X-Photo-Age-S': '5'}), "no valid temperature_c"),
    (FakeResponse(200, {"temperature_c": 22.0, "humidity_pct": "wet"}, {'X-Photo-Age-S': '5'}), "no valid humidity_pct"),
    (FakeResponse(200, {"temperature_c": float('nan'), "humidity_pct": 50}, {'X-Photo-Age-S': '5'}), "no valid temperature_c"),
])
def test_fetch_failures_say_why(response, message):
    with pytest.raises(LeafGantryError, match=message):
        leaf_gantry_fetch_reading('g', 's01-h', 't', 15, get=FakeGet(response), now=NOW)


@pytest.mark.parametrize("err, message", [
    (requests.ConnectTimeout(), "did not answer within"),
    (requests.ConnectionError(), "Gantry unreachable at http://g:8080"),
])
def test_fetch_network_failures(err, message):
    with pytest.raises(LeafGantryError, match=message):
        leaf_gantry_fetch_reading('g', 's01-h', 't', 15, get=FakeGet(raises=err), now=NOW)


def make_input(name='gantry-s01-h', **options):
    inp = mod.InputModule(types.SimpleNamespace(name=name), testing=True)
    inp.gantry_address = options.get('gantry_address', '192.168.1.50')
    inp.stop_id = options.get('stop_id', '')
    inp.token = options.get('token', 'tok')
    inp.max_age_min = options.get('max_age_min', 15.0)
    inp.channels_measurement = {0: types.SimpleNamespace(is_enabled=True),
                                1: types.SimpleNamespace(is_enabled=options.get('humidity', True))}
    return inp


def test_input_stores_both_values_with_stop_from_the_name(monkeypatch):
    seen = {}

    def fake_fetch(address, stop, token, max_age):
        seen.update(address=address, stop=stop, token=token, max_age=max_age)
        return {'temperature_c': 23.41, 'humidity_pct': 55.12}, {'capture_id': 'c1', 'captured_at': 'x'}
    monkeypatch.setattr(mod, 'leaf_gantry_fetch_reading', fake_fetch)
    out = make_input().get_measurement()
    assert seen == {'address': '192.168.1.50', 'stop': 's01-h', 'token': 'tok', 'max_age': 15.0}
    assert out[0]['value'] == 23.41 and out[0]['measurement'] == 'temperature' and out[0]['unit'] == 'C'
    assert out[1]['value'] == 55.12 and out[1]['measurement'] == 'humidity' and out[1]['unit'] == 'percent'
    assert set(out) == {0, 1}                                   # nothing derived


def test_input_respects_disabled_channels_and_stop_option(monkeypatch):
    monkeypatch.setattr(mod, 'leaf_gantry_fetch_reading',
                        lambda a, stop, t, m: ({'temperature_c': 20.0, 'humidity_pct': 40.0},
                                               {'capture_id': stop, 'captured_at': 'x'}))
    out = make_input(name='Shelf climate', stop_id='s07-h', humidity=False).get_measurement()
    assert out[0]['value'] == 20.0 and 'value' not in out[1]


def test_input_failures_store_nothing_and_log_the_cause(monkeypatch):
    def boom(*a):
        raise LeafGantryError("Gantry unreachable at http://192.168.1.50:8080 (ConnectionError)")
    monkeypatch.setattr(mod, 'leaf_gantry_fetch_reading', boom)
    inp = make_input()
    errors = []
    monkeypatch.setattr(inp.logger, 'error', errors.append)
    assert inp.get_measurement() is None
    assert errors == ["Gantry unreachable at http://192.168.1.50:8080 (ConnectionError)"]
    # no stop id and a name without the prefix: explained, nothing stored
    errors.clear()
    inp2 = make_input(name='Climate')
    monkeypatch.setattr(inp2.logger, 'error', errors.append)
    assert inp2.get_measurement() is None and "No stop ID" in errors[0]


def test_input_is_discovered_by_mycodo():
    from mycodo.utils.inputs import parse_input_information
    info = parse_input_information(exclude_custom=True)['LEAF_GANTRY_SHT41']
    assert [o['id'] for o in info['custom_options']] == ['gantry_address', 'stop_id', 'token', 'max_age_min']
    assert info['measurements_dict'] == {0: {'measurement': 'temperature', 'unit': 'C'},
                                         1: {'measurement': 'humidity', 'unit': 'percent'}}

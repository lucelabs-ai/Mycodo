# coding=utf-8
"""Tests for devices/luce_leaf_gantry_thermal.py. No gantry, network or Mycodo install needed.

Run: python -m pytest -q mycodo/tests/luce_tests
"""
import datetime
import hashlib
import json
import os

import pytest

from mycodo.devices.luce_leaf_gantry_rgb import LeafGantryError
from mycodo.devices.luce_leaf_gantry_rgb import leaf_gantry_capture_time
from mycodo.devices.luce_leaf_gantry_thermal import TEMPERATURE_SCALE
from mycodo.devices.luce_leaf_gantry_thermal import thermal_check
from mycodo.devices.luce_leaf_gantry_thermal import thermal_fetch
from mycodo.devices.luce_leaf_gantry_thermal import thermal_header
from mycodo.devices.luce_leaf_gantry_thermal import thermal_image
from mycodo.devices.luce_leaf_gantry_thermal import thermal_page_info
from mycodo.devices.luce_leaf_gantry_thermal import thermal_record
from mycodo.devices.luce_leaf_gantry_thermal import thermal_record_path
from mycodo.devices.luce_leaf_gantry_thermal import thermal_save
from mycodo.devices.luce_leaf_gantry_thermal import thermal_settings_from_form
from mycodo.devices.luce_leaf_gantry_thermal import thermal_settings_json
from mycodo.devices.luce_leaf_gantry_thermal import thermal_stop_id

JPEG = b'\xff\xd8\xff\xe0' + bytes(range(256)) * 8 + b'\xff\xd9'
PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(256)) * 8
NOW = datetime.datetime(2026, 12, 17, 15, 0, 0, tzinfo=datetime.timezone.utc)
CAPTURED = '2026-12-17T08:56:00.000-06:00'          # 4 min before NOW
CAPTURE_ID = 'r20261217-085200_s03_t_thermal'


def metadata(capture_id=CAPTURE_ID, thermal=True):
    """The stop's sidecar as the gantry (rack_gantry/gantry.py sidecar) writes it."""
    sensor = {'key': 'thermal', 'name': 'Thermal', 'model': 'Topdon TC001N (USB 2bdf:0102)'}
    if thermal:
        sensor['thermal'] = {
            'min_c': 19.14, 'max_c': 29.33, 'mean_c': 25.05, 'centre_c': 25.3,
            'sensor_width': 256, 'sensor_height': 192, 'frames_averaged': 4,
            'camera_settings': {'emissivity': 0.95, 'distance_cm': 70, 'ambient_c': 24.0},
            'camera_state': {'warming_up': False, 'streaming_for_s': 900},
            'colour_map': 'inferno', 'colour_min_c': 15.0, 'colour_max_c': 35.0}
    return {'schema_version': 1, 'timestamp': CAPTURED, 'capture_id': capture_id, 'sensor': sensor}


class FakeResponse:
    def __init__(self, status=200, content=b'', headers=None, body=None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}
        self._body = body
        self.text = json.dumps(body) if body is not None else ''

    def json(self):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body


class FakeGantry:
    """Stands in for requests.get: answers by URL, from lists of responses."""
    def __init__(self, **routes):
        self.routes = {k: list(v) if isinstance(v, list) else [v] for k, v in routes.items()}
        self.calls = []

    def __call__(self, url, headers=None, timeout=None):
        self.calls.append({'url': url, 'headers': headers, 'timeout': timeout})
        for suffix, answers in self.routes.items():
            if url.endswith(suffix):
                return answers.pop(0) if len(answers) > 1 else answers[0]
        return FakeResponse(404, body={'error': 'not_found', 'message': url})


def image(data, capture_id=CAPTURE_ID, ctype='image/png', **extra):
    headers = {'Content-Type': ctype, 'X-Captured-At': CAPTURED, 'X-Capture-Id': capture_id}
    headers.update(extra)
    return FakeResponse(200, data, headers)


def gantry(png=None, jpeg=None, meta=None):
    return FakeGantry(**{
        '/latest/temperature': png or image(PNG),
        '/latest': jpeg or image(JPEG, ctype='image/jpeg'),
        '/latest/metadata': meta or FakeResponse(200, body=metadata())})


# -- settings ------------------------------------------------------------------

def test_image_setting_defaults_to_the_temperatures():
    assert thermal_image('') == 'temperature'
    assert thermal_image('not json') == 'temperature'
    assert thermal_image(json.dumps({'image': 'false_colour'})) == 'false_colour'
    assert thermal_image(json.dumps({'image': 'rgb'})) == 'temperature'


@pytest.mark.parametrize('name,stop', [
    ('gantry-s03_t', 's03_t'), ('gantry-s03_t-temp', 's03_t'),
    ('gantry-s03_t-temperature', 's03_t'), ('gantry-s03_t-false-colour', 's03_t')])
def test_stop_from_the_name(name, stop):
    assert thermal_stop_id('', name) == stop


def test_stop_field_wins_and_is_checked():
    assert thermal_stop_id('s07', 'gantry-s03-temp') == 's07'
    with pytest.raises(LeafGantryError):
        thermal_stop_id('S 07', 'x')


def test_form_keeps_the_saved_token_and_checks_the_image():
    saved = thermal_settings_json('rg_tok', 15, 'temperature')
    options, errors = thermal_settings_from_form(
        {'leaf_gantry_token': '', 'leaf_gantry_max_age': '20', 'leaf_gantry_image': 'false_colour'}, saved)
    assert errors == []
    assert json.loads(options) == {'token': 'rg_tok', 'max_age_min': 20.0, 'image': 'false_colour'}
    _, errors = thermal_settings_from_form({'leaf_gantry_image': 'rgb'}, saved)
    assert errors and 'Image must be one of' in errors[0]


def test_page_info_has_no_token_and_the_right_path():
    info = thermal_page_info('', thermal_settings_json('rg_secret', 15, 'temperature'), 'gantry-s03_t-temp')
    assert 'rg_secret' not in json.dumps(info)
    assert info['default_stop'] == 's03_t' and info['path'] == '/temperature' and info['has_token']


# -- fetching ------------------------------------------------------------------

def test_temperatures_come_with_what_the_cloud_needs():
    get = gantry()
    data, info = thermal_fetch('gantry.local', 's03_t', 'rg_tok', 15, 'temperature', get=get, now=NOW)
    assert data == PNG
    assert [c['url'] for c in get.calls] == [
        'http://gantry.local:8080/api/v1/stops/s03_t/latest/temperature',
        'http://gantry.local:8080/api/v1/stops/s03_t/latest/metadata']
    assert get.calls[0]['headers']['Accept'].startswith('image/png')
    assert get.calls[0]['headers']['Authorization'] == 'Bearer rg_tok'
    th = info['thermal']
    assert info['media_type'] == th['media_type'] == 'image/png' and info['ext'] == 'png'
    assert th['scale'] == TEMPERATURE_SCALE == 'celsius = value / 100 - 273.15'
    assert (th['emissivity'], th['distance_cm'], th['ambient_c']) == (0.95, 70, 24.0)
    assert th['warming_up'] is False
    assert th['summary'] == {'min_c': 19.14, 'max_c': 29.33, 'mean_c': 25.05, 'centre_c': 25.3}
    assert th['captured_at'] == CAPTURED and th['capture_id'] == CAPTURE_ID and th['stop'] == 's03_t'
    assert 'colour_map' not in th
    assert 3.9 < info['age_min'] < 4.1


def test_false_colour_and_temperatures_of_one_capture_pair():
    get = gantry()
    _, png = thermal_fetch('gantry.local', 's03_t', '', 15, 'temperature', get=get, now=NOW)
    jpeg_data, jpg = thermal_fetch('gantry.local', 's03_t', '', 15, 'false_colour', get=get, now=NOW)
    assert jpeg_data == JPEG and jpg['media_type'] == 'image/jpeg' and jpg['ext'] == 'jpg'
    assert jpg['thermal']['colour_scale_c'] == [15.0, 35.0] and 'scale' not in jpg['thermal']
    assert (png['captured_at'], png['capture_id']) == (jpg['captured_at'], jpg['capture_id'])


def test_an_rgb_stop_is_refused():
    get = gantry(meta=FakeResponse(200, body=metadata(thermal=False)))
    with pytest.raises(LeafGantryError, match='not a thermal camera'):
        thermal_fetch('gantry.local', 's03', '', 15, 'false_colour', get=get, now=NOW)


def test_a_stop_without_temperatures_says_so():
    get = FakeGantry(**{'/latest/temperature': FakeResponse(404, body={'error': 'not_found', 'message': 'x'})})
    with pytest.raises(LeafGantryError, match='has no temperatures'):
        thermal_fetch('gantry.local', 's03', '', 15, 'temperature', get=get, now=NOW)


def test_a_round_in_between_fetches_both_again_once():
    newer = 'r20261217-085800_s03_t_thermal'
    get = gantry(png=[image(PNG), image(PNG, capture_id=newer)],
                 meta=[FakeResponse(200, body=metadata(newer)), FakeResponse(200, body=metadata(newer))])
    _, info = thermal_fetch('gantry.local', 's03_t', '', 15, 'temperature', get=get, now=NOW)
    assert info['capture_id'] == newer and len(get.calls) == 4

    always_changing = gantry(meta=FakeResponse(200, body=metadata('r-other')))
    with pytest.raises(LeafGantryError, match='changed while'):
        thermal_fetch('gantry.local', 's03_t', '', 15, 'temperature', get=always_changing, now=NOW)


def test_old_or_wrong_images_are_refused():
    old = gantry(png=image(PNG, **{'X-Photo-Age-S': str(16 * 60)}))
    with pytest.raises(LeafGantryError, match='min old'):
        thermal_fetch('gantry.local', 's03_t', '', 15, 'temperature', get=old, now=NOW)
    not_png = gantry(png=image(JPEG))
    with pytest.raises(LeafGantryError, match='did not send a PNG'):
        thermal_fetch('gantry.local', 's03_t', '', 15, 'temperature', get=not_png, now=NOW)


# -- saving --------------------------------------------------------------------

def test_save_keeps_the_bytes_and_the_record(tmp_path):
    _, info = thermal_fetch('gantry.local', 's03_t', '', 15, 'temperature', get=gantry(), now=NOW)
    path = str(tmp_path / 'Still-1-gantry-s03_t-temp-2026-12-17_08-59-00.png')
    thermal_save(PNG, path, info)
    with open(path, 'rb') as f:
        assert f.read() == PNG
    assert leaf_gantry_capture_time(path) == CAPTURED
    record = thermal_record(path)
    assert record == info['thermal']
    with open(thermal_record_path(path)) as f:
        assert json.load(f)['sha256'] == hashlib.sha256(PNG).hexdigest()
    header = thermal_header(record)
    assert '\n' not in header and json.loads(header)['scale'] == TEMPERATURE_SCALE


def test_a_record_for_other_bytes_is_not_used(tmp_path):
    _, info = thermal_fetch('gantry.local', 's03_t', '', 15, 'temperature', get=gantry(), now=NOW)
    path = str(tmp_path / 'x_tmp.png')
    thermal_save(PNG, path, info)
    with open(path, 'wb') as f:
        f.write(PNG + b'changed')
    assert thermal_record(path) is None
    assert thermal_record(str(tmp_path / 'missing.png')) is None


# -- the check when the camera is saved ----------------------------------------------

def test_check_on_save():
    thermal = FakeGantry(**{'/stops/s03_t': FakeResponse(200, body={'id': 's03_t', 'sensor': 'thermal'}),
                            '/sensors/thermal': FakeResponse(200, body={'key': 'thermal', 'type': 'tc001n'})})
    assert thermal_check('gantry.local', 's03_t', '', get=thermal) == ''
    rgb = FakeGantry(**{'/stops/s03': FakeResponse(200, body={'id': 's03', 'sensor': 'cam1'}),
                        '/sensors/cam1': FakeResponse(200, body={'key': 'cam1', 'type': 'uvc'})})
    assert 'not a thermal camera' in thermal_check('gantry.local', 's03', '', get=rgb)
    missing = FakeGantry()
    assert thermal_check('gantry.local', 's09', '', get=missing).startswith('Saved, but')

# coding=utf-8
"""The leaf_gantry_thermal camera through Mycodo itself: added and saved on the Camera
page, a capture through camera_record() that relays the gantry's bytes unchanged (a
.png for the temperatures), and the API serving it as a PNG with its record.
No gantry or network: requests.get is replaced.
"""
import json
import os
import types

import mock

from mycodo.databases.models import Camera
from mycodo.devices.luce_leaf_gantry_thermal import thermal_record
from mycodo.devices.luce_leaf_gantry_thermal import thermal_settings_json

PNG = b'\x89PNG\r\n\x1a\n' + os.urandom(4096)
JPEG = b'\xff\xd8\xff\xe0' + os.urandom(4096) + b'\xff\xd9'
CAPTURED = '2026-12-17T08:56:00.000-06:00'
CAPTURE_ID = 'r20261217-085200_s03_t_thermal'
META = {'capture_id': CAPTURE_ID, 'timestamp': CAPTURED, 'sensor': {'key': 'thermal', 'thermal': {
    'min_c': 19.1, 'max_c': 29.3, 'mean_c': 25.0, 'centre_c': 25.3,
    'camera_settings': {'emissivity': 0.95, 'distance_cm': 70},
    'camera_state': {'warming_up': True}, 'colour_min_c': 15.0, 'colour_max_c': 35.0}}}


class FakeResponse:
    def __init__(self, status=200, content=b'', headers=None, body=None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}
        self._body = body
        self.text = json.dumps(body) if body is not None else ''

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


def fake_gantry(png_age_s='240.0'):
    calls = []

    def get(url, headers=None, timeout=None):
        calls.append(url)
        if url.endswith('/latest/metadata'):
            return FakeResponse(200, body=META)
        head = {'X-Captured-At': CAPTURED, 'X-Capture-Id': CAPTURE_ID, 'X-Photo-Age-S': png_age_s}
        if url.endswith('/latest/temperature'):
            return FakeResponse(200, PNG, dict(head, **{'Content-Type': 'image/png'}))
        if url.endswith('/latest'):
            return FakeResponse(200, JPEG, dict(head, **{'Content-Type': 'image/jpeg'}))
        return FakeResponse(404, body={'error': 'not_found'})
    return get, calls


def add_and_save(app, fields, check_answer=''):
    from mycodo.mycodo_flask.forms import forms_camera
    from mycodo.mycodo_flask.utils import utils_camera
    app.config['WTF_CSRF_ENABLED'] = False
    with app.test_request_context('/camera', method='POST',
                                  data={'name': 'gantry-s03_t-temp', 'library': 'leaf_gantry_thermal',
                                        'camera_add': 'Add'}):
        utils_camera.camera_add(forms_camera.Camera())
    camera = Camera.query.filter(Camera.name == 'gantry-s03_t-temp').first()
    data = {'camera_id': camera.unique_id, 'name': 'gantry-s03_t-temp', 'rotation': '0', 'camera_mod': 'Save'}
    data.update(fields)
    with app.test_request_context('/camera_submit', method='POST', data=data), \
            mock.patch('mycodo.mycodo_flask.utils.utils_camera.thermal_check',
                       return_value=check_answer) as check:
        messages = utils_camera.camera_mod(forms_camera.Camera())
    return messages, check, Camera.query.filter(Camera.name == 'gantry-s03_t-temp').first()


def test_add_and_save_a_thermal_camera(app, db):
    messages, check, camera = add_and_save(app, {
        'leaf_gantry_address': '192.168.1.212', 'leaf_gantry_stop': '', 'leaf_gantry_token': 'rg_tok_123',
        'leaf_gantry_max_age': '15', 'leaf_gantry_image': 'temperature'})
    assert messages['error'] == [], messages
    assert camera.library == 'leaf_gantry_thermal'
    check.assert_called_once_with('192.168.1.212', 's03_t', 'rg_tok_123')
    assert json.loads(camera.custom_options) == {'token': 'rg_tok_123', 'max_age_min': 15.0, 'image': 'temperature'}


def test_a_stop_that_is_not_thermal_is_a_warning(app, db):
    messages, _, camera = add_and_save(app, {
        'leaf_gantry_address': 'gantry.local', 'leaf_gantry_stop': 's03', 'leaf_gantry_image': 'false_colour'},
        check_answer="Saved, but stop s03 is taken by 'cam1', which is not a thermal camera")
    assert messages['error'] == [] and 'not a thermal camera' in messages['warning'][0]
    assert camera.device == 's03'


def test_options_page_renders(app, db):
    from flask import render_template_string
    from mycodo.devices.luce_leaf_gantry_thermal import thermal_page_info
    cam = types.SimpleNamespace(unique_id='u1', url_still='gantry.local', device='',
                                custom_options=thermal_settings_json('rg_secret_token_123', 15, 'temperature'))
    with app.test_request_context():
        app.jinja_env.get_template('pages/camera.html')
        html = render_template_string(
            '{% include "pages/camera_options/leaf_gantry_thermal.html" %}', each_camera=cam,
            leaf_gantry_info={'u1': thermal_page_info('', cam.custom_options, 'gantry-s03_t-temp')},
            leaf_gantry_default_port=8080, leaf_gantry_max_age_limit=1440)
    assert 'rg_secret_token_123' not in html
    assert '/api/v1/stops/s03_t/latest/temperature' in html
    assert '<option value="temperature" selected>' in html
    assert 'Do not add thermal cameras' in html


def settings(**kw):
    s = types.SimpleNamespace(
        id=1, unique_id='cam-thermal', name='gantry-s03_t-temp', library='leaf_gantry_thermal',
        device='', url_still='gantry.local:8080',
        custom_options=thermal_settings_json('rg_tok', 15, 'temperature'), output_id=None, output_duration=0,
        path_still='', path_timelapse='', path_video='', cmd_pre_camera='', cmd_post_camera='')
    s.__dict__.update(kw)
    return s


def capture(tmp_path, get, tag, **kw):
    """A capture as Mycodo's capture_image API makes it (a temporary file name, so no
    database), with requests.get replaced. Returns (result, file path asked for)."""
    from mycodo.devices import camera as camera_module
    name = f'test_thermal_{tag}_{os.getpid()}_tmp.jpg'
    with mock.patch.object(camera_module, 'db_retrieve_table_daemon', return_value=settings(**kw)), \
            mock.patch.object(camera_module, 'assure_path_exists', side_effect=lambda p: p), \
            mock.patch.object(camera_module, 'set_user_grp'), \
            mock.patch.object(camera_module, 'PATH_CAMERAS', str(tmp_path)), \
            mock.patch('requests.get', side_effect=get):
        result = camera_module.camera_record('photo', 'cam-thermal', tmp_filename=name)
    return result, name


def cleanup(name):
    for base in (name, name.rsplit('.', 1)[0] + '.png'):
        for f in (base, f'.{base}.gantry.json', f'.{base}.captured_at.json'):
            if os.path.exists(os.path.join('/tmp', f)):
                os.remove(os.path.join('/tmp', f))


def test_capture_saves_the_png_unchanged_with_its_record(tmp_path):
    get, calls = fake_gantry()
    (path, filename), name = capture(tmp_path, get, 'png')
    try:
        assert filename == name.rsplit('.', 1)[0] + '.png'
        file = os.path.join(path, filename)
        with open(file, 'rb') as f:
            assert f.read() == PNG
        record = thermal_record(file)
        assert record['scale'] == 'celsius = value / 100 - 273.15'
        assert record['warming_up'] is True and record['capture_id'] == CAPTURE_ID
        assert record['media_type'] == 'image/png'
        assert calls == ['http://gantry.local:8080/api/v1/stops/s03_t/latest/temperature',
                         'http://gantry.local:8080/api/v1/stops/s03_t/latest/metadata']
    finally:
        cleanup(name)


def test_capture_of_the_false_colour_is_a_jpeg(tmp_path):
    get, _ = fake_gantry()
    (path, filename), name = capture(tmp_path, get, 'jpg', name='gantry-s03_t',
                                     custom_options=thermal_settings_json('', 15, 'false_colour'))
    try:
        assert filename == name
        with open(os.path.join(path, filename), 'rb') as f:
            assert f.read() == JPEG
        assert thermal_record(os.path.join(path, filename))['media_type'] == 'image/jpeg'
    finally:
        cleanup(name)


def test_a_stale_image_gives_no_file_not_the_previous_one(tmp_path):
    get, _ = fake_gantry()
    _, name = capture(tmp_path, get, 'stale')          # a good capture leaves a _tmp.png ...
    try:
        stale, _ = fake_gantry(png_age_s=str(16 * 60))
        result, _ = capture(tmp_path, stale, 'stale')  # ... which a refused one must not hand back
        assert result == (None, None)
        assert not os.path.exists(os.path.join('/tmp', name.rsplit('.', 1)[0] + '.png'))
    finally:
        cleanup(name)


def test_api_serves_png_as_png():
    from mycodo.mycodo_flask.api.camera import _image_mimetype
    assert _image_mimetype('Still-1-x.png') == 'image/png'
    assert _image_mimetype('Still-1-x.PNG') == 'image/png'
    assert _image_mimetype('Still-1-x.jpg') == 'image/jpeg'

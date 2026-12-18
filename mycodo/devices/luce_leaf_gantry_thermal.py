# coding=utf-8
"""leaf_gantry_thermal: a Mycodo camera that relays one image of a gantry's thermal stop.

A thermal stop on the gantry (lucelabs-ai/leaf_gantry, sensor type tc001n)
keeps two images of every capture:

  false_colour  the false-colour JPEG (a picture of the temperatures, on a
                fixed colour scale)       GET /api/v1/stops/<stop>/latest
  temperature   the temperatures themselves, a 256 x 192 16-bit greyscale
                PNG, C = value / 100 - 273.15
                                          GET /api/v1/stops/<stop>/latest/temperature

One Mycodo camera of this library relays one of them (settings: Image), so a
thermal stop is two Mycodo cameras, each with its own stamp downstream, and
both are apart from the colour cameras (leaf_gantry_rgb). As with that
library, no photo is taken here and the gantry is never asked to move: each
capture fetches the stop's newest image, refuses it if older than the maximum
photo age, and writes its bytes unchanged (a .png file for the temperatures).

Beside the image it keeps, in a hidden `.<file name>.gantry.json` tied to the
image's SHA-256, what the cloud needs to use it (thermal_record): the
capture time and capture id, which are the same for both images of one capture
so the two can be paired; the media type; for the temperatures, the scale;
the camera's emissivity, distance and ambient; whether the camera was still
warming up; and the gantry's summary (min, max, mean, centre). Mycodo's
capture_image API returns the capture time as X-Captured-At (as for
leaf_gantry_rgb) and the record as X-Gantry-Thermal (compact JSON). The image's
bytes are not touched.

The summary comes from the stop's metadata (GET /api/v1/stops/<stop>/latest/
metadata), read after the image; if a round replaced the stop's capture in
between (different capture id), both are fetched again, once.

Settings (camera_options/leaf_gantry_thermal.html):
  url_still       the gantry's address, as leaf_gantry_rgb
  device          the stop id; empty = from the camera's name (gantry-s03_t ->
                  s03_t; a trailing -temp or -temperature is dropped:
                  gantry-s03_t-temp -> s03_t)
  custom_options  JSON {"token": "...", "max_age_min": 15, "image": "temperature"}
"""
import hashlib
import json
import os
import tempfile

from mycodo.devices.luce_leaf_gantry_rgb import LEAF_GANTRY_CHECK_TIMEOUT_SEC
from mycodo.devices.luce_leaf_gantry_rgb import LEAF_GANTRY_DEFAULT_MAX_AGE_MIN
from mycodo.devices.luce_leaf_gantry_rgb import LEAF_GANTRY_TIMEOUT_SEC
from mycodo.devices.luce_leaf_gantry_rgb import LeafGantryError
from mycodo.devices.luce_leaf_gantry_rgb import _photo_age_min
from mycodo.devices.luce_leaf_gantry_rgb import _raise_for_answer
from mycodo.devices.luce_leaf_gantry_rgb import leaf_gantry_base_url
from mycodo.devices.luce_leaf_gantry_rgb import leaf_gantry_settings
from mycodo.devices.luce_leaf_gantry_rgb import leaf_gantry_stop_id

IMAGES = {
    'false_colour': {'path': '', 'media_type': 'image/jpeg', 'ext': 'jpg', 'magic': b'\xff\xd8',
                     'name': 'False-colour picture (JPEG)'},
    'temperature': {'path': '/temperature', 'media_type': 'image/png', 'ext': 'png',
                    'magic': b'\x89PNG\r\n\x1a\n', 'name': 'Temperatures (16-bit PNG)'},
}
DEFAULT_IMAGE = 'temperature'
TEMPERATURE_SCALE = 'celsius = value / 100 - 273.15'
_NAME_SUFFIXES = ('-temperature', '-temp', '-false-colour', '-colour')


# -- settings ------------------------------------------------------------------

def thermal_image(custom_options):
    """Which image this camera relays: 'false_colour' or 'temperature'."""
    try:
        image = (json.loads(custom_options or '{}') or {}).get('image', DEFAULT_IMAGE)
    except (ValueError, AttributeError):
        image = DEFAULT_IMAGE
    return image if image in IMAGES else DEFAULT_IMAGE


def thermal_stop_id(stop, camera_name=''):
    """The stop id, as leaf_gantry_rgb; from the name, an image suffix is dropped."""
    if (stop or '').strip():
        return leaf_gantry_stop_id(stop, camera_name)
    name = (camera_name or '').strip()
    for suffix in _NAME_SUFFIXES:
        if name.lower().endswith(suffix):
            name = name[:-len(suffix)]
            break
    return leaf_gantry_stop_id('', name)


def thermal_settings_json(token, max_age_min, image):
    return json.dumps({'token': token or '', 'max_age_min': float(max_age_min),
                       'image': image if image in IMAGES else DEFAULT_IMAGE})


def thermal_settings_from_form(form, current_custom_options=None):
    """(custom_options JSON, [errors]) from the page's form: the token and maximum
    age as leaf_gantry_rgb, plus `leaf_gantry_image`."""
    from mycodo.devices.luce_leaf_gantry_rgb import leaf_gantry_settings_from_form
    options, errors = leaf_gantry_settings_from_form(form, current_custom_options)
    image = (form.get('leaf_gantry_image') or thermal_image(current_custom_options)).strip()
    if image not in IMAGES:
        errors.append(f"Image must be one of: {', '.join(IMAGES)}")
        image = thermal_image(current_custom_options)
    token, max_age = leaf_gantry_settings(options)
    return thermal_settings_json(token, max_age, image), errors


def thermal_page_info(device, custom_options, camera_name):
    token, max_age = leaf_gantry_settings(custom_options)
    try:
        default_stop = thermal_stop_id('', camera_name)
    except LeafGantryError:
        default_stop = ''
    image = thermal_image(custom_options)
    return {'stop': device or '', 'default_stop': default_stop, 'max_age': max_age,
            'has_token': bool(token), 'image': image, 'images': {k: v['name'] for k, v in IMAGES.items()},
            'path': IMAGES[image]['path']}


# -- fetching ------------------------------------------------------------------

def _headers(token, accept):
    headers = {'Accept': f'{accept}, application/json'}
    if token:
        headers['Authorization'] = f"Bearer {token}"
    return headers


def _get(get, url, token, accept, base, timeout=LEAF_GANTRY_TIMEOUT_SEC):
    try:
        import requests
        timeout_errors = (requests.Timeout,)
        connection_errors = (requests.ConnectionError,)
        request_errors = (requests.RequestException,)
    except ImportError:  # pragma: no cover - requests ships with Mycodo
        timeout_errors = connection_errors = request_errors = ()
    try:
        return get(url, headers=_headers(token, accept), timeout=timeout)
    except timeout_errors:
        raise LeafGantryError(f"The gantry at {base} did not answer within {sum(timeout):g} s")
    except connection_errors as err:
        raise LeafGantryError(f"Gantry unreachable at {base} ({type(err).__name__})")
    except request_errors as err:
        raise LeafGantryError(f"Request to the gantry at {base} failed: {err}")


def _thermal_from_metadata(meta, image):
    """The cloud's record of one capture, from the stop's metadata (the gantry's sidecar)."""
    sensor = meta.get('sensor') or {}
    th = sensor.get('thermal')
    if not isinstance(th, dict):
        raise LeafGantryError(
            "This stop's camera is not a thermal camera (its photos carry no temperatures): "
            "use the leaf_gantry_rgb library for it")
    settings = th.get('camera_settings') or {}
    state = th.get('camera_state') or {}
    record = {
        'emissivity': settings.get('emissivity'),
        'distance_cm': settings.get('distance_cm'),
        'ambient_c': settings.get('ambient_c'),
        'warming_up': state.get('warming_up'),
        'summary': {k: th.get(k) for k in ('min_c', 'max_c', 'mean_c', 'centre_c')},
        'sensor_width': th.get('sensor_width'), 'sensor_height': th.get('sensor_height'),
        'frames_averaged': th.get('frames_averaged'),
        'camera': sensor.get('model'), 'camera_key': sensor.get('key'),
    }
    if image == 'temperature':
        record['scale'] = TEMPERATURE_SCALE
    else:
        record['colour_scale_c'] = [th.get('colour_min_c'), th.get('colour_max_c')]
        record['colour_map'] = th.get('colour_map')
    return record


def thermal_fetch(address, stop_id, token, max_age_min, image, get=None, now=None):
    """(image bytes, info) for the stop's newest image of the given kind, or LeafGantryError.

    info: {'captured_at', 'capture_id', 'age_min', 'url', 'media_type', 'ext', 'thermal'}.
    """
    if image not in IMAGES:
        raise LeafGantryError(f"Unknown image '{image}' (one of: {', '.join(IMAGES)})")
    spec = IMAGES[image]
    base = leaf_gantry_base_url(address)
    url = f"{base}/api/v1/stops/{stop_id}/latest{spec['path']}"
    meta_url = f"{base}/api/v1/stops/{stop_id}/latest/metadata"
    if get is None:
        import requests
        get = requests.get
    for attempt in range(2):
        response = _get(get, url, token, spec['media_type'], base)
        if response.status_code == 404 and image == 'temperature':
            error = ''
            try:
                error = (response.json() or {}).get('error', '')
            except ValueError:
                pass
            if error == 'not_found':
                raise LeafGantryError(
                    f"Stop {stop_id} has no temperatures: its camera is not a thermal camera, "
                    f"or the stop is not registered on the gantry at {base}")
        if response.status_code != 200:
            _raise_for_answer(response, base, stop_id)
        data = response.content or b''
        if not data.startswith(spec['magic']):
            raise LeafGantryError(
                f"The gantry at {base} did not send a {spec['ext'].upper()} for stop {stop_id} "
                f"({response.headers.get('Content-Type', 'no content type')})")
        age = _photo_age_min(response.headers, now)
        if age > max_age_min:
            shown = f"{age:.1f}" if age < 10 else f"{age:.0f}"
            raise LeafGantryError(
                f"The newest image of stop {stop_id} is {shown} min old (limit {max_age_min:g} min): "
                f"are rounds running on the gantry?")
        capture_id = response.headers.get('X-Capture-Id')
        meta_response = _get(get, meta_url, token, 'application/json', base)
        if meta_response.status_code != 200:
            _raise_for_answer(meta_response, base, stop_id)
        try:
            meta = meta_response.json()
        except ValueError:
            raise LeafGantryError(f"The gantry at {base} sent unreadable metadata for stop {stop_id}")
        if capture_id and meta.get('capture_id') not in (None, capture_id):
            if attempt == 0:
                continue                    # a round replaced the capture in between: fetch both again
            raise LeafGantryError(
                f"Stop {stop_id} changed while its image was being fetched; try again")
        thermal = _thermal_from_metadata(meta, image)
        captured_at = response.headers.get('X-Captured-At')
        thermal.update(media_type=spec['media_type'], image=image, capture_id=capture_id,
                       captured_at=captured_at, stop=stop_id)
        return data, {'captured_at': captured_at, 'capture_id': capture_id, 'age_min': round(age, 2),
                      'url': url, 'media_type': spec['media_type'], 'ext': spec['ext'], 'thermal': thermal}


# -- saving --------------------------------------------------------------------

def thermal_record_path(path_file):
    folder, name = os.path.split(path_file)
    return os.path.join(folder, f".{name}.gantry.json")


def thermal_record(path_file):
    """The record kept beside the image now at path_file, or None.

    Only if this library saved exactly these bytes (the recorded SHA-256 matches)."""
    try:
        with open(thermal_record_path(path_file)) as f:
            record = json.load(f)
        with open(path_file, 'rb') as f:
            digest = hashlib.sha256(f.read()).hexdigest()
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get('sha256') != digest:
        return None
    thermal = record.get('thermal')
    return thermal if isinstance(thermal, dict) else None


def _atomic_write(path, data, mode='wb'):
    folder = os.path.dirname(path) or '.'
    fd, tmp = tempfile.mkstemp(prefix='.leaf_gantry_', dir=folder)
    try:
        with os.fdopen(fd, mode) as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def thermal_save(data, path_file, info):
    """Write the image bytes unchanged, then the capture time (read by Mycodo's API as for
    leaf_gantry_rgb) and the thermal record beside them."""
    from mycodo.devices.luce_leaf_gantry_rgb import leaf_gantry_save
    leaf_gantry_save(data, path_file, info.get('captured_at'))
    digest = hashlib.sha256(data).hexdigest()
    _atomic_write(thermal_record_path(path_file),
                  json.dumps({'sha256': digest, 'thermal': info['thermal']}, sort_keys=True), 'w')


def thermal_header(record):
    """The record as one compact JSON header value (X-Gantry-Thermal)."""
    return json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def thermal_check(address, stop_id, token, get=None):
    """When the camera is saved: '' if the stop is a thermal stop on the gantry, else why not.
    Never fails the save."""
    try:
        base = leaf_gantry_base_url(address)
    except LeafGantryError as err:
        return str(err)
    if get is None:
        import requests
        get = requests.get
    try:
        st = _get(get, f"{base}/api/v1/stops/{stop_id}", token, 'application/json', base,
                  LEAF_GANTRY_CHECK_TIMEOUT_SEC)
        if st.status_code != 200:
            _raise_for_answer(st, base, stop_id)
        sensor = (st.json() or {}).get('sensor')
        sn = _get(get, f"{base}/api/v1/sensors/{sensor}", token, 'application/json', base,
                  LEAF_GANTRY_CHECK_TIMEOUT_SEC)
        if sn.status_code == 200 and (sn.json() or {}).get('type') not in (None, 'tc001n'):
            return (f"Saved, but stop {stop_id} is taken by '{sensor}', which is not a thermal camera: "
                    f"use the leaf_gantry_rgb library for it")
    except LeafGantryError as err:
        return f"Saved, but: {err}"
    except Exception as err:  # noqa: BLE001 - only a warning on the page
        return f"Saved, but the gantry at {base} could not be reached ({type(err).__name__})"
    return ''


__all__ = ['IMAGES', 'DEFAULT_IMAGE', 'LEAF_GANTRY_DEFAULT_MAX_AGE_MIN', 'TEMPERATURE_SCALE', 'thermal_image',
           'thermal_stop_id', 'thermal_settings_json', 'thermal_settings_from_form', 'thermal_page_info',
           'thermal_fetch', 'thermal_save', 'thermal_record', 'thermal_record_path', 'thermal_header',
           'thermal_check']

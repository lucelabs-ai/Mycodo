# coding=utf-8
"""leaf_gantry_sht41: a Mycodo Input that relays one climate stop of a rack gantry.

The gantry (lucelabs-ai/leaf_gantry) carries a Sensirion SHT41 on its carriage. In every round
it stops at each registered climate stop, measures temperature and humidity, and keeps the
newest reading. This Input measures nothing itself. Each period it asks the gantry for one
stop's newest reading,

    GET http://<gantry address>/api/v1/stops/<stop id>/latest
    Authorization: Bearer <token>
    -> {"temperature_c": 23.41, "humidity_pct": 55.12, ...}

refuses it if it is older than the maximum age, and stores the sensor's own two values. Nothing
is derived. The same reading is stored again each period until the next round replaces it, as
the gantry cameras relay the newest photo; the gantry is never asked to move.

The stop id comes from the Stop ID option, or else from the Input's name (gantry-s01-h -> s01-h),
as for the gantry cameras (devices/luce_leaf_gantry_rgb.py, whose address and age helpers this
reuses).
"""
import copy
import math

from mycodo.devices.luce_leaf_gantry_rgb import LEAF_GANTRY_DEFAULT_MAX_AGE_MIN
from mycodo.devices.luce_leaf_gantry_rgb import LEAF_GANTRY_MAX_AGE_LIMIT_MIN
from mycodo.devices.luce_leaf_gantry_rgb import LEAF_GANTRY_TIMEOUT_SEC
from mycodo.devices.luce_leaf_gantry_rgb import LeafGantryError
from mycodo.devices.luce_leaf_gantry_rgb import _photo_age_min
from mycodo.devices.luce_leaf_gantry_rgb import _raise_for_answer
from mycodo.devices.luce_leaf_gantry_rgb import leaf_gantry_base_url
from mycodo.devices.luce_leaf_gantry_rgb import leaf_gantry_stop_id
from mycodo.inputs.base_input import AbstractInput

measurements_dict = {
    0: {
        'measurement': 'temperature',
        'unit': 'C'
    },
    1: {
        'measurement': 'humidity',
        'unit': 'percent'
    }
}

INPUT_INFORMATION = {
    'input_name_unique': 'LEAF_GANTRY_SHT41',
    'input_manufacturer': 'Luce',
    'input_name': 'Gantry SHT41 (leaf_gantry_sht41)',
    'input_name_short': 'Gantry SHT41',
    'input_library': 'leaf_gantry HTTP API',
    'measurements_name': 'Humidity/Temperature',
    'measurements_dict': measurements_dict,
    'message': "Relays one climate stop of a rack gantry: the newest temperature and humidity its "
               "SHT41 measured there. Name the Input gantry-<stop id> (for example gantry-s01-h) or "
               "fill in Stop ID. The gantry measures in its rounds; this Input never moves it, and "
               "stores the same reading each period until the next round replaces it.",

    'options_enabled': [
        'measurements_select',
        'period'
    ],
    'options_disabled': ['interface'],

    'dependencies_module': [],
    'interfaces': ['Mycodo'],

    'custom_options': [
        {
            'id': 'gantry_address',
            'type': 'text',
            'default_value': '',
            'required': True,
            'name': 'Gantry Address',
            'phrase': "The gantry's host and port, for example 192.168.1.50:8080 (port 8080 if left out)"
        },
        {
            'id': 'stop_id',
            'type': 'text',
            'default_value': '',
            'required': False,
            'name': 'Stop ID',
            'phrase': "The climate stop on the gantry, for example s01-h. Empty: taken from this "
                      "Input's name (gantry-s01-h)"
        },
        {
            'id': 'token',
            'type': 'text',
            'default_value': '',
            'required': False,
            'name': 'Access Token',
            'phrase': "A read token from the gantry's Integrations tab"
        },
        {
            'id': 'max_age_min',
            'type': 'float',
            'default_value': LEAF_GANTRY_DEFAULT_MAX_AGE_MIN,
            'required': True,
            'name': 'Maximum Reading Age (minutes)',
            'phrase': "Older readings are refused (no value is stored), so a stalled gantry shows "
                      "as missing data rather than as a constant value"
        }
    ]
}


def _number(reading, key):
    value = reading.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise LeafGantryError(f"The gantry's reading has no valid {key}")
    return float(value)


def leaf_gantry_fetch_reading(address, stop_id, token, max_age_min, get=None, now=None):
    """({'temperature_c', 'humidity_pct'}, info) for the stop's newest reading, or LeafGantryError.

    info: {'captured_at', 'capture_id', 'age_min', 'url'}. `get` and `now` are for tests.
    """
    base = leaf_gantry_base_url(address)
    url = f"{base}/api/v1/stops/{stop_id}/latest"
    import requests
    if get is None:
        get = requests.get
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f"Bearer {token}"
    try:
        response = get(url, headers=headers, timeout=LEAF_GANTRY_TIMEOUT_SEC)
    except requests.Timeout:
        raise LeafGantryError(f"The gantry at {base} did not answer within {sum(LEAF_GANTRY_TIMEOUT_SEC):g} s")
    except requests.ConnectionError as err:
        raise LeafGantryError(f"Gantry unreachable at {base} ({type(err).__name__})")
    except requests.RequestException as err:
        raise LeafGantryError(f"Request to the gantry at {base} failed: {err}")
    if response.status_code == 404:
        try:
            error = response.json().get('error')
        except ValueError:
            error = None
        if error == 'no_photo':
            raise LeafGantryError(
                f"The gantry has no reading yet for stop {stop_id}: is it in a round, and has a "
                f"round run since it was added?")
    if response.status_code != 200:
        _raise_for_answer(response, base, stop_id)
    content_type = response.headers.get('Content-Type', '')
    try:
        reading = response.json()
        if not isinstance(reading, dict):
            raise ValueError
    except ValueError:
        raise LeafGantryError(
            f"Stop {stop_id} on the gantry at {base} did not send a reading ({content_type or 'no content type'}): "
            f"is it a camera stop? Use a stop with the gantry's SHT41 sensor")
    values = {'temperature_c': _number(reading, 'temperature_c'),
              'humidity_pct': _number(reading, 'humidity_pct')}
    age = _photo_age_min(response.headers, now)
    if age > max_age_min:
        shown = f"{age:.1f}" if age < 10 else f"{age:.0f}"
        raise LeafGantryError(
            f"The newest reading of stop {stop_id} is {shown} min old (limit {max_age_min:g} min): "
            f"are rounds running on the gantry?")
    return values, {'captured_at': response.headers.get('X-Captured-At'),
                    'capture_id': response.headers.get('X-Capture-Id'),
                    'age_min': round(age, 2), 'url': url}


class InputModule(AbstractInput):
    """Relays the newest SHT41 reading of one gantry climate stop."""

    def __init__(self, input_dev, testing=False):
        super().__init__(input_dev, testing=testing, name=__name__)
        self.gantry_address = None
        self.stop_id = None
        self.token = None
        self.max_age_min = LEAF_GANTRY_DEFAULT_MAX_AGE_MIN
        self.input_name = getattr(input_dev, 'name', '') if input_dev is not None else ''
        self.last_capture_id = None

        if not testing:
            self.setup_custom_options(INPUT_INFORMATION['custom_options'], input_dev)

    def get_measurement(self):
        try:
            stop = leaf_gantry_stop_id(self.stop_id, self.input_name)
            max_age = float(self.max_age_min or LEAF_GANTRY_DEFAULT_MAX_AGE_MIN)
            if not 0 < max_age <= LEAF_GANTRY_MAX_AGE_LIMIT_MIN:
                max_age = LEAF_GANTRY_DEFAULT_MAX_AGE_MIN
            values, info = leaf_gantry_fetch_reading(
                self.gantry_address, stop, (self.token or '').strip(), max_age)
        except LeafGantryError as err:
            self.logger.error(str(err))
            return None

        if info['capture_id'] != self.last_capture_id:
            self.logger.debug(f"New reading from stop {stop}: {values} ({info['captured_at']})")
            self.last_capture_id = info['capture_id']

        self.return_dict = copy.deepcopy(measurements_dict)
        if self.is_enabled(0):
            self.value_set(0, values['temperature_c'])
        if self.is_enabled(1):
            self.value_set(1, values['humidity_pct'])
        return self.return_dict

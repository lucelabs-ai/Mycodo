# coding=utf-8
"""
Mycodo input (luce): ONE DFRobot SEN0641 PAR sensor (400-700 nm) over RS485 Modbus RTU.

Channel and unit (what the hub's device profile reads):
  0  ppfd  umol_m2_s   -> contract property light_intensity, MicroMOL-PER-M2-SEC (no conversion)
The ppfd measurement and umol_m2_s unit are added to mycodo/config_devices_units.py in the same change.

The sensor ships at address 1, 4800 baud, 8N1 (DFRobot wiki, Reference page docs/20337).
Register 0x0000 (function 03) is the PPFD in umol/m2/s as an integer, so no scaling.

It can share an RS485 bus with the SEN0601 probes only after its baud is set to the bus's (9600 on
leaf04) and it has a free address; both are register writes done once on the bench, not here.
Every read takes the same file lock as luce_sen0601, so inputs on one bus never talk at once.

STATUS: register map from the DFRobot SEN0641 wiki; the same read was confirmed on the bench with
par_tool.py on 2026-12-15 (Windows laptop, Waveshare USB-RS485). Not yet run on a Pi.
"""
import copy
import fcntl
import time

from mycodo.inputs.base_input import AbstractInput

# Shared with luce_sen0601: one lock for every luce RS485 input, so a shared bus is used by one at a time.
LOCK_FILE = '/tmp/sen0601_rs485.lock'

REG_PAR = 0x0000

measurements_dict = {
    0: {'measurement': 'ppfd', 'unit': 'umol_m2_s'},
}

INPUT_INFORMATION = {
    'input_name_unique': 'DFROBOT_SEN0641_RS485',
    'input_manufacturer': 'DFRobot',
    'input_name': 'SEN0641 PAR (RS485 Modbus)',
    'input_library': 'minimalmodbus',
    'measurements_name': 'PPFD',
    'measurements_dict': measurements_dict,
    'url_manufacturer': 'https://wiki.dfrobot.com/sen0641/',
    'options_enabled': ['uart_location', 'uart_baud_rate', 'measurements_select', 'period', 'pre_output'],
    'options_disabled': ['interface'],
    'dependencies_module': [
        ('pip-pypi', 'minimalmodbus', 'minimalmodbus==2.1.1'),
    ],
    'interfaces': ['UART'],
    'uart_location': '/dev/ttyUSB0',
    'uart_baud_rate': 4800,
    'custom_options': [
        {
            'id': 'modbus_address',
            'type': 'integer',
            'default_value': 1,
            'required': True,
            'name': 'Modbus address',
            'phrase': 'Address of this sensor on the RS485 bus (1-254; factory default 1)',
        },
    ],
}


class InputModule(AbstractInput):
    """Reads PPFD from one SEN0641 on an RS485 bus."""

    def __init__(self, input_dev, testing=False):
        super().__init__(input_dev, testing=testing, name=__name__)
        self.modbus_address = None
        self.port = None
        self.baud = 4800
        if not testing:
            self.setup_custom_options(INPUT_INFORMATION['custom_options'], input_dev)
            self.try_initialize()

    def initialize(self):
        import minimalmodbus  # noqa: F401  (fails here, in the log, if the library is missing)
        self.port = self.input_dev.uart_location
        self.baud = getattr(self.input_dev, 'baud_rate', None) or 4800

    def _read_once(self):
        import minimalmodbus
        inst = minimalmodbus.Instrument(self.port, int(self.modbus_address), mode=minimalmodbus.MODE_RTU)
        inst.serial.baudrate = self.baud
        inst.serial.bytesize = 8
        inst.serial.parity = minimalmodbus.serial.PARITY_NONE
        inst.serial.stopbits = 1
        inst.serial.timeout = 0.5
        inst.clear_buffers_before_each_transaction = True
        inst.close_port_after_each_call = True
        return inst.read_register(REG_PAR, 0, functioncode=3)

    def get_measurement(self):
        self.return_dict = copy.deepcopy(measurements_dict)
        raw = None
        last_err = None
        with open(LOCK_FILE, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                for _ in range(2):  # the first read after power-on can miss
                    try:
                        raw = self._read_once()
                        break
                    except Exception as err:
                        last_err = err
                        time.sleep(0.3)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
        if raw is None:
            self.logger.error(f"SEN0641 address {self.modbus_address}: no reply ({last_err})")
            return None
        if self.is_enabled(0):
            self.value_set(0, float(raw))
        return self.return_dict

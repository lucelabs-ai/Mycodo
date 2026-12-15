# coding=utf-8
"""
Mycodo input (luce): ONE DFRobot SEN0601 substrate probe (moisture, temperature, EC)
on an RS485 bus shared with other SEN0601 probes (USB-RS485 adapter on leaf04).

Add this input once per probe (one probe = one shelf on the hub):
  Substrate Shelf 01 -> Modbus address 1
  Substrate Shelf 02 -> Modbus address 2
  Substrate Shelf 03 -> Modbus address 3
All three use the same UART device (/dev/serial/by-id/...FTDI...), baud 9600.

The inputs share one serial port, so every read takes a file lock
(/tmp/sen0601_rs485.lock) first: only one input talks on the bus at a time.

Channels and units (what the hub's device profile reads):
  0  moisture                 percent
  1  temperature              C
  2  electrical_conductivity  uS_cm  (the bridge divides by 1000 to mS/cm)

STATUS: running on leaf04 since 2026-12-10. Register map from the DFRobot SEN0601 wiki
(0x0000 moisture / 10, 0x0001 temperature / 10 signed, 0x0002 EC uS/cm), tested with
sen0601_tool.py on 2026-12-10.
"""
import copy
import fcntl
import time

from mycodo.inputs.base_input import AbstractInput

LOCK_FILE = '/tmp/sen0601_rs485.lock'

measurements_dict = {
    0: {'measurement': 'moisture', 'unit': 'percent'},
    1: {'measurement': 'temperature', 'unit': 'C'},
    2: {'measurement': 'electrical_conductivity', 'unit': 'uS_cm'},
}

INPUT_INFORMATION = {
    'input_name_unique': 'DFROBOT_SEN0601_RS485',
    'input_manufacturer': 'DFRobot',
    'input_name': 'SEN0601 (RS485 Modbus, one probe)',
    'input_library': 'minimalmodbus',
    'measurements_name': 'Moisture/Temperature/EC',
    'measurements_dict': measurements_dict,
    'url_manufacturer': 'https://wiki.dfrobot.com/sen0601/',
    'options_enabled': ['uart_location', 'uart_baud_rate', 'measurements_select', 'period', 'pre_output'],
    'options_disabled': ['interface'],
    'dependencies_module': [
        ('pip-pypi', 'minimalmodbus', 'minimalmodbus==2.1.1'),
    ],
    'interfaces': ['UART'],
    'uart_location': '/dev/ttyUSB0',
    'uart_baud_rate': 9600,
    'custom_options': [
        {
            'id': 'modbus_address',
            'type': 'integer',
            'default_value': 1,
            'required': True,
            'name': 'Modbus address',
            'phrase': 'Address of this probe on the RS485 bus (1-254)',
        },
    ],
}


class InputModule(AbstractInput):
    """Reads moisture, temperature and EC from one SEN0601 on a shared RS485 bus."""

    def __init__(self, input_dev, testing=False):
        super().__init__(input_dev, testing=testing, name=__name__)
        self.modbus_address = None
        self.port = None
        self.baud = 9600
        if not testing:
            self.setup_custom_options(INPUT_INFORMATION['custom_options'], input_dev)
            self.try_initialize()

    def initialize(self):
        import minimalmodbus  # noqa: F401  (fails here, in the log, if the library is missing)
        self.port = self.input_dev.uart_location
        self.baud = getattr(self.input_dev, 'baud_rate', None) or 9600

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
        return inst.read_registers(0x0000, 3, functioncode=3)

    def get_measurement(self):
        self.return_dict = copy.deepcopy(measurements_dict)
        regs = None
        last_err = None
        with open(LOCK_FILE, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                for _ in range(2):  # the first read after power-on can miss
                    try:
                        regs = self._read_once()
                        break
                    except Exception as err:
                        last_err = err
                        time.sleep(0.3)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
        if regs is None:
            self.logger.error(f"SEN0601 address {self.modbus_address}: no reply ({last_err})")
            return None
        temp_raw = regs[1] - 0x10000 if regs[1] & 0x8000 else regs[1]
        if self.is_enabled(0):
            self.value_set(0, regs[0] / 10.0)
        if self.is_enabled(1):
            self.value_set(1, temp_raw / 10.0)
        if self.is_enabled(2):
            self.value_set(2, float(regs[2]))
        return self.return_dict

"""BME280 temperature/humidity/pressure sensor driver.

Communicates via I2C using smbus2. Uses forced mode for on-demand
single measurements. Implements the Bosch compensation formulas
from the BME280 datasheet (floating-point version).
"""

import struct
import time
import logging

from smbus2 import SMBus

logger = logging.getLogger(__name__)

# Registers
_REG_ID = 0xD0
_REG_RESET = 0xE0
_REG_CTRL_HUM = 0xF2
_REG_STATUS = 0xF3
_REG_CTRL_MEAS = 0xF4
_REG_CONFIG = 0xF5
_REG_DATA = 0xF7       # 0xF7-0xFE (8 bytes burst)

# Calibration register blocks
_REG_CALIB_T_P = 0x88  # 0x88-0x9F (26 bytes: T1-T3 + P1-P9)
_REG_CALIB_H1 = 0xA1   # 1 byte
_REG_CALIB_H2 = 0xE1   # 0xE1-0xE7 (7 bytes: H2-H6)

_CHIP_ID = 0x60
_RESET_CMD = 0xB6

# Oversampling
OSRS_OFF = 0b000
OSRS_X1 = 0b001
OSRS_X2 = 0b010
OSRS_X4 = 0b011
OSRS_X8 = 0b100
OSRS_X16 = 0b101

# Mode
MODE_SLEEP = 0b00
MODE_FORCED = 0b01
MODE_NORMAL = 0b11


class BME280:
    """BME280 sensor driver using I2C and forced mode."""

    def __init__(self, bus_num=1, address=0x76):
        self._bus_num = bus_num
        self._addr = address
        self._bus = None
        self._t_fine = 0

        # Calibration data (populated by _read_calibration)
        self._dig_T1 = 0
        self._dig_T2 = 0
        self._dig_T3 = 0
        self._dig_P1 = 0
        self._dig_P2 = 0
        self._dig_P3 = 0
        self._dig_P4 = 0
        self._dig_P5 = 0
        self._dig_P6 = 0
        self._dig_P7 = 0
        self._dig_P8 = 0
        self._dig_P9 = 0
        self._dig_H1 = 0
        self._dig_H2 = 0
        self._dig_H3 = 0
        self._dig_H4 = 0
        self._dig_H5 = 0
        self._dig_H6 = 0

    def open(self):
        """Initialize the sensor: verify chip ID, soft-reset, read calibration."""
        self._bus = SMBus(self._bus_num)

        chip_id = self._bus.read_byte_data(self._addr, _REG_ID)
        if chip_id != _CHIP_ID:
            raise RuntimeError(
                f"BME280 not found at 0x{self._addr:02X}. "
                f"Chip ID: 0x{chip_id:02X} (expected 0x{_CHIP_ID:02X})"
            )

        # Soft reset
        self._bus.write_byte_data(self._addr, _REG_RESET, _RESET_CMD)
        time.sleep(0.01)  # Wait for reset (startup time max 2ms per datasheet)

        # Wait for calibration data to become available
        while self._bus.read_byte_data(self._addr, _REG_STATUS) & 0x01:
            time.sleep(0.001)

        self._read_calibration()

        # Configure: humidity x1, temp x1, pressure x1, IIR filter off
        self._bus.write_byte_data(self._addr, _REG_CTRL_HUM, OSRS_X1)
        self._bus.write_byte_data(self._addr, _REG_CONFIG, 0x00)
        # Write ctrl_meas last (activates ctrl_hum changes). Start in sleep mode.
        self._bus.write_byte_data(
            self._addr, _REG_CTRL_MEAS,
            (OSRS_X1 << 5) | (OSRS_X1 << 2) | MODE_SLEEP
        )

        logger.info("BME280 initialized at 0x%02X on bus %d", self._addr, self._bus_num)

    def close(self):
        """Close the I2C bus."""
        if self._bus:
            self._bus.close()
            self._bus = None

    def read(self):
        """Trigger a forced-mode measurement and return compensated values.

        Returns:
            dict with keys:
                temperature_c (float): Temperature in Celsius
                temperature_f (float): Temperature in Fahrenheit
                humidity (float): Relative humidity in %
                pressure_hpa (float): Pressure in hPa
        """
        # Trigger forced measurement
        self._bus.write_byte_data(
            self._addr, _REG_CTRL_MEAS,
            (OSRS_X1 << 5) | (OSRS_X1 << 2) | MODE_FORCED
        )

        # Wait for measurement to complete (max ~10ms for x1 oversampling)
        for _ in range(20):
            status = self._bus.read_byte_data(self._addr, _REG_STATUS)
            if not (status & 0x08):  # measuring bit
                break
            time.sleep(0.001)

        # Burst read all data registers: press(3) + temp(3) + hum(2) = 8 bytes
        data = self._bus.read_i2c_block_data(self._addr, _REG_DATA, 8)

        # Assemble raw 20-bit pressure, 20-bit temperature, 16-bit humidity
        adc_p = (data[0] << 12) | (data[1] << 4) | (data[2] >> 4)
        adc_t = (data[3] << 12) | (data[4] << 4) | (data[5] >> 4)
        adc_h = (data[6] << 8) | data[7]

        # Compensate (temperature must be first to set t_fine)
        temp_c = self._compensate_temperature(adc_t)
        pres_pa = self._compensate_pressure(adc_p)
        hum_rh = self._compensate_humidity(adc_h)

        return {
            "temperature_c": round(temp_c, 2),
            "temperature_f": round(temp_c * 9.0 / 5.0 + 32.0, 2),
            "humidity": round(hum_rh, 2),
            "pressure_hpa": round(pres_pa / 100.0, 2),
        }

    # -- Calibration ----------------------------------------------------------

    def _read_calibration(self):
        """Read factory calibration data from the sensor."""
        # Block 1: temperature + pressure (0x88-0xA1, 26 bytes)
        cal1 = self._bus.read_i2c_block_data(self._addr, _REG_CALIB_T_P, 26)

        # Unpack little-endian: T1(H), T2(h), T3(h), P1(H), P2-P9(h)
        # H=uint16, h=int16. 12 values = 24 bytes, plus 2 unused = 26 read.
        vals = struct.unpack("<HhhHhhhhhhhh", bytes(cal1[:24]))
        self._dig_T1 = vals[0]
        self._dig_T2 = vals[1]
        self._dig_T3 = vals[2]
        self._dig_P1 = vals[3]
        self._dig_P2 = vals[4]
        self._dig_P3 = vals[5]
        self._dig_P4 = vals[6]
        self._dig_P5 = vals[7]
        self._dig_P6 = vals[8]
        self._dig_P7 = vals[9]
        self._dig_P8 = vals[10]
        self._dig_P9 = vals[11]

        # Block 2: humidity H1 (0xA1, 1 byte)
        self._dig_H1 = self._bus.read_byte_data(self._addr, _REG_CALIB_H1)

        # Block 3: humidity H2-H6 (0xE1-0xE7, 7 bytes)
        cal2 = self._bus.read_i2c_block_data(self._addr, _REG_CALIB_H2, 7)

        self._dig_H2 = struct.unpack_from("<h", bytes(cal2), 0)[0]
        self._dig_H3 = cal2[2]
        # H4 and H5 share register 0xE5
        self._dig_H4 = (cal2[3] << 4) | (cal2[4] & 0x0F)
        if self._dig_H4 & 0x800:
            self._dig_H4 -= 4096  # sign extend 12-bit
        self._dig_H5 = (cal2[5] << 4) | ((cal2[4] >> 4) & 0x0F)
        if self._dig_H5 & 0x800:
            self._dig_H5 -= 4096  # sign extend 12-bit
        self._dig_H6 = struct.unpack_from("<b", bytes(cal2), 6)[0]

        logger.debug(
            "Calibration: T=(%d,%d,%d) P=(%d,%d,%d,%d,%d,%d,%d,%d,%d) "
            "H=(%d,%d,%d,%d,%d,%d)",
            self._dig_T1, self._dig_T2, self._dig_T3,
            self._dig_P1, self._dig_P2, self._dig_P3,
            self._dig_P4, self._dig_P5, self._dig_P6,
            self._dig_P7, self._dig_P8, self._dig_P9,
            self._dig_H1, self._dig_H2, self._dig_H3,
            self._dig_H4, self._dig_H5, self._dig_H6,
        )

    # -- Compensation (floating-point, from BME280 datasheet) -----------------

    def _compensate_temperature(self, adc_t):
        """Compensate raw temperature ADC value. Sets self._t_fine.

        Returns temperature in degrees Celsius.
        """
        var1 = (adc_t / 16384.0 - self._dig_T1 / 1024.0) * self._dig_T2
        var2 = (
            (adc_t / 131072.0 - self._dig_T1 / 8192.0)
            * (adc_t / 131072.0 - self._dig_T1 / 8192.0)
        ) * self._dig_T3
        self._t_fine = int(var1 + var2)
        return (var1 + var2) / 5120.0

    def _compensate_pressure(self, adc_p):
        """Compensate raw pressure ADC value. Requires _t_fine to be set.

        Returns pressure in Pascals.
        """
        var1 = self._t_fine / 2.0 - 64000.0
        var2 = var1 * var1 * self._dig_P6 / 32768.0
        var2 = var2 + var1 * self._dig_P5 * 2.0
        var2 = var2 / 4.0 + self._dig_P4 * 65536.0
        var1 = (
            self._dig_P3 * var1 * var1 / 524288.0 + self._dig_P2 * var1
        ) / 524288.0
        var1 = (1.0 + var1 / 32768.0) * self._dig_P1
        if var1 == 0.0:
            return 0.0
        p = 1048576.0 - adc_p
        p = (p - var2 / 4096.0) * 6250.0 / var1
        var1 = self._dig_P9 * p * p / 2147483648.0
        var2 = p * self._dig_P8 / 32768.0
        return p + (var1 + var2 + self._dig_P7) / 16.0

    def _compensate_humidity(self, adc_h):
        """Compensate raw humidity ADC value. Requires _t_fine to be set.

        Returns relative humidity in %.
        """
        h = self._t_fine - 76800.0
        if h == 0.0:
            return 0.0
        h = (
            adc_h - (self._dig_H4 * 64.0 + self._dig_H5 / 16384.0 * h)
        ) * (
            self._dig_H2 / 65536.0
            * (
                1.0
                + self._dig_H6 / 67108864.0
                * h
                * (1.0 + self._dig_H3 / 67108864.0 * h)
            )
        )
        h = h * (1.0 - self._dig_H1 * h / 524288.0)
        return max(0.0, min(100.0, h))

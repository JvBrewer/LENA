"""Драйверы ввода-вывода и универсальный адаптер железа — без привязки к производителю."""
import os
import shutil
import struct
import tempfile
import time
import unittest

from tests.helpers import config
from tests.fake_devices import FakeModbus, FakeMqttBroker

from agropilot.io import Point, make_driver
from agropilot.io.modbus import crc16, decode, encode, read_pdu
from agropilot.io.mqtt import parse_payload
from agropilot.io.onewire import parse_w1_slave
from agropilot.hardware import Commands
from agropilot.config import load_config


class ModbusCodecTest(unittest.TestCase):
    def test_crc_matches_reference(self):
        # эталонный кадр «устройство 1, читать 2 holding-регистра с 0»: CRC = C4 0B
        self.assertEqual(b"\xc4\x0b", struct.pack("<H", crc16(bytes([1]) + read_pdu(3, 0, 2))))

    def test_decode_types(self):
        pdu = bytes([3, 4]) + struct.pack(">HH", 0xFFFF, 0x0001)
        self.assertEqual(65535, decode("holding", pdu, "u16"))
        self.assertEqual(-1, decode("holding", pdu, "s16"))
        self.assertEqual(0xFFFF0001, decode("holding", pdu, "u32"))
        self.assertEqual(0x0001FFFF, decode("holding", pdu, "u32", "little"))
        f = struct.unpack(">HH", struct.pack(">f", 21.5))
        self.assertAlmostEqual(21.5, decode("holding", bytes([3, 4]) + struct.pack(">HH", *f), "f32"))
        self.assertEqual(list(f), encode(21.5, "f32"))


class ModbusTcpDriverTest(unittest.TestCase):
    def setUp(self):
        self.dev = FakeModbus()
        self.drv = make_driver("plc", {"type": "modbus", "transport": "tcp", "host": "127.0.0.1",
                                       "port": self.dev.port, "poll_s": 3600})

    def tearDown(self):
        self.drv.stop()
        self.dev.close()

    def test_read_scaled_signed_and_write_coil(self):
        self.dev.input[(1, 1)] = (-52) & 0xFFFF            # −5.2 °C ×10
        temp = Point.from_cfg("air_temp", "sensor", {"driver": "plc", "unit": 1, "table": "input",
                                                     "address": 1, "dtype": "s16", "scale": 0.1})
        relay = Point.from_cfg("heater", "actuator", {"driver": "plc", "unit": 3, "table": "coil", "address": 3})
        self.drv.start([temp, relay])
        self.drv.poll_once()
        self.assertAlmostEqual(-5.2, self.drv.read(temp)[0], places=5)
        self.drv.write(relay, True)
        self.assertEqual(("coil", 3, 3, True), self.dev.writes[-1])

    def test_missing_register_counts_as_error_not_crash(self):
        p = Point.from_cfg("air_rh", "sensor", {"driver": "plc", "unit": 9, "table": "holding", "address": 7})
        self.drv.start([p])
        self.drv.poll_once()
        self.assertIsNone(self.drv.read(p))
        self.assertGreaterEqual(self.drv.errors, 1)


class MqttTest(unittest.TestCase):
    def test_payload_parsing(self):
        self.assertEqual(23.5, parse_payload(b" 23.5 "))
        self.assertEqual(1.0, parse_payload(b"ON"))
        self.assertEqual(0.0, parse_payload(b"off"))
        self.assertEqual(19.0, parse_payload(b'{"sensor": {"temperature": 19}}', "sensor.temperature"))

    def test_presets_wirenboard_and_generic(self):
        broker = FakeMqttBroker()
        broker.install()
        try:
            wb = make_driver("wb", {"type": "mqtt", "preset": "wirenboard"})
            p = Point.from_cfg("fan", "actuator", {"driver": "wb", "topic": "/devices/r/controls/K1"})
            wb.start([p])
            wb.write(p, True)
            self.assertEqual(("/devices/r/controls/K1/on", "1"), broker.published[-1])

            ha = make_driver("ha", {"type": "mqtt", "preset": "generic"})
            q = Point.from_cfg("pump", "actuator", {"driver": "ha", "command_topic": "gh/switch/pump/command"})
            s = Point.from_cfg("air_temp", "sensor", {"driver": "ha", "topic": "gh/sensor/t/state"})
            ha.start([q, s])
            ha.write(q, False)
            self.assertEqual(("gh/switch/pump/command", "OFF"), broker.published[-1])
            broker.send("gh/sensor/t/state", "24.25")
            self.assertEqual(24.25, ha.read(s)[0])
            # текстовые команды — трекеру панелей
            tr = Point.from_cfg("tracker", "actuator", {"driver": "ha", "command_topic": "agropilot/tracker/cmd"})
            ha.write(tr, "wind 12.5")
            self.assertEqual(("agropilot/tracker/cmd", "wind 12.5"), broker.published[-1])
        finally:
            broker.uninstall()


class OneWireTest(unittest.TestCase):
    def test_parse_and_driver(self):
        ok = "72 01 4b 46 7f ff 0e 10 57 : crc=57 YES\n72 01 4b 46 7f ff 0e 10 57 t=23125\n"
        self.assertEqual(23.125, parse_w1_slave(ok))
        self.assertIsNone(parse_w1_slave(ok.replace("YES", "NO")))          # ошибка контрольной суммы
        self.assertIsNone(parse_w1_slave(ok.replace("23125", "85000")))     # значение по включению
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "28-abc"))
            with open(os.path.join(d, "28-abc", "w1_slave"), "w") as f:
                f.write(ok)
            drv = make_driver("w1", {"type": "onewire", "base_dir": d, "poll_s": 3600})
            p = Point.from_cfg("soil_temp", "sensor", {"driver": "w1", "sensor_id": "28-abc"})
            drv.start([p])
            drv.poll_once()
            self.assertEqual(23.125, drv.read(p)[0])
            drv.stop()
        finally:
            shutil.rmtree(d)


class FieldHardwareTest(unittest.TestCase):
    """Полный цикл на «Raspberry Pi + Modbus», только по TCP и с поддельными модулями."""

    def setUp(self):
        self.dev = FakeModbus()
        self.tmp = tempfile.mkdtemp()
        cfg = load_config(hardware_file="hardware/raspberrypi-modbus.yaml")
        hw = cfg["hardware"]
        hw["drivers"] = {"rs485": {"type": "modbus", "transport": "tcp", "host": "127.0.0.1",
                                   "port": self.dev.port, "poll_s": 3600}}
        hw["sensors"].pop("soil_temp")                           # 1-Wire в этом тесте не нужен
        hw["camera"] = {}
        hw["weather"] = {"enabled": False}
        hw["window"]["travel_s"] = 0.2
        hw["heartbeat"] = {"file": os.path.join(self.tmp, "hb")}
        self.dev.input[(1, 1)] = 215          # 21.5 °C
        self.dev.input[(1, 2)] = 650          # 65 %
        self.dev.holding[(2, 0)] = 712        # 71.2 %
        self.dev.input[(4, 0x3102)] = 12000   # младшее слово: 120.00 Вт
        self.dev.input[(4, 0x3103)] = 0
        self.dev.input[(4, 0x311A)] = 87
        from agropilot.field import FieldHardware
        self.hw = FieldHardware(cfg)
        self.drv = self.hw.drivers["rs485"]

    def tearDown(self):
        self.drv.stop()
        self.dev.close()
        shutil.rmtree(self.tmp)

    def test_reads_all_sensors_with_scaling(self):
        self.drv.poll_once()
        r = self.hw.read()
        self.assertAlmostEqual(21.5, r.air_temp)
        self.assertAlmostEqual(65.0, r.air_rh)
        self.assertAlmostEqual(71.2, r.soil_moisture)
        self.assertAlmostEqual(120.0, r.pv_w)
        self.assertEqual(87, r.battery_soc)
        self.assertEqual([], r.stale)

    def test_stale_sensor_is_reported(self):
        self.drv.poll_once()
        self.hw.sensors["air_temp"].max_age_s = 0.05
        time.sleep(0.1)
        r = self.hw.read()
        self.assertIn("air_temp", r.stale)
        self.assertAlmostEqual(21.5, r.air_temp)      # последнее известное значение, но помечено

    def test_commands_reach_relays_and_window_relays_never_both_on(self):
        self.hw.apply(Commands(heater=True, led=40, window=100))
        coils = self.dev.coils
        self.assertTrue(coils[(3, 3)])                  # обогрев
        self.assertTrue(coils[(3, 6)])                  # фитосвет (без диммера — вкл)
        self.assertTrue(coils[(3, 0)])                  # форточка открывается
        self.assertFalse(coils.get((3, 1), False))      # реле «закрыть» выключено
        time.sleep(0.3)
        self.hw.read()                                  # время хода прошло — оба реле отпущены
        self.assertFalse(coils[(3, 0)])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "hb")))   # пульс для защитного слоя

    def test_all_example_hardware_files_are_valid(self):
        from agropilot.field import SENSORS
        for f in os.listdir("hardware"):
            cfg = load_config(hardware_file="hardware/" + f)
            hw = cfg["hardware"]
            self.assertTrue(set(hw["sensors"]) <= set(SENSORS), f)
            self.assertIn("air_temp", hw["sensors"], f)
            for p in list(hw["sensors"].values()) + list(hw["actuators"].values()):
                self.assertIn(p["driver"], hw["drivers"], f)


if __name__ == "__main__":
    unittest.main()

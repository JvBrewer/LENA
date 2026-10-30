"""Стартовый набор Wiren Board: поиск модулей по «*», датчики с Али через wb-mqtt-serial, крышка, питание от сети."""
import os
import shutil
import tempfile
import time
import unittest

from tests.helpers import config, profiles, ts
from tests.fake_devices import FakeMqttBroker, FakeModbus

from agropilot.config import load_config
from agropilot.energy import EnergyManager
from agropilot.engine import GrowEngine
from agropilot.hardware import Commands, Readings
from agropilot.io import make_driver
from agropilot.io.base import Point


class WildcardTest(unittest.TestCase):
    def test_device_found_by_pattern(self):
        broker = FakeMqttBroker()
        broker.install()
        try:
            d = make_driver("wb", {"type": "mqtt", "preset": "wirenboard"})
            t = Point.from_cfg("air_temp", "sensor", {"driver": "wb", "topic": "/devices/wb-msw-v4_*/controls/Temperature"})
            k1 = Point.from_cfg("fan", "actuator", {"driver": "wb", "topic": "/devices/wb-mr6c_*/controls/K1"})
            d.start([t, k1])
            with self.assertRaises(ValueError):
                d.write(k1, True)                                   # модуль ещё не нашёлся — не пишем наугад
            broker.send("/devices/wb-msw-v4_42/controls/Temperature", "23.4")
            broker.send("/devices/wb-msw-v4_77/controls/Temperature", "99")      # второй такой же — игнор
            self.assertEqual(23.4, d.read(t)[0])
            broker.send("/devices/wb-mr6c_131/controls/K1", "0")
            d.write(k1, True)
            self.assertEqual(("/devices/wb-mr6c_131/controls/K1/on", "1"), broker.published[-1])
        finally:
            broker.uninstall()


class StarterFieldTest(unittest.TestCase):
    """Щит со схемы: WB8 + WB-MRPS6 + WB-MS v.2, крышка на линейном актуаторе (K5 открыть, K6 закрыть)."""
    def setUp(self):
        self.broker = FakeMqttBroker()
        self.broker.install()
        self.tmp = tempfile.mkdtemp()
        cfg = load_config(hardware_file="hardware/wirenboard-starter.yaml")
        hw = cfg["hardware"]
        hw["camera"] = {}
        hw["weather"] = {"enabled": False}
        hw["heartbeat"] = {"file": os.path.join(self.tmp, "hb")}
        hw["window"]["travel_s"] = 0.2
        from agropilot.field import FieldHardware
        self.hw = FieldHardware(cfg)

    def tearDown(self):
        for d in self.hw.drivers.values():
            d.stop()
        self.broker.uninstall()
        shutil.rmtree(self.tmp)

    def relay(self, k):
        return [v for t, v in self.broker.published if t == "/devices/wb-mrps6_120/controls/K%d/on" % k]

    def test_readings_relays_and_lid(self):
        for k, v in (("Temperature", "26.5"), ("Humidity", "71"), ("Illuminance", "5400"), ("CO2", "640")):
            self.broker.send("/devices/wb-msw-v4_33/controls/" + k, v)
        self.broker.send("/devices/soil_sensor_1/controls/Humidity", "34.5")        # шаблон из deploy/wirenboard
        self.broker.send("/devices/soil_sensor_1/controls/Temperature", "17.2")
        self.broker.send("/devices/par_sensor_2/controls/PAR", "212")
        for k in range(1, 7):
            self.broker.send("/devices/wb-mrps6_120/controls/K%d" % k, "0")
        r = self.hw.read()
        self.assertAlmostEqual(26.5, r.air_temp)
        self.assertAlmostEqual(71, r.air_rh)
        self.assertEqual(640, r.co2)
        self.assertAlmostEqual(34.5, r.soil_moisture)
        self.assertAlmostEqual(17.2, r.soil_temp)
        self.assertAlmostEqual(212, r.ppfd)                         # ФАР с датчика, а не пересчёт из люксов
        self.assertEqual("two_relays", self.hw.window_type)
        self.hw.apply(Commands(window=100, fan=True, led=100))
        self.assertEqual(["1"], self.relay(1))                       # K1 — свет
        self.assertEqual(["1"], self.relay(2))                       # K2 — вентилятор
        self.assertEqual("1", self.relay(5)[-1])                     # K5 — открыть крышку
        self.assertNotIn("1", self.relay(6))                         # K6 при этом выключено
        time.sleep(0.3)
        self.hw.read()                                               # ход кончился — оба реле выключены
        self.assertEqual("0", self.relay(5)[-1])
        self.hw.apply(Commands(window=0))
        self.assertEqual("1", self.relay(6)[-1])                     # закрываем: K6, а K5 выключено
        self.assertEqual("0", self.relay(5)[-1])

    def test_ms_and_msw_both_match(self):
        self.broker.send("/devices/wb-msw-v4_25/controls/Temperature", "21.0")
        self.assertAlmostEqual(21.0, self.hw.read().air_temp)


class TemplatesTest(unittest.TestCase):
    def test_wb_templates_valid(self):
        import json
        par = json.load(open("deploy/wirenboard/config-par-sensor.json"))["device"]["channels"][0]
        self.assertEqual((0, 1), (par["address"], par["scale"]))       # по инструкции Renke: регистр 0, без множителя
        soil = json.load(open("deploy/wirenboard/config-soil-sensor.json"))["device"]["channels"]
        addrs = [c["address"] for c in soil]
        self.assertEqual(sorted(addrs), list(range(7)))                 # 7 разных регистров, без повторов


class MainsPowerTest(unittest.TestCase):
    def test_mains_never_saves(self):
        cfg = config()
        cfg["energy"]["source"] = "mains"
        eng = GrowEngine(profiles(), state_path=None)
        eng.start("lettuce", ts(hour=6))
        sp = eng.setpoints(ts(hour=12))
        pol = EnergyManager(cfg).plan(Readings(time=ts(), battery_soc=5), sp, [], 0, 12)
        self.assertEqual("normal", pol.mode)
        self.assertEqual(sp.dli, pol.dli_target)
        self.assertEqual("full", pol.heat_mode)


if __name__ == "__main__":
    unittest.main()

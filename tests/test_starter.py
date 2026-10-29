"""Стартовый набор Wiren Board: поиск модулей по «*», вентилятор вместо форточки, питание от сети."""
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
    def setUp(self):
        self.broker = FakeMqttBroker()
        self.broker.install()
        self.dev = FakeModbus()
        self.tmp = tempfile.mkdtemp()
        cfg = load_config(hardware_file="hardware/wirenboard-starter.yaml")
        hw = cfg["hardware"]
        hw["drivers"]["soil"] = {"type": "modbus", "transport": "tcp", "host": "127.0.0.1", "port": self.dev.port, "poll_s": 3600}
        hw["camera"] = {}
        hw["weather"] = {"enabled": False}
        hw["heartbeat"] = {"file": os.path.join(self.tmp, "hb")}
        self.dev.holding[(1, 0)] = 634          # 63.4 %
        self.dev.holding[(1, 1)] = 185          # 18.5 °C
        from agropilot.field import FieldHardware
        self.hw = FieldHardware(cfg)

    def tearDown(self):
        for d in self.hw.drivers.values():
            d.stop()
        self.dev.close()
        self.broker.uninstall()
        shutil.rmtree(self.tmp)

    def test_readings_and_fan_instead_of_window(self):
        for k, v in (("Temperature", "26.5"), ("Humidity", "71"), ("CO2", "640")):
            self.broker.send("/devices/wb-msw-v4_25/controls/" + k, v)
        self.broker.send("/devices/wb-mr6c_120/controls/Input 1", "1")
        for k in range(1, 7):
            self.broker.send("/devices/wb-mr6c_120/controls/K%d" % k, "0")
        self.hw.drivers["soil"].poll_once()
        r = self.hw.read()
        self.assertAlmostEqual(26.5, r.air_temp)
        self.assertAlmostEqual(63.4, r.soil_moisture)
        self.assertAlmostEqual(18.5, r.soil_temp)
        self.assertEqual(100, r.tank_level)
        self.hw.apply(Commands(window=40))                          # регулятор хочет проветрить
        self.assertIn(("/devices/wb-mr6c_120/controls/K1/on", "1"), self.broker.published)
        self.broker.send("/devices/wb-mr6c_120/controls/Input 1", "0")
        self.assertEqual(0, self.hw.read().tank_level)              # бак пуст (или оборван провод)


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

"""Независимый защитный слой: правила и работа через Modbus."""
import os
import shutil
import tempfile
import time
import unittest

from tests.helpers import config
from tests.fake_devices import FakeModbus

from agropilot.safety import decide, SafetyState, LIMITS, SafetyService
from agropilot.config import load_config


class SafetyRulesTest(unittest.TestCase):
    def d(self, t=20, soil=70, hb=10, pump=None, st=None, now=1000.0):
        st = st or SafetyState()
        return decide(now, {"air_temp": t, "soil_moisture": soil, "pump_state": pump}, hb, st, LIMITS), st

    def test_normal_does_nothing(self):
        out, st = self.d()
        self.assertEqual({}, out)
        self.assertFalse(st.fallback)

    def test_overheat_and_frost_always_act(self):
        self.assertEqual({"heater": False, "fan": True, "window": 100}, self.d(t=40)[0])
        self.assertEqual({"heater": True, "window": 0}, self.d(t=3)[0])

    def test_pump_stuck_is_switched_off(self):
        st = SafetyState()
        self.d(pump=1, st=st, now=0)
        out, _ = self.d(pump=1, st=st, now=LIMITS["pump_max_s"] + 5)
        self.assertIs(False, out["pump"])

    def test_fallback_when_main_program_silent(self):
        out, st = self.d(t=8, soil=40, hb=LIMITS["heartbeat_s"] + 1)
        self.assertTrue(st.fallback)
        self.assertTrue(out["heater"])
        self.assertTrue(out["pump"])
        # следующий полив — не раньше чем через fb_pump_every_s
        out2, _ = self.d(t=8, soil=40, hb=LIMITS["heartbeat_s"] + 1, st=st, now=1100)
        self.assertNotIn("pump", out2)


class SafetyServiceModbusTest(unittest.TestCase):
    def test_overheat_through_modbus_relays(self):
        dev = FakeModbus()
        tmp = tempfile.mkdtemp()
        try:
            cfg = load_config(hardware_file="hardware/raspberrypi-modbus.yaml")
            hw = cfg["hardware"]
            hw["drivers"] = {"rs485": {"type": "modbus", "transport": "tcp", "host": "127.0.0.1",
                                       "port": dev.port, "poll_s": 3600}}
            hw["sensors"].pop("soil_temp")
            hw["heartbeat"] = {"file": os.path.join(tmp, "hb")}
            dev.input[(1, 1)] = 412            # 41.2 °C — перегрев
            dev.holding[(2, 0)] = 700
            svc = SafetyService(cfg)
            svc.state_file = os.path.join(tmp, "state.json")
            s = svc.step()
            self.assertIn("Перегрев", s["alarm"])
            self.assertTrue(s["fallback"])              # пульса нет — основная программа «молчит»
            self.assertFalse(dev.coils[(3, 3)])          # обогрев выключен
            self.assertTrue(dev.coils[(3, 2)])           # вентилятор включён
            self.assertTrue(dev.coils[(3, 0)])           # форточка открывается
            self.assertTrue(os.path.exists(svc.state_file))
            for d in svc.drivers.values():
                d.stop()
        finally:
            dev.close()
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()

"""Клубника ремонтантная: опыление вентилятором, защита от серой гнили, полный цикл в симуляторе."""
import unittest

from tests.helpers import config, profiles, ts

from agropilot.controller import ClimateController
from agropilot.energy import EnergyPolicy
from agropilot.engine import GrowEngine
from agropilot.hardware import Readings


def stage_sp(stage_id, hour=12):
    eng = GrowEngine(profiles(), state_path=None)
    eng.start("strawberry", ts(hour=6))
    eng._enter_stage(eng.profile.stage_index(stage_id), ts(hour=6))
    return eng.setpoints(ts(hour=hour))


class StrawberryProfileTest(unittest.TestCase):
    def test_profile(self):
        p = profiles()["strawberry"]
        self.assertEqual(p.icon, "🍓")
        self.assertTrue(any(s.harvest for s in p.stages))
        self.assertTrue(any(s.pollinate for s in p.stages))
        self.assertLessEqual(p.risks["disease_rh_hours"], 4)          # серая гниль — быстрая болезнь
        for s in p.stages:
            if s.dli:
                self.assertGreaterEqual(s.temp_day - s.temp_night, 4)  # прохладные ночи — слаще ягода


class PollinationTest(unittest.TestCase):
    def setUp(self):
        self.c = ClimateController(config())
        self.sp = stage_sp("flowering")
        self.pol = EnergyPolicy(mode="normal", led_max=100, dli_target=self.sp.dli, heat_mode="full")

    def fan(self, t, rh=65):
        r = Readings(time=t, air_temp=self.sp.temp_target, air_rh=rh, soil_moisture=70, tank_level=80, outdoor_temp=15)
        return self.c.compute(t, r, self.sp, self.pol, 5).fan

    def test_fan_pulses_midday_only(self):
        noon = ts(hour=12) - ts(hour=12) % 1800                      # начало получасового окна
        self.assertTrue(self.fan(noon + 10))
        self.assertFalse(self.fan(noon + 300))                        # между импульсами — тихо
        self.assertFalse(self.fan(ts(hour=8) - ts(hour=8) % 1800 + 10))   # утром пыльца ещё влажная
        self.assertFalse(self.fan(noon + 10, rh=78))                  # в сырость не опыляем: пыльца слипается

    def test_no_pulses_outside_flowering(self):
        self.c = ClimateController(config())
        self.sp = stage_sp("vegetative")
        noon = ts(hour=12) - ts(hour=12) % 1800
        self.assertFalse(self.fan(noon + 10))


class DiseaseGuardTest(unittest.TestCase):
    def test_long_dampness_triggers_warming_and_fan_even_when_saving(self):
        c = ClimateController(config())
        sp = stage_sp("fruiting", hour=2)
        pol = EnergyPolicy(mode="saving", led_max=70, dli_target=sp.dli_min, heat_mode="economy")
        t = ts(hour=2)
        cmd = None
        for k in range(4 * 12):                                       # 4 часа при 92 %
            t += 300
            r = Readings(time=t, air_temp=sp.temp_night, air_rh=92, soil_moisture=70, tank_level=80, outdoor_temp=8)
            cmd = c.compute(t, r, sp, pol, 0)
        self.assertTrue(c.disease_guard)
        self.assertTrue(cmd.heater and cmd.fan)
        crit = EnergyPolicy(mode="critical", led_max=0, dli_target=0, heat_mode="frost")
        r = Readings(time=t + 300, air_temp=sp.temp_night, air_rh=92, soil_moisture=70, tank_level=80, outdoor_temp=8)
        c.compute(t + 300, r, sp, crit, 0)
        self.assertFalse(c.disease_guard)                            # в критическом режиме АКБ важнее


class StrawberrySimulationTest(unittest.TestCase):
    def test_spring_cycle_start(self):
        from agropilot.app import Greenhouse
        cfg = config()
        cfg["mode"] = "sim"
        cfg["sim"]["scenario"] = "outdoor_spring"
        gh = Greenhouse(cfg)
        gh.start("strawberry")
        t0 = gh.hw.now()
        while gh.hw.now() - t0 < 12 * 86400:
            gh.step(gh.SUBSTEP)
        self.assertNotEqual(gh.engine.stage.id, "rooting")          # укоренилась и пошла в рост
        self.assertGreater(gh.hw.plant.health, 0.9)


if __name__ == "__main__":
    unittest.main()

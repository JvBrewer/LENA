"""Рулонная шторка от перегрева: регулятор и симулятор."""
import unittest

from tests.helpers import config, profiles, ts

from agropilot.controller import ClimateController
from agropilot.energy import EnergyPolicy
from agropilot.engine import GrowEngine
from agropilot.hardware import Readings


def setpoints(crop="lettuce"):
    eng = GrowEngine(profiles(), state_path=None)
    eng.start(crop, ts(month=6, day=20, hour=6))
    return eng.setpoints(ts(month=6, day=21, hour=13))


class ShadeControlTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.cfg["greenhouse"]["roller_shade"] = True
        self.ctrl = ClimateController(self.cfg)
        self.t = ts(month=6, day=21, hour=13)

    def step(self, air, crop="lettuce", outdoor=20, ppfd=900, dt=700, dli=20.0):
        self.t += dt
        sp = setpoints(crop)
        pol = EnergyPolicy(mode="normal", led_max=100, dli_target=sp.dli, heat_mode="full")
        r = Readings(time=self.t, air_temp=air, outdoor_temp=outdoor, ppfd_sun=ppfd, ghi=700,
                     soil_moisture=70, battery_soc=70)
        return self.ctrl.compute(self.t, r, sp, pol, dli).shade

    def test_disabled_by_default(self):
        ctrl = ClimateController(config())
        sp = setpoints()
        pol = EnergyPolicy(mode="normal", led_max=100, dli_target=sp.dli, heat_mode="full")
        r = Readings(time=self.t, air_temp=35, outdoor_temp=20, ppfd_sun=900, ghi=700)
        self.assertEqual(ctrl.compute(self.t, r, sp, pol, 20).shade, 0.0)

    def test_cool_keeps_shade_up(self):
        self.assertEqual(self.step(18), 0.0)

    def test_hot_lowers_and_cooling_raises_stepwise(self):
        sp = setpoints()
        self.assertEqual(self.step(sp.heat_stress + 1.5), 100.0)
        self.assertEqual(self.step(sp.heat_stress - 2.5), 100.0)        # мёртвая зона — не дёргаемся
        self.assertEqual(self.step(sp.heat_stress - 5), 75.0)           # поднимается по ступени
        self.assertEqual(self.step(sp.heat_stress - 5), 50.0)

    def test_no_frequent_moves(self):
        sp = setpoints()
        self.step(sp.heat_stress + 1.5)
        self.assertEqual(self.step(sp.heat_stress - 5, dt=60), 100.0)    # прошла минута — ждём

    def test_low_light_limits_shade(self):
        sp = setpoints()
        self.assertEqual(self.step(sp.heat_stress - 0.5, dli=0.5, outdoor=30), 50.0)

    def test_mushrooms_always_shaded_in_sun(self):
        self.assertEqual(self.step(15, crop="oyster_mushroom"), 100.0)

    def test_dusk_rolls_up(self):
        sp = setpoints()
        self.step(sp.heat_stress + 1.5)
        self.assertEqual(self.step(sp.heat_stress, ppfd=5, dt=60), 0.0)


class ShadeSimulationTest(unittest.TestCase):
    def run_sim(self, shade):
        from agropilot.app import Greenhouse
        cfg = config()
        cfg["mode"] = "sim"
        cfg["sim"]["scenario"] = "outdoor_summer"
        cfg["greenhouse"]["roller_shade"] = shade
        gh = Greenhouse(cfg)
        gh.start("microgreens")
        t0 = gh.hw.now()
        peak, used = 0.0, 0
        while gh.hw.now() - t0 < 3 * 86400:
            gh.step(gh.SUBSTEP)
            r = gh.hw.read()
            peak = max(peak, r.air_temp)
            used += r.shade > 0
        return peak, used

    def test_shade_lowers_peak_temperature(self):
        peak0, used0 = self.run_sim(False)
        peak1, used1 = self.run_sim(True)
        self.assertEqual(used0, 0)
        self.assertGreater(used1, 0)
        self.assertLess(peak1, peak0)


if __name__ == "__main__":
    unittest.main()

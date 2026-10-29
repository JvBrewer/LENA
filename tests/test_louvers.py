"""Солнечные жалюзи: геометрия, положение солнца, выбор угла регулятором, симулятор."""
import unittest

from tests.helpers import config, profiles, ts

from agropilot import louvers as lv
from agropilot.sun import sun_position, profile_angle
from agropilot.controller import ClimateController
from agropilot.energy import EnergyPolicy
from agropilot.engine import GrowEngine
from agropilot.hardware import Readings


class GeometryTest(unittest.TestCase):
    def test_edge_on_passes_all_direct_light(self):
        self.assertAlmostEqual(lv.direct_transmission(40, lv.open_angle(40), 1.05), 1.0, places=6)

    def test_perpendicular_blocks_direct_light(self):
        self.assertEqual(lv.direct_transmission(40, lv.block_angle(40), 1.05), 0.0)

    def test_flat_overlapping_slats_close(self):
        self.assertEqual(lv.direct_transmission(90, 0, 1.05), 0.0)

    def test_diffuse_open_is_limited(self):
        # даже открытые ламели внахлёст пропускают меньше половины рассеянного света
        best = max(lv.diffuse_transmission(b, 1.05) for b in range(0, 181, 5))
        self.assertLess(best, 0.6)
        self.assertGreater(best, 0.3)

    def test_energy_balance(self):
        cfg = dict(lv.DEFAULTS, coverage=1.0)
        for beta in (0, 45, 90, 140):
            inside, pv, _, _ = lv.light_and_power(800, 0.2, 45, beta, cfg)
            self.assertLessEqual(inside, 800 + 1e-6)
            self.assertLessEqual(pv, (800 - inside) * cfg["pv_efficiency"] + 1e-6)

    def test_choose_angle_respects_light_target(self):
        cfg = dict(lv.DEFAULTS)
        _, max_in, _ = lv.choose_angle(45, 800, 0.2, 1e9, cfg)
        beta, inside, pv = lv.choose_angle(45, 800, 0.2, 0.6 * max_in, cfg)
        self.assertGreaterEqual(inside, 0.6 * max_in)
        self.assertGreater(pv, lv.choose_angle(45, 800, 0.2, max_in, cfg)[2])

    def test_erbs(self):
        self.assertGreater(lv.diffuse_fraction_estimate(100, 50), 0.8)    # пасмурно — почти весь свет рассеянный
        self.assertLess(lv.diffuse_fraction_estimate(850, 55), 0.35)      # ясно — в основном прямой


class SunTest(unittest.TestCase):
    def test_moscow_midsummer_noon(self):
        el, az = sun_position(ts(month=6, day=21, hour=12, minute=32), 55.75, 37.62)   # солнечный полдень ≈ 12:30 МСК
        self.assertAlmostEqual(el, 57.7, delta=1.5)
        self.assertAlmostEqual(az, 180, delta=12)

    def test_night_and_profile(self):
        el, az = sun_position(ts(month=12, day=21, hour=2))
        self.assertLess(el, 0)
        self.assertEqual(profile_angle(el, az), -1.0)
        self.assertAlmostEqual(profile_angle(30, 180), 30, places=3)       # солнце с юга
        self.assertGreater(profile_angle(10, 80), 90)                      # утреннее солнце с северо-востока


def setpoints(crop="lettuce", hour=12):
    eng = GrowEngine(profiles(), state_path=None)
    eng.start(crop, ts(month=6, day=20, hour=6))
    return eng.setpoints(ts(month=6, day=21, hour=hour))


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.cfg["louvers"] = dict(enabled=True)
        self.ctrl = ClimateController(self.cfg)

    def run_ctrl(self, crop="lettuce", hour=13, air=17, dli=0.0, mode="normal", outdoor=18, ghi=800):
        sp = setpoints(crop, hour)
        pol = EnergyPolicy(mode=mode, led_max=100, dli_target=sp.dli, heat_mode="full")
        r = Readings(time=ts(month=6, day=21, hour=hour), air_temp=air, outdoor_temp=outdoor, ghi=ghi,
                     soil_moisture=70, battery_soc=70)
        c = self.ctrl.compute(ts(month=6, day=21, hour=hour), r, sp, pol, dli)
        return c, sp

    def test_disabled_gives_none(self):
        ctrl = ClimateController(config())
        sp = setpoints()
        pol = EnergyPolicy(mode="normal", led_max=100, dli_target=sp.dli, heat_mode="full")
        c = ctrl.compute(ts(month=6, day=21), Readings(time=ts(month=6, day=21), ghi=800), sp, pol, 0)
        self.assertIsNone(c.louver)

    def test_open_until_daily_light(self):
        c, _ = self.run_ctrl(dli=1.0)
        self.assertEqual(self.ctrl.louver_mode, "light")

    def test_harvest_after_daily_light(self):
        c, sp = self.run_ctrl(dli=50.0)
        self.assertEqual(self.ctrl.louver_mode, "harvest")

    def test_shade_when_hot(self):
        c, sp = self.run_ctrl(air=40, dli=1.0)
        self.assertEqual(self.ctrl.louver_mode, "shade")

    def test_mushrooms_closed_for_power(self):
        c, _ = self.run_ctrl(crop="oyster_mushroom")
        self.assertEqual(self.ctrl.louver_mode, "harvest")

    def test_night_closed_when_cold(self):
        c, _ = self.run_ctrl(hour=2, outdoor=5, ghi=0)
        self.assertEqual(c.louver, 0.0)
        c, _ = self.run_ctrl(hour=2, outdoor=25, ghi=0)
        self.assertEqual(c.louver, 90.0)


class SimulationTest(unittest.TestCase):
    def test_louvers_generate_and_shade(self):
        from agropilot.app import Greenhouse
        cfg = config()
        cfg["mode"] = "sim"
        cfg["sim"]["scenario"] = "outdoor_summer"
        cfg["louvers"] = dict(enabled=True)
        gh = Greenhouse(cfg)
        gh.start("lettuce")
        t0 = gh.hw.now()
        seen = 0
        while gh.hw.now() - t0 < 2 * 86400:
            gh.step(gh.SUBSTEP)
            seen += gh.hw.read().louver is not None
        self.assertGreater(seen, 0)
        self.assertGreater(gh.hw.energy_today["louver"] + sum(d.get("louver", 0) for d in gh.hw.energy_log), 50)


if __name__ == "__main__":
    unittest.main()


class RollerShadeTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.cfg["greenhouse"]["roller_shade"] = True
        self.ctrl = ClimateController(self.cfg)

    def run_ctrl(self, crop="lettuce", hour=13, air=17, outdoor=18, ppfd=900, dli=10.0, t_add=0):
        sp = setpoints(crop, hour)
        pol = EnergyPolicy(mode="normal", led_max=100, dli_target=sp.dli, heat_mode="full")
        t = ts(month=6, day=21, hour=hour) + t_add
        r = Readings(time=t, air_temp=air, outdoor_temp=outdoor, ppfd_sun=ppfd, ghi=ppfd / 1.6,
                     soil_moisture=70, battery_soc=70)
        return self.ctrl.compute(t, r, sp, pol, dli), sp

    def test_rolled_up_when_cool(self):
        self.assertEqual(self.run_ctrl(air=17)[0].shade, 0.0)

    def test_lowers_when_hot(self):
        c, sp = self.run_ctrl(air=sp_heat() + 0.5)
        self.assertGreater(c.shade, 0)

    def test_rolls_up_at_night(self):
        self.run_ctrl(air=sp_heat() + 0.5)
        c, _ = self.run_ctrl(hour=23, air=18, ppfd=0, t_add=0)
        self.assertEqual(c.shade, 0.0)

    def test_no_hunting(self):
        c1, _ = self.run_ctrl(air=sp_heat() + 0.5)
        c2, _ = self.run_ctrl(air=15, t_add=60)          # через минуту остыло — шторка ещё не дёргается
        self.assertEqual(c1.shade, c2.shade)

    def test_mushrooms_shaded(self):
        self.assertEqual(self.run_ctrl(crop="oyster_mushroom")[0].shade, 100.0)


def sp_heat():
    return setpoints().heat_stress

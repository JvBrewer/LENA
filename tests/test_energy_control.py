"""Энергоменеджер и регулятор климата/полива/света."""
import unittest

from tests.helpers import config, profiles, ts

from agropilot.energy import EnergyManager, EnergyPolicy
from agropilot.controller import ClimateController
from agropilot.engine import GrowEngine
from agropilot.hardware import Readings

SUNNY = [{"hour_offset": i, "ghi": 600 if 6 <= i <= 18 else 0, "wind_ms": 5, "temp": 15} for i in range(24)]
DARK = [{"hour_offset": i, "ghi": 0, "wind_ms": 1, "temp": 5} for i in range(24)]


def setpoints(hour=12):
    eng = GrowEngine(profiles(), state_path=None)
    eng.start("lettuce", ts(hour=6))
    return eng.setpoints(ts(hour=hour))


class EnergyTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.em = EnergyManager(self.cfg)
        self.sp = setpoints()

    def plan(self, soc, forecast=SUNNY, **kw):
        r = Readings(time=ts(), battery_soc=soc, outdoor_temp=12, load_w=kw.pop("load", 20),
                     pv_w=kw.pop("pv", 0), air_temp=kw.pop("air", 18), soil_moisture=kw.pop("soil", 70), **kw)
        return self.em.plan(r, self.sp, forecast, 0, 12)

    def test_critical_turns_light_off(self):
        p = self.plan(soc=10)
        self.assertEqual("critical", p.mode)
        self.assertEqual(0, p.led_max)
        self.assertEqual("frost", p.heat_mode)

    def test_surplus_when_battery_full_and_sun(self):
        p = self.plan(soc=97, pv=200, load=30)
        self.assertEqual("surplus", p.mode)
        self.assertGreater(p.dli_target, self.sp.dli)

    def test_saving_never_goes_below_stage_minimum(self):
        p = self.plan(soc=30, forecast=DARK)
        self.assertEqual("saving", p.mode)
        self.assertGreaterEqual(p.dli_target, self.sp.dli_min)

    def test_grid_only_to_save_plants(self):
        self.assertFalse(self.plan(soc=14, air=18).grid)                    # растениям ничего не грозит
        self.assertTrue(self.plan(soc=14, air=self.sp.cold_stress - 1).grid)  # холод — подключаем сеть

    def test_no_forecast_offline_does_not_force_saving(self):
        p = self.plan(soc=70, forecast=[])
        self.assertEqual("normal", p.mode)
        self.assertTrue(any("Прогноза погоды нет" in r["ru"] for r in p.reasons))

    def test_measured_history_forecast_is_used(self):
        hist = [{"hour_offset": i, "pv_w": 200.0 if 8 <= i <= 16 else 0.0, "wind_w": 0.0, "ghi": 0, "wind_ms": 0,
                 "temp": 15} for i in range(24)]
        p = self.plan(soc=70, forecast=hist)
        self.assertAlmostEqual(9 * 200.0, p.forecast_gen_wh, delta=1)

    def test_every_decision_is_explained(self):
        for soc in (10, 30, 70, 97):
            self.assertTrue(self.plan(soc=soc, pv=200).reasons)


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.c = ClimateController(config())
        self.sp = setpoints()
        self.pol = EnergyPolicy(mode="normal", led_max=100, dli_target=self.sp.dli, heat_mode="full")
        self.t = ts()

    def r(self, **kw):
        base = dict(time=self.t, air_temp=self.sp.temp_target, air_rh=65, soil_moisture=70,
                    tank_level=80, outdoor_temp=12, ppfd_sun=300)
        base.update(kw)
        return Readings(**base)

    def test_heater_hysteresis_and_window_closed_while_heating(self):
        cmd = self.c.compute(self.t, self.r(air_temp=self.sp.temp_target - 1.0), self.sp, self.pol, 5)
        self.assertTrue(cmd.heater)
        self.assertEqual(0, cmd.window)
        # чуть ниже цели — обогрев ещё держится (гистерезис), выше цели +0.3 — выключается
        self.assertTrue(self.c.compute(self.t, self.r(air_temp=self.sp.temp_target), self.sp, self.pol, 5).heater)
        self.assertFalse(self.c.compute(self.t, self.r(air_temp=self.sp.temp_target + 0.5), self.sp, self.pol, 5).heater)

    def test_overheat_opens_window_and_fan(self):
        cmd = self.c.compute(self.t, self.r(air_temp=self.sp.heat_stress + 1), self.sp, self.pol, 5)
        self.assertEqual(100, cmd.window)
        self.assertTrue(cmd.fan)

    def test_irrigation_in_pulses_with_soak_and_daily_limit(self):
        dry = self.r(soil_moisture=self.sp.soil_min - 5)
        self.assertTrue(self.c.compute(self.t, dry, self.sp, self.pol, 5).pump)
        # через минуту импульс закончился, идёт пауза на впитывание
        self.assertFalse(self.c.compute(self.t + 60, dry, self.sp, self.pol, 5).pump)
        # дневной лимит: после него насос не включается
        self.c.liters_today = self.c.MAX_LITERS_DAY
        self.assertFalse(self.c.compute(self.t + 3600, dry, self.sp, self.pol, 5).pump)

    def test_no_pump_when_tank_empty(self):
        cmd = self.c.compute(self.t, self.r(soil_moisture=20, tank_level=0), self.sp, self.pol, 5)
        self.assertFalse(cmd.pump)

    def test_no_grow_light_at_night(self):
        night = ts(hour=23, minute=30)
        sp = setpoints(hour=23)
        for _ in range(10):
            cmd = self.c.compute(night, self.r(time=night, ppfd_sun=0), sp, self.pol, 0)
        self.assertEqual(0, cmd.led)

    def test_grow_light_respects_energy_cap(self):
        pol = EnergyPolicy(mode="saving", led_max=70, dli_target=self.sp.dli, heat_mode="economy")
        for _ in range(30):
            cmd = self.c.compute(self.t, self.r(ppfd_sun=0), self.sp, pol, 0)
        self.assertLessEqual(cmd.led, 70)
        self.assertGreater(cmd.led, 0)


if __name__ == "__main__":
    unittest.main()


class HumidityCo2Test(unittest.TestCase):
    """Увлажнитель и проветривание по CO2 (нужны грибам, микрозелени, проращиванию)."""

    def setUp(self):
        from agropilot.engine import GrowEngine
        self.c = ClimateController(config())
        eng = GrowEngine(profiles(), state_path=None)
        eng.start("oyster_mushroom", ts(hour=6))
        eng._enter_stage(2, ts(hour=6))               # плодоношение: влажность 85–92 %, CO2 ≤ 1000
        self.sp = eng.setpoints(ts(hour=12))
        self.pol = EnergyPolicy(mode="normal", led_max=100, dli_target=self.sp.dli, heat_mode="full")

    def r(self, **kw):
        base = dict(time=ts(), air_temp=self.sp.temp_target, air_rh=88, soil_moisture=50, tank_level=80,
                    outdoor_temp=5, co2=600)
        base.update(kw)
        return Readings(**base)

    def test_humidifier_hysteresis(self):
        self.assertTrue(self.c.compute(ts(), self.r(air_rh=80), self.sp, self.pol, 0).humidifier)
        self.assertTrue(self.c.compute(ts(), self.r(air_rh=86), self.sp, self.pol, 0).humidifier)   # ещё ниже середины
        self.assertFalse(self.c.compute(ts(), self.r(air_rh=90), self.sp, self.pol, 0).humidifier)

    def test_no_humidifier_without_water_or_energy(self):
        self.assertFalse(self.c.compute(ts(), self.r(air_rh=60, tank_level=2), self.sp, self.pol, 0).humidifier)
        crit = EnergyPolicy(mode="critical", led_max=0, dli_target=0, heat_mode="frost")
        self.assertFalse(self.c.compute(ts(), self.r(air_rh=60), self.sp, crit, 0).humidifier)

    def test_co2_venting(self):
        cmd = self.c.compute(ts(), self.r(co2=1500), self.sp, self.pol, 0)
        self.assertTrue(cmd.fan)
        self.assertGreaterEqual(cmd.window, 15)

    def test_no_cooling_by_venting_warm_air(self):
        # в комнате 22 °C, цель 16 °C: открывать форточку бесполезно — только высушит воздух
        cmd = self.c.compute(ts(), self.r(air_temp=21, outdoor_temp=22), self.sp, self.pol, 0)
        self.assertEqual(0, cmd.window)
        self.assertFalse(cmd.fan)

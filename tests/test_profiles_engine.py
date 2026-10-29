"""Профили культур и движок выращивания."""
import os
import tempfile
import unittest

from tests.helpers import profiles, ts

from agropilot.profile import load_profile, ProfileError
from agropilot.engine import GrowEngine
from agropilot.hardware import Readings, VisionResult


class ProfilesTest(unittest.TestCase):
    def test_all_profiles_load_and_are_consistent(self):
        ps = profiles()
        self.assertEqual({"cucumber", "lettuce", "microgreens", "basil", "seedlings", "radish", "oyster_mushroom", "strawberry"}, set(ps))
        for p in ps.values():
            self.assertGreater(p.total_days, 0, p.id)
            self.assertTrue(p.base_temp < p.opt_temp < p.max_temp, p.id)
            for s in p.stages:
                self.assertLessEqual(s.dli_min, s.dli, (p.id, s.id))
                self.assertLessEqual(s.soil[0], s.soil[1], (p.id, s.id))
                self.assertLessEqual(s.rh[0], s.rh[1], (p.id, s.id))
            self.assertTrue(any(s.harvest for s in p.stages), p.id)

    def test_night_warmer_than_day_is_rejected(self):
        bad = """id: bad
name: {ru: x, en: x}
base_temp: 5
opt_temp: 20
max_temp: 30
stages:
  - {id: s, name: {ru: s, en: s}, days: 3, temp_day: 18, temp_night: 25, rh: [60, 80],
     soil: [60, 80], photoperiod: 12, dli: 10}
"""
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as f:
            f.write(bad)
        try:
            with self.assertRaises(ProfileError):
                load_profile(f.name)
        finally:
            os.unlink(f.name)


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.eng = GrowEngine(profiles(), state_path=None)
        self.t0 = ts(hour=6)
        self.eng.start("lettuce", self.t0)

    def run_days(self, days, emerged, temp=None):
        t = self.eng.s.started_at if not hasattr(self, "_t") else self._t
        for _ in range(int(days * 24 * 6)):
            t += 600
            sp = self.eng.setpoints(t)
            r = Readings(time=t, air_temp=temp if temp is not None else sp.temp_target)
            self.eng.tick(t, 600, r, VisionResult(emerged=emerged))
        self._t = t

    def test_profile_tasks_are_created_on_start(self):
        self.assertTrue(any("Посейте" in t.ru for t in self.eng.tasks))

    def test_germination_waits_for_camera(self):
        self.run_days(6, emerged=False)
        self.assertEqual("germination", self.eng.stage.id)
        self.assertIsNotNone(self.eng.s.waiting_vision_since)
        self.run_days(0.2, emerged=True)
        self.assertEqual("seedling", self.eng.stage.id)

    def test_cold_slows_development(self):
        self.run_days(3, emerged=False, temp=8.0)        # гораздо холоднее режима профиля
        self.assertLess(self.eng.s.stage_progress, 2.0)
        self.assertLess(self.eng.forecast_dates(self._t)["rate"], 0.8)

    def test_light_window_follows_photoperiod(self):
        # салат: 16 ч света, окно центрировано на 14:00 → 06:00–22:00
        self.assertTrue(self.eng.setpoints(ts(hour=7)).light_on)
        self.assertFalse(self.eng.setpoints(ts(hour=23)).light_on)

    def test_stop_clears_cycle(self):
        self.eng.stop(self.t0 + 10)
        self.assertFalse(self.eng.active)
        self.assertEqual([], self.eng.tasks)


if __name__ == "__main__":
    unittest.main()

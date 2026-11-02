"""Калибровка тепловой модели по ночам: на симуляторе, где правильный ответ известен."""
import copy
import os
import tempfile
import unittest

from tests.helpers import config

from agropilot.calibrate import fit


def run_sim(days=8, scenario="outdoor_now", **gh_over):
    from agropilot.app import Greenhouse
    cfg = copy.deepcopy(config())
    cfg["mode"] = "sim"
    cfg["sim"]["scenario"] = scenario
    cfg["sim"]["start"] = "2026-10-25 07:00"     # фиксированная осень: результат не зависит от сегодняшней даты
    cfg["greenhouse"].update(gh_over)
    gh = Greenhouse(cfg)
    gh.start("lettuce")
    t0 = gh.hw.now()
    while gh.hw.now() - t0 < days * 86400:
        gh.step(gh.SUBSTEP)
    return gh, cfg


class CalibrateSimTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gh, cls.cfg = run_sim()
        cls.pts = list(cls.gh.history)

    def test_recovers_sim_physics(self):
        r = fit(self.pts, self.cfg)
        self.assertTrue(r["ok"], r.get("message"))
        g = self.cfg["greenhouse"]
        # правда симулятора: ночью экран закрыт → U·(1−0,4)·S + щели ≈ 9,4 Вт/К; грунт 4 Вт/К; вода 6 Вт/К
        k_true = g["cover_u_value"] * (1 - g["screen_saving"]) * g["cover_area_m2"] + 1.0
        self.assertAlmostEqual(k_true, r["k_out_w_k"], delta=0.2 * k_true)
        self.assertAlmostEqual(4.0, r["k_soil_w_k"], delta=1.0)
        self.assertAlmostEqual(6.0, r["k_mass_w_k"], delta=1.5)
        self.assertTrue(15 < r["c_kj_k"] < 45, r["c_kj_k"])          # воздух + каркас + поверхность грунта
        self.assertIn("Вт на каждый градус", r["message"])

    def test_wrong_heater_power_scales_everything(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["greenhouse"]["heater_watts"] = 240                       # в настройках вдвое больше, чем на самом деле
        a, b = fit(self.pts, self.cfg), fit(self.pts, cfg)
        self.assertAlmostEqual(2 * a["k_out_w_k"], b["k_out_w_k"], delta=0.2)
        self.assertAlmostEqual(a["frost_margin_c"], b["frost_margin_c"], delta=0.2)   # запас в градусах не зависит

    def test_without_soil_temperature_warns(self):
        pts = [dict(p, soil_t=None) for p in self.pts]
        r = fit(pts, self.cfg)
        self.assertTrue(r["ok"])
        self.assertIsNone(r["k_soil_w_k"])
        self.assertIn("грунта в истории нет", r["message"])

    def test_not_enough_data_and_no_heater(self):
        r = fit(self.pts[:30], self.cfg)
        self.assertFalse(r["ok"])
        self.assertIn("Мало ночных данных", r["message"])
        cfg = copy.deepcopy(self.cfg)
        cfg["greenhouse"]["heater_watts"] = 0
        self.assertIn("мощность обогревателя", fit(self.pts, cfg)["message"])
        flat = [dict(p, heat=0.0) for p in self.pts]
        self.assertIn("не включался", fit(flat, self.cfg)["message"])

    def test_api(self):
        r = self.gh.calibration()
        self.assertTrue(r["ok"])
        raw = self.gh.history_since(48, raw=True)
        self.assertGreater(len(raw), 250)                             # без прореживания: все десятиминутки за 2 суток
        self.assertIn("heat", raw[-1])


class HistoryPersistTest(unittest.TestCase):
    def test_history_survives_restart(self):
        from agropilot.app import Greenhouse
        cfg = copy.deepcopy(config())
        cfg["mode"] = "sim"
        gh = Greenhouse(cfg)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "history.jsonl")
            gh._history_path = lambda: path
            for i in range(5):
                gh._save_point({"t": 1000 + i * 600, "air": 20 + i})
            with open(path, "a", encoding="utf-8") as f:
                f.write('{"t": 99, "air"')                           # строка оборвалась при отключении питания
            gh2 = Greenhouse(cfg)
            gh2._history_path = lambda: path
            gh2.history.clear()
            gh2._load_history()
            self.assertEqual([20, 21, 22, 23, 24], [h["air"] for h in gh2.history])


if __name__ == "__main__":
    unittest.main()

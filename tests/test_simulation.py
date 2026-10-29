"""Сквозная проверка: сутки работы теплицы в симуляторе вместе с AI-сервером и очередью."""
import unittest

from tests.helpers import config

from agropilot.app import Greenhouse
from agropilot.engine import local


class SimulationSmokeTest(unittest.TestCase):
    def test_two_days_lettuce_with_ai_pipeline(self):
        cfg = config()
        cfg["mode"] = "sim"
        cfg["sim"]["scenario"] = "outdoor_spring"
        gh = Greenhouse(cfg)
        gh.start("lettuce")
        asked = False
        temps = []
        for _ in range(int(2 * 86400 / gh.SUBSTEP)):
            gh.step(gh.SUBSTEP)
            while gh.sim_llm and gh.work_once():
                pass
            r = gh.hw.read()
            temps.append(r.air_temp)
            if not asked and local(r.time).hour == 8:
                res = gh.chat("Когда урожай?", "ru")
                self.assertIn("queued", res)               # сервер спал — вопрос в очереди
                asked = True
        st = gh.state()
        self.assertTrue(st["grow"]["active"])
        self.assertTrue(-5 < min(temps) and max(temps) < 45, (min(temps), max(temps)))
        self.assertEqual(0, st["jobs"]["question"])              # вопрос разобран
        self.assertTrue(st["chat_answers"])
        self.assertTrue(st["reports"])                           # ежедневный отчёт написан
        self.assertEqual("off", st["ai_server"]["state"])        # и сервер снова спит
        self.assertLess(st["ai_server"]["energy_wh_today"], 300)
        # без интернета прогноз строится по вчерашним замерам
        fc = gh.persistence_forecast(gh.hw.now())
        self.assertGreaterEqual(len(fc), 20)
        self.assertGreater(sum(f["pv_w"] for f in fc), 0)


if __name__ == "__main__":
    unittest.main()


class FungusSimulationTest(unittest.TestCase):
    def test_oyster_mushrooms_indoors(self):
        """Вешенка в помещении: свет почти не нужен, растёт за счёт влажности; полный цикл."""
        cfg = config()
        cfg["mode"] = "sim"
        cfg["sim"]["scenario"] = "indoor_lab"
        gh = Greenhouse(cfg)
        gh.start("oyster_mushroom")
        while not gh.engine.s.finished and gh.hw.now() - gh.engine.s.started_at < 60 * 86400:
            gh.step(gh.SUBSTEP)            # шаг как у настоящего регулятора: на крупном шаге увлажнитель «раскачивается»
            for t in gh.engine.tasks:
                if not t.done and gh.hw.now() - t.due > 6 * 3600:
                    gh.complete_task(t.id)
        self.assertTrue(gh.engine.s.finished)
        self.assertGreater(gh.hw.plant.yield_kg, 1.0)
        self.assertGreater(gh.hw.plant.health, 0.8)

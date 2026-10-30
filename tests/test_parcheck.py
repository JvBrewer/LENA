"""Проверка датчика ФАР по модели ясного неба и люксметру."""
import unittest

from agropilot.parcheck import check, clear_sky_ppfd
from tests.helpers import ts


class ParCheckTest(unittest.TestCase):
    def test_clear_sky_seasons(self):
        june, dec = clear_sky_ppfd(ts(month=6, day=21, hour=12, minute=30), 55.75, 37.62), \
            clear_sky_ppfd(ts(month=12, day=21, hour=12, minute=30), 55.75, 37.62)
        self.assertTrue(1500 < june < 2000, june)       # летний полдень в Москве ~1700
        self.assertTrue(150 < dec < 450, dec)           # зимний — в разы меньше
        self.assertEqual(0, clear_sky_ppfd(ts(month=6, day=21, hour=1), 55.75, 37.62))

    def test_verdicts(self):
        noon = ts(month=6, day=21, hour=12, minute=30)
        self.assertTrue(check(1600, noon)["ok"])
        self.assertFalse(check(16000, noon)["ok"])                 # множитель ×10
        self.assertFalse(check(40, ts(month=6, day=21, hour=1))["ok"])   # ночью светло — смещение
        self.assertTrue(check(1600, noon, lux=86000)["ok"])        # 54 лк на мкмоль
        self.assertFalse(check(1600, noon, lux=20000)["ok"])


if __name__ == "__main__":
    unittest.main()

"""Солнечный трекер панелей: модель выработки и прошивка ESP32 (ядро на C++ проверяется компилятором хоста)."""
import math
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone, timedelta

from agropilot.pvgeom import poa, panel_orientation, tracking_gain
from agropilot.sun import sun_position

MSK = timezone(timedelta(hours=3))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def day_energy(mode, month, day, clear=True):
    t0 = datetime(2026, month, day, tzinfo=MSK).timestamp()
    tot = 0.0
    for m in range(0, 1440, 10):
        t = t0 + m * 60
        el, az = sun_position(t)
        if el <= 0:
            continue
        ghi = (800 * math.sin(math.radians(el)) ** 1.15) if clear else 250 * math.sin(math.radians(el))
        tot += ghi * tracking_gain(t, ghi, 55.75, 37.62, mode) * 10 / 60
    return tot


class PvGeometryTest(unittest.TestCase):
    def test_poa_normal_incidence(self):
        # панель прямо на солнце, рассеянного нет: освещённость = прямой нормальный поток
        self.assertAlmostEqual(poa(500, 0.0, 30, 180, 60, 180, albedo=0), 1000, delta=1)

    def test_orientation(self):
        self.assertEqual(panel_orientation("dual", 40, 200), (50, 200))
        tilt, paz = panel_orientation("single", 20, 90)
        self.assertEqual((tilt, paz), (50, 90.0))
        self.assertEqual(panel_orientation("fixed", 40, 200), (40.0, 180.0))

    def test_gain_clear_summer(self):
        fixed = day_energy("fixed", 6, 21)
        self.assertGreater(day_energy("dual", 6, 21) / fixed, 1.2)
        self.assertGreater(day_energy("single", 6, 21) / fixed, 1.15)

    def test_overcast_never_worse(self):
        # в сплошную облачность трекер ложится горизонтально и не проигрывает неподвижной панели
        self.assertGreaterEqual(day_energy("dual", 6, 21, clear=False) / day_energy("fixed", 6, 21, clear=False), 0.99)


@unittest.skipUnless(shutil.which("g++"), "нет компилятора g++")
class FirmwareCoreTest(unittest.TestCase):
    def test_core_logic(self):
        src = os.path.join(ROOT, "firmware", "esp32-tracker", "test", "test_core.cpp")
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "t")
            subprocess.run(["g++", "-std=c++17", "-O2", "-Wall", "-Werror", src, "-o", exe], check=True)
            out = subprocess.run([exe], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout)


if __name__ == "__main__":
    unittest.main()

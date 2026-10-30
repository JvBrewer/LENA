"""Прошивка головы робота (ESP32 + LX-16A): ядро проверяется на компьютере с имитатором приводов."""
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(shutil.which("g++"), "нет компилятора g++")
class RobotHeadCoreTest(unittest.TestCase):
    def test_core_with_fake_servos(self):
        src = os.path.join(ROOT, "firmware", "esp32-robot-head", "test", "test_head.cpp")
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "t")
            subprocess.run(["g++", "-std=c++17", "-O2", "-Wall", "-Werror", src, "-o", exe], check=True)
            out = subprocess.run([exe], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("0 failed", out.stdout)


if __name__ == "__main__":
    unittest.main()

"""Victron VE.Direct: разбор потока, контрольная сумма, оценка заряда, чтение через настоящий pty."""
import os
import pty
import time
import unittest

from agropilot.io import make_driver
from agropilot.io.base import Point
from agropilot.io.vedirect import FrameReader, soc_from_voltage


def frame(fields):
    body = b"".join(b"\r\n" + k.encode() + b"\t" + v.encode() for k, v in fields) + b"\r\nChecksum\t"
    return body + bytes([(256 - sum(body) % 256) % 256])


MPPT = [("PID", "0xA053"), ("FW", "164"), ("SER#", "HQ2236ABCDE"), ("V", "26580"), ("I", "2100"), ("VPV", "38220"),
        ("PPV", "62"), ("CS", "3"), ("MPPT", "2"), ("ERR", "0"), ("LOAD", "ON"), ("H19", "1234"), ("H20", "12"),
        ("H21", "180"), ("H22", "40"), ("H23", "200"), ("HSDS", "15")]


class FrameTest(unittest.TestCase):
    def test_partial_first_block_dropped_then_parsed(self):
        r = FrameReader()
        f = frame(MPPT)
        self.assertEqual([], r.feed(f[20:]))                     # подключились посреди блока
        blocks = r.feed(f[:30]) + r.feed(f[30:])                 # следующий блок приходит кусками
        self.assertEqual(1, len(blocks))
        self.assertEqual("62", blocks[0]["PPV"])
        self.assertEqual("0xA053", blocks[0]["PID"])

    def test_corrupted_block_rejected(self):
        r = FrameReader()
        f = bytearray(frame(MPPT))
        f[40] ^= 0x01                                             # один испорченный бит
        r.feed(frame(MPPT))
        self.assertEqual([], r.feed(bytes(f)))

    def test_soc_estimate(self):
        self.assertAlmostEqual(50, soc_from_voltage(13.12, "lifepo4"), delta=3)    # 12 В: 3,28 В на ячейку
        self.assertAlmostEqual(50, soc_from_voltage(26.24, "lifepo4"), delta=3)    # 24 В
        self.assertEqual(100, soc_from_voltage(27.4, "lifepo4"))
        self.assertIsNone(soc_from_voltage(26.6, "lifepo4", charging=True))         # под зарядом не врём


class DriverTest(unittest.TestCase):
    def test_reads_from_serial_port(self):
        master, slave = pty.openpty()
        drv = make_driver("victron", {"type": "vedirect", "serial": os.ttyname(slave), "battery": "lifepo4"})
        pts = [Point.from_cfg("pv_w", "sensor", {"driver": "victron", "field": "PPV"}),
               Point.from_cfg("bat_v", "sensor", {"driver": "victron", "field": "V"}),
               Point.from_cfg("yield", "sensor", {"driver": "victron", "field": "H20"})]
        drv.start(pts)
        try:
            for _ in range(3):
                os.write(master, frame(MPPT))
                time.sleep(0.2)
            deadline = time.time() + 3
            while drv.read(pts[0]) is None and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(62, drv.read(pts[0])[0])
            self.assertAlmostEqual(26.58, drv.read(pts[1])[0])
            self.assertEqual(120, drv.read(pts[2])[0])            # 12 × 0,01 кВт·ч = 120 Вт·ч
            self.assertEqual("3", drv.status()["state"])
        finally:
            drv.stop()
            os.close(master)
            os.close(slave)


if __name__ == "__main__":
    unittest.main()

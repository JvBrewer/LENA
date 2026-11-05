"""Victron VE.Direct: контроллеры заряда SmartSolar/BlueSolar MPPT, монитор батареи SmartShunt/BMV.

Устройство само раз в секунду присылает по последовательному порту текстовый блок:
    V       25640        ← напряжение АКБ, мВ
    I       3120         ← ток заряда АКБ, мА
    VPV     38220        ← напряжение панелей, мВ
    PPV     81           ← мощность панелей, Вт
    CS      3            ← режим заряда (0 выкл, 3 bulk, 4 absorption, 5 float)
    H20     12           ← выработка за сегодня, ×0,01 кВт·ч
    Checksum <байт>      ← сумма всех байтов блока по модулю 256 = 0
Подключение: кабель Victron «VE.Direct to USB interface» в USB контроллера (Wiren Board, Raspberry Pi…).
Порт: 19200 бод, 8N1. Только стандартная библиотека (termios).

Настройка драйвера:
  type: vedirect
  serial: /dev/ttyUSB0
  battery: lifepo4 | agm      (для оценки заряда по напряжению, если нет SmartShunt)
Точка:
  field: PPV                  — любое поле протокола; V, I, VPV, IL — переводятся в В и А
  field: SOC_EST              — оценка заряда АКБ по напряжению, %
  field: SOC                  — точный заряд от SmartShunt/BMV (‰ в протоколе → %)
"""
from __future__ import annotations

import os
import threading
import time
from typing import Dict, Optional

from .base import Driver, Point, register

SCALE = {"V": 0.001, "V2": 0.001, "VPV": 0.001, "VS": 0.001, "I": 0.001, "IL": 0.001,
         "SOC": 0.1, "H19": 10.0, "H20": 10.0, "H22": 10.0}      # → В, А, %, Вт·ч
# напряжение ячейки в покое → заряд, %: LiFePO4 почти плоская, поэтому оценка грубая
CURVES = {
    "lifepo4": [(2.50, 0), (3.00, 8), (3.20, 20), (3.25, 35), (3.28, 50), (3.30, 65), (3.32, 80), (3.35, 92), (3.40, 100)],
    "agm":     [(1.93, 0), (1.98, 20), (2.02, 40), (2.05, 60), (2.09, 80), (2.13, 100)],
}
CELLS = {"lifepo4": 4, "agm": 6}       # ячеек на 12 В


def checksum_ok(block: bytes) -> bool:
    return sum(block) % 256 == 0


def parse_block(block: bytes) -> Dict[str, str]:
    """Блок «\\r\\nМЕТКА\\tЗНАЧЕНИЕ…Checksum\\t<байт>» → словарь (контрольный байт может быть любым символом)."""
    out = {}
    for line in block.split(b"\r\n"):
        if b"\t" not in line:
            continue
        k, v = line.split(b"\t", 1)
        key = k.decode("ascii", "replace")
        if key == "Checksum":
            continue
        out[key] = v.decode("ascii", "replace")
    return out


def soc_from_voltage(v: float, chemistry: str = "lifepo4", charging: bool = False) -> Optional[float]:
    """Грубая оценка заряда по напряжению. Под током заряда напряжение завышено — тогда не оцениваем."""
    if v <= 0 or charging:
        return None
    cells = CELLS.get(chemistry, 4)
    for system in (12, 24, 48):                       # 12/24/48 В — по напряжению
        per_cell = v / (cells * system / 12)
        curve = CURVES.get(chemistry, CURVES["lifepo4"])
        if curve[0][0] * 0.9 <= per_cell <= curve[-1][0] * 1.08:
            if per_cell <= curve[0][0]:
                return 0.0
            for (v0, s0), (v1, s1) in zip(curve, curve[1:]):
                if per_cell <= v1:
                    return s0 + (s1 - s0) * (per_cell - v0) / (v1 - v0)
            return 100.0
    return None


class FrameReader:
    """Склеивает поток байтов в проверенные блоки (без потоков — удобно тестировать)."""

    def __init__(self):
        self.buf = b""

    def feed(self, data: bytes):
        self.buf += data
        blocks = []
        while True:
            i = self.buf.find(b"Checksum\t")
            if i < 0 or len(self.buf) < i + 10:
                break
            end = i + 10                                  # «Checksum\t» + 1 контрольный байт
            # контрольная сумма покрывает всё от предыдущего контрольного байта: первый блок
            # после подключения обычно неполный — он не сойдётся и будет отброшен
            block, self.buf = self.buf[:end], self.buf[end:]
            if checksum_ok(block):
                blocks.append(parse_block(block))
        if len(self.buf) > 4096:
            self.buf = self.buf[-1024:]
        return blocks


@register
class VeDirectDriver(Driver):
    type = "vedirect"

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg)
        self.fields: Dict[str, str] = {}
        self.reader = FrameReader()
        self.stop_ev = threading.Event()
        self.thread = None

    def start(self, points) -> None:
        super().start(points)
        if self.cfg.get("serial"):
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def stop(self) -> None:
        self.stop_ev.set()

    def _open(self):
        import termios
        fd = os.open(self.cfg["serial"], os.O_RDONLY | os.O_NOCTTY)
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0                                       # iflag: сырые байты
        attrs[1] = 0                                       # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] = 0                                       # lflag: без эха и построчного режима
        attrs[4] = attrs[5] = termios.B19200
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 10                       # read() ждёт до 1 с
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        return fd

    def _loop(self) -> None:
        while not self.stop_ev.is_set():
            fd = None
            try:
                fd = self._open()
                while not self.stop_ev.is_set():
                    data = os.read(fd, 512)
                    if data:
                        self.feed(data)
            except OSError as e:
                self._fail(e)
                self.stop_ev.wait(5)                       # кабель выдернули — ждём и пробуем снова
            finally:
                if fd is not None:
                    os.close(fd)

    def feed(self, data: bytes) -> None:
        for block in self.reader.feed(data):
            self.fields.update(block)
            now = time.time()
            for p in self.points:
                v = self.value(p.spec.get("field", ""))
                if v is not None:
                    self._store(p, v, now)

    def value(self, field: str) -> Optional[float]:
        f = self.fields
        if field == "SOC_EST":
            if "V" not in f:
                return None
            charging = float(f.get("I", "0") or 0) > 500 and f.get("CS") in ("3", "4")
            return soc_from_voltage(float(f["V"]) / 1000, self.cfg.get("battery", "lifepo4"), charging)
        if field not in f:
            return None
        try:
            return float(f[field]) * SCALE.get(field, 1.0)
        except ValueError:
            return None

    def status(self) -> dict:
        s = super().status()
        s.update({"product": self.fields.get("PID"), "state": self.fields.get("CS"), "error": self.fields.get("ERR")})
        return s

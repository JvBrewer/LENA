"""1-Wire: датчики температуры DS18B20 напрямую через ядро Linux (модуль w1-gpio).

Работает на Raspberry Pi, Orange Pi и любом Linux, где датчики видны в /sys/bus/w1/devices.

Настройка драйвера:
  type: onewire
  base_dir: /sys/bus/w1/devices     (можно изменить для тестов)
  poll_s: 10
Точка:
  sensor_id: 28-0123456789ab
"""
from __future__ import annotations

import os
from typing import Optional

from .base import PollingDriver, Point, register


def parse_w1_slave(text: str) -> Optional[float]:
    """Формат файла w1_slave: первая строка заканчивается YES при верной контрольной сумме, во второй t=23125."""
    lines = text.strip().splitlines()
    if len(lines) < 2 or not lines[0].strip().endswith("YES") or "t=" not in lines[1]:
        return None
    milli = int(lines[1].split("t=")[1])
    if milli == 85000:            # 85 °C — значение по включению питания, а не измерение
        return None
    return milli / 1000.0


@register
class OneWireDriver(PollingDriver):
    type = "onewire"

    def read_raw(self, p: Point) -> Optional[float]:
        base = os.path.join(self.cfg.get("base_dir", "/sys/bus/w1/devices"), p.spec["sensor_id"])
        with open(os.path.join(base, "w1_slave"), encoding="ascii") as f:
            return parse_w1_slave(f.read())

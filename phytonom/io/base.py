"""Общая модель точек ввода-вывода и базовый драйвер."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class Point:
    """Одна величина: датчик (читаем) или исполнительное устройство (пишем).

    spec — адрес в терминах драйвера (topic, register, sensor_id…).
    scale/offset — пересчёт «сырого» значения: value = raw * scale + offset (и обратно при записи).
    max_age_s — сколько секунд показание считается свежим; старше — «датчик не отвечает».
    """
    name: str
    driver: str
    spec: dict = field(default_factory=dict)
    kind: str = "sensor"            # sensor | actuator
    scale: float = 1.0
    offset: float = 0.0
    max_age_s: float = 300.0

    @classmethod
    def from_cfg(cls, name: str, kind: str, d: dict) -> "Point":
        d = dict(d)
        return cls(name=name, driver=d.pop("driver"), kind=kind,
                   scale=float(d.pop("scale", 1.0)), offset=float(d.pop("offset", 0.0)),
                   max_age_s=float(d.pop("max_age_s", 300.0)), spec=d)

    def to_value(self, raw: float) -> float:
        return raw * self.scale + self.offset

    def to_raw(self, value: float) -> float:
        return (value - self.offset) / self.scale if self.scale else value


class Driver:
    """Базовый драйвер. Хранит последние значения с меткой времени (кеш)."""
    type = "base"

    def __init__(self, name: str, cfg: dict):
        self.name = name
        self.cfg = cfg
        self.points: List[Point] = []
        self._values: Dict[str, Tuple[float, float]] = {}    # point.name → (value, unix time)
        self._lock = threading.Lock()
        self.errors = 0
        self.last_error = ""

    def start(self, points: List[Point]) -> None:
        self.points = points

    def stop(self) -> None:
        pass

    def _store(self, point: Point, raw: float, t: Optional[float] = None) -> None:
        with self._lock:
            self._values[point.name] = (point.to_value(raw), t or time.time())

    def read(self, point: Point) -> Optional[Tuple[float, float]]:
        """Последнее значение и время его получения, либо None, если значения ещё не было."""
        with self._lock:
            return self._values.get(point.name)

    def write(self, point: Point, value: float) -> None:
        raise NotImplementedError("драйвер %s не поддерживает запись" % self.type)

    def _fail(self, e: Exception) -> None:
        self.errors += 1
        self.last_error = str(e)[:200]

    def status(self) -> dict:
        return {"type": self.type, "errors": self.errors, "last_error": self.last_error,
                "points": len(self.points)}


class PollingDriver(Driver):
    """Драйвер, который сам опрашивает устройства в отдельном потоке (Modbus, 1-Wire)."""

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg)
        self.poll_s = float(cfg.get("poll_s", 5))
        self._stop = threading.Event()
        self._thread = None

    def start(self, points: List[Point]) -> None:
        super().start(points)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="io-" + self.name)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self.poll_s)

    def poll_once(self) -> None:
        read_actuators = bool(self.cfg.get("read_actuators"))
        for p in self.points:
            if p.kind != "sensor" and not read_actuators:
                continue
            try:
                raw = self.read_raw(p)
                if raw is not None:
                    self._store(p, raw)
            except Exception as e:      # устройство не ответило — значение просто устареет
                self._fail(e)

    def read_raw(self, point: Point) -> Optional[float]:
        raise NotImplementedError


DRIVERS: Dict[str, type] = {}


def register(cls):
    DRIVERS[cls.type] = cls
    return cls


def make_driver(name: str, cfg: dict) -> Driver:
    t = cfg.get("type")
    if t not in DRIVERS:
        # импорт по требованию: необязательные зависимости (paho, pyserial) грузятся только когда нужны
        from . import mqtt, modbus, onewire, vedirect  # noqa: F401
    if t not in DRIVERS:
        raise ValueError("неизвестный тип драйвера '%s' (есть: %s)" % (t, ", ".join(sorted(DRIVERS))))
    return DRIVERS[t](name, cfg)

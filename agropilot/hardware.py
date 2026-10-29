"""Общий интерфейс к железу: симулятор и Wiren Board реализуют одно и то же."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import List, Optional


@dataclass
class Readings:
    time: float = 0.0             # unix-время (в симуляторе — модельное)
    air_temp: float = 20.0
    air_rh: float = 60.0
    co2: float = 420.0
    ppfd: float = 0.0             # суммарный свет на уровне листьев, мкмоль/м²/с
    ppfd_sun: float = 0.0         # доля солнца
    soil_moisture: float = 70.0   # %
    soil_temp: float = 18.0
    tank_level: float = 100.0     # % бака
    outdoor_temp: Optional[float] = None
    pv_w: float = 0.0
    wind_w: float = 0.0
    battery_soc: float = 80.0
    load_w: float = 0.0
    grid_w: float = 0.0
    # фактическое состояние исполнительных устройств
    window: float = 0.0
    fan: bool = False
    heater: bool = False
    pump: bool = False
    led: float = 0.0
    grid: bool = False
    screen: bool = False
    humidifier: bool = False
    shade: float = 0.0                  # рулонная шторка днём: опущена на 0–100 %
    louver: Optional[float] = None      # угол ламелей солнечных жалюзи, градусы (0 — закрыты)
    louver_pv_w: float = 0.0            # выработка солнечных элементов на ламелях
    ghi: Optional[float] = None         # солнечная радиация снаружи, Вт/м² (датчик или оценка)
    mass_temp: Optional[float] = None   # температура теплового аккумулятора
    tracker: Optional[dict] = None      # трекер панелей: {mode, reason, a0, a1, gain}
    stale: List[str] = field(default_factory=list)   # датчики, от которых давно нет данных

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Commands:
    window: float = 0.0     # 0–100 %
    fan: bool = False
    heater: bool = False
    pump: bool = False
    led: float = 0.0        # 0–100 %
    grid: bool = False      # подключить резервный ввод от сети
    screen: bool = False    # закрыть ночной термоэкран
    shade: float = 0.0      # рулонная шторка днём: 0 — свёрнута, 100 — опущена полностью
    humidifier: bool = False   # увлажнитель (туманообразователь)
    louver: Optional[float] = None   # угол ламелей солнечных жалюзи, 0–180°

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class VisionResult:
    """Что AI видит на камере."""
    canopy_cover: float = 0.0     # доля площади, закрытая листьями, 0–1
    green_index: float = 0.0      # 0–1, насколько листья здорово-зелёные
    yellowing: float = 0.0        # 0–1, доля пожелтевших листьев
    spots: float = 0.0            # 0–1, оценка пятнистости (болезни)
    emerged: bool = False         # всходы видны
    fruits: int = 0               # число видимых плодов (для огурца)
    source: str = "none"
    image_path: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


class Hardware:
    """Базовый класс. Реализации: SimHardware, WirenBoardHardware."""
    name = "base"

    def read(self) -> Readings:
        raise NotImplementedError

    def apply(self, cmd: Commands) -> None:
        raise NotImplementedError

    def vision(self) -> VisionResult:
        return VisionResult()

    def forecast(self, hours: int = 24) -> list:
        """Прогноз на ближайшие часы: [{hour_offset, ghi, wind_ms, temp}]."""
        return []

    def step(self, dt: float) -> None:
        """Только для симулятора: продвинуть модельное время."""
        pass

    def now(self) -> float:
        return self.read().time

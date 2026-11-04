"""Положение солнца по времени и координатам (без интернета и библиотек).

Точности ~0,5–1° хватает для управления жалюзи, трекером панелей и прогноза освещённости.
Время — московское (UTC+3); местное солнечное время учитывается через долготу.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone, timedelta
from typing import Tuple

MSK = timezone(timedelta(hours=3))


def sun_position(t: float, lat: float = 55.75, lon: float = 37.62) -> Tuple[float, float]:
    """(высота над горизонтом, азимут от севера по часовой), градусы."""
    dt = datetime.fromtimestamp(t, MSK)
    doy = dt.timetuple().tm_yday
    decl = 23.44 * math.sin(math.radians(360 / 365 * (doy - 81)))
    # уравнение времени (минуты) — поправка на эллиптичность орбиты
    b = math.radians(360 / 365 * (doy - 81))
    eot = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    solar_h = dt.hour + dt.minute / 60 + dt.second / 3600 + (lon - 45.0) / 15 + eot / 60   # 45° — меридиан UTC+3
    ha = math.radians(15 * (solar_h - 12))
    la, de = math.radians(lat), math.radians(decl)
    sin_el = math.sin(la) * math.sin(de) + math.cos(la) * math.cos(de) * math.cos(ha)
    el = math.asin(max(-1.0, min(1.0, sin_el)))
    az = math.atan2(math.sin(ha), math.cos(ha) * math.sin(la) - math.tan(de) * math.cos(la)) + math.pi
    return math.degrees(el), math.degrees(az) % 360


def profile_angle(elevation: float, azimuth: float, axis_azimuth: float = 90.0) -> float:
    """Угол солнца в плоскости, поперечной осям ламелей, 0–180°.

    Оси ламелей вдоль конька (по умолчанию восток–запад, axis_azimuth=90).
    0° — солнце у горизонта со стороны «юга» (по нормали к оси), 90° — в зените, 180° — с «севера».
    """
    if elevation <= 0:
        return -1.0
    normal_az = (axis_azimuth + 90) % 360           # направление, перпендикулярное осям (юг при оси В–З)
    c = math.cos(math.radians(azimuth - normal_az))
    return math.degrees(math.atan2(math.tan(math.radians(elevation)), c)) % 180

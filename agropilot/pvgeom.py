"""Солнечные панели: неподвижные, на одноосевом или двухосевом трекере.

Считаем освещённость в плоскости панели (модель изотропного неба):
прямой свет × косинус угла падения + рассеянный свет неба + отражённый от земли.
Отношение «трекер / неподвижная панель» — это прибавка выработки от трекера.
"""
from __future__ import annotations

import math

from .sun import sun_position
from .louvers import diffuse_fraction_estimate

D = math.pi / 180


def poa(ghi: float, kd: float, el: float, az: float, tilt: float, panel_az: float, albedo: float = 0.2) -> float:
    """Освещённость в плоскости панели, Вт/м²."""
    if ghi <= 0:
        return 0.0
    dif = ghi * kd
    beam_h = ghi - dif
    cos_inc = 0.0
    if el > 1:
        cos_inc = (math.sin(el * D) * math.cos(tilt * D) +
                   math.cos(el * D) * math.sin(tilt * D) * math.cos((az - panel_az) * D))
        beam = beam_h / math.sin(el * D) * max(0.0, cos_inc)
        beam = min(beam, beam_h * 12)        # у самого горизонта не даём «взорваться» делению
    else:
        beam = 0.0
    return beam + dif * (1 + math.cos(tilt * D)) / 2 + ghi * albedo * (1 - math.cos(tilt * D)) / 2


def panel_orientation(mode: str, el: float, az: float, fixed_tilt: float = 40.0,
                      stowed: bool = False, rot_limit: float = 50.0, tilt_range=(10.0, 75.0), az_range=(70.0, 290.0)):
    """(наклон, азимут) панели для режима fixed | single | dual."""
    if mode == "dual":
        if stowed or el < 4:
            return tilt_range[0], 180.0
        return max(tilt_range[0], min(tilt_range[1], 90 - el)), max(az_range[0], min(az_range[1], az))
    if mode == "single":                     # горизонтальная ось север–юг
        if stowed or el < 4:
            return 0.0, 90.0
        east = math.cos(el * D) * math.sin(az * D)
        up = math.sin(el * D)
        r = max(-rot_limit, min(rot_limit, math.degrees(math.atan2(east, up))))
        return abs(r), (90.0 if r >= 0 else 270.0)
    return fixed_tilt, 180.0


# коды причин — те же, что в прошивке (tracker_core.h, enum Reason)
R_TRACK, R_NIGHT, R_LOW_SUN, R_WIND, R_OVERCAST = 0, 1, 2, 3, 9


def tracker_state(t: float, ghi: float, lat: float, lon: float, mode: str, fixed_tilt: float = 40.0,
                  stowed: bool = False) -> dict:
    """Что делает трекер и во сколько раз его выработка больше, чем у неподвижной панели (fixed_tilt на юг).

    a0, a1 — углы осей как в прошивке: двухосевой — азимут и наклон, одноосевой — поворот (+ на восток).
    """
    el, az = sun_position(t, lat, lon)
    flat_tilt = 10.0 if mode == "dual" else 0.0
    st = {"mode": mode, "reason": R_TRACK, "gain": 1.0, "a0": 180.0 if mode == "dual" else 0.0, "a1": flat_tilt}
    if el < -2:
        st["reason"] = R_NIGHT
    elif stowed:
        st["reason"] = R_WIND
    elif el < 4:
        st["reason"] = R_LOW_SUN
    if mode not in ("single", "dual") or ghi <= 0:
        return st
    kd = diffuse_fraction_estimate(ghi, el)
    base = poa(ghi, kd, el, az, fixed_tilt, 180.0)
    tilt, paz = panel_orientation(mode, el, az, fixed_tilt, stowed)
    tracked = poa(ghi, kd, el, az, tilt, paz)
    # в сплошную облачность трекер ложится горизонтально (так делает и прошивка: режим overcast)
    flat = poa(ghi, kd, el, az, flat_tilt, 180.0)
    if st["reason"] == R_TRACK:
        if flat > 1.05 * tracked:
            st["reason"] = R_OVERCAST
        elif mode == "dual":
            st["a0"], st["a1"] = paz, tilt
        else:
            st["a0"] = tilt if paz < 180 else -tilt
    st["gain"] = max(tracked, flat) / base if base > 1 else 1.0
    return st


def tracking_gain(t: float, ghi: float, lat: float, lon: float, mode: str, fixed_tilt: float = 40.0,
                  stowed: bool = False) -> float:
    """Во сколько раз выработка панели на трекере больше, чем у неподвижной (наклон fixed_tilt, на юг)."""
    if mode not in ("single", "dual") or ghi <= 0:
        return 1.0
    return tracker_state(t, ghi, lat, lon, mode, fixed_tilt, stowed)["gain"]

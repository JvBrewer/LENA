"""Проверка датчика ФАР (PPFD, мкмоль/м²·с) без эталонного прибора.

Сверяем показание с тем, сколько света может дать солнце прямо сейчас при ясном небе (модель Haurwitz),
и — если есть — с люксметром (WB-MS): для солнечного света 1 мкмоль/м²·с ≈ 54 лк.

    python3 -m agropilot.parcheck 312                 # датчик снаружи, сейчас
    python3 -m agropilot.parcheck 312 --lux 17500     # плюс сверка с люксметром
    python3 -m agropilot.parcheck 140 --inside        # датчик внутри теплицы (поликарбонат ≈ 80 %)
"""
import argparse
import math
import time
from typing import Optional

from agropilot.sun import sun_position

PAR_PER_WATT = 2.04      # мкмоль/Дж: ~45 % солнечной энергии — ФАР, 4,57 мкмоль на джоуль ФАР
LUX_PER_PPFD = 54.0


def clear_sky_ppfd(t: float, lat: float, lon: float) -> float:
    """Ожидаемая ФАР на горизонтальной площадке при ясном небе (Haurwitz), мкмоль/м²·с."""
    el, _ = sun_position(t, lat, lon)
    if el <= 0:
        return 0.0
    s = math.sin(math.radians(el))
    ghi = 1098.0 * s * math.exp(-0.057 / s)
    return ghi * PAR_PER_WATT


def check(ppfd: float, t: Optional[float] = None, lat: float = 55.75, lon: float = 37.62,
          inside: bool = False, transmission: float = 0.8, lux: Optional[float] = None,
          lamp_on: bool = False) -> dict:
    t = time.time() if t is None else t
    el, _ = sun_position(t, lat, lon)
    clear = clear_sky_ppfd(t, lat, lon) * (transmission if inside else 1.0)
    notes, ok = [], True
    if ppfd < 0 or ppfd > 2600:
        ok = False
        notes.append("Значение вне диапазона датчика (0–2500): скорее всего, неверный регистр или множитель.")
    elif el <= 0 and not lamp_on:
        if ppfd > 5:
            ok = False
            notes.append("Солнце за горизонтом, а датчик видит %.0f — смещение (регистр 0x52) или посторонний свет." % ppfd)
        else:
            notes.append("Темно, датчик показывает ноль — так и должно быть.")
    elif not lamp_on:
        ratio = ppfd / clear if clear > 0 else 0
        if ratio > 1.3:
            ok = False
            notes.append("Больше, чем может дать ясное небо (%.0f), в %.1f раза: проверьте множитель "
                         "(вдруг ×10) и смещение в регистре 0x52." % (clear, ratio))
        elif ratio > 0.6:
            notes.append("Похоже на ясное небо (ожидание %.0f) — правдоподобно." % clear)
        elif ratio > 0.1:
            notes.append("Меньше ясного неба (%.0f): облачно или тень — правдоподобно, если небо не ясное." % clear)
        else:
            notes.append("Очень мало против ясного неба (%.0f): густая облачность, тень, не снята защитная "
                         "крышка или датчик в помещении." % clear)
    if lux is not None and lux > 50 and ppfd > 0:
        k = lux / ppfd
        if 35 <= k <= 85:
            notes.append("Сверка с люксметром: %.0f лк на 1 мкмоль — сходится (норма 45–75 для солнца и белых ламп)." % k)
        else:
            ok = False
            notes.append("Сверка с люксметром: %.0f лк на 1 мкмоль, а должно быть ~54. Если свет фиолетовый "
                         "(красно-синие фитолампы) — люксметр сильно занижает, это нормально; иначе один из "
                         "датчиков врёт." % k)
    return {"ok": ok, "sun_elevation": round(el, 1), "clear_sky": round(clear), "notes": notes}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Проверка датчика ФАР")
    ap.add_argument("ppfd", type=float, help="показание датчика, мкмоль/м²·с")
    ap.add_argument("--lux", type=float, help="показание люксметра рядом (WB-MS Illuminance)")
    ap.add_argument("--inside", action="store_true", help="датчик внутри теплицы")
    ap.add_argument("--lamp", action="store_true", help="горит фитолампа (сравнение с солнцем не делаем)")
    ap.add_argument("--lat", type=float, default=55.75)
    ap.add_argument("--lon", type=float, default=37.62)
    a = ap.parse_args(argv)
    r = check(a.ppfd, lat=a.lat, lon=a.lon, inside=a.inside, lux=a.lux, lamp_on=a.lamp)
    print("Высота солнца: %.1f°, ясное небо дало бы ≈ %d мкмоль/м²·с" % (r["sun_elevation"], r["clear_sky"]))
    for n in r["notes"]:
        print("•", n)
    print("Итог:", "правдоподобно" if r["ok"] else "есть сомнения")


if __name__ == "__main__":
    main()

"""Калибровка тепловой модели теплицы по ночным данным.

Ночью нет солнца, и температура воздуха меняется только от обогревателя, света и обмена теплом:

    C · dT/dt = P · (доля времени работы обогрева) + K_ул·(T_улица − T) + K_гр·(T_грунт − T) + K_вода·(T_вода − T) + …

По истории AgroPilot (точка раз в 10 минут) коэффициенты подбираются методом наименьших квадратов.
Одних температур мало, чтобы найти ватты: масштаб общий. Поэтому опора — мощность обогревателя из настроек
(heater_watts; узнайте её по наклейке или мультиметром: ватты = 24 В × ток). Если она другая, все найденные
ватты и джоули изменятся в ту же пропорцию.

Важно учесть грунт и воду: днём они запасают тепло, а ночью отдают воздуху. Если этого не делать, их тепло
приписывается обогревателю, и защита от заморозков выглядит сильнее, чем на самом деле. Проверка на симуляторе:
теплопотери, обмен с грунтом и с водой находятся с ошибкой 2–18 % (tests/test_calibrate.py).

    python3 -m agropilot.calibrate --url http://<wirenboard>:8090
    python3 -m agropilot.calibrate --file data/history.jsonl
"""
from __future__ import annotations

import json
import math
from typing import List, Optional

from .sun import sun_position

LEAK_W_K = 1.0          # щели: ~0,0008 м³/с × 1200 Дж/(м³·К)


def _solve(a: List[List[float]], b: List[float]) -> Optional[List[float]]:
    """Решение небольшой системы уравнений методом Гаусса (без numpy — как и весь AgroPilot)."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[piv][c]) < 1e-15:
            return None
        m[c], m[piv] = m[piv], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    return [m[i][n] / m[i][i] for i in range(n)]


def _night_rows(points: List[dict], lat: float, lon: float):
    """Ночные десятиминутки без проветривания: остаются обогрев, свет и обмен теплом."""
    pts = sorted((p for p in points if p.get("air") is not None and p.get("out") is not None and "heat" in p),
                 key=lambda p: p["t"])
    use_soil = sum(1 for p in pts if p.get("soil_t") is not None) >= 0.8 * max(1, len(pts))
    use_mass = sum(1 for p in pts if p.get("mass_t") is not None) >= 0.8 * max(1, len(pts))
    rows = []
    for p, q in zip(pts, pts[1:]):
        dt = q["t"] - p["t"]
        if not 300 <= dt <= 1200:
            continue
        mid = (p["t"] + q["t"]) / 2
        if sun_position(mid, lat, lon)[0] > -2:          # солнце и сумерки греют — такие отрезки не берём
            continue
        if q.get("fan", 0) > 0.05 or q.get("win", 0) > 0.05:
            continue                                     # проветривали — это другая физика
        ta = (p["air"] + q["air"]) / 2
        r = {"t": mid, "y": (q["air"] - p["air"]) / dt, "h": q["heat"], "l": q.get("ledp", 0.0),
             "d": (p["out"] + q["out"]) / 2 - ta, "ta_out": ta - (p["out"] + q["out"]) / 2}
        if use_soil:
            if p.get("soil_t") is None or q.get("soil_t") is None:
                continue
            r["s"] = (p["soil_t"] + q["soil_t"]) / 2 - ta
        if use_mass:
            if p.get("mass_t") is None or q.get("mass_t") is None:
                continue
            r["m"] = (p["mass_t"] + q["mass_t"]) / 2 - ta
        rows.append(r)
    return rows, use_soil, use_mass


def _var(xs):
    m = sum(xs) / len(xs)
    return sum((x - m) ** 2 for x in xs) / len(xs)


def fit(points: List[dict], cfg: dict) -> dict:
    g = cfg.get("greenhouse", {})
    site = cfg.get("site") or {}
    lat, lon = site.get("latitude", 55.75), site.get("longitude", 37.62)
    rows, use_soil, use_mass = _night_rows(points, lat, lon)
    nights = len({int((x["t"] + 3 * 3600 - 12 * 3600) // 86400) for x in rows})
    res = {"ok": False, "samples": len(rows), "nights": nights}
    P = float(g.get("heater_watts") or 0)
    if len(rows) < 36 or nights < 2:
        res["message"] = ("Мало ночных данных: нужно хотя бы две ночи без проветривания (сейчас %d точек за %d ноч.). "
                          "Оставьте AgroPilot работать — посчитаю сам." % (len(rows), nights))
        return res
    if P <= 0:
        res["message"] = "Укажите мощность обогревателя в настройках (по наклейке или 24 В × ток) — от неё считаются ватты."
        return res
    if _var([x["h"] for x in rows]) < 0.01:
        res["message"] = ("Ночью обогрев почти не включался и не выключался — не с чем сравнивать. "
                          "Калибровка получится в холодные ночи, когда термостат работает.")
        return res
    names = ["h", "d"] + (["s"] if use_soil else []) + (["m"] if use_mass else [])
    if _var([x["l"] for x in rows]) > 0.01:
        names.append("l")
    X = [[x[k] for k in names] + [1.0] for x in rows]
    Y = [x["y"] for x in rows]
    n = len(names) + 1
    ata = [[sum(r[i] * r[j] for r in X) for j in range(n)] for i in range(n)]
    aty = [sum(r[i] * y for r, y in zip(X, Y)) for i in range(n)]
    coef = _solve(ata, aty)
    if coef is None or coef[0] <= 0 or coef[1] <= 0:
        res["message"] = "Данные не складываются в простую картину (обогрев не греет или теплица не остывает к улице). Проверьте датчики."
        return res
    c = dict(zip(names, coef))
    pred = [sum(a * b for a, b in zip(coef, r)) for r in X]
    my = sum(Y) / len(Y)
    r2 = 1 - sum((y - p) ** 2 for y, p in zip(Y, pred)) / (sum((y - my) ** 2 for y in Y) or 1e-12)
    C = P / c["h"]
    k_out = c["d"] * C
    k_soil = c.get("s", 0.0) * C
    k_mass = c.get("m", 0.0) * C
    area = g.get("cover_area_m2", 3.6)
    res.update(ok=True, r2=round(r2, 2), heater_w=round(P), c_kj_k=round(C / 1000, 1), k_out_w_k=round(k_out, 1),
               k_soil_w_k=round(k_soil, 1) if use_soil else None, k_mass_w_k=round(k_mass, 1) if use_mass else None,
               u_night=round(max(0.0, k_out - LEAK_W_K) / area, 2),
               tau_min=round(C / (k_out + max(0.0, k_soil) + max(0.0, k_mass)) / 60, 0),
               frost_margin_c=round(P / k_out, 1), led_heat_w=round(c["l"] * C) if "l" in c else None,
               used_soil=use_soil, used_mass=use_mass)
    msg = ["Через стенки уходит %.1f Вт на каждый градус разницы с улицей (ночная теплопередача %.1f Вт/(м²·°C))."
           % (k_out, res["u_night"])]
    if use_soil:
        msg.append("Грунт отдаёт воздуху %.1f Вт на градус — ночью он помогает обогреву." % k_soil)
    else:
        msg.append("Температуры грунта в истории нет — его вклад не учтён, теплопотери могут выйти заниженными.")
    msg.append("Обогрев %d Вт без помощи грунта держит до %.0f °C выше улицы — так будет в долгий мороз, когда грунт остынет."
               % (P, res["frost_margin_c"]))
    if r2 < 0.4:
        msg.append("Точность низкая (R² = %.2f): мешают сквозняк, шумные датчики или мало ночей." % r2)
    import re
    res["message"] = re.sub(r"(\d)\.(\d)", r"\1,\2", " ".join(msg))   # по-русски — десятичная запятая
    return res


def main(argv=None):
    import argparse
    import urllib.request
    ap = argparse.ArgumentParser(description="Калибровка тепловой модели теплицы по ночам")
    ap.add_argument("--url", help="адрес AgroPilot, например http://192.168.1.10:8090")
    ap.add_argument("--file", help="data/history.jsonl")
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    from .config import load_config
    cfg = load_config(a.config) if a.config else load_config()
    if a.url:
        pts = json.load(urllib.request.urlopen(a.url.rstrip("/") + "/api/history?hours=1440&raw=1", timeout=20))
    elif a.file:
        with open(a.file, encoding="utf-8") as f:
            pts = [json.loads(line) for line in f if line.strip()]
    else:
        ap.error("нужен --url или --file")
    r = fit(pts, cfg)
    print(r["message"])
    for k in ("samples", "nights", "r2", "heater_w", "k_out_w_k", "u_night", "k_soil_w_k", "k_mass_w_k", "c_kj_k",
              "tau_min", "frost_margin_c", "led_heat_w"):
        if k in r:
            print("  %-12s %s" % (k, r[k]))


if __name__ == "__main__":
    main()

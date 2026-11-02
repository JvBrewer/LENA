"""Солнечные жалюзи: поворотные ламели с солнечными элементами под крышей.

Геометрия (сечение поперёк осей ламелей):
  ламель шириной w, шаг между осями p (w > p — внахлёст, чтобы полностью закрываться);
  угол ламели beta от плоскости массива: 0° — лежат плашмя (закрыто), 90° — стоят ребром;
  угол солнца в сечении phi: 0° — горизонт с юга, 90° — зенит, 180° — горизонт с севера.

Тень одной ламели на плоскости массива вдоль луча: w·|sin(phi+beta)| / sin(phi).
Доля прямого света, прошедшего сквозь массив: 1 − тень/p (не меньше 0).
Ламели «ребром к солнцу» (phi+beta = 180°) не дают тени, а повёрнутые
перпендикулярно лучам (phi+beta = 90°) перехватывают максимум — и максимум
выработки солнечных элементов: жалюзи вырабатывают ровно то, что не пропускают к растениям.
"""
from __future__ import annotations

import math

DEFAULTS = {"enabled": False, "coverage": 0.5, "w_over_p": 1.05, "pv_efficiency": 0.18, "cell_fill": 0.8,
            "night_saving": 0.15, "axis_azimuth": 90, "plant_priority": 0.5}
# coverage — доля крыши под жалюзи. 0,5 = только южный скат: прямое солнце приходит с юга,
# а северный скат остаётся прозрачным для рассеянного света неба (поворотные ламели с перекрытием
# даже открытыми пропускают меньше половины рассеянного света).


def direct_transmission(phi: float, beta: float, w_over_p: float) -> float:
    if phi <= 0 or phi >= 180:
        return 0.0
    shadow = w_over_p * abs(math.sin(math.radians(phi + beta))) / math.sin(math.radians(phi))
    return max(0.0, 1.0 - shadow)


_DIFF_CACHE = {}


def diffuse_transmission(beta: float, w_over_p: float) -> float:
    """Рассеянный свет неба: среднее пропускание по всем направлениям (вес sin — по яркости проекции)."""
    key = (round(beta), round(w_over_p, 3))
    if key not in _DIFF_CACHE:
        num = den = 0.0
        for i in range(1, 36):
            phi = i * 5.0
            wgt = math.sin(math.radians(phi))
            num += direct_transmission(phi, beta, w_over_p) * wgt
            den += wgt
        # часть света отражается ламелями внутрь и всё же доходит до растений
        _DIFF_CACHE[key] = min(1.0, num / den + 0.08 * (1 - num / den))
    return _DIFF_CACHE[key]


def open_angle(phi: float) -> float:
    """Ламели ребром к солнцу — максимум света растениям."""
    return 90.0 if phi < 0 else max(0.0, min(180.0, 180.0 - phi))


def block_angle(phi: float) -> float:
    """Ламели поперёк лучей — прямой свет перехвачен (и превращён в электричество), рассеянный проходит."""
    if phi < 0:
        return 0.0
    return (90.0 - phi) % 180.0


def mix_angle(phi: float, shade: float) -> float:
    """Плавный переход от «открыто» (shade=0) к «перехват прямого» (shade=1)."""
    a, b = open_angle(phi), block_angle(phi)
    # идём кратчайшим путём в пределах 0–180°
    return max(0.0, min(180.0, a + (b - a) * max(0.0, min(1.0, shade))))


def light_and_power(ghi: float, diffuse_fraction: float, phi: float, beta: float, cfg: dict):
    """Свет внутрь (Вт/м² пола, до остекления) и электричество с ламелей (Вт на м² пола)."""
    wp = cfg.get("w_over_p", DEFAULTS["w_over_p"])
    cov = cfg.get("coverage", DEFAULTS["coverage"])
    diffuse = ghi * diffuse_fraction
    direct = ghi - diffuse
    t_dir = direct_transmission(phi, beta, wp) if direct > 0 else 0.0
    t_dif = diffuse_transmission(beta, wp)
    under = direct * t_dir + diffuse * t_dif
    inside = (1 - cov) * ghi + cov * under
    intercepted = cov * (direct * (1 - t_dir) + 0.5 * diffuse * (1 - t_dif))
    pv = intercepted * cfg.get("pv_efficiency", 0.18) * cfg.get("cell_fill", 0.8)
    return inside, pv, t_dir, t_dif


def diffuse_fraction_estimate(ghi: float, elevation: float) -> float:
    """Доля рассеянного света по измеренной освещённости (корреляция Эрбса по индексу ясности)."""
    if elevation <= 1 or ghi <= 0:
        return 1.0
    kt = min(1.0, ghi / (1361 * math.sin(math.radians(elevation))))
    if kt <= 0.22:
        return 1 - 0.09 * kt
    if kt <= 0.8:
        return 0.9511 - 0.1604 * kt + 4.388 * kt ** 2 - 16.638 * kt ** 3 + 12.336 * kt ** 4
    return 0.165


def choose_angle(phi: float, ghi: float, kd: float, target_inside: float, cfg: dict):
    """Угол, при котором растениям приходит не меньше target_inside, а остальное — в электричество.

    Перебор углов 0–180° с шагом 5°: среди углов, дающих достаточно света, берём самый «энергетический»;
    если нужного света не даёт ни один угол — берём самый светлый.
    """
    best_ok, best_any = None, None
    for beta in range(0, 181, 5):
        inside, pv, _, _ = light_and_power(ghi, kd, phi, beta, cfg)
        if best_any is None or inside > best_any[1]:
            best_any = (beta, inside, pv)
        if inside >= target_inside and (best_ok is None or pv > best_ok[2]):
            best_ok = (beta, inside, pv)
    return best_ok or best_any

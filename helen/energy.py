"""Энергоменеджер: выращивание под доступную энергию солнца, ветра и АКБ.

Идея: растению нужна суточная сумма света (DLI), а не свет в конкретный час.
Поэтому досветку можно переносить на часы избытка энергии, а в дефицит
снижать DLI до минимально допустимого для стадии. Тепло и вода важнее света.

Приоритеты нагрузок:
  P0  защита растений (заморозок, перегрев, полная засуха) — всегда, при нужде от сети
  P1  полив
  P2  обогрев до целевой температуры
  P3  досветка до целевого DLI
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import List

MODES = {
    "surplus":  {"ru": "Избыток энергии", "en": "Energy surplus"},
    "normal":   {"ru": "Норма", "en": "Normal"},
    "saving":   {"ru": "Экономия", "en": "Saving"},
    "critical": {"ru": "Критический заряд", "en": "Critical"},
}


@dataclass
class EnergyPolicy:
    mode: str = "normal"
    led_max: float = 100.0         # % верхний предел досветки
    dli_target: float = 0.0        # DLI, к которому стремимся сегодня
    heat_mode: str = "full"        # full | economy | frost
    grid: bool = False
    forecast_gen_wh: float = 0.0
    forecast_need_wh: float = 0.0
    battery_wh: float = 0.0
    autonomy_h: float = 0.0
    reasons: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["mode_name"] = MODES[self.mode]
        return d


def pv_power(cfg_e: dict, ghi: float) -> float:
    return cfg_e["pv_wp"] * ghi / 1000 * 1.15 * 0.85


def wind_power(cfg_e: dict, v: float) -> float:
    lo, hi, rated = cfg_e["wind_cutin_ms"], cfg_e["wind_rated_ms"], cfg_e["wind_rated_w"]
    if v < lo or v > 22:
        return 0.0
    return rated * ((min(v, hi) - lo) / (hi - lo)) ** 3


class EnergyManager:
    def __init__(self, cfg: dict):
        self.e = cfg["energy"]
        self.g = cfg["greenhouse"]
        self.policy = EnergyPolicy()
        a = cfg.get("ai_server", {}) or {}
        # ожидаемый расход AI-сервера за сутки: ~1 сеанс × 30 мин × 200 Вт
        self.ai_wh_day = float(a.get("expected_wh_day", 120)) if a.get("enabled") else 0.0

    def _mains(self, sp) -> EnergyPolicy:
        """Питание от сети через блок питания (первый этап макета): энергии всегда хватает, экономить нечего."""
        pol = EnergyPolicy(mode="normal", led_max=100, dli_target=sp.dli if sp else 0.0, heat_mode="full", grid=True)
        pol.reasons = [{"ru": "Питание от сети через блок питания: энергии хватает на всё",
                        "en": "Mains power via the power supply: energy for everything"}]
        self.policy = pol
        return pol

    def plan(self, readings, sp, forecast: list, dli_so_far: float, hour_now: float) -> EnergyPolicy:
        e, g = self.e, self.g
        if e.get("source") == "mains":
            return self._mains(sp)
        pol = EnergyPolicy()
        cap = e["battery_wh"]
        soc = readings.battery_soc
        pol.battery_wh = round(cap * soc / 100, 0)
        reasons = []

        # --- прогноз выработки на 24 ч ---
        gen = 0.0
        for f in forecast[:24]:
            if "pv_w" in f:      # прогноз «как вчера» по собственным замерам — уже в ваттах
                gen += f["pv_w"] + f.get("wind_w", 0.0) * 0.7
            else:
                gen += pv_power(e, f["ghi"]) + wind_power(e, f["wind_ms"]) * 0.7  # ветер в прогнозе менее надёжен
        pol.forecast_gen_wh = round(gen, 0)

        # --- оценка потребности на 24 ч ---
        need = g["base_load_watts"] * 24 + g["pump_watts"] * 0.3 + self.ai_wh_day
        if sp is not None:
            # обогрев: теплопотери при прогнозной наружной температуре
            ua = g["cover_u_value"] * g["cover_area_m2"]
            for i, f in enumerate(forecast[:24]):
                hh = (hour_now + i) % 24
                tgt = sp.temp_day if sp.light_start_h <= hh < sp.light_end_h else sp.temp_night
                if readings.outdoor_temp is None:
                    break
                deficit_w = ua * (tgt - f["temp"]) - pv_power(e, f["ghi"]) * 0  # солнце греет, учтём ниже
                sun_heat = f["ghi"] * g["light_transmission"] * g["floor_m2"] * 0.45
                if f["ghi"] < 5 and g.get("night_screen"):
                    deficit_w *= 1 - g.get("screen_saving", 0.4)
                need += min(g["heater_watts"], max(0.0, deficit_w - sun_heat))
            # свет: сколько DLI не доберём от солнца
            sun_dli = sum(f["ghi"] * g["light_transmission"] * 2.02 * 3600 / 1e6 for f in forecast[:24])
            led_dli_need = max(0.0, sp.dli - sun_dli)
            led_hours = led_dli_need * 1e6 / max(1, g["led_ppfd_max"]) / 3600
            need += led_hours * g["led_watts"]
        pol.forecast_need_wh = round(need, 0)
        avg_load = max(5.0, readings.load_w)
        pol.autonomy_h = round(pol.battery_wh / avg_load, 1)

        # --- выбор режима ---
        gen_now = readings.pv_w + readings.wind_w
        balance = pol.battery_wh - cap * e["battery_min_soc"] / 100 + gen - need
        if not forecast:
            # прогноза нет совсем (нет интернета и ещё нет своей истории) — решаем только по заряду АКБ
            balance = 0.0
            reasons.append({"ru": "Прогноза погоды нет — решения только по заряду АКБ",
                            "en": "No weather forecast — decisions by battery charge only"})
        if soc <= e["battery_min_soc"]:
            pol.mode = "critical"
            reasons.append({"ru": "Заряд АКБ %.0f%% ниже минимума %d%%" % (soc, e["battery_min_soc"]),
                            "en": "Battery %.0f%% below minimum %d%%" % (soc, e["battery_min_soc"])})
        elif balance < 0 or soc < 35:
            pol.mode = "saving"
            reasons.append({"ru": "Прогноз выработки %.0f Вт·ч на сутки меньше потребности %.0f Вт·ч" % (gen, need)
                            if balance < 0 else "Заряд АКБ ниже 35%",
                            "en": "Forecast generation %.0f Wh/day is below need %.0f Wh" % (gen, need)
                            if balance < 0 else "Battery below 35%"})
            reasons = reasons[-1:] + reasons[:-1]
        elif soc >= 92 and gen_now > readings.load_w + 15:
            pol.mode = "surplus"
            reasons.append({"ru": "АКБ почти полная, ВИЭ дают %.0f Вт сверх нагрузки — запасаем свет растениям" % (gen_now - readings.load_w),
                            "en": "Battery nearly full, renewables give %.0f W over load: banking light for plants" % (gen_now - readings.load_w)})
        else:
            pol.mode = "normal"
            reasons.append({"ru": "Энергии хватает: запас АКБ %.0f + прогноз ВИЭ %.0f Вт·ч покрывают потребность %.0f Вт·ч"
                                  % (pol.battery_wh, gen, need),
                            "en": "Enough energy: battery %.0f + renewables forecast %.0f Wh cover the %.0f Wh need"
                                  % (pol.battery_wh, gen, need)})

        # --- политика нагрузок ---
        if sp is not None:
            if pol.mode == "surplus":
                pol.led_max, pol.dli_target, pol.heat_mode = 100, sp.dli * 1.1, "full"
            elif pol.mode == "normal":
                pol.led_max, pol.dli_target, pol.heat_mode = 100, sp.dli, "full"
            elif pol.mode == "saving":
                # снижаем DLI пропорционально дефициту, но не ниже минимума стадии
                ratio = max(0.0, min(1.0, (pol.battery_wh + gen) / max(1.0, need)))
                pol.dli_target = max(sp.dli_min, sp.dli * ratio)
                pol.led_max, pol.heat_mode = 70, "economy"
                if pol.dli_target < sp.dli:
                    reasons.append({"ru": "Досветка снижена: DLI %.1f вместо %.1f моль/м²" % (pol.dli_target, sp.dli),
                                    "en": "Supplemental light reduced: DLI %.1f instead of %.1f mol/m²" % (pol.dli_target, sp.dli)})
            else:
                pol.led_max, pol.dli_target, pol.heat_mode = 0, 0, "frost"
                reasons.append({"ru": "Свет выключен, обогрев только против заморозка",
                                "en": "Lights off, heating only for frost protection"})

            # резервная сеть: только для спасения растений (или всегда, если так настроено)
            if e.get("grid_backup"):
                survival = (readings.air_temp < sp.cold_stress + 1) or (readings.soil_moisture < sp.soil_min - 15)
                if soc <= e["battery_min_soc"] + 2 and (survival or not e.get("grid_only_for_survival", True)):
                    pol.grid = True
                    pol.heat_mode = "economy" if survival else pol.heat_mode
                    reasons.append({"ru": "Подключена резервная сеть: растениям угрожает %s" % ("холод" if readings.air_temp < sp.cold_stress + 1 else "засуха")
                                    if survival else "Подключена резервная сеть: АКБ разряжена",
                                    "en": "Grid backup on: plants threatened by %s" % ("cold" if readings.air_temp < sp.cold_stress + 1 else "drought")
                                    if survival else "Grid backup on: battery empty"})
        pol.reasons = reasons
        self.policy = pol
        return pol

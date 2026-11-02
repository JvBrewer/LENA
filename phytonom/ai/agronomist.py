"""AI-агроном: следит за растениями и техникой, учится на данных, ставит задачи человеку.

Что делает:
1. Диагностика по датчикам и камере: жара, холод, засуха, переувлажнение,
   риск грибковых болезней по часам высокой влажности, нехватка света, вытягивание.
2. Обучение на данных теплицы: скорость высыхания почвы (модель от света и VPD),
   прогноз времени следующего полива.
3. Поиск неисправностей: насос работает, а почва не мокнет; обогрев включён,
   а температура не растёт; датчик «завис».
4. Адаптация уставок: при повторяющемся тепловом стрессе снижает целевую
   температуру, при признаках болезней снижает допустимую влажность (в пределах).
5. Индекс здоровья 0–100 и тренд роста по камере.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Deque, List, Optional

from ..engine import GrowEngine, local
from ..sim import vpd_kpa

SEV_ORDER = {"info": 0, "warn": 1, "alert": 2}


class Agronomist:
    def __init__(self):
        self.alerts: List[dict] = []
        # обучаемая модель высыхания: dθ/dt = a + b·PPFD + c·VPD (по часам без полива)
        self.dry_model = [0.1, 0.4, 0.3]   # %/ч: базовое + на 500 мкмоль + на 1 кПа VPD
        self.dry_samples = 0
        self._last = None
        self._hist: Deque[dict] = deque(maxlen=720)       # ~12 ч поминутно
        self._heat_hours = 0.0
        self._cover_hist: Deque[tuple] = deque(maxlen=400)
        self.health_index = 100.0
        self.next_irrigation_h: Optional[float] = None
        self._last_adapt = 0.0
        self._pump_check = None
        self._heater_check = None
        self.vlm_finding: Optional[dict] = None    # последняя находка модели по фото (Qwen)
        self.vlm_t = -1e18

    # ---------- обучение модели высыхания (онлайн-регрессия, стохастический градиент) ----------
    def _learn_drying(self, r, dt: float) -> None:
        last = self._last
        if last is None or r.pump or last["pump"]:
            return
        dtheta = (last["soil"] - r.soil_moisture) / (dt / 3600)   # %/ч
        if not (-2 < dtheta < 10):
            return
        x = [1.0, r.ppfd / 500.0, vpd_kpa(r.air_temp, r.air_rh)]
        pred = sum(w * xi for w, xi in zip(self.dry_model, x))
        err = dtheta - pred
        lrs = [0.003, 0.003, 0.003]
        self.dry_model = [w + lr * err * xi for w, lr, xi in zip(self.dry_model, lrs, x)]
        self.dry_model = [max(0.0, w) for w in self.dry_model]
        self.dry_samples += 1

    def predict_dry_rate(self, ppfd: float, vpd: float) -> float:
        a, b, c = self.dry_model
        return max(0.02, a + b * ppfd / 500.0 + c * vpd)

    # ---------- основной анализ ----------
    def analyze(self, now: float, dt: float, r, sp, vision, engine: GrowEngine, pol) -> List[dict]:
        alerts = []
        self._learn_drying(r, dt)
        self._last = {"soil": r.soil_moisture, "pump": r.pump, "t": now}
        self._hist.append({"t": now, "air": r.air_temp, "out": r.outdoor_temp if r.outdoor_temp is not None else r.air_temp, "soil": r.soil_moisture, "rh": r.air_rh,
                           "heater": r.heater, "pump": r.pump})
        if sp is None:
            self.alerts = []
            return []
        p = engine.profile

        def add(sev, code, ru, en, task_ru=None, task_en=None, action=None):
            alerts.append({"sev": sev, "code": code, "ru": ru, "en": en})
            if task_ru:
                engine.add_task(now, task_ru, task_en, source="ai",
                                priority="high" if sev == "alert" else "normal", action=action)

        # --- датчики, от которых давно нет данных ---
        names = {"air_temp": "температура воздуха", "air_rh": "влажность воздуха", "soil_moisture": "влажность почвы",
                 "battery_soc": "заряд АКБ", "tank_level": "уровень бака"}
        stale = getattr(r, "stale", []) or []
        if stale:
            crit = [s for s in stale if s in ("air_temp", "soil_moisture")]
            add("alert" if crit else "warn", "stale",
                "Нет данных от датчиков: %s" % ", ".join(names.get(s, s) for s in stale)
                + (". Обогрев и полив по ним приостановлены" if crit else ""),
                "No data from sensors: %s" % ", ".join(stale) + (". Heating/irrigation paused" if crit else ""),
                "Проверьте датчики и связь с ними: %s." % ", ".join(names.get(s, s) for s in stale),
                "Check the sensors and their wiring: %s." % ", ".join(stale))

        # --- климат ---
        if r.air_temp > sp.heat_stress:
            self._heat_hours += dt / 3600
            add("alert", "heat", "Жара %.1f°C: выше порога %.0f°C для культуры" % (r.air_temp, sp.heat_stress),
                "Heat %.1f°C: above crop threshold %.0f°C" % (r.air_temp, sp.heat_stress))
        else:
            self._heat_hours = max(0.0, self._heat_hours - dt / 3600 * 0.25)
        if r.air_temp < sp.cold_stress:
            add("alert", "cold", "Холод %.1f°C: ниже порога %.0f°C" % (r.air_temp, sp.cold_stress),
                "Cold %.1f°C: below threshold %.0f°C" % (r.air_temp, sp.cold_stress))
        # цель ниже, чем воздух снаружи, — охладить нечем (нужен кондиционер или место попрохладнее)
        if r.outdoor_temp is not None and sp.temp_target < r.outdoor_temp - 2 and r.air_temp > sp.temp_target + 3:
            self._nocool_h = getattr(self, "_nocool_h", 0.0) + dt / 3600
        else:
            self._nocool_h = 0.0
        if self._nocool_h > 3:
            add("warn", "no_cooling",
                "Цель %.0f°C ниже температуры снаружи (%.0f°C): охладить проветриванием невозможно" % (sp.temp_target, r.outdoor_temp),
                "Target %.0f°C is below outside air (%.0f°C): venting cannot cool" % (sp.temp_target, r.outdoor_temp),
                "Нужно охлаждение: перенесите теплицу в прохладное место или добавьте охладитель (кондиционер, элемент Пельтье).",
                "Cooling needed: move the greenhouse somewhere cooler or add a cooler (AC, Peltier).")

        vpd = vpd_kpa(r.air_temp, r.air_rh)
        if engine.stage and engine.stage.photoperiod > 0 and sp.kind != "fungus" and vpd < 0.25 and r.air_rh > 88:
            add("warn", "vpd_low", "Слишком сыро (VPD %.2f кПа): растения плохо испаряют воду, риск болезней" % vpd,
                "Too humid (VPD %.2f kPa): poor transpiration, disease risk" % vpd)
        if vpd > 1.8:
            add("warn", "vpd_high", "Сухой воздух (VPD %.2f кПа): устьица закрываются, рост тормозится" % vpd,
                "Dry air (VPD %.2f kPa): stomata close, growth slows" % vpd)

        # --- вода ---
        if r.soil_moisture < sp.soil_min - 12:
            add("alert", "drought", "Почва пересохла: %.0f%% при норме от %.0f%%" % (r.soil_moisture, sp.soil_min),
                "Soil too dry: %.0f%% (min %.0f%%)" % (r.soil_moisture, sp.soil_min))
        if r.soil_moisture > 95:
            add("warn", "waterlog", "Почва переувлажнена: корням не хватает воздуха",
                "Soil waterlogged: roots lack oxygen")
        if r.tank_level < 25:
            add("warn" if r.tank_level > 5 else "alert", "tank", "В баке осталось %.0f%% воды" % r.tank_level,
                "Water tank at %.0f%%" % r.tank_level,
                "Долейте воду в бак полива (%.0f л)." % 20, "Refill the irrigation tank (%.0f L)." % 20,
                action="refill_tank")
        dry = self.predict_dry_rate(r.ppfd, vpd)
        self.next_irrigation_h = max(0.0, (r.soil_moisture - sp.soil_min) / dry) if dry > 0 else None

        # --- неисправности ---
        if r.pump:
            if self._pump_check is None:
                self._pump_check = (now, r.soil_moisture)
        elif self._pump_check is not None:
            t0, s0 = self._pump_check
            if now - t0 > 15 and r.soil_moisture - s0 < 0.3 and r.tank_level > 5:
                add("alert", "pump_fault", "Насос работал, а влажность почвы не выросла",
                    "Pump ran but soil moisture did not rise",
                    "Проверьте насос, трубки и капельницы: возможно засор или воздух в системе.",
                    "Check the pump, tubing and drippers: possible clog or air lock.")
            self._pump_check = None
        heater_hist = [h for h in self._hist if now - h["t"] < 3600]
        if len(heater_hist) > 30 and all(h["heater"] for h in heater_hist):
            d_air = heater_hist[-1]["air"] - heater_hist[0]["air"]
            d_out = heater_hist[-1]["out"] - heater_hist[0]["out"]
            # падение заметно быстрее, чем остывает улица → обогреватель не греет
            if d_air < -1.0 and d_air - d_out < -1.0 and r.window < 5:
                add("warn", "heater_weak", "Обогрев работает час, а температура падает",
                    "Heater on for an hour but temperature is falling",
                    "Проверьте обогреватель и закрыта ли форточка.", "Check the heater and that the window is closed.")
        same = [h["air"] for h in self._hist if now - h["t"] < 3 * 3600]
        if len(same) > 120 and max(same) - min(same) < 0.01:
            add("alert", "sensor_stuck", "Датчик температуры не меняется 3 часа — возможно, завис",
                "Air temperature unchanged for 3 h — sensor may be stuck",
                "Проверьте датчик воздуха и его подключение.", "Check the air sensor and its wiring.")

        # --- камера ---
        if vision.emerged:
            self._cover_hist.append((now, vision.canopy_cover))
            if vision.spots > 0.15:
                add("alert", "disease", "Камера: пятна на листьях (оценка %.0f%%). Похоже на грибковую болезнь" % (vision.spots * 100),
                    "Camera: leaf spots (score %.0f%%). Looks like a fungal disease" % (vision.spots * 100),
                    "Осмотрите листья. Удалите поражённые, снизьте влажность. AI уже уменьшил порог влажности.",
                    "Inspect leaves, remove affected ones, lower humidity. AI has already reduced the humidity limit.")
            if vision.yellowing > 0.3:
                add("warn", "yellow", "Камера: пожелтение листьев %.0f%%" % (vision.yellowing * 100),
                    "Camera: leaf yellowing %.0f%%" % (vision.yellowing * 100),
                    "Осмотрите нижние листья. Если желтеют снизу — нужна подкормка азотом.",
                    "Inspect lower leaves; yellowing from below means nitrogen is needed.")
        if engine.stage and engine.stage.dli > 1 and sp.kind != "fungus" and r.ppfd < 40 and sp.light_on \
                and pol.mode in ("saving", "critical"):
            add("info", "low_light_energy", "Мало света из-за экономии энергии — рост замедлится, AI сдвинул прогноз урожая",
                "Low light due to energy saving — growth will slow; harvest forecast adjusted")

        # --- адаптация уставок (не чаще раза в сутки, в пределах ±2°C и −10% влажности) ---
        if now - self._last_adapt > 86400:
            adj = engine.s.adjust
            if self._heat_hours > 3:
                adj["temp"] = max(-2.0, adj.get("temp", 0.0) - 1.0)
                engine.log(now, "adapt", "AI снизил целевую температуру на 1°C: повторяющийся тепловой стресс",
                           "AI lowered target temperature by 1°C: repeated heat stress")
                self._last_adapt = now
            if vision.spots > 0.1 and adj.get("rh_max", 0.0) > -10:
                adj["rh_max"] = adj.get("rh_max", 0.0) - 5
                engine.log(now, "adapt", "AI снизил порог влажности на 5%: признаки болезни",
                           "AI lowered humidity limit by 5%: disease signs")
                self._last_adapt = now

        # --- находка модели по фото (действует сутки) ---
        f = self.vlm_finding
        if f and now - self.vlm_t < 86400 and f["condition"] not in ("healthy", "unknown") \
                and f["confidence"] >= self.VLM_MIN_CONF:
            what = {"disease": ("болезнь", "disease"), "pest": ("вредители", "pests"),
                    "stress": ("стресс", "stress")}[f["condition"]]
            sus = (": " + f["suspected"]) if f.get("suspected") else ""
            alerts.append({"sev": "alert" if f["condition"] in ("disease", "pest") else "warn", "code": "vlm",
                           "ru": "Qwen по фото: %s%s (уверенность %.0f%%)" % (what[0], sus, f["confidence"] * 100),
                           "en": "Qwen on photo: %s%s (confidence %.0f%%)" % (what[1], sus, f["confidence"] * 100)})

        # --- индекс здоровья ---
        score = 100.0
        score -= 25 * vision.yellowing + 40 * vision.spots
        score -= 10 * sum(1 for a in alerts if a["sev"] == "alert")
        score -= 3 * sum(1 for a in alerts if a["sev"] == "warn")
        self.health_index += 0.05 * (max(0.0, min(100.0, score)) - self.health_index)

        alerts.sort(key=lambda a: -SEV_ORDER[a["sev"]])
        self.alerts = alerts
        return alerts

    VLM_MIN_CONF = 0.6     # ниже этой уверенности находки модели только записываются в журнал

    def apply_finding(self, f: dict, engine: GrowEngine, now: float) -> str:
        """Превращает находку языковой модели по фото в безопасные действия.

        Модель ничего не включает сама. Здесь — жёсткие правила, что можно сделать на основе её мнения:
        задача человеку, тревога на сутки и не больше одной небольшой поправки уставки.
        Возвращает краткое описание сделанного.
        """
        self.vlm_finding, self.vlm_t = f, now
        cond, conf = f["condition"], f["confidence"]
        label = {"healthy": "здоровы", "stress": "стресс", "disease": "подозрение на болезнь",
                 "pest": "подозрение на вредителей", "unknown": "неясно"}[cond]
        if cond in ("healthy", "unknown") or conf < self.VLM_MIN_CONF:
            engine.log(now, "vlm", "Qwen посмотрела фото: %s (уверенность %.0f%%)" % (label, conf * 100),
                       "Qwen checked the photo: %s (confidence %.0f%%)" % (cond, conf * 100))
            return "logged"
        advice_ru = f.get("advice_ru") or "Осмотрите растения."
        advice_en = f.get("advice_en") or "Inspect the plants."
        engine.add_task(now, "По фото Qwen: %s. %s" % (label, advice_ru),
                        "Qwen photo check: %s. %s" % (cond, advice_en),
                        source="ai", priority="high" if cond in ("disease", "pest") else "normal")
        done = "task"
        if cond == "disease":
            adj = engine.s.adjust
            if adj.get("rh_max", 0.0) > -10:            # не больше −10% в сумме
                adj["rh_max"] = adj.get("rh_max", 0.0) - 5
                done = "task+rh"
                engine.log(now, "adapt", "По фото Qwen подозрение на болезнь: порог влажности снижен на 5%",
                           "Qwen suspects disease on photo: humidity limit lowered by 5%")
        return done

    def growth_rate(self) -> Optional[float]:
        """Прирост покрытия листьями, п.п. в сутки (по камере)."""
        if len(self._cover_hist) < 10:
            return None
        t0, c0 = self._cover_hist[0]
        t1, c1 = self._cover_hist[-1]
        if t1 - t0 < 3600:
            return None
        return round((c1 - c0) * 100 / ((t1 - t0) / 86400), 2)

    def summary(self) -> dict:
        return {
            "alerts": self.alerts,
            "health_index": round(self.health_index, 0),
            "next_irrigation_h": None if self.next_irrigation_h is None else round(self.next_irrigation_h, 1),
            "dry_model": {"a": round(self.dry_model[0], 3), "b_ppfd500": round(self.dry_model[1], 3),
                          "c_vpd": round(self.dry_model[2], 3), "samples": self.dry_samples},
            "growth_rate_pp_day": self.growth_rate(),
        }

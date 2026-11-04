"""Симулятор макета теплицы 1×1×0,7 м с энергосистемой на ВИЭ.

Модель упрощённая, но физически осмысленная:
- солнце по широте, дате и облачности (марковская погода «ясно/переменно/пасмурно»);
- тепловой баланс: солнце + обогрев + свет − теплопотери через поликарбонат − проветривание;
- влага: транспирация растений и испарение почвы, обмен с наружным воздухом;
- почва: полив насосом, испарение зависит от света, VPD и площади листьев;
- растение: развитие по эффективным температурам, рост листовой поверхности от света,
  здоровье падает от стрессов (жара, холод, засуха, переувлажнение, сырость → болезни);
- энергия: солнечные панели, ветрогенератор, АКБ, резервная сеть.
"""
from __future__ import annotations

import math
import random
import time as _time
from datetime import datetime, timezone, timedelta
from typing import Optional

from .hardware import Hardware, Readings, Commands, VisionResult
from .sun import sun_position, profile_angle
from . import louvers as louv
from .pvgeom import tracker_state

RHO_CP = 1200.0           # объёмная теплоёмкость воздуха, Дж/(м³·К)
PPFD_PER_WM2 = 2.02       # мкмоль/м²/с ФАР на 1 Вт/м² глобальной радиации (≈0.45 × 4.5)


def sat_vapor_g_m3(t: float) -> float:
    """Насыщающая абсолютная влажность, г/м³."""
    es = 0.6108 * math.exp(17.27 * t / (t + 237.3))  # кПа
    return 2166.8 * es / (t + 273.15)


def vpd_kpa(t: float, rh: float) -> float:
    es = 0.6108 * math.exp(17.27 * t / (t + 237.3))
    return max(0.0, es * (1 - rh / 100.0))


SCENARIOS = {
    "outdoor_now":    {"start": None,   "indoor": False},
    "outdoor_spring": {"start": "05-10", "indoor": False},
    "outdoor_summer": {"start": "07-01", "indoor": False},
    "indoor_lab":     {"start": None,   "indoor": True},
}


class Weather:
    """Наружная погода: облачность по дням, температура, ветер."""

    def __init__(self, lat: float, rng: random.Random):
        self.lat = lat
        self.rng = rng
        self.day_states = {}   # номер дня → (облачность 0..1, аномалия температуры, средний ветер)
        self.wind = 4.0

    def _day(self, day_key: int):
        if day_key not in self.day_states:
            prev = self.day_states.get(day_key - 1)
            r = self.rng.random()
            if prev is not None and r < 0.45:
                cloud = min(1, max(0, prev[0] + self.rng.uniform(-0.2, 0.2)))
            else:
                cloud = self.rng.choice([0.1, 0.15, 0.4, 0.55, 0.8, 0.9])
            anomaly = self.rng.gauss(0, 2.5)
            wind_mean = max(1.0, self.rng.gauss(4.5 + 2 * cloud, 1.8))
            self.day_states[day_key] = (cloud, anomaly, wind_mean)
        return self.day_states[day_key]

    def sun_elevation(self, dt: datetime) -> float:
        doy = dt.timetuple().tm_yday
        decl = 23.44 * math.sin(math.radians(360 / 365 * (doy - 81)))
        # солнечное время: МСК (UTC+3) ≈ местное солнечное +0.5 ч для 37°в.д.
        hour = dt.hour + dt.minute / 60 - 0.5
        ha = 15 * (hour - 12)
        la, de, h = map(math.radians, (self.lat, decl, ha))
        s = math.sin(la) * math.sin(de) + math.cos(la) * math.cos(de) * math.cos(h)
        return math.degrees(math.asin(max(-1, min(1, s))))

    def ghi(self, dt: datetime, day_key: int, cloud_override: Optional[float] = None) -> float:
        """Глобальная горизонтальная радиация, Вт/м²."""
        el = self.sun_elevation(dt)
        if el <= 0:
            return 0.0
        clear = 1050 * math.sin(math.radians(el)) ** 1.15 * 0.78
        cloud = self._day(day_key)[0] if cloud_override is None else cloud_override
        # внутридневная изменчивость облаков
        flicker = 1 - 0.25 * cloud * (0.5 + 0.5 * math.sin(dt.minute / 9.0 + dt.hour))
        return clear * (1 - 0.75 * cloud) * flicker

    def temp(self, dt: datetime, day_key: int) -> float:
        doy = dt.timetuple().tm_yday
        mean = 6.0 + 12.8 * math.sin(2 * math.pi * (doy - 109) / 365)
        cloud, anomaly, _ = self._day(day_key)
        amp = 3 + 4 * (1 - cloud)
        hour = dt.hour + dt.minute / 60
        diurnal = amp * math.sin(2 * math.pi * (hour - 9) / 24)
        return mean + anomaly + diurnal

    def step_wind(self, day_key: int, dt_s: float) -> float:
        mean = self._day(day_key)[2]
        k = min(1.0, dt_s / 1800)
        self.wind += k * (mean - self.wind) + self.rng.gauss(0, 0.6) * math.sqrt(k)
        self.wind = max(0.0, self.wind)
        return self.wind


class Plant:
    """Простая модель культуры для симулятора."""

    def __init__(self, crop: dict):
        self.crop = crop                       # base_temp, opt_temp, max_temp, total_days, yield
        self.sown = True
        self.thermal_days = 0.0                 # эквивалент суток развития при оптимуме
        self.emerge_at = crop.get("emerge_days", 4) * random.uniform(0.85, 1.15)
        self.emerged = False
        self.cover = 0.0                        # 0..1
        self.health = 1.0
        self.yield_kg = 0.0
        self.wet_hours = 0.0
        self.disease = 0.0                      # 0..1
        self.fruits = 0
        self.etiolation = 0.0

    def dev_rate(self, t: float) -> float:
        b, o, m = self.crop["base_temp"], self.crop["opt_temp"], self.crop["max_temp"]
        if t <= b or t >= m + 5:
            return 0.0
        if t <= o:
            return (t - b) / (o - b)
        if t <= m:
            return 1.0 - 0.4 * (t - o) / (m - o)
        return 0.6 * (m + 5 - t) / 5

    def step(self, dt_s: float, t: float, rh: float, ppfd: float, soil: float,
             in_harvest: bool, risks: dict, soil_range, ctx_light=(0, 0)) -> None:
        h = dt_s / 3600.0
        self.thermal_days += self.dev_rate(t) * dt_s / 86400.0
        fungus = self.crop.get("kind") == "fungus"
        if not self.emerged:
            if self.thermal_days >= self.emerge_at and (fungus or 25 < soil < 98):
                self.emerged = True
                self.cover = 0.02
            return
        # рост листовой поверхности: свет × температура × вода × здоровье
        light_f = min(1.0, ppfd / 250.0)
        lo, hi = soil_range
        water_f = 1.0 if soil >= lo - 5 else max(0.0, (soil - 15) / max(1, lo - 20))
        if fungus:
            # грибам свет для роста не нужен, а вода берётся из воздуха: решает влажность
            light_f = 1.0
            water_f = max(0.15, min(1.0, (rh - 70) / 15))
        temp_f = self.dev_rate(t)
        growth = 0.55 * light_f * temp_f * water_f * self.health
        self.cover += growth * self.cover * (1 - self.cover / 0.95) * h / 24 * 3.2
        self.cover = max(0.0, min(0.95, self.cover))
        # вытягивание при нехватке света и тепле
        if not fungus and ppfd < 60 and t > self.crop["opt_temp"] - 2 and self.cover < 0.6:
            self.etiolation = min(1.0, self.etiolation + 0.02 * h)
        else:
            self.etiolation = max(0.0, self.etiolation - 0.01 * h)
        # стрессы
        stress = 0.0
        sl = self.__dict__.setdefault("stress_log", {})
        def _s(k, v):
            sl[k] = sl.get(k, 0.0) + v * h
            return v
        if t > risks.get("heat_stress_above", 32):
            stress += _s("heat", 0.02 * (t - risks["heat_stress_above"]))
        if t < risks.get("cold_stress_below", 10):
            stress += _s("cold", 0.015 * (risks["cold_stress_below"] - t))
        if fungus and rh < 70:
            stress += _s("drought", 0.01 * (70 - rh) / 10)     # грибы пересыхают в сухом воздухе
        elif not fungus and soil < lo - 15:
            stress += _s("drought", 0.02 * (lo - 15 - soil) / 10)
        if soil > 97:
            stress += _s("waterlog", 0.01)
        if rh > 90 and not fungus:
            self.wet_hours += h
        else:
            self.wet_hours = max(0.0, self.wet_hours - 2 * h)
        if self.wet_hours > risks.get("disease_rh_hours", 6):
            self.disease = min(1.0, self.disease + 0.01 * h)
        else:
            self.disease = max(0.0, self.disease - 0.002 * h)
        stress += _s("disease", self.disease * 0.01)
        self.health = max(0.05, min(1.0, self.health - stress * h + 0.004 * h))
        # урожай
        if in_harvest:
            # урожай за сутки ∝ полученной доле целевого DLI (свет выше 1,5× среднего не помогает)
            rate = self.crop["yield_kg"] / max(1.0, self.crop["harvest_days"])  # кг/сутки при идеале
            dli, ph = ctx_light
            if dli > 0 and ph > 0 and not fungus:
                avg = dli * 1e6 / (ph * 3600)
                light_term = min(ppfd, 1.5 * avg) * dt_s / 1e6 / dli
            else:
                light_term = dt_s / 86400
            t_term = min(1.0, temp_f / 0.75)
            self.yield_kg += rate * light_term * t_term * water_f * self.health * (self.cover / 0.95)
            if self.crop["id"] == "cucumber":
                self.fruits = int(self.yield_kg / 0.09)


class SimHardware(Hardware):
    name = "sim"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        g, e, s = cfg["greenhouse"], cfg["energy"], cfg["sim"]
        self.g, self.e = g, e
        self.rng = random.Random(s.get("seed", 7))
        self.lat = s.get("latitude", 55.75)
        self.start_override = s.get("start")
        self.set_scenario(s.get("scenario", "outdoor_spring"))
        self.plant: Optional[Plant] = None
        self.plant_ctx = {"in_harvest": False, "risks": {}, "soil_range": (60, 80)}

    # ---------- сценарий и состояние ----------
    def set_scenario(self, name: str) -> None:
        if name not in SCENARIOS:
            name = "outdoor_spring"
        self.scenario = name
        sc = SCENARIOS[name]
        msk = timezone(timedelta(hours=3))
        now = datetime.now(msk)
        fixed = getattr(self, "start_override", None)         # sim.start: "2026-10-20 18:00" — для повторяемых тестов
        if fixed:
            start = datetime.strptime(fixed, "%Y-%m-%d %H:%M").replace(tzinfo=msk)
        elif sc["start"]:
            mm, dd = map(int, sc["start"].split("-"))
            start = datetime(now.year, mm, dd, 7, 0, tzinfo=msk)
        else:
            start = now.replace(second=0, microsecond=0)
        self.t = start.timestamp()
        self.indoor = sc["indoor"]
        self.weather = Weather(self.lat, self.rng)
        out = self._outdoor_temp()
        base = 21.0 if self.indoor else out
        self.air_t = base + 3
        self.abs_h = sat_vapor_g_m3(self.air_t) * 0.65
        self.co2 = 430.0
        self.soil = 72.0
        self.soil_t = base + 2
        self.mass_t = base + 3
        self.tank_l = float(self.g["tank_liters"])
        self.soc = 75.0
        self.window_pos = 0.0
        self.cmd = Commands()
        self.last = Readings()
        self.energy_today = {"pv": 0.0, "wind": 0.0, "grid": 0.0, "load": 0.0, "louver": 0.0, "pv_avail": 0.0}
        self.brownout = False
        self.extra_load_w = 0.0

    def dt_local(self, t: Optional[float] = None) -> datetime:
        return datetime.fromtimestamp(self.t if t is None else t, timezone(timedelta(hours=3)))

    def day_key(self, t: Optional[float] = None) -> int:
        return int(((self.t if t is None else t) + 3 * 3600) // 86400)

    def _outdoor_temp(self) -> float:
        return self.weather.temp(self.dt_local(), self.day_key())

    def start_crop(self, profile) -> None:
        harvest_days = sum(s.days for s in profile.stages if s.harvest) or 1
        self.plant = Plant({
            "id": profile.id, "base_temp": profile.base_temp, "opt_temp": profile.opt_temp,
            "max_temp": profile.max_temp, "emerge_days": profile.stages[0].days * 0.9, "kind": profile.kind,
            "yield_kg": profile.expected_yield_kg, "harvest_days": harvest_days,
        })
        self.soil = max(self.soil, 78.0)
        self.tank_l = float(self.g["tank_liters"])

    def stop_crop(self) -> None:
        self.plant = None

    def robot_water(self, liters: float) -> float:
        """Робот полил под куст: вода из бака уходит в почву. Возвращает, сколько реально налито."""
        l = max(0.0, min(self.tank_l, liters))
        self.tank_l -= l
        self.soil = min(100.0, self.soil + l / 30.0 * 100)
        return l

    def refill_tank(self) -> None:
        self.tank_l = float(self.g["tank_liters"])

    # ---------- интерфейс Hardware ----------
    def apply(self, cmd: Commands) -> None:
        self.cmd = cmd

    def read(self) -> Readings:
        return self.last

    def now(self) -> float:
        return self.t

    def forecast(self, hours: int = 24) -> list:
        """Прогноз: модель «знает» облачность дня с шумом, как реальный прогноз погоды."""
        out = []
        for hcount in range(hours):
            tt = self.t + hcount * 3600
            dk = self.day_key(tt)
            cloud = self.weather._day(dk)[0]
            noisy = min(1, max(0, cloud + self.rng.gauss(0, 0.1)))
            dt = self.dt_local(tt)
            out.append({
                "hour_offset": hcount,
                "ghi": self.weather.ghi(dt, dk, cloud_override=noisy),
                "wind_ms": self.weather._day(dk)[2],
                "temp": self.weather.temp(dt, dk),
            })
        return out

    def vision(self) -> VisionResult:
        p = self.plant
        if p is None:
            return VisionResult(source="sim")
        yellow = max(0.0, min(1.0, (1 - p.health) * 0.9 + p.etiolation * 0.3))
        noise = self.rng.gauss(0, 0.01)
        return VisionResult(
            canopy_cover=max(0.0, p.cover + noise),
            green_index=max(0.0, min(1.0, 0.85 * p.health - 0.2 * p.etiolation + noise)),
            yellowing=yellow,
            spots=min(1.0, p.disease * 1.2),
            emerged=p.emerged,
            fruits=p.fruits,
            source="sim",
        )

    def step(self, dt: float) -> None:
        g, e = self.g, self.e
        self.t += dt
        lt = self.dt_local()
        dk = self.day_key()
        if getattr(self, "_energy_day", dk) != dk:
            self.energy_log = (getattr(self, "energy_log", []) + [dict(self.energy_today, day=self._energy_day)])[-60:]
            self.energy_today = {"pv": 0.0, "wind": 0.0, "grid": 0.0, "load": 0.0, "louver": 0.0, "pv_avail": 0.0}
        self._energy_day = dk

        # --- погода и генерация ---
        ghi = self.weather.ghi(lt, dk)
        t_out = self.weather.temp(lt, dk)
        wind = self.weather.step_wind(dk, dt)
        pv_w = e["pv_wp"] * ghi / 1000 * 1.15 * 0.85 * (1 - 0.004 * max(0, t_out + ghi / 40 - 25))
        tracking = e.get("pv_tracking", "fixed")
        self.tracker = None
        if tracking in ("single", "dual"):
            stowed = wind * 1.5 > e.get("tracker_stow_ms", 14.0)     # порыв ≈ 1,5 × средний ветер
            self.tracker = tracker_state(self.t, ghi, self.lat, self.cfg["sim"].get("longitude", 37.62), tracking,
                                         e.get("pv_fixed_tilt", 40.0), stowed)
            if not self.indoor:
                pv_w *= self.tracker["gain"]
        if wind < e["wind_cutin_ms"]:
            wind_w = 0.0
        else:
            frac = (min(wind, e["wind_rated_ms"]) - e["wind_cutin_ms"]) / (e["wind_rated_ms"] - e["wind_cutin_ms"])
            wind_w = e["wind_rated_w"] * frac ** 3
        if wind > 22:
            wind_w = 0.0  # защита от урагана

        # --- исполнительные устройства (с учётом отключения при разряде) ---
        cmd = self.cmd
        on = not self.brownout
        led = cmd.led if on else 0.0
        heater = cmd.heater and on
        fan = cmd.fan and on
        pump = cmd.pump and on and self.tank_l > 0.1
        humid = bool(getattr(cmd, "humidifier", False)) and on and self.tank_l > 0.1 and g.get("humidifier", False)
        target_w = max(0.0, min(100.0, cmd.window))
        move = 100.0 / 20.0 * dt
        if abs(target_w - self.window_pos) <= move:
            self.window_pos = target_w
        else:
            self.window_pos += move if target_w > self.window_pos else -move

        load = g["base_load_watts"] + g["led_watts"] * led / 100 + (g["heater_watts"] if heater else 0) \
            + (g["fan_watts"] if fan else 0) + (g["pump_watts"] if pump else 0) \
            + (self.extra_load_w if on else 0.0) \
            + (g.get("humidifier_watts", 5) if humid else 0.0) \
            + (e.get("tracker_watts", 0.8) if e.get("pv_tracking", "fixed") in ("single", "dual") else 0.0)

        # --- АКБ и сеть ---
        # --- солнечные жалюзи: сколько света проходит к растениям и сколько вырабатывают ламели ---
        lv = self.cfg.get("louvers") or {}
        louver_on = bool(lv.get("enabled")) and not self.indoor and cmd.louver is not None
        louver_pv, louver_inside = 0.0, None
        if louver_on:
            el, az = sun_position(self.t, self.lat, self.cfg["sim"].get("longitude", 37.62))
            phi = profile_angle(el, az, lv.get("axis_azimuth", 90))
            if ghi > 0 and phi >= 0:
                kd = min(1.0, 0.15 + 0.75 * self.weather._day(dk)[0])
                louver_inside, pvd, _, _ = louv.light_and_power(ghi, kd, phi, cmd.louver, lv)
                louver_pv = pvd * g["floor_m2"] if on else 0.0
            else:
                louver_inside = 0.0
        gen = pv_w + wind_w + louver_pv
        pv_avail = pv_w          # сколько панели могли бы дать, даже если АКБ полная и энергию некуда деть
        net = gen - load
        grid_w = 0.0
        cap = e["battery_wh"]
        if net >= 0:
            if self.soc >= 100:
                gen_used = load   # излишек некуда девать — контроллер заряда ограничивает
                pv_w, wind_w = (pv_w, wind_w) if gen == 0 else (pv_w * gen_used / gen, wind_w * gen_used / gen)
            else:
                self.soc = min(100.0, self.soc + net * 0.95 * dt / 3600 / cap * 100)
            self.brownout = False
        else:
            if cmd.grid and e.get("grid_backup", True):
                grid_w = -net
            else:
                self.soc -= (-net) / 0.95 * dt / 3600 / cap * 100
                if self.soc <= 3:
                    self.soc = 3.0
                    self.brownout = True
            if cmd.grid and self.soc < 20:
                grid_w += 60.0   # медленный заряд от сети
                self.soc += 60 * 0.9 * dt / 3600 / cap * 100
        if self.brownout and self.soc > 8:
            self.brownout = False
        h = dt / 3600
        self.energy_today["pv"] += pv_w * h
        self.energy_today["pv_avail"] += pv_avail * h
        self.energy_today["louver"] += louver_pv * h
        self.energy_today["wind"] += wind_w * h
        self.energy_today["grid"] += grid_w * h
        self.energy_today["load"] += load * h

        # --- окружение снаружи теплицы ---
        if self.indoor:
            amb_t = 21.0 + 1.0 * math.sin(2 * math.pi * (lt.hour - 9) / 24)
            amb_abs = sat_vapor_g_m3(amb_t) * 0.40
            sun_in = ghi * 0.12      # свет из окна
        else:
            amb_t = t_out
            rh_out = 85 - 30 * (ghi / 800)
            amb_abs = sat_vapor_g_m3(t_out) * rh_out / 100
            sun_in = (louver_inside if louver_inside is not None else ghi) * g["light_transmission"]
        if cmd.screen and g.get("night_screen", False):
            sun_in *= 0.5
        # рулонная шторка: пропускает shade_transmission света; часть поглощённого ею солнца
        # всё равно остаётся теплом внутри (внутренняя шторка хуже наружной)
        shade_f = (cmd.shade / 100.0) if g.get("roller_shade") else 0.0
        shade_absorbed = sun_in * shade_f * (1 - g.get("shade_transmission", 0.5))
        sun_in -= shade_absorbed

        # --- свет в теплице ---
        ppfd_sun = sun_in * PPFD_PER_WM2
        ppfd_led = g["led_ppfd_max"] * led / 100
        ppfd = ppfd_sun + ppfd_led

        # --- тепловой баланс воздуха ---
        cover = self.plant.cover if self.plant else 0.0
        vent_m3s = 0.0008 + 0.012 * self.window_pos / 100 + (0.016 if fan else 0.0)
        C = 22000.0 + 15000.0 * cover   # Дж/К: воздух + каркас + поверхность почвы
        q_solar = sun_in * g["floor_m2"] * 0.45
        q_solar += shade_absorbed * g["floor_m2"] * 0.45 * (1 - g.get("shade_heat_block", 0.7))
        q_led = g["led_watts"] * led / 100 * 0.85
        q_heat = g["heater_watts"] if heater else 0.0
        screen = bool(cmd.screen) and g.get("night_screen", False)
        u_eff = g["cover_u_value"] * (1 - g.get("screen_saving", 0.4) * max(float(screen), 0.5 * shade_f))
        if louver_on and ghi <= 0 and cmd.louver < 15:     # закрытые ламели ночью — немного утепляют
            u_eff *= 1 - lv.get("night_saving", 0.15) * lv.get("coverage", 0.5)
        q_loss = u_eff * g["cover_area_m2"] * (self.air_t - amb_t)
        # тепловой аккумулятор: вода у пола обменивается теплом с воздухом
        c_mass = g.get("thermal_mass_liters", 0) * 4186.0
        q_mass = 6.0 * (self.air_t - self.mass_t) if c_mass > 0 else 0.0
        if c_mass > 0:
            self.mass_t += (q_mass + sun_in * 0.08) * dt / c_mass
        q_vent = RHO_CP * vent_m3s * (self.air_t - amb_t)
        q_soil = 4.0 * (self.air_t - self.soil_t)
        # транспирация охлаждает (латентное тепло)
        vpd = vpd_kpa(self.air_t, self._rh())
        et_gs = 0.0
        if self.plant and self.plant.emerged:
            # ~0,1 г/с с 1 м² сомкнутого посева на солнце ≈ 0,35 л/ч — типично для теплицы
            et_gs += (0.0002 * (ppfd / PPFD_PER_WM2) + 0.025 * vpd) * cover * min(1.0, self.soil / 40)
        et_gs += 0.0015 * (self.soil / 100) * (1 - cover) * (0.3 + vpd)   # испарение с почвы, г/с
        q_latent = et_gs * 2.45e3
        self.air_t += (q_solar + q_led + q_heat - q_loss - q_vent - q_soil - q_latent - q_mass) * dt / C
        self.soil_t += (q_soil + q_heat * 0.5) * dt / 90000.0

        # --- влажность ---
        vol = g["volume_m3"]
        mist_gs = g.get("humidifier_ml_h", 45) / 3600.0 if humid else 0.0   # мл/ч → г/с
        if humid:
            self.tank_l = max(0.0, self.tank_l - mist_gs * dt / 1000)
        self.abs_h += (et_gs + mist_gs - vent_m3s * (self.abs_h - amb_abs)) * dt / vol
        # конденсация на холодном поликарбонате (стекает в почву)
        cover_t = 0.4 * self.air_t + 0.6 * amb_t
        sat_c = sat_vapor_g_m3(cover_t)
        if self.abs_h > sat_c:
            cond = 0.004 * g["cover_area_m2"] * (self.abs_h - sat_c)     # г/с
            self.abs_h -= cond * dt / vol
            self.soil += cond * dt / 1000 / 30.0 * 100 * 0.5
        sat = sat_vapor_g_m3(self.air_t)
        if self.abs_h > sat * 0.99:
            self.abs_h = sat * 0.99
        self.abs_h = max(0.5, self.abs_h)

        # --- CO2 ---
        uptake = 0.0
        if self.plant and self.plant.emerged:
            uptake = 0.6 * min(1.0, ppfd / 400) * cover * (self.co2 / 600)
        resp = 0.05 + 0.08 * cover
        if self.plant and self.plant.crop.get("kind") == "fungus" and self.plant.emerged:
            resp = 0.05 + 0.9 * max(cover, 0.3)    # мицелий и плодовые тела активно дышат
        self.co2 += (resp - uptake) * dt / vol * 0.2 - vent_m3s * (self.co2 - 420) * dt / vol
        self.co2 = max(150.0, self.co2)

        # --- почва и бак ---
        soil_water_l = 30.0
        if pump:
            l = min(self.tank_l, g["pump_lpm"] / 60 * dt)
            self.tank_l -= l
            self.soil += l / soil_water_l * 100
        drain = max(0.0, self.soil - 92) * 0.002 * dt
        self.soil -= et_gs * dt / 1000 / soil_water_l * 100 + drain
        self.soil = max(0.0, min(100.0, self.soil))

        # --- растение ---
        if self.plant:
            ctx = self.plant_ctx
            self.plant.step(dt, self.air_t, self._rh(), ppfd, self.soil,
                            ctx["in_harvest"], ctx["risks"], ctx["soil_range"], ctx.get("light", (0, 0)))

        noise = self.rng.gauss
        self.last = Readings(
            time=self.t,
            air_temp=round(self.air_t + noise(0, 0.05), 2),
            air_rh=round(self._rh() + noise(0, 0.3), 1),
            co2=round(self.co2, 0),
            ppfd=round(ppfd, 1),
            ppfd_sun=round(ppfd_sun, 1),
            soil_moisture=round(self.soil + noise(0, 0.2), 1),
            soil_temp=round(self.soil_t, 2),
            tank_level=round(100 * self.tank_l / g["tank_liters"], 1),
            outdoor_temp=round(amb_t, 1),   # воздух, который приходит при проветривании
            pv_w=round(pv_w, 1), wind_w=round(wind_w, 1),
            battery_soc=round(self.soc, 1), load_w=round(load, 1), grid_w=round(grid_w, 1),
            window=round(self.window_pos, 0), fan=fan, heater=heater, pump=pump,
            led=round(led, 0), grid=bool(cmd.grid), humidifier=humid,
            louver=cmd.louver if louver_on else None, louver_pv_w=round(louver_pv, 1), ghi=round(ghi, 1), screen=bool(cmd.screen) and g.get("night_screen", False), shade=shade_f * 100,
            tracker=getattr(self, "tracker", None),
            mass_temp=round(self.mass_t, 2) if g.get("thermal_mass_liters", 0) else None,
        )
        self.wind_ms = wind

    def _rh(self) -> float:
        return max(5.0, min(100.0, 100 * self.abs_h / sat_vapor_g_m3(self.air_t)))

"""Регулятор климата, полива и света: превращает уставки и энергополитику в команды."""
from __future__ import annotations

from .hardware import Commands, Readings
from .energy import EnergyPolicy
from .engine import Setpoints, local
from .sun import sun_position, profile_angle
from . import louvers as louv


class ClimateController:
    PUMP_PULSE_S = 25        # длительность импульса полива
    PUMP_SOAK_S = 600        # пауза на впитывание
    MAX_LITERS_DAY = 8.0

    def __init__(self, cfg: dict):
        self.g = cfg["greenhouse"]
        self.lv = dict(louv.DEFAULTS, **(cfg.get("louvers") or {}))
        site = cfg.get("site") or {}
        self.lat = site.get("latitude", (cfg.get("sim") or {}).get("latitude", 55.75))
        self.lon = site.get("longitude", (cfg.get("sim") or {}).get("longitude", 37.62))
        self.louver_mode = ""
        self.heater_on = False
        self.pump_until = 0.0
        self.shade_pos, self.shade_moved = 0.0, 0.0
        self.wet_h, self._last_t, self.disease_guard = 0.0, 0.0, False
        self.soak_until = 0.0
        self.liters_today = 0.0
        self.day = None
        self.led_level = 0.0
        self.fan_on = False
        self.humid_on = False
        self.notes = []        # пояснения последних решений (для интерфейса и LLM)

    def compute(self, now: float, r: Readings, sp: Setpoints, pol: EnergyPolicy, dli_today: float) -> Commands:
        c = Commands()
        notes = []
        lt = local(now)
        if self.day != lt.date():
            self.day, self.liters_today = lt.date(), 0.0

        # ---------- температура ----------
        heat_target = sp.temp_target
        # тепловой аккумулятор: на избытке энергии днём перегреваем на 2°C и заряжаем воду теплом
        bank = 2.0 if (pol.mode == "surplus" and sp.is_day and sp.temp_target + 2 < sp.heat_stress - 3) else 0.0
        heat_target += bank
        if bank:
            notes.append({"ru": "Избыток энергии: заряжаю тепловой аккумулятор (+2°C)",
                          "en": "Energy surplus: charging thermal storage (+2°C)"})
        if pol.heat_mode == "economy":
            heat_target = max(sp.cold_stress + 2, sp.temp_night - 2)
        elif pol.heat_mode == "frost":
            heat_target = sp.cold_stress
        # защита от грибных болезней: долгая сырость (листья в росе) опаснее, чем лишние ватт-часы.
        # Подогрев на 2 °C снижает относительную влажность примерно на 12 %, вентилятор сушит листья.
        dt_h = min(1.0, max(0.0, (now - self._last_t) / 3600.0)) if self._last_t else 0.0
        self._last_t = now
        if r.air_rh > 88:
            self.wet_h += dt_h
        else:
            self.wet_h = max(0.0, self.wet_h - 2 * dt_h)
        self.disease_guard = (sp.kind != "fungus" and pol.mode != "critical" and
                              (self.wet_h >= 0.5 * sp.disease_hours or r.air_rh > 94))
        if self.disease_guard:
            heat_target = max(heat_target, sp.temp_target + 2.0)
            notes.append({"ru": "Защита от гнили: %.1f ч сырости — подогреваю и сушу воздух" % self.wet_h,
                          "en": "Rot protection: %.1f h of dampness — warming and drying the air" % self.wet_h})
        if r.air_temp < heat_target - 0.6:
            self.heater_on = True
        elif r.air_temp > heat_target + 0.3:
            self.heater_on = False
        c.heater = self.heater_on
        if c.heater:
            notes.append({"ru": "Обогрев: %.1f°C ниже цели %.1f°C" % (r.air_temp, heat_target),
                          "en": "Heating: %.1f°C below target %.1f°C" % (r.air_temp, heat_target)})

        # проветривание по температуре: пропорционально превышению
        vent_from = sp.temp_target + 1.5 + bank
        excess = r.air_temp - vent_from
        window = max(0.0, min(100.0, excess / 4.0 * 100))
        # охлаждать проветриванием можно, только если снаружи заметно холоднее — иначе лишь сушим воздух
        can_cool = r.outdoor_temp is None or r.outdoor_temp < r.air_temp - 1.0
        if not can_cool and r.air_temp < sp.heat_stress - 1:
            if window > 0:
                notes.append({"ru": "Охладить проветриванием нельзя: снаружи %.1f°C, не холоднее, чем внутри" % r.outdoor_temp,
                              "en": "Cannot cool by venting: outside %.1f°C is not colder" % r.outdoor_temp})
            window = 0.0
        # по влажности: открываем, если наружный воздух не холоднее порога стресса
        too_humid = r.air_rh > sp.rh_max
        outdoor_ok = r.outdoor_temp is None or r.outdoor_temp > sp.cold_stress - 2
        if too_humid and outdoor_ok and r.air_temp > sp.temp_target - 1.5:
            window = max(window, 25.0)
            notes.append({"ru": "Проветривание: влажность %.0f%% выше %.0f%%" % (r.air_rh, sp.rh_max),
                          "en": "Venting: humidity %.0f%% above %.0f%%" % (r.air_rh, sp.rh_max)})
        if c.heater:
            # проветривание с подогревом: при сильной сырости чуть приоткрываем, обогрев компенсирует
            if r.air_rh > sp.rh_max + 8 and (pol.mode in ("normal", "surplus") or self.disease_guard):
                window = 12.0
                notes.append({"ru": "Проветривание с подогревом: влажность %.0f%%" % r.air_rh,
                              "en": "Heat-and-vent dehumidifying: RH %.0f%%" % r.air_rh})
            else:
                window = 0.0
        if r.outdoor_temp is not None and r.outdoor_temp < sp.cold_stress and excess < 3:
            window = min(window, 15.0)
        c.window = round(window, 0)
        if window > 0 and excess > 0:
            notes.append({"ru": "Форточка %.0f%%: %.1f°C выше цели" % (window, r.air_temp - sp.temp_target),
                          "en": "Window %.0f%%: %.1f°C above target" % (window, r.air_temp - sp.temp_target)})

        # вентилятор: сильный перегрев или сырость при уже открытой форточке
        if (r.air_temp > sp.temp_target + 4 and can_cool) or r.air_temp > sp.heat_stress - 1:
            self.fan_on = True
        elif (r.air_temp < sp.temp_target + 2.5 or not can_cool) \
                and not (too_humid and window >= 25 and r.air_rh > sp.rh_max + 5):
            self.fan_on = False      # охлаждать нечем — вентилятор только сушил бы воздух
        if too_humid and r.air_rh > sp.rh_max + 5 and not c.heater:
            self.fan_on = True
        if self.disease_guard:
            self.fan_on = True       # движение воздуха сушит росу на листьях и ягодах
        c.fan = self.fan_on and pol.mode != "critical" or (r.air_temp > sp.heat_stress)
        # «шмель»: в цветение днём, когда пыльца сухая и летит (10–15 ч, влажность в норме стадии),
        # вентилятор раз в полчаса минуту качает цветки — пыльца пересыпается на пестики.
        # Так делают в тепличных хозяйствах вибраторами и воздуходувками, когда нет шмелей.
        if sp.pollinate and pol.mode != "critical" and not c.fan and r.air_rh < sp.rh_max:
            h = lt.hour + lt.minute / 60
            if 10 <= h < 15 and (now % 1800) < 60:
                c.fan = True
                notes.append({"ru": "Опыление: вентилятор покачивает цветки, чтобы пыльца попала на пестики",
                              "en": "Pollination: the fan shakes flowers so pollen reaches the pistils"})

        # ---------- CO2: грибы «задыхаются» в своём углекислом газе — нужен приток свежего воздуха ----------
        if sp.co2_max and r.co2 > sp.co2_max and pol.mode != "critical":
            c.fan = True
            c.window = max(c.window, 15.0)
            notes.append({"ru": "Проветривание по CO₂: %.0f ppm выше %.0f" % (r.co2, sp.co2_max),
                          "en": "CO₂ venting: %.0f ppm above %.0f" % (r.co2, sp.co2_max)})

        # ---------- увлажнитель: держим влажность не ниже нижней границы стадии ----------
        rh_mid = (sp.rh_min + sp.rh_max) / 2
        if r.air_rh < sp.rh_min:
            self.humid_on = True
        elif r.air_rh >= rh_mid:
            self.humid_on = False
        c.humidifier = self.humid_on and pol.mode != "critical" and r.tank_level > 5 and c.window < 50
        if c.humidifier:
            notes.append({"ru": "Увлажнение: влажность %.0f%%, поднимаю до %.0f%%" % (r.air_rh, rh_mid),
                          "en": "Humidifying: RH %.0f%%, raising to %.0f%%" % (r.air_rh, rh_mid)})

        # ---------- полив ----------
        soil_mid = (sp.soil_min + sp.soil_max) / 2
        want = r.soil_moisture < sp.soil_min
        if pol.mode == "surplus" and r.soil_moisture < sp.soil_min + 0.3 * (sp.soil_max - sp.soil_min) and sp.is_day:
            want = True   # заранее поливаем днём на избытке энергии, чтобы не качать ночью от АКБ
        if now < self.pump_until:
            c.pump = True
        elif want and now >= self.soak_until and r.soil_moisture < soil_mid and r.tank_level > 1 \
                and self.liters_today < self.MAX_LITERS_DAY and pol.mode != "critical":
            self.pump_until = now + self.PUMP_PULSE_S
            self.soak_until = now + self.PUMP_PULSE_S + self.PUMP_SOAK_S
            self.liters_today += self.g["pump_lpm"] * self.PUMP_PULSE_S / 60
            c.pump = True
        elif pol.mode == "critical" and r.soil_moisture < sp.soil_min - 15 and now >= self.soak_until:
            # аварийный полив даже в критическом режиме: насос потребляет мало
            self.pump_until = now + self.PUMP_PULSE_S
            self.soak_until = now + self.PUMP_PULSE_S + self.PUMP_SOAK_S
            c.pump = True
        if c.pump:
            notes.append({"ru": "Полив: влажность почвы %.0f%%, цель %.0f–%.0f%%" % (r.soil_moisture, sp.soil_min, sp.soil_max),
                          "en": "Irrigation: soil %.0f%%, target %.0f–%.0f%%" % (r.soil_moisture, sp.soil_min, sp.soil_max)})

        # ---------- досветка ----------
        led = 0.0
        if sp.light_on and pol.dli_target > 0:
            h = lt.hour + lt.minute / 60
            remain_s = max(600.0, (sp.light_end_h - h) * 3600)
            need = max(0.0, pol.dli_target - dli_today)
            avg_ppfd_needed = need * 1e6 / remain_s
            led_ppfd = max(0.0, avg_ppfd_needed - r.ppfd_sun * 0.8)
            led = led_ppfd / self.g["led_ppfd_max"] * 100
            if pol.mode == "surplus" and r.ppfd_sun < 400 and need > 0:
                led = 100.0   # копим свет, пока энергия бесплатная
            led = max(0.0, min(pol.led_max, led))
            if need <= 0:
                led = 0.0
        # плавность, чтобы лента не моргала
        self.led_level += 0.3 * (led - self.led_level)
        if self.led_level < 3:
            self.led_level = 0.0 if led == 0 else self.led_level
        c.led = round(self.led_level, 0)
        if c.led > 0:
            notes.append({"ru": "Досветка %.0f%%: до цели DLI %.1f осталось %.1f моль/м²" % (c.led, pol.dli_target, max(0, pol.dli_target - dli_today)),
                          "en": "Grow light %.0f%%: %.1f mol/m² left to DLI target %.1f" % (c.led, max(0, pol.dli_target - dli_today), pol.dli_target)})

        # ночной термоэкран: закрыт, когда солнца нет и снаружи заметно холоднее
        if self.g.get("night_screen"):
            cold_out = r.outdoor_temp is not None and r.outdoor_temp < sp.temp_target - 3
            c.screen = cold_out and r.ppfd_sun < 15 and c.window < 20
            if c.screen:
                notes.append({"ru": "Термоэкран закрыт: снижаю теплопотери ночью",
                              "en": "Night screen closed: cutting heat loss"})
        # ---------- рулонная шторка от перегрева ----------
        if self.g.get("roller_shade"):
            c.shade = self._shade(now, r, sp, pol, dli_today, c, can_cool)
            if c.shade > 0:
                notes.append({"ru": "Шторка опущена на %.0f%%: защищаю от перегрева" % c.shade
                              if sp.kind != "fungus" else "Шторка опущена на %.0f%%: грибам солнце не нужно" % c.shade,
                              "en": "Shade %.0f%% down: preventing overheating" % c.shade
                              if sp.kind != "fungus" else "Shade %.0f%% down: mushrooms need no sun" % c.shade})
        # ---------- солнечные жалюзи ----------
        c.louver = self._louver(now, r, sp, pol, dli_today, notes)

        c.grid = pol.grid
        self.notes = notes
        return c

    def refresh(self, cfg: dict) -> None:
        """Подхватить изменённые настройки без перезапуска (страница «Настройки»)."""
        self.g = cfg["greenhouse"]
        self.lv = dict(louv.DEFAULTS, **(cfg.get("louvers") or {}))
        site = cfg.get("site") or {}
        self.lat = site.get("latitude", self.lat)
        self.lon = site.get("longitude", self.lon)

    SHADE_STEP = 25.0          # шторка ходит ступенями по 25 %, чтобы мотор не дёргался
    SHADE_MIN_INTERVAL = 600   # и не чаще раза в 10 минут

    def _shade(self, now, r, sp, pol, dli_today, c, can_cool):
        """Положение рулонной шторки днём, %.

        Сначала охлаждаем проветриванием; шторка опускается, когда до теплового стресса остаётся меньше 2 °C (shade_start),
        а форточка уже открыта (или снаружи жарче и проветривать бессмысленно). В прохладу — всегда свёрнута:
        весной свет дороже. Поднимается с запасом в 1,5 °C, чтобы не качаться вверх-вниз.
        """
        if r.ppfd_sun < 15:
            want = 0.0                                          # ночь или сумерки — день закончился
        elif sp.kind == "fungus":
            want = 100.0                                        # грибам свет не нужен, а тепло от солнца — вред
        else:
            start = sp.heat_stress - self.g.get("shade_start_below_stress", 3.0)
            cooling_used = c.window >= 80 or not can_cool
            if r.air_temp > start and cooling_used:
                want = max(self.shade_pos, min(100.0, (r.air_temp - start) / 3.0 * 100))
            elif r.air_temp < start - 1.5:
                want = self.shade_pos - self.SHADE_STEP         # поднимаем по одной ступени
            else:
                want = self.shade_pos                           # в «мёртвой зоне» не трогаем
            # пока растения далеко от дневной нормы света, а жара умеренная — не больше половины
            if dli_today < 0.5 * pol.dli_target and r.air_temp < sp.heat_stress:
                want = min(want, 50.0)
        want = max(0.0, min(100.0, round(want / self.SHADE_STEP) * self.SHADE_STEP))
        urgent = want == 0.0 and r.ppfd_sun < 15
        if want != self.shade_pos and (urgent or now - self.shade_moved >= self.SHADE_MIN_INTERVAL):
            self.shade_pos, self.shade_moved = want, now
        return self.shade_pos

    def _louver(self, now, r, sp, pol, dli_today, notes):
        """Угол ламелей: растениям — нужный свет, остальное — в электричество; в жару — тень."""
        lv = self.lv
        if not lv.get("enabled"):
            return None
        el, az = sun_position(now, self.lat, self.lon)
        phi = profile_angle(el, az, lv.get("axis_azimuth", 90))
        if phi < 0:
            cold = r.outdoor_temp is not None and r.outdoor_temp < sp.temp_target - 3
            self.louver_mode = "night_closed" if cold else "night_open"
            return 0.0 if cold else 90.0
        tau = self.g.get("light_transmission", 0.78)
        ghi = r.ghi
        if ghi is None:              # нет датчика снаружи — оценка по свету внутри
            ghi = r.ppfd_sun / 2.02 / max(0.1, tau)
        if ghi < 20:
            self.louver_mode = "dim"
            return louv.open_angle(phi)
        kd = louv.diffuse_fraction_estimate(ghi, el)
        _, max_inside, _ = louv.choose_angle(phi, ghi, kd, 1e9, lv)
        # тень — только при настоящем перегреве: в прохладе тень отнимает свет, и его пришлось бы
        # добирать досветкой — то есть гонять энергию по кругу «солнце → панель → АКБ → LED»
        heat = max(0.0, min(1.0, (r.air_temp - (sp.heat_stress - 4.0)) / 4.0))
        if sp.kind == "fungus" or sp.dli <= 0.5:
            target, mode = 0.0, "harvest"
        else:
            if pol.mode == "surplus" and heat == 0:
                target, mode = max_inside, "open"         # АКБ полная — энергию всё равно некуда деть
            elif dli_today < pol.dli_target:
                target, mode = max_inside, "light"        # пока дневная норма света не набрана — весь свет растениям
            else:
                # норма набрана: растения получают plant_priority от максимума, остальное — в электричество
                target, mode = lv.get("plant_priority", 0.5) * max_inside, "harvest"
            if heat > 0:
                target, mode = min(target, max_inside * (1 - 0.85 * heat)), "shade"
        beta, inside, pv = louv.choose_angle(phi, ghi, kd, target, lv)
        self.louver_mode = mode
        texts = {"light": ("Дневная норма света не набрана — жалюзи открыты",
                           "Daily light target not reached — louvers open"),
                 "harvest": ("Свет для растений набран — ламели вырабатывают энергию",
                             "Plants have their light — louvers are generating power"),
                 "shade": ("Жарко: жалюзи перехватывают прямое солнце", "Hot: louvers intercept direct sun"),
                 "open": ("АКБ полна — жалюзи открыты, весь свет растениям", "Battery full — louvers open, all light to plants")}
        if mode in texts:
            notes.append({"ru": "%s (ламели %.0f°, ≈%.0f Вт)" % (texts[mode][0], beta, pv * self.g.get("floor_m2", 1)),
                          "en": "%s (slats %.0f°, ≈%.0f W)" % (texts[mode][1], beta, pv * self.g.get("floor_m2", 1))})
        return float(beta)

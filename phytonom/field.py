"""Универсальное подключение к реальной теплице через точки ввода-вывода.

Не зависит от производителя: какой драйвер читает датчик и куда писать команду реле,
задаётся в файле описания железа (папка hardware/). Готовые примеры:
  hardware/wirenboard.yaml          — Wiren Board 8 (MQTT)
  hardware/raspberrypi-modbus.yaml  — любой Linux-ПК + USB-RS485 + Modbus-модули (ОВЕН, китайские и др.)
  hardware/esp32-esphome.yaml       — ESP32 с ESPHome/Tasmota через MQTT

Датчики (все необязательные, кроме air_temp):
  air_temp air_rh co2 lux ppfd soil_moisture soil_temp tank_level outdoor_temp
  pv_w wind_w battery_soc load_w grid_w mass_temp
Исполнительные устройства:
  fan heater pump grid screen humidifier — включено/выключено
  shade                        — рулонная шторка от перегрева, положение 0–100 %
  led                          — яркость 0–100 (или вкл/выкл, если binary: true)
  window_open window_close     — форточка на двух реле (window.type: two_relays)
  window                       — форточка с позиционером 0–100 (window.type: position)
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Dict, Optional

from .hardware import Hardware, Readings, Commands, VisionResult
from .io import Point, make_driver
from .config import ROOT

SENSORS = ("air_temp", "air_rh", "co2", "lux", "ppfd", "soil_moisture", "soil_temp", "tank_level",
           "outdoor_temp", "pv_w", "wind_w", "battery_soc", "load_w", "grid_w", "mass_temp",
           "ghi", "louver_pv_w", "tracker_reason", "tracker_a0", "tracker_a1", "tracker_online")
DEFAULTS = {"air_temp": 20.0, "air_rh": 60.0, "co2": 420.0, "soil_moisture": 70.0, "soil_temp": 18.0,
            "tank_level": 100.0, "pv_w": 0.0, "wind_w": 0.0, "battery_soc": 100.0, "grid_w": 0.0}
LUX_PER_PPFD = 54.0     # для солнечного и белого света ≈ 54 лк на 1 мкмоль/м²/с


class FieldHardware(Hardware):
    name = "field"

    def __init__(self, cfg: dict, drivers: Optional[dict] = None):
        self.cfg = cfg
        hw = cfg["hardware"]
        self.hw = hw
        self.title = hw.get("name", "Контроллер")
        self.g = cfg["greenhouse"]
        self.sensors: Dict[str, Point] = {k: Point.from_cfg(k, "sensor", v) for k, v in (hw.get("sensors") or {}).items()}
        self.actuators: Dict[str, Point] = {k: Point.from_cfg(k, "actuator", v)
                                            for k, v in (hw.get("actuators") or {}).items()}
        unknown = set(self.sensors) - set(SENSORS)
        if unknown:
            raise ValueError("неизвестные датчики в описании железа: %s" % ", ".join(sorted(unknown)))
        # драйверы можно подменить (тесты) — иначе создаём по описанию
        self.drivers = drivers if drivers is not None else {n: make_driver(n, c) for n, c in (hw.get("drivers") or {}).items()}
        for n, d in self.drivers.items():
            pts = [p for p in list(self.sensors.values()) + list(self.actuators.values()) if p.driver == n]
            d.start(pts)
        for p in list(self.sensors.values()) + list(self.actuators.values()):
            if p.driver not in self.drivers:
                raise ValueError("точка %s ссылается на неизвестный драйвер %s" % (p.name, p.driver))

        self.window_cfg = hw.get("window") or {}
        self.window_type = self.window_cfg.get("type", "two_relays" if "window_open" in self.actuators else
                                               ("position" if "window" in self.actuators else "none"))
        self.window_pos = 0.0
        self.window_moving_until = 0.0
        self.window_dir = 0
        self.last_cmd = Commands()
        self.last_values: Dict[str, float] = dict(DEFAULTS)
        hb = (hw.get("heartbeat") or {}).get("file", "data/heartbeat")
        self.heartbeat_file = hb if os.path.isabs(hb) else os.path.join(ROOT, hb)
        self.heartbeat_topic = (hw.get("heartbeat") or {}).get("mqtt_topic")
        self._forecast, self._forecast_t = [], 0.0
        cam = hw.get("camera") or {}
        self.camera = None
        self.camera_every = float(cam.get("every_s", 1800))
        if cam.get("device"):
            from .ai.vision import Camera
            self.camera = Camera(cam["device"], save_dir="data/camera")
        self._vision = VisionResult(source="camera-pending")

    # ---------- чтение ----------
    def _value(self, key: str, now: float, stale: list) -> Optional[float]:
        p = self.sensors.get(key)
        if p is None:
            return None
        got = self.drivers[p.driver].read(p)
        if got is None or now - got[1] > p.max_age_s:
            stale.append(key)
            if got is not None:
                self.last_values[key] = got[0]     # запомним последнее реальное значение, но оно устарело
            return None
        self.last_values[key] = got[0]
        return got[0]

    def read(self) -> Readings:
        now = time.time()
        self._update_window(now)
        stale = []
        v = {k: self._value(k, now, stale) for k in self.sensors}
        self._now_values = v

        def get(k):
            # свежее значение; если датчик молчит — последнее известное (оно уже помечено как устаревшее)
            return v.get(k) if v.get(k) is not None else self.last_values.get(k, DEFAULTS.get(k))

        c = self.last_cmd
        ppfd_led = self.g["led_ppfd_max"] * c.led / 100
        if v.get("ppfd") is not None:
            ppfd = v["ppfd"]
        elif v.get("lux") is not None:
            ppfd = v["lux"] / LUX_PER_PPFD
        else:
            ppfd = ppfd_led
        load = v.get("load_w")
        if load is None:     # нет счётчика — оцениваем по включённым нагрузкам
            g = self.g
            load = g["base_load_watts"] + g["led_watts"] * c.led / 100 + (g["heater_watts"] if c.heater else 0) \
                + (g["fan_watts"] if c.fan else 0) + (g["pump_watts"] if c.pump else 0)
        outdoor = v.get("outdoor_temp")
        if outdoor is None and self._forecast:
            outdoor = self._forecast[0]["temp"]
        return Readings(
            time=now, air_temp=get("air_temp"), air_rh=get("air_rh"), co2=get("co2"),
            ppfd=ppfd, ppfd_sun=max(0.0, ppfd - ppfd_led),
            soil_moisture=get("soil_moisture"), soil_temp=get("soil_temp"), tank_level=get("tank_level"),
            outdoor_temp=outdoor, pv_w=get("pv_w"), wind_w=get("wind_w"), battery_soc=get("battery_soc"),
            load_w=round(load, 1), grid_w=get("grid_w"),
            window=round(self.window_pos), fan=c.fan, heater=c.heater, pump=c.pump, led=c.led,
            grid=c.grid, screen=c.screen, humidifier=c.humidifier, louver=c.louver, shade=c.shade,
            louver_pv_w=v.get("louver_pv_w") or 0.0,
            tracker=self._tracker_reading(v),
            ghi=v.get("ghi") if v.get("ghi") is not None else (self._forecast[0]["ghi"] if self._forecast else None),
            mass_temp=v.get("mass_temp"), stale=stale,
        )

    # ---------- запись ----------
    def _write(self, key: str, value) -> None:
        p = self.actuators.get(key)
        if p is None:
            return
        if p.spec.get("binary") and not isinstance(value, bool):
            value = float(value) > 0
        try:
            self.drivers[p.driver].write(p, value)
        except Exception:
            pass    # ошибка записи учтена в статусе драйвера; повторим на следующем шаге

    def _update_window(self, now: float) -> None:
        if self.window_type == "two_relays" and self.window_dir and now >= self.window_moving_until:
            self._write("window_open", False)
            self._write("window_close", False)
            self.window_dir = 0

    def _move_window(self, target: float) -> None:
        target = max(0.0, min(100.0, target))
        if self.window_type == "position":
            if abs(target - self.window_pos) >= 2:
                self._write("window", target)
                self.window_pos = target
            return
        if self.window_type != "two_relays" or self.window_dir or abs(target - self.window_pos) < 8:
            return
        travel = float(self.window_cfg.get("travel_s", 20))
        dur = abs(target - self.window_pos) / 100 * travel + (2 if target <= 0 else 0)   # дожать до упора
        self.window_dir = 1 if target > self.window_pos else -1
        self._write("window_close" if self.window_dir > 0 else "window_open", False)    # никогда оба сразу
        self._write("window_open" if self.window_dir > 0 else "window_close", True)
        self.window_moving_until = time.time() + dur
        self.window_pos = target

    def apply(self, cmd: Commands) -> None:
        if self.window_type == "none" and cmd.window > 0 and not cmd.fan:
            # форточки нет: проветривает вытяжной вентилятор — включаем его вместо открытия форточки
            from dataclasses import replace
            cmd = replace(cmd, fan=True)
        last = self.last_cmd
        self._move_window(cmd.window)
        for key in ("fan", "heater", "pump", "grid", "screen", "humidifier"):
            if getattr(cmd, key) != getattr(last, key) or not getattr(self, "_initialized", False):
                self._write(key, getattr(cmd, key))
        if abs(cmd.led - last.led) >= 1 or not getattr(self, "_initialized", False):
            self._write("led", int(cmd.led))
        if cmd.shade != last.shade or not getattr(self, "_initialized", False):
            self._write("shade", float(cmd.shade))        # мотор рулонной шторки, 0–100 %
        if cmd.louver is not None and (last.louver is None or abs(cmd.louver - last.louver) >= 3):
            self._write("louver", float(cmd.louver))      # сервопривод ламелей, угол 0–180°
        self._tracker_sync()
        self._initialized = True
        self.last_cmd = cmd
        self.heartbeat()

    def _tracker_reading(self, v: dict):
        """Состояние трекера панелей из его MQTT-сообщения (если трекер подключён)."""
        if "tracker_reason" not in self.sensors or v.get("tracker_reason") is None:
            return None
        mode = self.cfg.get("energy", {}).get("pv_tracking", "dual")
        return {"mode": mode, "reason": int(v["tracker_reason"]), "a0": v.get("tracker_a0"), "a1": v.get("tracker_a1"),
                "online": v.get("tracker_online", 1.0) > 0.5, "gain": None}

    def _tracker_sync(self) -> None:
        """Трекеру панелей раз в минуту: точное время (на случай, если нет интернета) и ожидаемые порывы ветра."""
        if "tracker" not in self.actuators:
            return
        now = time.time()
        if now - getattr(self, "_tracker_t", 0) < 60:
            return
        self._tracker_t = now
        self._write("tracker", "time %d" % now)
        ghi = getattr(self, "_now_values", {}).get("ghi")
        if ghi is None and self._forecast:
            ghi = self._forecast[0]["ghi"]
        if ghi is not None:
            self._write("tracker", "ghi %.0f" % ghi)     # трекер сам решит, не лечь ли горизонтально в облачность
        if self._forecast:
            gust = max(f["wind_ms"] for f in self._forecast[:2]) * 1.5     # порыв ≈ 1,5 × средний ветер
            self._write("tracker", "wind %.1f" % gust)

    def heartbeat(self) -> None:
        """Пульс для независимого защитного слоя: «основная программа жива»."""
        try:
            os.makedirs(os.path.dirname(self.heartbeat_file) or ".", exist_ok=True)
            with open(self.heartbeat_file, "w") as f:
                f.write(str(time.time()))
        except OSError:
            pass
        if self.heartbeat_topic:
            for d in self.drivers.values():
                if hasattr(d, "publish_raw"):
                    d.publish_raw(self.heartbeat_topic, str(int(time.time()) % 100000))
                    break

    # ---------- камера и погода ----------
    def vision(self) -> VisionResult:
        if self.camera and time.time() - self.camera.last_t > self.camera_every:
            self._vision = self.camera.capture()
        return self._vision

    def forecast(self, hours: int = 24) -> list:
        w = self.hw.get("weather") or {}
        if not w.get("enabled", True):
            return []
        if time.time() - self._forecast_t > 3 * 3600:
            try:
                url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
                       "&hourly=temperature_2m,shortwave_radiation,wind_speed_10m&wind_speed_unit=ms"
                       "&forecast_hours=48&timezone=auto") % (w.get("latitude", 55.75), w.get("longitude", 37.62))
                with urllib.request.urlopen(url, timeout=15) as r:
                    d = json.loads(r.read())["hourly"]
                self._forecast = [{"hour_offset": i, "ghi": d["shortwave_radiation"][i],
                                   "wind_ms": d["wind_speed_10m"][i], "temp": d["temperature_2m"][i]}
                                  for i in range(len(d["time"]))]
                self._forecast_t = time.time()
            except Exception:
                self._forecast_t = time.time() - 3 * 3600 + 600   # нет сети — повторим через 10 минут
        return self._forecast[:hours]

    def now(self) -> float:
        return time.time()

    def status(self) -> dict:
        return {"name": self.title, "drivers": {n: d.status() for n, d in self.drivers.items()},
                "window": self.window_type}

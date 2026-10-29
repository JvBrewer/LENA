"""Адаптер к контроллеру Wiren Board 8 через встроенный MQTT-брокер.

Wiren Board публикует все каналы устройств в топиках /devices/<устройство>/controls/<канал>,
а команды принимает в /devices/<устройство>/controls/<канал>/on.
Сопоставление «наш датчик → топик» задаётся в config.yaml (раздел wirenboard).

Пакеты: python3-paho-mqtt (apt), для камеры — python3-opencv.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Dict

from .hardware import Hardware, Readings, Commands, VisionResult


class WirenBoardHardware(Hardware):
    name = "wirenboard"

    def __init__(self, cfg: dict):
        import paho.mqtt.client as mqtt
        self.cfg = cfg
        self.wb = cfg["wirenboard"]
        self.values: Dict[str, float] = {}
        self.topic_to_key = {v: k for k, v in self.wb["sensors"].items()}
        self.lock = threading.Lock()
        self.window_pos = 0.0
        self.window_moving_until = 0.0
        self.window_dir = 0
        self.last_cmd = Commands()
        self._forecast = []
        self._forecast_t = 0.0
        try:
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id="agropilot")  # paho 2.x
        except AttributeError:
            self.client = mqtt.Client(client_id="agropilot")                                     # paho 1.x
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.connect(self.wb.get("mqtt_host", "127.0.0.1"), int(self.wb.get("mqtt_port", 1883)), 30)
        self.client.loop_start()
        self.camera = None
        if self.wb.get("camera_device"):
            from .ai.vision import Camera
            self.camera = Camera(self.wb["camera_device"], save_dir="data/camera")
        self._vision = VisionResult(source="camera-pending")

    def _on_connect(self, client, userdata, flags, rc):
        for topic in self.topic_to_key:
            client.subscribe(topic)

    def _on_message(self, client, userdata, msg):
        key = self.topic_to_key.get(msg.topic)
        if key is None:
            return
        try:
            v = float(msg.payload.decode())
        except ValueError:
            return
        with self.lock:
            self.values[key] = v

    def _pub(self, key: str, value) -> None:
        topic = self.wb["actuators"].get(key)
        if topic:
            if isinstance(value, bool):
                value = 1 if value else 0
            self.client.publish(topic + "/on", str(value), retain=False)

    # ---------- чтение ----------
    def read(self) -> Readings:
        with self.lock:
            v = dict(self.values)
        now = time.time()
        self._update_window(now)
        lux = v.get("lux", 0.0)
        ppfd_led = self.cfg["greenhouse"]["led_ppfd_max"] * self.last_cmd.led / 100
        ppfd = lux * 0.0185 if lux else ppfd_led   # для белого/солнечного света ~54 лк на 1 мкмоль/м²/с
        return Readings(
            time=now,
            air_temp=v.get("air_temp", 20.0), air_rh=v.get("air_rh", 60.0), co2=v.get("co2", 420.0),
            ppfd=ppfd, ppfd_sun=max(0.0, ppfd - ppfd_led),
            soil_moisture=v.get("soil_moisture", 70.0), soil_temp=v.get("soil_temp", 18.0),
            tank_level=v.get("tank_level", 100.0), outdoor_temp=self._outdoor_now(),
            pv_w=v.get("pv_w", 0.0), wind_w=v.get("wind_w", 0.0), battery_soc=v.get("battery_soc", 100.0),
            load_w=0.0, grid_w=v.get("grid_w", 0.0),
            window=round(self.window_pos), fan=self.last_cmd.fan, heater=self.last_cmd.heater,
            pump=self.last_cmd.pump, led=self.last_cmd.led, grid=self.last_cmd.grid, screen=self.last_cmd.screen,
        )

    # ---------- форточка на линейном актуаторе: два реле, позиция по времени хода ----------
    def _update_window(self, now: float) -> None:
        if self.window_dir and now >= self.window_moving_until:
            self._pub("window", False)
            self._pub("window_close", False)
            self.window_dir = 0

    def _move_window(self, target: float) -> None:
        now = time.time()
        if self.window_dir or abs(target - self.window_pos) < 8:
            return
        travel = self.wb.get("window_travel_s", 20)
        dur = abs(target - self.window_pos) / 100 * travel
        if target <= 0:
            dur += 2   # дожать до упора
        self.window_dir = 1 if target > self.window_pos else -1
        self._pub("window_close" if self.window_dir > 0 else "window", False)
        self._pub("window" if self.window_dir > 0 else "window_close", True)
        self.window_moving_until = now + dur
        self.window_pos = max(0.0, min(100.0, target))

    def apply(self, cmd: Commands) -> None:
        last = self.last_cmd
        self._move_window(cmd.window)
        for key in ("fan", "heater", "pump", "grid", "screen"):
            if getattr(cmd, key) != getattr(last, key):
                self._pub(key, getattr(cmd, key))
        if abs(cmd.led - last.led) >= 1:
            self._pub("led", int(cmd.led))
        self.last_cmd = cmd
        # пульс для сторожевого таймера в wb-rules/agropilot_safety.js
        self.client.publish("/devices/agropilot/controls/heartbeat/on", str(int(time.time()) % 100000))

    # ---------- камера ----------
    def vision(self) -> VisionResult:
        if self.camera and time.time() - self.camera.last_t > 1800:   # снимок раз в 30 минут
            self._vision = self.camera.capture()
        return self._vision

    # ---------- прогноз погоды (open-meteo, без ключа) ----------
    def forecast(self, hours: int = 24) -> list:
        if not self.wb.get("weather_api"):
            return []
        if time.time() - self._forecast_t > 3 * 3600:
            try:
                url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
                       "&hourly=temperature_2m,shortwave_radiation,wind_speed_10m&wind_speed_unit=ms"
                       "&forecast_hours=48&timezone=auto") % (self.wb.get("latitude", 55.75), self.wb.get("longitude", 37.62))
                with urllib.request.urlopen(url, timeout=15) as r:
                    d = json.loads(r.read())["hourly"]
                self._forecast = [{"hour_offset": i, "ghi": d["shortwave_radiation"][i],
                                   "wind_ms": d["wind_speed_10m"][i], "temp": d["temperature_2m"][i]}
                                  for i in range(len(d["time"]))]
                self._forecast_t = time.time()
            except Exception:
                pass
        return self._forecast[:hours]

    def _outdoor_now(self):
        return self._forecast[0]["temp"] if self._forecast else None

    def now(self) -> float:
        return time.time()

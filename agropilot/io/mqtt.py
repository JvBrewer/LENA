"""MQTT-драйвер для любого брокера.

Настройка драйвера:
  type: mqtt
  host: 127.0.0.1
  port: 1883
  username / password_env   (необязательно)
  preset: wirenboard | generic
      wirenboard — команды в <topic>/on, значения 1/0 (так устроен Wiren Board)
      generic    — команды в command_topic точки, ON/OFF (Home Assistant, ESPHome, Tasmota, Node-RED)

Точка:
  topic: путь, где публикуется значение
  json: ключ в JSON-сообщении, через точку для вложенных (например, "sensor.temperature")
  command_topic, payload_on, payload_off   (для исполнительных устройств)
"""
from __future__ import annotations

import fnmatch
import json
import os
from typing import Dict, List

from .base import Driver, Point, register

PRESETS = {
    "wirenboard": {"command_suffix": "/on", "payload_on": "1", "payload_off": "0"},
    "generic": {"command_suffix": None, "payload_on": "ON", "payload_off": "OFF"},
}
TRUE_WORDS = {"on", "true", "open", "1", "yes"}
FALSE_WORDS = {"off", "false", "closed", "0", "no"}


def parse_payload(payload: bytes, json_key: str = None):
    """Число из MQTT-сообщения: «23.5», «ON», {"temperature": 23.5}, {"a": {"b": 1}}, {"pos": [180, 40]}."""
    text = payload.decode("utf-8", "replace").strip()
    if json_key:
        obj = json.loads(text)
        for k in json_key.split("."):
            obj = obj[int(k)] if isinstance(obj, list) else obj[k]     # «pos.0» — первый элемент списка
        text = str(obj).strip()
    low = text.lower()
    if low in TRUE_WORDS:
        return 1.0
    if low in FALSE_WORDS:
        return 0.0
    return float(text)


@register
class MqttDriver(Driver):
    type = "mqtt"

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg)
        self.preset = dict(PRESETS.get(cfg.get("preset", "generic"), PRESETS["generic"]))
        self.by_topic: Dict[str, List[Point]] = {}
        self.resolved: Dict[str, str] = {}   # шаблон «/devices/wb-msw-v4_*/…» → настоящий топик найденного устройства
        self.client = None

    def _make_client(self):
        import paho.mqtt.client as mqtt
        cid = self.cfg.get("client_id", "agropilot-" + self.name)
        try:
            return mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id=cid)     # paho 2.x
        except AttributeError:
            return mqtt.Client(client_id=cid)                                       # paho 1.x

    def start(self, points: List[Point]) -> None:
        super().start(points)
        for p in points:
            if p.spec.get("topic"):
                self.by_topic.setdefault(p.spec["topic"], []).append(p)
        self.client = self._make_client()
        if self.cfg.get("username"):
            self.client.username_pw_set(self.cfg["username"], os.environ.get(self.cfg.get("password_env", ""), ""))
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.connect_async(self.cfg.get("host", "127.0.0.1"), int(self.cfg.get("port", 1883)), 30)
        self.client.loop_start()     # переподключение при обрыве paho делает сам

    def stop(self) -> None:
        if self.client:
            self.client.loop_stop()

    def _on_connect(self, client, userdata, flags, rc):
        for topic in self.by_topic:
            # «*» в имени устройства: адрес Modbus не нужно знать заранее — подпишемся на все и возьмём первое
            client.subscribe("/".join("+" if "*" in part else part for part in topic.split("/")))

    def _match(self, topic: str) -> List[Point]:
        pts = list(self.by_topic.get(topic, []))
        for pattern, points in self.by_topic.items():
            if "*" not in pattern or not fnmatch.fnmatchcase(topic, pattern):
                continue
            if self.resolved.setdefault(pattern, topic) == topic:
                pts.extend(points)
        return pts

    def _on_message(self, client, userdata, msg):
        for p in self._match(msg.topic):
            try:
                self._store(p, parse_payload(msg.payload, p.spec.get("json")))
            except (ValueError, KeyError, TypeError) as e:
                self._fail(e)

    def command_topic(self, p: Point) -> str:
        if p.spec.get("command_topic"):
            return p.spec["command_topic"]
        if self.preset["command_suffix"] and p.spec.get("topic"):
            topic = p.spec["topic"]
            if "*" in topic:
                if topic not in self.resolved:
                    raise ValueError("устройство для %s ещё не найдено в MQTT" % p.name)
                topic = self.resolved[topic]
            return topic + self.preset["command_suffix"]
        raise ValueError("у точки %s нет command_topic" % p.name)

    def encode(self, p: Point, value) -> str:
        if isinstance(value, str):
            return value                      # текстовая команда (например, трекеру: «stow», «wind 12.5»)
        if isinstance(value, bool):
            return str(p.spec.get("payload_on" if value else "payload_off",
                                  self.preset["payload_on" if value else "payload_off"]))
        raw = p.to_raw(float(value))
        return str(int(round(raw))) if float(raw).is_integer() or p.spec.get("integer", True) else "%.3f" % raw

    def write(self, p: Point, value) -> None:
        self.client.publish(self.command_topic(p), self.encode(p, value), retain=bool(p.spec.get("retain", False)))

    def publish_raw(self, topic: str, payload: str) -> None:
        if self.client:
            self.client.publish(topic, payload)

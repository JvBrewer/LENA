"""Настройки из веб-интерфейса.

config.yaml — заводские настройки с пояснениями; его никто не правит руками.
Всё, что человек меняет на странице «Настройки», хранится отдельно:
  data/settings.json — обычные значения («greenhouse.led_watts»: 80, …);
  data/secrets.json  — секреты (токен Telegram), только для владельца файла (права 600).
При запуске HELEN кладёт эти значения поверх config.yaml. Удалить data/settings.json —
значит вернуться к заводским настройкам.
"""
from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, List

from .config import ROOT

# Поля страницы «Настройки». live=False — изменение вступит в силу после перезапуска HELEN.
SCHEMA: List[dict] = [
    {"id": "site", "ru": "Место", "en": "Location", "icon": "📍", "fields": [
        {"key": "site.latitude", "type": "number", "min": -66, "max": 66, "step": 0.01, "unit": "°",
         "ru": "Широта", "en": "Latitude", "hint_ru": "Нужна, чтобы считать положение солнца", "hint_en": "Used to compute the sun position"},
        {"key": "site.longitude", "type": "number", "min": -180, "max": 180, "step": 0.01, "unit": "°",
         "ru": "Долгота", "en": "Longitude"},
    ]},
    {"id": "greenhouse", "ru": "Теплица и оборудование", "en": "Greenhouse & equipment", "icon": "🏡", "fields": [
        {"key": "greenhouse.led_watts", "type": "number", "min": 0, "max": 2000, "step": 1, "unit": "Вт",
         "ru": "Фитолампа", "en": "Grow light"},
        {"key": "greenhouse.heater_watts", "type": "number", "min": 0, "max": 5000, "step": 1, "unit": "Вт",
         "ru": "Обогреватель", "en": "Heater"},
        {"key": "greenhouse.tank_liters", "type": "number", "min": 1, "max": 1000, "step": 1, "unit": "л",
         "ru": "Бак для полива", "en": "Water tank"},
        {"key": "greenhouse.thermal_mass_liters", "type": "number", "min": 0, "max": 1000, "step": 1, "unit": "л",
         "ru": "Тепловой аккумулятор (вода)", "en": "Thermal store (water)"},
        {"key": "greenhouse.night_screen", "type": "bool", "ru": "Ночной термоэкран", "en": "Night screen"},
        {"key": "greenhouse.roller_shade", "type": "bool", "ru": "Рулонная шторка от перегрева", "en": "Roller sun shade"},
        {"key": "greenhouse.humidifier", "type": "bool", "ru": "Увлажнитель", "en": "Humidifier"},
    ]},
    {"id": "energy", "ru": "Энергия", "en": "Energy", "icon": "🔋", "fields": [
        {"key": "energy.source", "type": "select", "ru": "Питание теплицы", "en": "Power source",
         "options": [["mains", "от сети (блок питания)", "mains (power supply)"],
                     ["renewables", "солнце, ветер, аккумулятор", "solar, wind, battery"]]},
        {"key": "energy.pv_wp", "type": "number", "min": 0, "max": 20000, "step": 10, "unit": "Вт",
         "ru": "Солнечные панели (пиковая мощность)", "en": "Solar panels (peak)"},
        {"key": "energy.pv_tracking", "type": "select", "ru": "Панели", "en": "Panels",
         "options": [["fixed", "неподвижные", "fixed"], ["single", "одноосевой трекер", "single-axis tracker"],
                     ["dual", "двухосевой трекер", "dual-axis tracker"]]},
        {"key": "energy.wind_rated_w", "type": "number", "min": 0, "max": 20000, "step": 10, "unit": "Вт",
         "ru": "Ветрогенератор", "en": "Wind turbine"},
        {"key": "energy.battery_wh", "type": "number", "min": 100, "max": 100000, "step": 50, "unit": "Вт·ч",
         "ru": "Аккумулятор", "en": "Battery", "hint_ru": "12 В × 100 А·ч = 1200 Вт·ч", "hint_en": "12 V × 100 Ah = 1200 Wh"},
        {"key": "energy.battery_min_soc", "type": "number", "min": 5, "max": 60, "step": 1, "unit": "%",
         "ru": "Ниже этого заряда — только защита растений", "en": "Below this charge — plant protection only"},
        {"key": "energy.grid_backup", "type": "bool", "ru": "Есть резервный ввод от сети", "en": "Grid backup available"},
        {"key": "energy.grid_only_for_survival", "type": "bool", "ru": "Сеть — только для спасения растений",
         "en": "Grid only to save plants"},
    ]},
    {"id": "louvers", "ru": "Солнечные жалюзи", "en": "Solar louvers", "icon": "🪟", "fields": [
        {"key": "louvers.enabled", "type": "bool", "ru": "Установлены", "en": "Installed"},
        {"key": "louvers.coverage", "type": "number", "min": 0.1, "max": 1, "step": 0.05, "unit": "",
         "ru": "Доля крыши под жалюзи", "en": "Roof share under louvers", "hint_ru": "0,5 — только южный скат",
         "hint_en": "0.5 — south slope only"},
    ]},
    {"id": "robot", "ru": "Робот", "en": "Robot", "icon": "🤖", "fields": [
        {"key": "robot.enabled", "type": "bool", "ru": "Робот на грядке", "en": "Robot on the bed",
         "hint_ru": "Обходы с камерой, опыление кисточкой, точечный полив", "hint_en": "Camera surveys, brush pollination, spot watering"},
        {"key": "robot.irrigation", "type": "select", "ru": "Кто поливает", "en": "Who waters",
         "options": [["pump", "насос по датчику почвы", "pump by soil sensor"],
                     ["robot", "робот под каждый куст", "robot at each plant"]]},
        {"key": "robot.camera_url", "type": "text", "ru": "Видео с камеры на голове", "en": "Head camera stream",
         "placeholder": "http://192.168.1.60:81/stream", "hint_ru": "MJPEG-поток для пульта; пусто — схема", "hint_en": "MJPEG stream for the remote; empty — diagram"},
        {"key": "robot.overview_url", "type": "text", "ru": "Видео с обзорной камеры", "en": "Overview camera stream",
         "placeholder": "http://192.168.1.61:81/stream"},
    ]},
    {"id": "alice", "ru": "Алиса (Яндекс Станция)", "en": "Alice (Yandex Station)", "icon": "🔊", "fields": [
        {"key": "alice.enabled", "type": "bool", "live": False, "ru": "Говорить с HELEN через Алису", "en": "Talk to HELEN via Alice",
         "hint_ru": "Отдельный порт только для Яндекса; основной интерфейс в интернет не попадает",
         "hint_en": "A separate port for Yandex only; the main interface stays private"},
        {"key": "alice.public_url", "type": "text", "ru": "Адрес HELEN для Яндекса (https)", "en": "Public https address",
         "placeholder": "https://helen.example.keenetic.pro", "hint_ru": "Как сделать — docs/voice/README.md",
         "hint_en": "See docs/voice/README.md"},
        {"key": "alice.skill_id", "type": "text", "ru": "Id навыка умного дома", "en": "Smart home skill id",
         "hint_ru": "Для обновления показаний в «Доме с Алисой»", "hint_en": "To push readings to the Yandex home app"},
        {"key": "alice.oauth_token", "type": "secret", "ru": "OAuth-токен для уведомлений", "en": "OAuth token for notifications"},
        {"key": "alice.pump_seconds", "type": "number", "min": 5, "max": 120, "step": 1, "unit": "с",
         "ru": "«Полей» — насос на", "en": "“Water” runs the pump for"},
        {"key": "alice.override_min", "type": "number", "min": 5, "max": 480, "step": 5, "unit": "мин",
         "ru": "Голосовая команда действует", "en": "A voice command lasts"},
        {"key": "alice.confirm", "type": "bool", "ru": "Полив и крышка — только после «да»", "en": "Confirm watering and lid"},
    ]},
    {"id": "telegram", "ru": "Telegram", "en": "Telegram", "icon": "✈️", "fields": [
        {"key": "telegram.enabled", "type": "bool", "ru": "Присылать сообщения в Telegram", "en": "Send Telegram messages"},
        {"key": "telegram.token", "type": "secret", "ru": "Токен бота от @BotFather", "en": "Bot token from @BotFather"},
        {"key": "telegram.chat_ids", "type": "intlist", "ru": "Номера чатов хозяев", "en": "Owner chat ids",
         "hint_ru": "Через запятую. Мастер ниже подставит сам", "hint_en": "Comma-separated. The wizard below fills it in"},
        {"key": "telegram.morning_hour", "type": "number", "min": 0, "max": 23, "step": 1, "unit": "ч",
         "ru": "Утренняя сводка в", "en": "Morning summary at"},
        {"key": "telegram.quiet_hours", "type": "hours", "ru": "Тихие часы (только срочное)", "en": "Quiet hours (urgent only)"},
    ]},
    {"id": "ai", "ru": "AI-сервер", "en": "AI server", "icon": "🧠", "fields": [
        {"key": "ai_server.enabled", "type": "bool", "live": False, "ru": "Сервер с видеокартой есть", "en": "GPU server present"},
        {"key": "ai_server.host", "type": "text", "live": False, "ru": "IP-адрес сервера", "en": "Server IP", "placeholder": "192.168.1.50"},
        {"key": "ai_server.mac", "type": "text", "live": False, "ru": "MAC-адрес (для пробуждения)", "en": "MAC address (Wake-on-LAN)",
         "placeholder": "00:1a:2b:3c:4d:5e"},
        {"key": "llm.local.base_url", "type": "text", "live": False, "ru": "Адрес llama-server", "en": "llama-server URL",
         "placeholder": "http://192.168.1.50:8080"},
        {"key": "llm.cloud.enabled", "type": "bool", "live": False, "ru": "Разрешить облачного Claude (нужен интернет)",
         "en": "Allow cloud Claude (needs internet)"},
    ]},
]
FIELDS: Dict[str, dict] = {f["key"]: f for g in SCHEMA for f in g["fields"]}


def _get(cfg: dict, key: str, default=None):
    cur: Any = cfg
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _set(cfg: dict, key: str, value) -> None:
    parts = key.split(".")
    cur = cfg
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt                    # меняем вложенные словари на месте: модули держат ссылки на них
    cur[parts[-1]] = value


def validate(key: str, value):
    """Привести значение к типу поля и проверить пределы. ValueError — с понятным текстом."""
    f = FIELDS.get(key)
    if f is None:
        raise ValueError("неизвестная настройка: %s" % key)
    t = f["type"]
    if t == "number":
        try:
            v = float(str(value).replace(",", "."))
        except ValueError:
            raise ValueError("%s: нужно число" % f["ru"])
        if v < f.get("min", -1e18) or v > f.get("max", 1e18):
            raise ValueError("%s: от %s до %s" % (f["ru"], f.get("min"), f.get("max")))
        return int(v) if float(f.get("step", 1)).is_integer() and v.is_integer() else v
    if t == "bool":
        if isinstance(value, str):
            return value.lower() in ("1", "true", "yes", "on", "да")
        return bool(value)
    if t == "select":
        if value not in [o[0] for o in f["options"]]:
            raise ValueError("%s: недопустимое значение" % f["ru"])
        return value
    if t == "intlist":
        if isinstance(value, str):
            value = [x for x in value.replace(";", ",").replace(" ", ",").split(",") if x.strip()]
        try:
            return [int(x) for x in value]
        except (TypeError, ValueError):
            raise ValueError("%s: только числа через запятую" % f["ru"])
    if t == "hours":
        try:
            a, b = [int(x) for x in value]
        except (TypeError, ValueError):
            raise ValueError("%s: два часа, например 23 и 7" % f["ru"])
        if not (0 <= a <= 23 and 0 <= b <= 23):
            raise ValueError("%s: часы от 0 до 23" % f["ru"])
        return [a, b]
    if t in ("text", "secret"):
        v = str(value).strip()
        if len(v) > 300:
            raise ValueError("%s: слишком длинно" % f["ru"])
        return v
    raise ValueError(key)


class Settings:
    def __init__(self, cfg: dict, directory: str = None):
        self.cfg = cfg
        self.dir = directory or os.path.join(ROOT, "data")
        self.lock = threading.Lock()

    @property
    def path(self) -> str:
        return os.path.join(self.dir, "settings.json")

    @property
    def secrets_path(self) -> str:
        return os.path.join(self.dir, "secrets.json")

    def _read(self, path: str) -> dict:
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, path: str, data: dict, private: bool = False) -> None:
        os.makedirs(self.dir, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
        if private:
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def apply_saved(self) -> None:
        """При запуске: сохранённые значения — поверх config.yaml. Испорченные значения пропускаем."""
        for src in (self._read(self.path), self._read(self.secrets_path)):
            for key, value in src.items():
                try:
                    self._apply_one(key, validate(key, value))
                except ValueError:
                    pass

    def _apply_one(self, key: str, value) -> None:
        _set(self.cfg, key, value)
        if key in ("site.latitude", "site.longitude"):         # симулятор тоже должен знать, где теплица
            _set(self.cfg, "sim." + key.split(".")[1], value)

    def values(self) -> dict:
        """Текущие значения для страницы. Секреты не отдаём — только «задан/не задан»."""
        out = {}
        for key, f in FIELDS.items():
            v = _get(self.cfg, key)
            if f["type"] == "secret":
                env = _get(self.cfg, key.rsplit(".", 1)[0] + ".token_env")
                out[key] = {"set": bool(v) or bool(env and os.environ.get(env)), "from_env": bool(env and os.environ.get(env))}
            else:
                out[key] = v
        return out

    def update(self, changes: dict) -> dict:
        """Проверить и применить изменения. Ошибка в одном поле — не сохраняем ничего."""
        clean = {}
        errors = {}
        for key, value in changes.items():
            try:
                clean[key] = validate(key, value)
            except ValueError as e:
                errors[key] = str(e)
        if errors:
            return {"ok": False, "errors": errors}
        with self.lock:
            saved, secrets = self._read(self.path), self._read(self.secrets_path)
            for key, value in clean.items():
                if FIELDS[key]["type"] == "secret":
                    if value:
                        secrets[key] = value
                    else:
                        secrets.pop(key, None)          # пустое поле — удалить секрет
                else:
                    saved[key] = value
                self._apply_one(key, value)
            self._write(self.path, saved)
            self._write(self.secrets_path, secrets, private=True)
        restart = sorted(k for k in clean if FIELDS[k].get("live", True) is False)
        return {"ok": True, "changed": sorted(clean), "restart_needed": restart}

    def reset(self) -> None:
        """Вернуть заводские настройки (вступит в силу после перезапуска)."""
        for p in (self.path, self.secrets_path):
            try:
                os.remove(p)
            except OSError:
                pass

    def schema(self) -> list:
        return SCHEMA

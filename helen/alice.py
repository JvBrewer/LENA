"""Голос: Яндекс Станция с Алисой разговаривает с HELEN.

Два способа, оба — штатные возможности Яндекса, колонку не перепрошиваем:

1. Навык «Умный дом» — теплица появляется в приложении «Дом с Алисой» как устройства:
   «Алиса, какая температура в теплице?», «Алиса, включи свет в теплице», «Алиса, открой крышку теплицы».
   Отвечать нужно за 3 секунды — это просто показания и реле, их HELEN отдаёт мгновенно.
2. Навык-диалог «HELEN» — разговор: «Алиса, попроси HELEN рассказать, как дела в теплице»,
   «Алиса, запусти навык HELEN» → «что нужно сделать?», «полей грядку», «почему желтеют листья?».
   На вопросы агроному отвечает своя модель (Qwen) на AI-сервере. Яндекс ждёт ответ 4,5 секунды; если модель
   думает дольше, HELEN говорит «думаю» и договаривает по просьбе «что ты надумала?» (и в Telegram).

Яндекс должен достучаться до HELEN по https. Поэтому голос работает на отдельном порту (alice.port, по умолчанию
8091), где есть только эти адреса, и каждый защищён: диалог — секретным адресом, умный дом — токеном,
который выдаётся один раз по коду привязки с экрана «Настройки». Основной интерфейс (8090) в интернет не выставляем.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler
from typing import Optional

from .config import ROOT

DIALOG_BUDGET_S = 3.0          # сколько ждём модель внутри 4,5 с, которые Яндекс даёт навыку (остальное — сеть)
TOKEN_TTL_S = 30 * 86400
PIN_TTL_S = 15 * 60
NOTIFY_EVERY_S = 15 * 60       # показания в «Дом с Алисой» — не реже, чем раз в 15 минут
CALLBACK_URL = "https://dialogs.yandex.net/api/v1/skills/%s/callback/state"
REDIRECT_HOSTS = ("social.yandex.net", "social.yandex.ru", "oauth.yandex.ru", "oauth.yandex.com")
USER_ID = "helen-owner"        # одна теплица — один хозяин в «Доме с Алисой»


def plural(n: float, one: str, few: str, many: str) -> str:
    n = abs(int(round(n)))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def deg(t: Optional[float]) -> str:
    if t is None:
        return "нет данных"
    return "%d %s" % (round(t), plural(t, "градус", "градуса", "градусов"))


def pct(v: Optional[float]) -> str:
    if v is None:
        return "нет данных"
    return "%d %s" % (round(v), plural(v, "процент", "процента", "процентов"))


def for_speech(text: str, limit: int = 1000) -> str:
    """Ответ модели — в речь: без разметки и смайликов, не длиннее лимита Алисы (1024 знака)."""
    t = re.sub(r"[*_#`>|]+", "", text)
    t = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", t)
    t = re.sub(r"\(симуляция:[^)]*\)", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        t = cut[:max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? ")) + 1] or cut
    return t


MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря")


def tts(text: str) -> str:
    """Как произнести: единицы словами, точка в дробях — запятая (иначе Алиса читает «точка»)."""
    t = re.sub(r"(\d)\.(\d)", r"\1,\2", text)
    for a, b in (("°C", " градусов"), ("°", " градусов"), ("моль/м²", " моль на метр"), ("%", " процентов"),
                 ("ppm", " пэ пэ эм"), ("Вт", " ватт"), ("мл", " миллилитров"), ("см", " сантиметров")):
        t = re.sub(r"(?<=\d)\s*" + re.escape(a) + r"(?![а-яА-Я])", b, t)
    return t


def date_ru(dt) -> str:
    return "%d %s" % (dt.day, MONTHS[dt.month - 1])


def _norm(s: str) -> str:
    return " " + re.sub(r"[^\w ]+", " ", (s or "").lower().replace("ё", "е")) + " "


def _has(s: str, *words) -> bool:
    return any(w in s for w in words)


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Alice:
    def __init__(self, gh, cfg: dict, directory: Optional[str] = None, persist: bool = True):
        self.gh = gh
        self.cfg = cfg
        self.dir = directory or os.path.join(ROOT, "data")
        self.lock = threading.Lock()
        self.pin = None                  # (код, до какого времени)
        self.pending = {}                # пользователь → {"holder": {...}} или {"job": id}
        self.last = {"dialog": None, "home": None, "notify": None, "notify_error": None}
        self.sent = {}                   # что последним отправили в «Дом с Алисой»
        self.sent_t = 0.0
        self.persist = persist           # в симуляторе секреты живут только в памяти
        self.data = self._load()
        if persist and not os.path.exists(self.path):
            self._save()                 # секретный адрес не должен меняться после перезапуска

    # ---------- хранение: секретный адрес, токены ----------
    @property
    def path(self) -> str:
        return os.path.join(self.dir, "alice.json")

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        d.setdefault("secret", secrets.token_urlsafe(18))
        d.setdefault("client_secret", secrets.token_urlsafe(24))
        d.setdefault("access", {})       # хеш токена → до какого времени
        d.setdefault("refresh", [])      # хеши токенов обновления
        d.setdefault("codes", {})        # одноразовые коды OAuth → до какого времени
        d.setdefault("users", [])        # кто говорил с навыком-диалогом
        return d

    def _save(self) -> None:
        if not self.persist:
            return
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled"))

    @property
    def linked(self) -> bool:
        return bool(self.data["refresh"])

    def urls(self) -> dict:
        base = (self.cfg.get("public_url") or "").rstrip("/") or "https://<ваш-адрес>"
        return {"dialog": "%s/alice/dialog/%s" % (base, self.data["secret"]),
                "home": base + "/alice/home",
                "authorize": base + "/alice/oauth/authorize",
                "token": base + "/alice/oauth/token"}

    def status(self) -> dict:
        """Для страницы «Настройки» (только в локальной сети): что вставить в консоль Яндекса."""
        return {"enabled": self.enabled, "port": self.cfg.get("port", 8091), "linked": self.linked,
                "urls": self.urls(), "client_id": self.cfg.get("client_id", "helen"),
                "client_secret": self.data["client_secret"],
                "pin": self.pin[0] if self.pin and self.pin[1] > time.time() else None,
                "users": self.data["users"][-5:], "notify": bool(self.cfg.get("skill_id") and self.cfg.get("oauth_token")),
                "last": self.last}

    def new_pin(self) -> str:
        code = "%06d" % secrets.randbelow(10 ** 6)
        self.pin = (code, time.time() + PIN_TTL_S)
        return code

    def unlink(self) -> None:
        with self.lock:
            self.data["access"], self.data["refresh"], self.data["codes"] = {}, [], {}
            self._save()

    # ---------- OAuth: привязка «Дома с Алисой» к теплице ----------
    def authorize_page(self, q: dict, error: str = "") -> str:
        hidden = "".join('<input type="hidden" name="%s" value="%s">' % (html.escape(k), html.escape(v))
                         for k, v in q.items() if k in ("client_id", "redirect_uri", "state", "scope", "response_type"))
        err = '<p style="color:#b3261e">%s</p>' % html.escape(error) if error else ""
        return ("""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>H.E.L.E.N. — привязка к Алисе</title>
<body style="font-family:system-ui;background:#f6f1e8;color:#1d3a2a;max-width:420px;margin:40px auto;padding:0 16px">
<h2>H.E.L.E.N.</h2><p>Подключить теплицу к «Дому с Алисой». Откройте HELEN → «Настройки» → «Алиса» → «Код привязки»
и введите шесть цифр.</p>%s
<form method="post">%s<input name="pin" inputmode="numeric" autocomplete="one-time-code" maxlength="6"
 style="font-size:28px;width:180px;letter-spacing:6px;padding:8px" autofocus>
<p><button style="font-size:18px;padding:10px 20px">Подключить</button></p></form></body></html>""" % (err, hidden))

    def authorize(self, form: dict):
        """Проверить код с экрана и вернуть адрес, куда отправить браузер (или текст ошибки)."""
        redirect = form.get("redirect_uri", "")
        host = urllib.parse.urlparse(redirect).hostname or ""
        if form.get("client_id") != self.cfg.get("client_id", "helen"):
            return None, "Неизвестное приложение"
        if not redirect.startswith("https://") or host not in REDIRECT_HOSTS:
            return None, "Привязка возможна только к Яндексу"
        pin = (form.get("pin") or "").strip()
        if not self.pin or self.pin[1] < time.time() or not secrets.compare_digest(pin, self.pin[0]):
            return None, "Код не подошёл или устарел — получите новый в «Настройках»"
        self.pin = None                                  # код одноразовый
        code = secrets.token_urlsafe(24)
        with self.lock:
            self.data["codes"][_h(code)] = time.time() + 600
            self._save()
        sep = "&" if "?" in redirect else "?"
        return redirect + sep + urllib.parse.urlencode({"code": code, "state": form.get("state", ""),
                                                        "client_id": form.get("client_id")}), None

    def token(self, form: dict, basic: Optional[tuple] = None):
        cid, csec = basic or (form.get("client_id"), form.get("client_secret"))
        if cid != self.cfg.get("client_id", "helen") or not secrets.compare_digest(str(csec or ""), self.data["client_secret"]):
            return 401, {"error": "invalid_client"}
        now = time.time()
        with self.lock:
            g = form.get("grant_type")
            if g == "authorization_code":
                exp = self.data["codes"].pop(_h(form.get("code", "")), 0)
                if exp < now:
                    self._save()
                    return 400, {"error": "invalid_grant"}
            elif g == "refresh_token":
                if _h(form.get("refresh_token", "")) not in self.data["refresh"]:
                    return 400, {"error": "invalid_grant"}
                self.data["refresh"].remove(_h(form["refresh_token"]))
            else:
                return 400, {"error": "unsupported_grant_type"}
            access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            self.data["access"] = {k: v for k, v in self.data["access"].items() if v > now}
            self.data["access"][_h(access)] = now + TOKEN_TTL_S
            self.data["refresh"] = (self.data["refresh"] + [_h(refresh)])[-4:]
            self._save()
        return 200, {"access_token": access, "token_type": "bearer", "expires_in": TOKEN_TTL_S,
                     "refresh_token": refresh}

    def check_bearer(self, header: str) -> bool:
        tok = (header or "").split(" ", 1)[-1].strip()
        return bool(tok) and self.data["access"].get(_h(tok), 0) > time.time()

    # ---------- «Дом с Алисой»: теплица как устройства ----------
    def _snapshot(self):
        with self.gh.lock:
            r = self.gh.hw.read()
            return r, self.gh.cmd, dict(self.gh.overrides)

    def devices(self) -> list:
        allow = set(self.cfg.get("voice_devices") or [])
        room = self.cfg.get("room", "Теплица")
        f = lambda inst, unit: {"type": "devices.properties.float", "retrievable": True, "reportable": True,
                                "parameters": {"instance": inst, "unit": unit}}
        onoff = {"type": "devices.capabilities.on_off", "retrievable": True, "reportable": True}
        ds = [{"id": "climate", "name": "Теплица", "room": room, "type": "devices.types.sensor.climate",
               "description": "Воздух в теплице",
               "properties": [f("temperature", "unit.temperature.celsius"), f("humidity", "unit.percent"),
                              f("co2_level", "unit.ppm")], "capabilities": []},
              {"id": "soil", "name": "Почва", "room": room, "type": "devices.types.sensor.climate",
               "description": "Датчик почвы на грядке",
               "properties": [f("humidity", "unit.percent"), f("temperature", "unit.temperature.celsius")],
               "capabilities": []},
              {"id": "tank", "name": "Бак", "room": room, "type": "devices.types.sensor",
               "description": "Вода для полива", "properties": [f("water_level", "unit.percent")], "capabilities": []}]
        if "light" in allow:
            ds.append({"id": "light", "name": "Свет", "room": room, "type": "devices.types.light",
                       "description": "Фитолампа", "capabilities": [onoff], "properties": []})
        if "fan" in allow:
            ds.append({"id": "fan", "name": "Вентилятор", "room": room, "type": "devices.types.ventilation.fan",
                       "capabilities": [onoff], "properties": []})
        if "window" in allow:
            ds.append({"id": "window", "name": "Крышка", "room": room, "type": "devices.types.openable",
                       "description": "Откидная крышка (форточка)",
                       "capabilities": [onoff, {"type": "devices.capabilities.range", "retrievable": True, "reportable": True,
                                                "parameters": {"instance": "open", "unit": "unit.percent",
                                                               "range": {"min": 0, "max": 100, "precision": 10}}}],
                       "properties": []})
        if "pump" in allow:
            ds.append({"id": "pump", "name": "Полив", "room": room, "type": "devices.types.openable.valve",
                       "description": "Насос: включается на %d с и выключается сам" % self.cfg.get("pump_seconds", 20),
                       "capabilities": [onoff], "properties": []})
        for d in ds:
            d["device_info"] = {"manufacturer": "H.E.L.E.N.", "model": "HELEN"}
        return ds

    def device_state(self, did: str) -> Optional[dict]:
        r, c, _ = self._snapshot()
        fs = lambda inst, v: {"type": "devices.properties.float", "state": {"instance": inst, "value": round(float(v), 1)}}
        oo = lambda v: {"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": bool(v)}}
        if did == "climate":
            return {"id": did, "properties": [fs("temperature", r.air_temp), fs("humidity", r.air_rh), fs("co2_level", r.co2)],
                    "capabilities": []}
        if did == "soil":
            return {"id": did, "properties": [fs("humidity", r.soil_moisture), fs("temperature", r.soil_temp)], "capabilities": []}
        if did == "tank":
            return {"id": did, "properties": [fs("water_level", r.tank_level)], "capabilities": []}
        if did == "light":
            return {"id": did, "capabilities": [oo(c.led > 0)], "properties": []}
        if did == "fan":
            return {"id": did, "capabilities": [oo(c.fan)], "properties": []}
        if did == "window":
            return {"id": did, "properties": [], "capabilities": [
                oo(c.window > 0), {"type": "devices.capabilities.range", "state": {"instance": "open", "value": round(c.window)}}]}
        if did == "pump":
            return {"id": did, "capabilities": [oo(c.pump)], "properties": []}
        return None

    def act(self, did: str, cap: dict) -> dict:
        """Команда из «Дома с Алисой». Ручное управление на время: потом HELEN снова решает сама;
        независимый защитный слой (safety.py) работает поверх любых команд."""
        if did not in {d["id"] for d in self.devices()} or did in ("climate", "soil", "tank"):
            return {"status": "ERROR", "error_code": "DEVICE_NOT_FOUND" if did not in ("climate", "soil", "tank") else "INVALID_ACTION"}
        st = cap.get("state") or {}
        minutes = float(self.cfg.get("override_min", 60))
        v = st.get("value")
        if did == "light":
            self.gh.override("led", 100.0 if v else 0.0, minutes)
        elif did == "fan":
            self.gh.override("fan", bool(v), minutes)
        elif did == "window":
            pos = float(v) if st.get("instance") == "open" else (100.0 if v else 0.0)
            self.gh.override("window", max(0.0, min(100.0, pos)), minutes)
        elif did == "pump":
            if v:
                self.gh.override("pump", True, self.cfg.get("pump_seconds", 20) / 60.0)
            else:
                self.gh.override("pump", False, minutes)
        return {"status": "DONE"}

    def home(self, method: str, path: str, auth: str, rid: str, body: dict):
        """Протокол провайдера умного дома Яндекса: /v1.0, /user/devices, /query, /action, /unlink."""
        self.last["home"] = time.time()
        sub = path[len("/alice/home"):] or "/"
        if sub.rstrip("/") == "/v1.0" and method in ("HEAD", "GET"):
            return 200, None
        if not self.check_bearer(auth):
            return 401, {"error": "unauthorized"}
        if sub == "/v1.0/user/unlink" and method == "POST":
            self.unlink()
            return 200, {"request_id": rid}
        if sub == "/v1.0/user/devices" and method == "GET":
            return 200, {"request_id": rid, "payload": {"user_id": USER_ID, "devices": self.devices()}}
        if sub == "/v1.0/user/devices/query" and method == "POST":
            out = []
            for d in (body.get("payload") or body).get("devices", []):
                s = self.device_state(d.get("id"))
                out.append(s or {"id": d.get("id"), "error_code": "DEVICE_NOT_FOUND"})
            return 200, {"request_id": rid, "payload": {"devices": out}}
        if sub == "/v1.0/user/devices/action" and method == "POST":
            out = []
            for d in (body.get("payload") or {}).get("devices", []):
                caps = []
                for cap in d.get("capabilities", []):
                    try:
                        res = self.act(d.get("id"), cap)
                    except (ValueError, TypeError):
                        res = {"status": "ERROR", "error_code": "INVALID_VALUE"}
                    caps.append({"type": cap.get("type"), "state": {"instance": (cap.get("state") or {}).get("instance"),
                                                                     "action_result": res}})
                out.append({"id": d.get("id"), "capabilities": caps})
            return 200, {"request_id": rid, "payload": {"devices": out}}
        return 404, {"error": "not found"}

    # ---------- уведомления: показания сами появляются в «Доме с Алисой» ----------
    def notify_once(self, now: Optional[float] = None, post=None) -> bool:
        """Отправить показания, если они заметно изменились или давно не отправлялись. True — отправлено."""
        skill, token = self.cfg.get("skill_id"), self.cfg.get("oauth_token")
        if not (self.enabled and self.linked and skill and token):
            return False
        now = now or time.time()
        r, _, _ = self._snapshot()
        cur = {"t": r.air_temp, "rh": r.air_rh, "co2": r.co2, "soil": r.soil_moisture, "tank": r.tank_level}
        prev = self.sent
        big = (not prev or abs(cur["t"] - prev["t"]) >= 0.5 or abs(cur["rh"] - prev["rh"]) >= 3
               or abs(cur["co2"] - prev["co2"]) >= 50 or abs(cur["soil"] - prev["soil"]) >= 2
               or abs(cur["tank"] - prev["tank"]) >= 5)
        if not big and now - self.sent_t < NOTIFY_EVERY_S:
            return False
        devs = [self.device_state(i) for i in ("climate", "soil", "tank")]
        body = {"ts": round(now, 1), "payload": {"user_id": USER_ID, "devices": devs}}
        req = urllib.request.Request(CALLBACK_URL % skill, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": "OAuth " + token, "Content-Type": "application/json"})
        try:
            (post or (lambda q: urllib.request.urlopen(q, timeout=5).read()))(req)
        except Exception as e:           # нет интернета — попробуем в следующий раз
            self.last["notify_error"] = str(e)[:200]
            return False
        self.sent, self.sent_t = cur, now
        self.last["notify"], self.last["notify_error"] = now, None
        return True

    def notify_loop(self) -> None:
        while True:
            try:
                self.notify_once()
            except Exception as e:
                self.last["notify_error"] = str(e)[:200]
            time.sleep(30)

    # ---------- навык-диалог «HELEN» ----------
    def _say(self, text: str, tts: Optional[str] = None, end: bool = False, state: Optional[dict] = None,
             buttons=None) -> dict:
        r = {"response": {"text": text[:1024], "tts": (tts or globals()["tts"](text))[:1024], "end_session": end},
             "version": "1.0"}
        if buttons:
            r["response"]["buttons"] = [{"title": b, "hide": True} for b in buttons]
        if state is not None:
            r["session_state"] = state
        return r

    def status_speech(self) -> str:
        s = self.gh.state()
        g, r = s.get("grow") or {}, s.get("readings") or {}
        parts = []
        if g.get("active"):
            day = int(g.get("day", 0)) + 1
            parts.append("%s, %s, %d-й день." % (g["crop"]["name"]["ru"], g["stage"]["name"]["ru"].lower(), day))
        else:
            parts.append("Культура не выбрана.")
        parts.append("В теплице %s, влажность %s, почва %s." % (deg(r.get("air_temp")), pct(r.get("air_rh")),
                                                              pct(r.get("soil_moisture"))))
        if r.get("outdoor_temp") is not None:
            parts.append("На улице %s." % deg(r["outdoor_temp"]))
        alerts = [a["ru"] for a in (s.get("ai") or {}).get("alerts", []) if a.get("sev") in ("warn", "alert")]
        parts.append(("Внимание: " + "; ".join(alerts[:2]) + ".") if alerts else "Всё в порядке.")
        tasks = [t for t in g.get("tasks", []) if not t["done"] and t["due"] <= s["time"]] if g else []
        if tasks:
            parts.append("Для вас %d %s — спросите «что нужно сделать»." % (len(tasks), plural(len(tasks), "задача", "задачи", "задач")))
        return " ".join(parts)

    def tasks_speech(self) -> str:
        s = self.gh.state()
        g = s.get("grow") or {}
        tasks = [t for t in g.get("tasks", []) if not t["done"] and t["due"] <= s["time"]] if g.get("active") else []
        if not tasks:
            return "Сейчас ничего делать не нужно — я справляюсь сама."
        lines = [for_speech(t["ru"], 300) for t in tasks[:3]]
        if len(lines) > 1:
            lines = ["%s. %s" % (("Первое", "Второе", "Третье")[i], x) for i, x in enumerate(lines)]
        more = " И ещё %d — в приложении." % (len(tasks) - 3) if len(tasks) > 3 else ""
        return "Для вас: " + " ".join(lines) + more

    def _ask_agronomist(self, user: str, q: str) -> dict:
        holder = {}

        def run():
            try:
                holder["res"] = self.gh.chat(q, "ru")
            except Exception as e:
                holder["res"] = {"answer": "Не получилось ответить: %s" % e, "source": "error"}

        th = threading.Thread(target=run, daemon=True)
        th.start()
        th.join(DIALOG_BUDGET_S)
        if "res" in holder:
            res = holder["res"]
            if res.get("queued"):
                self.pending[user] = {"job": res["queued"], "q": q}
                return self._say(for_speech(res["answer"].split("\n\n")[0], 700) +
                                 " Подробнее ответит модель на AI-сервере, когда он проснётся — спросите потом «что ты надумала?».")
            return self._say(for_speech(res.get("answer", "")))
        self.pending[user] = {"holder": holder, "q": q}
        return self._say("Хороший вопрос, думаю над ответом. Спросите через минуту: «что ты надумала?»",
                         buttons=["Что ты надумала?"])

    def _pending_answer(self, user: str) -> dict:
        p = self.pending.get(user)
        if not p:
            return self._say("Я пока ни над чем не думаю. Задайте вопрос — например, «почему желтеют листья?»")
        if "holder" in p:
            if "res" not in p["holder"]:
                return self._say("Ещё думаю. Спросите чуть позже.")
            self.pending.pop(user, None)
            return self._say(for_speech(p["holder"]["res"].get("answer", "")))
        with self.gh.lock:
            done = {j["id"]: j for j in self.gh.jobs.done("question", 20)}
        j = done.get(p["job"])
        if not j:
            return self._say("AI-сервер ещё не ответил на вопрос «%s». Спросите позже." % p["q"][:80])
        self.pending.pop(user, None)
        return self._say(for_speech(j["result"].get("answer", "")))

    def _do(self, act: str) -> str:
        m = float(self.cfg.get("override_min", 60))
        allow = set(self.cfg.get("voice_devices") or [])
        dev = {"light_on": "light", "light_off": "light", "fan_on": "fan", "fan_off": "fan", "open": "window",
               "close": "window", "water": "pump"}.get(act)
        if dev and dev not in allow:
            return "Это голосом делать нельзя — разрешите в настройках HELEN."
        if act == "light_on":
            self.gh.override("led", 100.0, m)
            return "Включила свет на %d минут, потом снова решаю сама." % m
        if act == "light_off":
            self.gh.override("led", 0.0, m)
            return "Выключила свет на %d минут." % m
        if act == "fan_on":
            self.gh.override("fan", True, m)
            return "Включила вентилятор на %d минут." % m
        if act == "fan_off":
            self.gh.override("fan", False, m)
            return "Выключила вентилятор на %d минут." % m
        if act == "open":
            self.gh.override("window", 100.0, m)
            return "Открываю крышку на %d минут." % m
        if act == "close":
            self.gh.override("window", 0.0, m)
            return "Закрываю крышку."
        if act == "water":
            sec = self.cfg.get("pump_seconds", 20)
            self.gh.override("pump", True, sec / 60.0)
            return "Поливаю %d %s." % (sec, plural(sec, "секунду", "секунды", "секунд"))
        if act == "auto":
            with self.gh.lock:
                self.gh.overrides.clear()
            return "Вернула всё в автоматический режим."
        if act in ("survey", "park"):
            if not self.gh.robot.enabled:
                return "Робот не подключён."
            r = self.gh.robot_cmd({"action": "task", "kind": act})
            if not r["ok"]:
                return "Робот не может: %s." % for_speech(r["task"].get("reason") or "правила не разрешают", 200)
            return "Робот поехал на обход." if act == "survey" else "Робот едет на парковку."
        if act == "robot_stop":
            self.gh.robot_cmd({"action": "stop"})
            return "Робот остановлен."
        return ""

    CONFIRM = {"water": "Полить грядку? Скажите «да» или «нет».", "open": "Открыть крышку теплицы? Скажите «да» или «нет»."}

    def intent(self, s: str) -> Optional[str]:
        on, off = _has(s, " включи", " зажги", " вруби"), _has(s, " выключи", " погаси", " отключи")
        if _has(s, " робот"):
            if _has(s, " стоп ", " останов", " замри"):
                return "robot_stop"
            if _has(s, " домой", " парк"):
                return "park"
            if _has(s, " обход", " осмотр", " объезд", " посмотри", " проверь"):
                return "survey"
        if _has(s, " свет", " ламп", " досветк"):
            if on:
                return "light_on"
            if off:
                return "light_off"
        if _has(s, " вентилятор", " обдув"):
            if on:
                return "fan_on"
            if off:
                return "fan_off"
        if _has(s, " проветри", " открой"):
            return "open"
        if _has(s, " закрой"):
            return "close"
        if _has(s, " полей ", " полить ", " полейте ", " включи полив", " включи насос"):
            if not _has(s, " нужно ли", " надо ли", " когда "):
                return "water"
        if _has(s, " автомат", " сама решай", " верни как было", " отмени ручн"):
            return "auto"
        if _has(s, " надумала", " придумала", " что ответил", " какой ответ", " ответ готов"):
            return "pending"
        if _has(s, " задач", " что нужно сделать", " что надо сделать", " что мне сделать", " что делать", " чем помочь"):
            return "tasks"
        if _has(s, " что ты умеешь", " помощь", " помоги ", " что можно"):
            return "help"
        if _has(s, " температур", " градус", " тепло ли", " холодно ли", " жарко ли"):
            return "temp"
        if _has(s, " влажност", " сырост"):
            return "rh"
        if _has(s, " почв", " земл", " грунт"):
            return "soil"
        if _has(s, " бак", " воды хватит", " вода в баке"):
            return "tank"
        if _has(s, " углекисл", " co2", " це о два", " со2"):
            return "co2"
        if _has(s, " энерги", " аккумулятор", " заряд", " батаре", " солнечн"):
            return "energy"
        if _has(s, " урожа", " собирать", " стади", " созре"):
            return "harvest"
        if _has(s, " как дела", " как там", " что в теплице", " что с теплиц", " как теплица", " сводк", " отчет",
                " статус", " все ли в порядке", " как растения", " как поживаешь"):
            return "status"
        return None

    def dialog(self, req: dict) -> dict:
        self.last["dialog"] = time.time()
        rq = req.get("request") or {}
        sess = req.get("session") or {}
        user = ((sess.get("user") or {}).get("user_id") or (sess.get("application") or {}).get("application_id")
                or sess.get("user_id") or "anon")
        allowed = self.cfg.get("allowed_users") or []
        if user not in self.data["users"]:
            with self.lock:
                self.data["users"] = (self.data["users"] + [user])[-20:]
                self._save()
        if allowed and user not in allowed:
            return self._say("Эта теплица отвечает только хозяевам.", end=True)
        cmd = (rq.get("command") or "").strip()
        if cmd == "ping":
            return self._say("pong", end=True)
        s = _norm(rq.get("original_utterance") or cmd)
        st = (req.get("state") or {}).get("session") or {}
        if st.get("confirm"):
            if _has(s, " да ", " давай", " подтверждаю", " конечно", " ага "):
                return self._say(self._do(st["confirm"]), state={})
            if _has(s, " нет ", " не надо", " отмена", " не нужно"):
                return self._say("Хорошо, не буду.", state={})
        if not cmd:
            return self._say("Привет! Я HELEN, ваша теплица. Спросите, как дела, что нужно сделать, или задайте вопрос "
                             "агроному.", buttons=["Как дела?", "Что нужно сделать?", "Что ты умеешь?"])
        if _has(s, " хватит", " выход", " пока ", " до свидания", " спасибо "):
            return self._say("Хорошо. Я присмотрю за теплицей.", end=True)
        it = self.intent(s)
        r = self.gh.state()["readings"] if it in ("temp", "rh", "soil", "tank", "co2", "energy") else {}
        if it == "status":
            return self._say(self.status_speech())
        if it == "tasks":
            return self._say(self.tasks_speech())
        if it == "help":
            return self._say("Я расскажу, как дела в теплице, сколько градусов, нужно ли что-то сделать. Могу включить "
                             "свет или вентилятор, проветрить, полить и отправить робота на обход. И отвечу на вопросы "
                             "о растениях — например, «почему желтеют листья?»")
        if it == "temp":
            t = "В теплице %s." % deg(r.get("air_temp"))
            if r.get("outdoor_temp") is not None:
                t += " На улице %s." % deg(r["outdoor_temp"])
            return self._say(t)
        if it == "rh":
            return self._say("Влажность воздуха %s." % pct(r.get("air_rh")))
        if it == "soil":
            return self._say("Влажность почвы %s, температура почвы %s." % (pct(r.get("soil_moisture")), deg(r.get("soil_temp"))))
        if it == "tank":
            return self._say("В баке %s воды." % pct(r.get("tank_level")))
        if it == "co2":
            return self._say("Углекислого газа %d ppm." % round(r.get("co2") or 0))
        if it == "energy":
            return self._say("Аккумулятор заряжен на %s, солнце даёт %d %s." % (
                pct(r.get("battery_soc")), round(r.get("pv_w") or 0), plural(r.get("pv_w") or 0, "ватт", "ватта", "ватт")))
        if it == "harvest":
            g = self.gh.state().get("grow") or {}
            if not g.get("active"):
                return self._say("Сейчас ничего не растёт. Выберите культуру в приложении HELEN.")
            if g["stage"].get("harvest"):
                return self._say("Идёт сбор урожая — можно собирать.")
            hs = (g.get("forecast") or {}).get("harvest_start")
            if hs:
                from .engine import local
                return self._say("Стадия — %s. Урожай примерно с %s." % (g["stage"]["name"]["ru"].lower(),
                                                                         date_ru(local(hs))))
            return self._say("Стадия — %s." % g["stage"]["name"]["ru"].lower())
        if it == "pending":
            return self._pending_answer(user)
        if it in self.CONFIRM and self.cfg.get("confirm", True):
            allow = set(self.cfg.get("voice_devices") or [])
            if {"water": "pump", "open": "window"}[it] not in allow:
                return self._say("Это голосом делать нельзя — разрешите в настройках HELEN.")
            return self._say(self.CONFIRM[it], state={"confirm": it}, buttons=["Да", "Нет"])
        if it:
            return self._say(self._do(it))
        return self._ask_agronomist(user, rq.get("original_utterance") or cmd)


def make_alice_handler(alice: Alice):
    class A(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, obj=None, ctype="application/json; charset=utf-8", extra=None):
            body = b"" if obj is None else (obj.encode() if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False).encode())
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _raw(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(min(n, 65536)) if n else b""

        def _basic(self):
            h = self.headers.get("Authorization") or ""
            if h.lower().startswith("basic "):
                import base64
                try:
                    a, b = base64.b64decode(h[6:]).decode().split(":", 1)
                    return urllib.parse.unquote(a), urllib.parse.unquote(b)
                except (ValueError, UnicodeDecodeError):
                    return None
            return None

        def _route(self, method: str):
            u = urllib.parse.urlparse(self.path)
            if not alice.enabled:
                return self._send(404, {"error": "voice disabled"})
            raw = self._raw() if method == "POST" else b""
            if u.path.startswith("/alice/dialog/") and method == "POST":
                if not secrets.compare_digest(u.path.rsplit("/", 1)[-1], alice.data["secret"]):
                    return self._send(404, {"error": "not found"})
                try:
                    req = json.loads(raw or b"{}")
                except ValueError:
                    return self._send(400, {"error": "bad json"})
                return self._send(200, alice.dialog(req))
            if u.path.startswith("/alice/home"):
                try:
                    body = json.loads(raw or b"{}") if raw else {}
                except ValueError:
                    return self._send(400, {"error": "bad json"})
                code, obj = alice.home(method, u.path, self.headers.get("Authorization", ""),
                                       self.headers.get("X-Request-Id", ""), body)
                return self._send(code, obj)
            if u.path == "/alice/oauth/authorize":
                if method == "GET":
                    q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                    return self._send(200, alice.authorize_page(q), "text/html; charset=utf-8")
                form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
                url, err = alice.authorize(form)
                if err:
                    return self._send(200, alice.authorize_page(form, err), "text/html; charset=utf-8")
                return self._send(302, "", "text/plain", {"Location": url})
            if u.path == "/alice/oauth/token" and method == "POST":
                if (self.headers.get("Content-Type") or "").startswith("application/json"):
                    try:
                        form = {k: str(v) for k, v in json.loads(raw or b"{}").items()}
                    except (ValueError, AttributeError):
                        return self._send(400, {"error": "invalid_request"})
                else:
                    form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
                code, obj = alice.token(form, self._basic())
                return self._send(code, obj)
            return self._send(404, {"error": "not found"})

        def do_GET(self):
            self._route("GET")

        def do_HEAD(self):
            self._route("HEAD")

        def do_POST(self):
            self._route("POST")

    return A

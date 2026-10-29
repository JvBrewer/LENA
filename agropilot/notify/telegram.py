"""Telegram-бот AgroPilot: теплица сама пишет хозяину и отвечает на вопросы.

Что присылает:
  • новые задачи — с кнопкой «✅ Готово» (нажали — задача закрыта в AgroPilot);
  • тревоги AI-агронома и защитного слоя, а потом — что всё вернулось в норму;
  • смену стадии, начало сбора урожая, окончание цикла;
  • утреннюю сводку и ежедневный отчёт AI;
  • отложенные ответы Qwen, когда AI-сервер проснулся.
Что понимает:
  /status — как дела сейчас; /tasks — открытые задачи; /photo — последний снимок камеры;
  любой другой текст — вопрос агроному (тот же, что в чате веб-интерфейса).

Безопасность: команды выполняются только из чатов, перечисленных в telegram.chat_ids.
Незнакомому чату бот сообщает только его номер — чтобы хозяин мог добавить себя в настройки.
Без интернета сообщения копятся в очереди и уходят, когда связь появится.
Только стандартная библиотека Python.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from datetime import datetime
from typing import Dict, List, Optional

from ..engine import local

HELP = {
    "ru": ("Я — AgroPilot, ваша теплица.\n"
           "/status — как дела сейчас\n/tasks — что нужно сделать\n/photo — снимок с камеры\n"
           "Или просто напишите вопрос — отвечу как агроном."),
    "en": ("I am AgroPilot, your greenhouse.\n"
           "/status — current state\n/tasks — to-do list\n/photo — camera snapshot\n"
           "Or just type a question — I'll answer as an agronomist."),
}
ALERT_COOLDOWN_S = 6 * 3600     # одно и то же предупреждение — не чаще раза в 6 часов


def _fmt(v, d=1, unit=""):
    return "—" if v is None else ("%.*f%s" % (d, v, unit))


class TelegramBot:
    def __init__(self, cfg: dict, gh):
        tg = cfg.get("telegram") or {}
        self.gh = gh
        self.token = os.environ.get(tg.get("token_env", "AGROPILOT_TG_TOKEN"), "") or tg.get("token", "")
        self.enabled = bool(tg.get("enabled")) and bool(self.token)
        self.chat_ids = {int(c) for c in tg.get("chat_ids") or []}
        self.api = tg.get("api_base", "https://api.telegram.org").rstrip("/")
        self.lang = tg.get("lang", "ru")
        self.morning_hour = int(tg.get("morning_hour", 8))
        self.quiet = tg.get("quiet_hours", [23, 7])       # ночью — только срочные тревоги
        self.poll_timeout = int(tg.get("poll_timeout_s", 25))
        self.offset = 0
        self.outbox: deque = deque(maxlen=100)
        self.sent_tasks: set = set()
        self.alerts: Dict[str, float] = {}               # код → когда отправили
        self.alert_text: Dict[str, str] = {}
        self.stage_id: Optional[str] = None
        self.finished = False
        self.harvest_told = False
        self.last_report_t = 0.0
        self.pending_q: Dict[int, int] = {}              # номер вопроса в очереди → чат
        self.morning_done_day = None
        self.safety_alarm = None
        self.first = True
        self.stop_ev = threading.Event()
        self.seen_chats: Dict[int, dict] = {}            # кто писал боту — для мастера подключения
        self.last_error: Optional[str] = None

    # ---------- Telegram API ----------
    def call(self, method: str, payload: dict, timeout: float = 15):
        url = "%s/bot%s/%s" % (self.api, self.token, method)
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                res = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:          # Telegram ответил ошибкой (неверный токен и т. п.)
            try:
                res = json.loads(e.read().decode())
            except ValueError:
                raise RuntimeError("HTTP %d" % e.code)
        if not res.get("ok"):
            raise RuntimeError(res.get("description", "telegram error"))
        return res.get("result")

    def send_photo(self, chat_id: int, path: str, caption: str = "") -> None:
        boundary = uuid.uuid4().hex
        with open(path, "rb") as f:
            img = f.read()
        parts = []
        for k, v in (("chat_id", str(chat_id)), ("caption", caption)):
            parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode())
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"%s\"\r\n"
                      "Content-Type: image/jpeg\r\n\r\n" % (boundary, os.path.basename(path))).encode() + img + b"\r\n")
        parts.append(("--%s--\r\n" % boundary).encode())
        req = urllib.request.Request("%s/bot%s/sendPhoto" % (self.api, self.token), data=b"".join(parts),
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()

    def send(self, text: str, chat_id: Optional[int] = None, buttons: Optional[List[List[dict]]] = None,
             urgent: bool = False) -> None:
        """В очередь; уйдёт сразу, если есть связь. chat_id=None — всем хозяевам."""
        for cid in ([chat_id] if chat_id is not None else sorted(self.chat_ids)):
            msg = {"chat_id": cid, "text": text[:4000], "disable_web_page_preview": True}
            if buttons:
                msg["reply_markup"] = {"inline_keyboard": buttons}
            self.outbox.append((msg, urgent))
        self.flush()

    def quiet_now(self, t: float) -> bool:
        h = local(t).hour
        a, b = self.quiet
        return (h >= a or h < b) if a > b else (a <= h < b)

    def flush(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        held = []
        while self.outbox:
            msg, urgent = self.outbox[0]
            if not urgent and self.quiet_now(now):
                held.append(self.outbox.popleft())       # ночью несрочное подождёт утра
                continue
            try:
                self.call("sendMessage", msg)
                self.outbox.popleft()
            except (urllib.error.URLError, OSError, RuntimeError, ValueError):
                break                                    # нет связи — попробуем позже
        for item in reversed(held):
            self.outbox.appendleft(item)

    # ---------- тексты ----------
    def t(self, ru: str, en: str) -> str:
        return ru if self.lang == "ru" else en

    def status_text(self, s: dict) -> str:
        g, r, e = s.get("grow") or {}, s.get("readings") or {}, s.get("energy") or {}
        L = self.lang
        lines = []
        if g.get("active") or g.get("finished"):
            crop = g["crop"]
            lines.append("%s %s — %s, %s %.0f" % (crop.get("icon", "🌿"), crop["name"][L], g["stage"]["name"][L],
                                                  self.t("день", "day"), g.get("day", 0)))
            hs = (g.get("forecast") or {}).get("harvest_start")
            if hs and not g["stage"].get("harvest"):
                lines.append(self.t("🧺 Сбор урожая — примерно с ", "🧺 Harvest from about ") + local(hs).strftime("%d.%m"))
            elif g["stage"].get("harvest"):
                lines.append(self.t("🧺 Идёт сбор урожая", "🧺 Harvest in progress"))
        else:
            lines.append(self.t("Культура не выбрана", "No crop selected"))
        lines.append(self.t("🌡 Воздух %s, влажность %s, почва %s" % (_fmt(r.get("air_temp"), 1, "°C"), _fmt(r.get("air_rh"), 0, "%"),
                                                                    _fmt(r.get("soil_moisture"), 0, "%")),
                            "🌡 Air %s, humidity %s, soil %s" % (_fmt(r.get("air_temp"), 1, "°C"), _fmt(r.get("air_rh"), 0, "%"),
                                                                _fmt(r.get("soil_moisture"), 0, "%"))))
        if r.get("outdoor_temp") is not None:
            lines.append(self.t("🌤 Снаружи ", "🌤 Outside ") + _fmt(r["outdoor_temp"], 1, "°C"))
        modes = {"surplus": ("избыток", "surplus"), "normal": ("норма", "normal"), "saving": ("экономия", "saving"),
                 "critical": ("критический", "critical")}
        m = modes.get(e.get("mode"), (e.get("mode"), e.get("mode")))
        lines.append(self.t("🔋 АКБ %s, режим: %s" % (_fmt(r.get("battery_soc"), 0, "%"), m[0]),
                            "🔋 Battery %s, mode: %s" % (_fmt(r.get("battery_soc"), 0, "%"), m[1])))
        alerts = [a[L] for a in (s.get("ai") or {}).get("alerts", []) if a.get("sev") in ("warn", "alert")]
        if alerts:
            lines.append("⚠️ " + "; ".join(alerts[:3]))
        open_tasks = [t for t in g.get("tasks", []) if not t["done"]] if g else []
        if open_tasks:
            lines.append(self.t("📝 Открытых задач: %d — /tasks" % len(open_tasks), "📝 Open tasks: %d — /tasks" % len(open_tasks)))
        return "\n".join(lines)

    def task_message(self, t: dict):
        text = ("❗ " if t.get("priority") == "high" else "📝 ") + t[self.lang]
        return text, [[{"text": self.t("✅ Готово", "✅ Done"), "callback_data": "done:%d" % t["id"]}]]

    # ---------- слежение за теплицей ----------
    def watch(self, s: dict) -> None:
        """Сравнить состояние с прошлым и рассказать о новом."""
        now = s.get("time") or time.time()
        g = s.get("grow") or {}
        L = self.lang
        first, self.first = self.first, False
        # задачи
        for t in g.get("tasks", []) if g.get("active") else []:
            if t["done"] or t["due"] > now or t["id"] in self.sent_tasks:
                continue
            self.sent_tasks.add(t["id"])
            text, kb = self.task_message(t)
            self.send(text, buttons=kb, urgent=t.get("priority") == "high")
        # стадии и урожай
        if g.get("active"):
            st = g["stage"]
            if self.stage_id is not None and st["id"] != self.stage_id:
                self.send(self.t("🌱 Новая стадия: ", "🌱 New stage: ") + st["name"][L])
            if st.get("harvest") and not self.harvest_told and not first:
                self.send(self.t("🧺 Начинается сбор урожая!", "🧺 Harvest begins!"))
            self.harvest_told = self.harvest_told or bool(st.get("harvest"))
            self.stage_id = st["id"]
        if g.get("finished") and not self.finished and not first:
            self.send(self.t("🎉 Цикл завершён. ", "🎉 Cycle complete. ") + self.status_text(s))
        self.finished = bool(g.get("finished"))
        # тревоги AI-агронома
        current = {}
        for a in (s.get("ai") or {}).get("alerts", []):
            if a.get("sev") in ("warn", "alert"):
                current[a["code"]] = a
        for code, a in current.items():
            if now - self.alerts.get(code, -1e12) >= ALERT_COOLDOWN_S:
                self.alerts[code] = now
                self.alert_text[code] = a[L]
                self.send(("🚨 " if a["sev"] == "alert" else "⚠️ ") + a[L], urgent=a["sev"] == "alert")
        for code in list(self.alerts):
            if code not in current and code in self.alert_text:
                self.send(self.t("✅ В норме: ", "✅ Back to normal: ") + self.alert_text.pop(code))
                self.alerts.pop(code, None)
        # независимый защитный слой
        saf = s.get("safety")
        alarm = saf.get("alarm") if saf else None
        if alarm and alarm != self.safety_alarm:
            self.send(self.t("🚨 Защитный слой сработал: ", "🚨 Safety layer tripped: ") + str(alarm), urgent=True)
        self.safety_alarm = alarm
        # отчёты AI и отложенные ответы
        for rep in s.get("reports") or []:
            if rep["t"] and rep["t"] > self.last_report_t:
                if self.last_report_t:
                    self.send("📋 " + rep["text"])
                self.last_report_t = rep["t"]
        for ans in s.get("chat_answers") or []:
            cid = self.pending_q.pop(ans["id"], None)
            if cid is not None:
                self.send(self.t("🤖 Подробный ответ Qwen:\n", "🤖 Qwen's detailed answer:\n") + ans.get("answer", ""), chat_id=cid)
        # утренняя сводка
        lt = local(now)
        if lt.hour == self.morning_hour and self.morning_done_day != lt.date() and not first:
            self.morning_done_day = lt.date()
            self.send(self.t("☀️ Доброе утро! ", "☀️ Good morning! ") + self.status_text(s))
        if first:
            self.morning_done_day = lt.date() if lt.hour >= self.morning_hour else None
        self.flush(now)

    # ---------- входящие ----------
    def handle_update(self, u: dict) -> None:
        if "callback_query" in u:
            cq = u["callback_query"]
            cid = cq.get("message", {}).get("chat", {}).get("id")
            data = cq.get("data", "")
            text = self.t("Не получилось", "Failed")
            if cid in self.chat_ids and data.startswith("done:"):
                ok = self.gh.complete_task(int(data[5:]))
                text = self.t("✅ Отмечено", "✅ Marked done") if ok else self.t("Задача уже закрыта", "Already closed")
                if ok and cq.get("message"):
                    try:
                        self.call("editMessageText", {"chat_id": cid, "message_id": cq["message"]["message_id"],
                                                      "text": "✅ " + cq["message"].get("text", "").lstrip("📝❗ ")})
                    except Exception:
                        pass
            try:
                self.call("answerCallbackQuery", {"callback_query_id": cq["id"], "text": text})
            except Exception:
                pass
            return
        msg = u.get("message") or {}
        cid = msg.get("chat", {}).get("id")
        text = (msg.get("text") or "").strip()
        if cid is None or not text:
            return
        self.seen_chats[cid] = {"id": cid, "name": _chat_name(msg.get("chat", {})), "owner": cid in self.chat_ids,
                                "t": time.time()}
        if cid not in self.chat_ids:
            # незнакомцам — ни слова о теплице, только номер чата для настройки
            self.send(self.t("Это частный бот теплицы. Номер вашего чата: %d. Чтобы получать сообщения, "
                             "добавьте его в config.yaml → telegram.chat_ids." % cid,
                             "This is a private greenhouse bot. Your chat id: %d. Add it to "
                             "config.yaml → telegram.chat_ids to receive messages." % cid), chat_id=cid, urgent=True)
            return
        cmd = text.split()[0].split("@")[0].lower()
        if cmd in ("/start", "/help"):
            self.send(HELP[self.lang], chat_id=cid, urgent=True)
        elif cmd == "/status":
            self.send(self.status_text(self.gh.state()), chat_id=cid, urgent=True)
        elif cmd == "/tasks":
            s = self.gh.state()
            tasks = [t for t in (s.get("grow") or {}).get("tasks", []) if not t["done"]]
            if not tasks:
                self.send(self.t("Задач нет — всё сделано 👍", "No tasks — all done 👍"), chat_id=cid, urgent=True)
            for t in tasks[:10]:
                txt, kb = self.task_message(t)
                self.send(txt, chat_id=cid, buttons=kb, urgent=True)
        elif cmd == "/photo":
            path = self.gh.latest_photo()
            if path and os.path.exists(path):
                try:
                    self.send_photo(cid, path, self.t("Снимок камеры", "Camera snapshot"))
                except Exception:
                    self.send(self.t("Не удалось отправить снимок", "Could not send the photo"), chat_id=cid, urgent=True)
            else:
                self.send(self.t("Снимков пока нет", "No photos yet"), chat_id=cid, urgent=True)
        else:
            res = self.gh.chat(text, self.lang)
            if res.get("queued"):
                self.pending_q[res["queued"]] = cid
            self.send(res.get("answer", ""), chat_id=cid, urgent=True)

    def poll_once(self, timeout: Optional[int] = None) -> int:
        ups = self.call("getUpdates", {"offset": self.offset, "timeout": self.poll_timeout if timeout is None else timeout,
                                       "allowed_updates": ["message", "callback_query"]},
                        timeout=(self.poll_timeout if timeout is None else timeout) + 10)
        for u in ups or []:
            self.offset = max(self.offset, u["update_id"] + 1)
            try:
                self.handle_update(u)
            except Exception:
                pass                                     # одно странное сообщение не должно ронять бота
        return len(ups or [])

    # ---------- потоки ----------
    def start(self) -> None:
        if not self.enabled:
            return
        threading.Thread(target=self._poll_loop, daemon=True).start()
        threading.Thread(target=self._watch_loop, daemon=True).start()

    def _poll_loop(self) -> None:
        delay = 5
        while not self.stop_ev.is_set():
            try:
                self.poll_once()
                delay = 5
                self.last_error = None
            except Exception as e:
                self.last_error = str(e)[:200]
                self.stop_ev.wait(delay)                # нет интернета — ждём и пробуем снова
                delay = min(300, delay * 2)

    def _watch_loop(self) -> None:
        while not self.stop_ev.is_set():
            try:
                self.watch(self.gh.state())
            except Exception:
                pass
            self.stop_ev.wait(30)


def _chat_name(chat: dict) -> str:
    name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
    return chat.get("title") or name or ("@" + chat["username"] if chat.get("username") else str(chat.get("id")))


def wizard(gh, step: str, body: dict) -> dict:
    """Мастер подключения Telegram на странице «Настройки».

    check — проверить токен (getMe); chats — кто писал боту; test — отправить пробное сообщение хозяевам.
    Токен можно передать в body (ещё не сохранён) — иначе берётся сохранённый.
    """
    cfg = gh.cfg
    tg = dict(cfg.get("telegram") or {})
    if body.get("token"):
        tg["token"] = str(body["token"]).strip()
        tg["token_env"] = "__none__"
    probe = TelegramBot({"telegram": dict(tg, enabled=True)}, gh)
    if not probe.token:
        return {"ok": False, "error": "Сначала вставьте токен бота от @BotFather"}
    try:
        if step == "check":
            me = probe.call("getMe", {})
            return {"ok": True, "username": me.get("username"), "name": me.get("first_name")}
        if step == "chats":
            bot = gh.bot
            if bot is not None and bot.enabled and bot.token == probe.token:
                chats = list(bot.seen_chats.values())     # бот уже работает и сам видит, кто ему пишет
            else:
                chats = {}
                for u in probe.call("getUpdates", {"timeout": 0, "allowed_updates": ["message"]}) or []:
                    ch = (u.get("message") or {}).get("chat") or {}
                    if ch.get("id") is not None:
                        chats[ch["id"]] = {"id": ch["id"], "name": _chat_name(ch), "owner": ch["id"] in probe.chat_ids}
                chats = list(chats.values())
            return {"ok": True, "chats": chats}
        if step == "test":
            if not probe.chat_ids:
                return {"ok": False, "error": "Добавьте хотя бы один номер чата"}
            for cid in sorted(probe.chat_ids):
                probe.call("sendMessage", {"chat_id": cid, "text": "✅ AgroPilot на связи. Сюда будут приходить задачи и тревоги теплицы."})
            return {"ok": True, "sent": len(probe.chat_ids)}
    except (urllib.error.URLError, OSError) as e:
        return {"ok": False, "error": "Нет связи с Telegram: %s" % getattr(e, "reason", e)}
    except RuntimeError as e:
        msg = str(e)
        if "Unauthorized" in msg:
            msg = "Токен не подошёл — скопируйте его из @BotFather ещё раз целиком"
        return {"ok": False, "error": msg}
    return {"ok": False, "error": "неизвестный шаг"}

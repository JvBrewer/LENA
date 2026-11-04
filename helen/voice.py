"""Свой голосовой помощник HELEN — без Яндекса и без облака, всё дома.

Как устроено:
  спутник (Raspberry Pi с микрофоном и динамиком, deploy/voice-satellite/) слушает слово «Хелен»,
  распознаёт речь сам (Vosk) или на AI-сервере (Whisper, если сервер не спит) и присылает сюда текст;
  здесь HELEN понимает, что от неё хотят, и отвечает текстом — спутник произносит его своим голосом (Piper).

Отсюда же спутник забирает объявления: тревоги и ответы агронома, которые думались долго.
Свой помощник может заговорить первым — Алиса так не умеет.

Вся связь — в домашней сети, как и весь интерфейс HELEN. В интернет ничего не выставляется.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Optional

ALERT_REPEAT_S = 3 * 3600      # одну и ту же тревогу вслух — не чаще, чем раз в 3 часа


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


class Voice:
    def __init__(self, gh, cfg: dict):
        self.gh = gh
        self.cfg = cfg
        self.lock = threading.Lock()
        self.pending = {}                # кто спрашивал → вопрос, над которым думаем
        self.ann = deque(maxlen=50)      # объявления для спутников
        self._id = 0
        self.alerts_said = {}            # код тревоги → когда сказали
        self.last = {"dialog": None, "satellite": None}

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled"))

    def _next_id(self) -> int:
        with self.lock:
            self._id += 1
            return self._id

    def announce_text(self, text: str, kind: str = "info", urgent: bool = False, ref=None) -> dict:
        a = {"id": self._next_id(), "t": time.time(), "kind": kind, "text": text, "tts": tts(text), "urgent": urgent}
        if ref is not None:
            a["ref"] = ref
        with self.lock:
            self.ann.append(a)
        return a

    def quiet(self, hour: int) -> bool:
        a, b = self.cfg.get("quiet_hours") or [23, 7]
        return (a <= hour or hour < b) if a > b else (a <= hour < b)

    def check(self) -> None:
        """Новые тревоги и ответы Qwen, пришедшие после сна сервера, → в объявления."""
        s = self.gh.state()
        now = s.get("time") or time.time()
        from .engine import local
        quiet = self.quiet(local(now).hour)
        if self.cfg.get("speak_alerts", True):
            for a in (s.get("ai") or {}).get("alerts", []):
                if a.get("sev") not in ("warn", "alert") or (quiet and a["sev"] != "alert"):
                    continue
                if now - self.alerts_said.get(a["code"], -1e18) >= ALERT_REPEAT_S:
                    self.alerts_said[a["code"]] = now
                    self.announce_text(("Внимание! " if a["sev"] == "alert" else "") + for_speech(a["ru"], 300),
                                       kind="alert", urgent=a["sev"] == "alert")
        done = {j["id"]: j for j in s.get("chat_answers") or []}
        for user, p in list(self.pending.items()):
            if "job" in p and p["job"] in done:
                self.pending.pop(user, None)
                self.announce_text("Ответ агронома. " + for_speech(done[p["job"]].get("answer", "")), kind="answer",
                                   ref=p["id"])

    def announcements(self, after: int = 0) -> dict:
        self.last["satellite"] = time.time()
        try:
            self.check()
        except Exception:
            pass
        with self.lock:
            items = [a for a in self.ann if a["id"] > after]
            last = self.ann[-1]["id"] if self.ann else after
        return {"items": items, "last": max(last, after)}

    def status(self) -> dict:
        ww = self.cfg.get("wake_words") or ["хелен"]
        if isinstance(ww, str):                          # со страницы «Настройки» — строкой через запятую
            ww = [w.strip().lower() for w in ww.replace(";", ",").split(",") if w.strip()] or ["хелен"]
        return {"enabled": self.enabled, "wake_words": ww, "last": self.last,
                "pending": len(self.pending), "announcements": len(self.ann)}

    def _say(self, text: str, end: bool = False, state=None, listen: bool = False, pending=None) -> dict:
        """Ответ спутнику: что показать, что произнести, ждать ли ответа без слова «Хелен»."""
        r = {"text": text, "tts": tts(text), "state": state if state is not None else {}, "end": end,
             "listen": listen or bool(state)}
        if pending is not None:
            r["pending"] = pending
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
        pid = self._next_id()
        done = threading.Event()

        def run():
            try:
                holder["res"] = self.gh.chat(q, "ru")
            except Exception as e:
                holder["res"] = {"answer": "Не получилось ответить: %s" % e, "source": "error"}
            with self.lock:
                late = holder.get("late")
                done.set()
            if late:                                     # спутник уже сказал «думаю» — договариваем объявлением
                self._finish(user, pid, holder["res"])

        threading.Thread(target=run, daemon=True).start()
        done.wait(float(self.cfg.get("answer_wait_s", 2.5)))
        with self.lock:
            if not done.is_set():
                holder["late"] = True
        if not holder.get("late"):
            return self._answer(user, pid, holder["res"], q)
        self.pending[user] = {"holder": holder, "q": q, "id": pid}
        return self._say("Сейчас подумаю.", pending=pid)

    def _answer(self, user: str, pid: int, res: dict, q: str) -> dict:
        if res.get("queued"):
            self.pending[user] = {"job": res["queued"], "q": q, "id": pid}
            return self._say(for_speech(res["answer"].split("\n\n")[0], 700) +
                             " Подробнее ответит модель на AI-сервере, когда он проснётся, — я скажу сама.",
                             pending=pid)
        return self._say(for_speech(res.get("answer", "")))

    def _finish(self, user: str, pid: int, res: dict) -> None:
        if res.get("queued"):                            # сервер спал: ответ Qwen придёт позже, его найдёт check()
            self.pending[user] = {"job": res["queued"], "q": "", "id": pid}
            return
        self.pending.pop(user, None)
        self.announce_text(for_speech(res.get("answer", "")), kind="answer", ref=pid)

    def _pending_answer(self, user: str) -> dict:
        p = self.pending.get(user)
        if not p:
            last = next((a for a in reversed(self.ann) if a["kind"] == "answer"), None)
            if last:
                return self._say(last["text"])
            return self._say("Я пока ни над чем не думаю. Задайте вопрос — например, «почему желтеют листья?»")
        if "holder" in p:
            return self._say("Ещё думаю. Скажу, как только будет ответ.")
        return self._say("AI-сервер ещё не ответил. Скажу сама, когда он проснётся и ответит.")

    def _do(self, act: str) -> str:
        m = float(self.cfg.get("override_min", 60))
        allow = set(self.cfg.get("voice_devices") or [])
        dev = {"light_on": "light", "light_off": "light", "fan_on": "fan", "fan_off": "fan", "open": "window",
               "close": "window", "water": "pump"}.get(act)
        if dev and dev not in allow:
            return "Это голосом делать нельзя — можно разрешить в настройках HELEN."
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

    CONFIRM = {"water": "Полить грядку? Да или нет?", "open": "Открыть крышку теплицы? Да или нет?"}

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

    def respond(self, text: str, state=None, user: str = "voice") -> dict:
        """Одна реплика человека (уже без слова «Хелен») → ответ HELEN."""
        self.last["dialog"] = time.time()
        cmd = (text or "").strip()
        s = _norm(cmd)
        st = state or {}
        if st.get("confirm"):
            if _has(s, " да ", " давай", " подтверждаю", " конечно", " ага ", " можно "):
                return self._say(self._do(st["confirm"]), state={})
            if _has(s, " нет ", " не надо", " отмена", " не нужно", " стоп "):
                return self._say("Хорошо, не буду.", state={})
        if not cmd:
            return self._say("Слушаю.", listen=True)
        if _has(s, " хватит", " до свидания", " спасибо ", " отбой"):
            return self._say("Пожалуйста. Я присмотрю за теплицей.", end=True)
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
                return self._say("Это голосом делать нельзя — можно разрешить в настройках HELEN.")
            return self._say(self.CONFIRM[it], state={"confirm": it})
        if it:
            return self._say(self._do(it))
        return self._ask_agronomist(user, cmd)


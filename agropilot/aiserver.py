"""Управление AI-сервером (Xeon + V100) как «отложенной нагрузкой» энергосистемы.

Сервер потребляет 100–300 Вт — больше всей теплицы, поэтому он не работает постоянно.
Контроллер будит его по сети (Wake-on-LAN), когда это оправдано энергией и задачами,
и выключает после работы. Решения принимает чистая функция decide(): её легко проверить
тестами и объяснить человеку — каждое решение сопровождается причиной.

Состояния:  off → waking → online ⇄ busy → shutting_down → off
                        ↘ unreachable (не ответил за boot_timeout)
"""
from __future__ import annotations

import json
import os
import socket
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Optional

MSK = timezone(timedelta(hours=3))

STATES = {
    "off":           {"ru": "Спит", "en": "Asleep"},
    "waking":        {"ru": "Просыпается", "en": "Waking up"},
    "online":        {"ru": "Готов", "en": "Ready"},
    "busy":          {"ru": "Работает", "en": "Working"},
    "shutting_down": {"ru": "Выключается", "en": "Shutting down"},
    "unreachable":   {"ru": "Не отвечает", "en": "Unreachable"},
    "disabled":      {"ru": "Не настроен", "en": "Not configured"},
}

DEFAULTS = {
    "enabled": False,
    "host": "",                    # IP сервера
    "mac": "",                     # MAC сетевой карты для Wake-on-LAN
    "broadcast": "255.255.255.255",
    "agent_port": 8099,
    "token_env": "AGROPILOT_AGENT_TOKEN",
    "power_w": {"off": 2, "waking": 140, "online": 95, "busy": 230, "shutting_down": 70, "unreachable": 2},
    "boot_timeout_s": 300,         # не ответил за 5 минут — считаем, что не проснулся
    "boot_s": 90,                  # (симулятор) время загрузки и подъёма модели
    "shutdown_s": 30,
    "max_session_min": 45,         # дольше не держим сервер включённым
    "manual_session_min": 15,      # после ручного пробуждения ждём вопросов хотя бы столько
    "idle_grace_s": 180,           # без задач — выключаем через 3 минуты
    "cooldown_min": 60,            # не будить чаще
    "report_hour": 13,             # ежедневный отчёт — после этого часа, когда обычно максимум солнца
    "min_soc_wake": 60,            # плановое пробуждение только при АКБ не ниже, %
    "max_wait_h": 24,              # задачи не ждут дольше суток, если энергия в норме
}


@dataclass
class Decision:
    action: Optional[str]          # wake | shutdown | None
    ru: str = ""
    en: str = ""


@dataclass
class ServerStatus:
    state: str = "off"
    since: float = 0.0
    session_start: Optional[float] = None
    last_session_end: float = -1e18
    manual_until: float = -1e18
    last_job_t: float = -1e18
    energy_wh_today: float = 0.0
    energy_day: int = -1
    sessions_today: int = 0
    last_reason: dict = field(default_factory=dict)
    gpu: dict = field(default_factory=dict)


def day_key(t: float) -> int:
    return int((t + 3 * 3600) // 86400)


def decide(now: float, st: ServerStatus, c: dict, mode: str, soc: float,
           pending: int, oldest_pending_age_s: float, report_due: bool, manual: bool,
           backlog: Optional[int] = None) -> Decision:
    """Чистое решение «будить / выключать / ничего» с объяснением.

    pending — срочная работа, ради которой стоит будить (вопросы людей);
    backlog — вся работа в очереди, включая «попутную» (фото): она не будит сервер сама,
              но не даёт выключить его, пока не разобрана.
    """
    if backlog is None:
        backlog = pending
    hour = datetime.fromtimestamp(now, MSK).hour
    state = st.state

    if state in ("off", "unreachable"):
        cooldown = now - st.last_session_end < c["cooldown_min"] * 60
        if manual:
            if mode == "critical":
                return Decision(None, "Не бужу AI: заряд АКБ критический, энергия нужна растениям",
                                "Not waking AI: battery critical, energy is reserved for plants")
            if mode == "saving":
                return Decision(None, "Не бужу AI: режим экономии энергии. Отвечает встроенный эксперт",
                                "Not waking AI: energy saving mode. The built-in expert answers")
            return Decision("wake", "Разбудил AI по вашей просьбе", "Woke AI at your request")
        if cooldown:
            return Decision(None)
        if mode == "surplus" and (pending > 0 or report_due):
            return Decision("wake", "Избыток солнечной энергии: бужу AI разобрать %d задач(и)" % max(pending, 1),
                            "Solar surplus: waking AI to process %d job(s)" % max(pending, 1))
        if report_due and hour >= c["report_hour"] and mode in ("normal", "surplus") and soc >= c["min_soc_wake"]:
            return Decision("wake", "Время ежедневного отчёта, АКБ %.0f%%: бужу AI" % soc,
                            "Daily report time, battery %.0f%%: waking AI" % soc)
        if backlog > 0 and oldest_pending_age_s > c["max_wait_h"] * 3600 and mode == "normal" \
                and soc >= c["min_soc_wake"]:
            return Decision("wake", "Задачи ждут больше %d ч: бужу AI" % c["max_wait_h"],
                            "Jobs waiting over %d h: waking AI" % c["max_wait_h"])
        return Decision(None)

    if state in ("online", "busy"):
        if mode in ("saving", "critical"):
            return Decision("shutdown", "Энергии мало (режим «%s»): выключаю AI, задачи подождут в очереди" %
                            ("экономия" if mode == "saving" else "критический"),
                            "Low energy (%s): shutting AI down, jobs stay queued" % mode)
        if st.session_start is not None and now - st.session_start > c["max_session_min"] * 60:
            return Decision("shutdown", "Сеанс AI длится дольше %d мин: выключаю" % c["max_session_min"],
                            "AI session over %d min: shutting down" % c["max_session_min"])
        idle = state == "online" and backlog == 0 and not report_due
        if idle and now >= st.manual_until and now - max(st.last_job_t, st.since) > c["idle_grace_s"]:
            return Decision("shutdown", "Все задачи выполнены: выключаю AI для экономии энергии",
                            "All jobs done: shutting AI down to save energy")
    return Decision(None)


class AIServerManager:
    """Связывает решение decide() с реальным железом (или симуляцией)."""

    def __init__(self, cfg: dict, sim: bool):
        raw = dict(DEFAULTS)
        raw.update(cfg.get("ai_server", {}) or {})
        # YAML без кавычек читает ключ off как логическое False — нормализуем
        pw = {("off" if k is False else str(k)): v for k, v in (raw.get("power_w") or {}).items()}
        raw["power_w"] = dict(DEFAULTS["power_w"], **pw)
        self.c = raw
        self.sim = sim
        self.enabled = bool(raw["enabled"]) and (sim or bool(raw["host"]))
        self.st = ServerStatus(state="off" if self.enabled else "disabled")
        self.token = os.environ.get(raw["token_env"], "")
        self.events = []          # журнал решений: [{t, ru, en}]
        self.manual_request = False
        self._probe_t = -1e18

    # ---------- свойства ----------
    @property
    def ready(self) -> bool:
        return self.st.state in ("online", "busy")

    def power_w(self) -> float:
        return float(self.c["power_w"].get(self.st.state, 0)) if self.enabled else 0.0

    def _set(self, state: str, now: float) -> None:
        if state == self.st.state:
            return
        if state in ("online",) and self.st.session_start is None:
            self.st.session_start = now
            self.st.sessions_today += 1
        if state in ("off", "unreachable") and self.st.session_start is not None:
            self.st.session_start = None
            self.st.last_session_end = now
        self.st.state, self.st.since = state, now

    def log(self, now: float, ru: str, en: str) -> None:
        if ru:
            self.events.append({"t": now, "ru": ru, "en": en})
            self.events = self.events[-50:]
            self.st.last_reason = {"ru": ru, "en": en}

    # ---------- работа с железом ----------
    def send_wol(self) -> None:
        mac = self.c["mac"].replace(":", "").replace("-", "")
        if len(mac) != 12:
            raise ValueError("ai_server.mac задан неверно")
        packet = b"\xff" * 6 + bytes.fromhex(mac) * 16
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.sendto(packet, (self.c["broadcast"], 9))

    def _agent(self, path: str, method: str = "GET", timeout: float = 2.0) -> dict:
        url = "http://%s:%d%s" % (self.c["host"], int(self.c["agent_port"]), path)
        req = urllib.request.Request(url, method=method, data=b"{}" if method == "POST" else None,
                                     headers={"X-Agent-Token": self.token, "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def probe(self, now: float) -> None:
        """Опрос агента на сервере (только для реального железа)."""
        if self.sim or now - self._probe_t < 10:
            return
        self._probe_t = now
        try:
            s = self._agent("/status")
            self.st.gpu = s.get("gpu") or {}
            if s.get("llm_ready"):
                if self.st.state in ("off", "waking", "unreachable"):
                    self._set("online", now)
                    self.log(now, "AI-сервер проснулся, модель готова", "AI server is up, model ready")
            elif self.st.state == "off":
                self._set("waking", now)        # включили вручную кнопкой — модель ещё грузится
        except Exception:
            if self.st.state in ("online", "busy", "shutting_down"):
                self._set("off", now)
                self.log(now, "AI-сервер выключен", "AI server is off")

    # ---------- главный шаг ----------
    def tick(self, now: float, dt: float, mode: str, soc: float, pending: int,
             oldest_pending_age_s: float, report_due: bool, backlog: Optional[int] = None) -> None:
        if not self.enabled:
            return
        dk = day_key(now)
        if dk != self.st.energy_day:
            self.st.energy_day, self.st.energy_wh_today, self.st.sessions_today = dk, 0.0, 0
        self.st.energy_wh_today += self.power_w() * dt / 3600

        self.probe(now)
        state = self.st.state
        # таймеры переходов
        if state == "waking":
            if self.sim and now - self.st.since >= self.c["boot_s"]:
                self._set("online", now)
                self.log(now, "AI-сервер проснулся, модель готова", "AI server is up, model ready")
            elif now - self.st.since > self.c["boot_timeout_s"]:
                self._set("unreachable", now)
                self.log(now, "AI-сервер не проснулся за %d с — проверьте Wake-on-LAN и питание" % self.c["boot_timeout_s"],
                         "AI server did not wake within %d s — check Wake-on-LAN and power" % self.c["boot_timeout_s"])
        elif state == "shutting_down":
            # в симуляторе — по таймеру; на железе probe() увидит, что агент пропал,
            # а если ответ так и не пришёл, через 2 минуты считаем сервер выключенным
            limit = self.c["shutdown_s"] if self.sim else 120
            if now - self.st.since >= limit:
                self._set("off", now)
                self.log(now, "AI-сервер выключен", "AI server is off")

        manual = self.manual_request
        self.manual_request = False
        d = decide(now, self.st, self.c, mode, soc, pending, oldest_pending_age_s, report_due, manual, backlog)
        if d.action == "wake":
            self.wake(now, d, manual)
        elif d.action == "shutdown":
            self.shutdown(now, d)
        elif manual and d.ru:
            self.log(now, d.ru, d.en)

    def wake(self, now: float, d: Decision, manual: bool = False) -> None:
        try:
            if not self.sim:
                self.send_wol()
            self._set("waking", now)
            if manual:
                self.st.manual_until = now + self.c["manual_session_min"] * 60
            self.log(now, d.ru, d.en)
        except Exception as e:
            self.log(now, "Не удалось разбудить AI-сервер: %s" % e, "Failed to wake AI server: %s" % e)

    def shutdown(self, now: float, d: Decision) -> None:
        try:
            if not self.sim:
                self._agent("/shutdown", "POST", timeout=5)
            self._set("shutting_down", now)
            self.log(now, d.ru, d.en)
        except Exception as e:
            self.log(now, "Не удалось выключить AI-сервер: %s" % e, "Failed to shut down AI server: %s" % e)

    def job_started(self, now: float) -> None:
        if self.st.state == "online":
            self._set("busy", now)

    def job_finished(self, now: float) -> None:
        self.st.last_job_t = now
        if self.st.state == "busy":
            self._set("online", now)

    def request_wake(self) -> None:
        self.manual_request = True

    def summary(self) -> dict:
        s = self.st
        return {"enabled": self.enabled, "state": s.state, "state_name": STATES.get(s.state, {}),
                "since": s.since, "power_w": self.power_w(), "energy_wh_today": round(s.energy_wh_today, 1),
                "sessions_today": s.sessions_today, "last_reason": s.last_reason, "gpu": s.gpu,
                "events": self.events[-10:][::-1], "sim": self.sim}

"""Движок выращивания: ведёт культуру по стадиям профиля, выдаёт уставки и задачи."""
from __future__ import annotations

import itertools
import json
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

from .profile import CropProfile, Stage

MSK = timezone(timedelta(hours=3))
_task_ids = itertools.count(1)


def local(t: float) -> datetime:
    return datetime.fromtimestamp(t, MSK)


def day_key(t: float) -> int:
    return int((t + 3 * 3600) // 86400)


@dataclass
class TaskItem:
    id: int
    ru: str
    en: str
    due: float
    source: str = "profile"          # profile | ai | energy
    priority: str = "normal"         # normal | high
    done: bool = False
    done_at: Optional[float] = None
    stage: str = ""
    action: Optional[str] = None     # действие, которое выполнит система по кнопке (refill_tank)


@dataclass
class Setpoints:
    temp_target: float
    temp_day: float
    temp_night: float
    rh_min: float
    rh_max: float
    soil_min: float
    soil_max: float
    light_on: bool
    light_start_h: float
    light_end_h: float
    photoperiod: float
    dli: float
    dli_min: float
    is_day: bool
    heat_stress: float
    cold_stress: float
    co2_max: Optional[float] = None
    kind: str = "plant"
    pollinate: bool = False
    disease_hours: float = 6.0            # сколько часов сырости культура терпит до вспышки болезни

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class EngineState:
    crop_id: Optional[str] = None
    started_at: float = 0.0
    stage_idx: int = 0
    stage_started_at: float = 0.0
    stage_progress: float = 0.0          # эффективные сутки внутри стадии
    total_progress: float = 0.0
    dev_rate_ema: float = 1.0            # средняя скорость развития (1 = оптимум)
    dli_day: int = 0
    dli_sun: float = 0.0
    dli_led: float = 0.0
    dli_history: List[dict] = field(default_factory=list)
    tasks: List[dict] = field(default_factory=list)
    events: List[dict] = field(default_factory=list)
    adjust: Dict[str, float] = field(default_factory=dict)   # поправки AI к уставкам
    finished: bool = False
    harvest_kg: float = 0.0
    waiting_vision_since: Optional[float] = None


class GrowEngine:
    def __init__(self, profiles: Dict[str, CropProfile], state_path: Optional[str] = None):
        self.profiles = profiles
        self.state_path = state_path
        self.s = EngineState()
        self.tasks: List[TaskItem] = []
        self._load()

    # ---------- сохранение ----------
    def _load(self) -> None:
        if self.state_path and os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as f:
                    d = json.load(f)
                if d.get("crop_id") in self.profiles:
                    self.s = EngineState(**d)
                    self.tasks = [TaskItem(**t) for t in self.s.tasks]
                    global _task_ids
                    _task_ids = itertools.count(max([t.id for t in self.tasks] + [0]) + 1)
            except Exception:
                self.s = EngineState()

    def save(self) -> None:
        if not self.state_path:
            return
        self.s.tasks = [asdict(t) for t in self.tasks]
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(asdict(self.s), f, ensure_ascii=False)
        os.replace(tmp, self.state_path)

    # ---------- управление циклом ----------
    @property
    def active(self) -> bool:
        return self.s.crop_id is not None and not self.s.finished

    @property
    def profile(self) -> Optional[CropProfile]:
        return self.profiles.get(self.s.crop_id) if self.s.crop_id else None

    @property
    def stage(self) -> Optional[Stage]:
        p = self.profile
        return p.stages[self.s.stage_idx] if p else None

    def start(self, crop_id: str, now: float) -> None:
        if crop_id not in self.profiles:
            raise KeyError(crop_id)
        self.s = EngineState(crop_id=crop_id, started_at=now, stage_started_at=now,
                             dli_day=day_key(now))
        self.tasks = []
        self.log(now, "start", "Запущен профиль «%s»" % self.profile.name["ru"],
                 "Started profile “%s”" % self.profile.name["en"])
        self._enter_stage(0, now)

    def stop(self, now: float) -> None:
        if self.s.crop_id:
            self.log(now, "stop", "Цикл остановлен вручную", "Cycle stopped manually")
        self.s = EngineState()
        self.tasks = []
        self.save()

    def log(self, now: float, kind: str, ru: str, en: str) -> None:
        self.s.events.append({"t": now, "kind": kind, "ru": ru, "en": en})
        self.s.events = self.s.events[-300:]

    def add_task(self, now: float, ru: str, en: str, source: str = "ai", priority: str = "normal",
                 due: Optional[float] = None, dedupe: bool = True, action: Optional[str] = None) -> Optional[TaskItem]:
        if dedupe:
            for t in self.tasks:
                if not t.done and t.ru == ru:
                    return None
        t = TaskItem(id=next(_task_ids), ru=ru, en=en, due=now if due is None else due,
                     source=source, priority=priority, stage=self.stage.id if self.stage else "",
                     action=action)
        self.tasks.append(t)
        return t

    def complete_task(self, task_id: int, now: float) -> Optional[TaskItem]:
        for t in self.tasks:
            if t.id == task_id and not t.done:
                t.done, t.done_at = True, now
                return t
        return None

    def _enter_stage(self, idx: int, now: float) -> None:
        p = self.profile
        self.s.stage_idx = idx
        self.s.stage_started_at = now
        self.s.stage_progress = 0.0
        self.s.waiting_vision_since = None
        st = p.stages[idx]
        self.log(now, "stage", "Стадия: %s" % st.name["ru"], "Stage: %s" % st.name["en"])
        for t in st.tasks:
            self.add_task(now, t.ru, t.en, source="profile", due=now + t.day * 86400, dedupe=False)
        if idx == len(p.stages) - 1 and st.days == 0:
            self.s.finished = True
            self.log(now, "finish", "Цикл выращивания завершён", "Grow cycle finished")

    # ---------- основной шаг ----------
    def dev_rate(self, t: float) -> float:
        p = self.profile
        b, o, m = p.base_temp, p.opt_temp, p.max_temp
        if t <= b or t >= m + 5:
            return 0.0
        if t <= o:
            return (t - b) / (o - b)
        if t <= m:
            return 1.0 - 0.4 * (t - o) / (m - o)
        return 0.6 * (m + 5 - t) / 5

    def tick(self, now: float, dt: float, readings, vision) -> None:
        if not self.s.crop_id:
            return
        # учёт света за сутки (DLI)
        dk = day_key(now)
        if dk != self.s.dli_day:
            self.s.dli_history.append({"day": self.s.dli_day, "sun": round(self.s.dli_sun, 2),
                                       "led": round(self.s.dli_led, 2)})
            self.s.dli_history = self.s.dli_history[-60:]
            self.s.dli_day, self.s.dli_sun, self.s.dli_led = dk, 0.0, 0.0
        self.s.dli_sun += readings.ppfd_sun * dt / 1e6
        self.s.dli_led += max(0.0, readings.ppfd - readings.ppfd_sun) * dt / 1e6

        if self.s.finished:
            return
        # скорость развития относительно режима профиля: держим уставки → 1.0,
        # холоднее или жарче рекомендованного → стадия растягивается
        sp = self.setpoints(now)
        ref = self.dev_rate(sp.temp_target) if sp else 1.0
        rate = min(1.3, self.dev_rate(readings.air_temp) / ref) if ref > 0.05 else 0.0
        k = dt / (86400 * 2)
        self.s.dev_rate_ema += k * (rate - self.s.dev_rate_ema)
        inc = rate * dt / 86400
        self.s.stage_progress += inc
        self.s.total_progress += inc

        st = self.stage
        if self.s.stage_progress >= st.days and st.days > 0:
            ok = True
            if st.vision_check == "emergence":
                ok = vision.emerged
                if not ok:
                    if self.s.waiting_vision_since is None:
                        self.s.waiting_vision_since = now
                        self.log(now, "vision", "Срок прорастания прошёл, AI ждёт всходов на камере",
                                 "Germination time passed; AI is waiting to see seedlings on camera")
                    elif now - self.s.waiting_vision_since > 3 * 86400:
                        self.add_task(now, "Всходов нет уже 3 дня сверх нормы. Проверьте семена и влажность почвы, при необходимости пересейте.",
                                      "No seedlings 3 days past due. Check seeds and soil moisture; resow if needed.",
                                      priority="high")
            if ok:
                if st.vision_check == "emergence":
                    self.log(now, "vision", "AI подтвердил всходы по камере", "AI confirmed emergence on camera")
                self._enter_stage(self.s.stage_idx + 1, now)

    # ---------- уставки ----------
    def setpoints(self, now: float) -> Optional[Setpoints]:
        st, p = self.stage, self.profile
        if st is None:
            return None
        lt = local(now)
        h = lt.hour + lt.minute / 60
        ph = st.photoperiod
        start = 14.0 - ph / 2 if ph > 0 else 7.0
        end = start + ph if ph > 0 else 20.0
        light_on = ph > 0 and start <= h < end
        is_day = start <= h < end
        adj_t = self.s.adjust.get("temp", 0.0)
        temp_day = st.temp_day + adj_t
        temp_night = st.temp_night + adj_t
        # плавный переход день/ночь за 1 час, чтобы не дёргать обогрев и форточку
        if is_day:
            frac = min(1.0, (h - start)) if h - start < 1 else 1.0
            target = temp_night + (temp_day - temp_night) * frac
        else:
            after_end = (h - end) % 24
            frac = min(1.0, after_end)
            target = temp_day + (temp_night - temp_day) * frac
        return Setpoints(
            temp_target=round(target, 2), temp_day=temp_day, temp_night=temp_night,
            rh_min=st.rh[0], rh_max=st.rh[1] + self.s.adjust.get("rh_max", 0.0),
            soil_min=st.soil[0] + self.s.adjust.get("soil", 0.0),
            soil_max=st.soil[1] + self.s.adjust.get("soil", 0.0),
            light_on=light_on, light_start_h=start, light_end_h=end, photoperiod=ph,
            dli=st.dli, dli_min=st.dli_min, is_day=is_day,
            heat_stress=p.risks.get("heat_stress_above", p.max_temp),
            cold_stress=p.risks.get("cold_stress_below", p.base_temp + 4),
            co2_max=st.co2_max, kind=p.kind, pollinate=st.pollinate,
            disease_hours=float(p.risks.get("disease_rh_hours", 6)),
        )

    # ---------- прогноз и сводка ----------
    def forecast_dates(self, now: float) -> dict:
        p = self.profile
        if not p:
            return {}
        rate = max(0.2, self.s.dev_rate_ema)
        remain_stage = max(0.0, self.stage.days - self.s.stage_progress)
        out = {"stage_end": now + remain_stage / rate * 86400}
        # дата начала сбора и конца цикла
        acc = remain_stage
        harvest_start = now if self.stage.harvest else None
        for st in p.stages[self.s.stage_idx + 1:]:
            if st.harvest and harvest_start is None:
                harvest_start = now + acc / rate * 86400
            acc += st.days
        out["harvest_start"] = harvest_start
        out["finish"] = now + acc / rate * 86400
        out["rate"] = round(rate, 2)
        return out

    def summary(self, now: float, lang: str = "ru") -> dict:
        p, st = self.profile, self.stage
        if not p:
            return {"active": False}
        stages = []
        for i, s in enumerate(p.stages):
            stages.append({"id": s.id, "name": s.name, "days": s.days,
                           "state": "done" if i < self.s.stage_idx else ("current" if i == self.s.stage_idx else "next")})
        tasks = sorted(self.tasks, key=lambda t: (t.done, t.due))
        return {
            "active": self.active,
            "finished": self.s.finished,
            "crop": p.summary(),
            "stage": {"id": st.id, "name": st.name, "index": self.s.stage_idx,
                      "progress_days": round(self.s.stage_progress, 2), "days": st.days,
                      "harvest": st.harvest,
                      "waiting_vision": self.s.waiting_vision_since is not None},
            "stages": stages,
            "day": round((now - self.s.started_at) / 86400, 2),
            "started_at": self.s.started_at,
            "total_progress": round(self.s.total_progress, 2),
            "total_days": p.total_days,
            "forecast": self.forecast_dates(now),
            "dli": {"sun": round(self.s.dli_sun, 2), "led": round(self.s.dli_led, 2),
                    "history": self.s.dli_history[-14:]},
            "tasks": [asdict(t) for t in tasks if (not t.done and t.due <= now + 86400) or (t.done and now - (t.done_at or 0) < 3 * 86400)],
            "upcoming": [asdict(t) for t in tasks if not t.done and t.due > now + 86400][:5],
            "events": self.s.events[-40:][::-1],
            "adjust": self.s.adjust,
        }

"""Робот теплицы: портал над грядкой с головой (камера, кисточка, носик полива).

Как устроено (так же, как в документе «AgroBot: робот для теплицы»):
  1. AgroPilot решает, ЧТО нужно: обход с камерой, точечный полив куста, опыление цветков.
  2. Правила проверяют каждое задание ДО отправки роботу: в пределах грядки, не в запретной зоне,
     культура и стадия подходят, вода в пределах нормы, энергии хватает. Новый вид действия
     сначала ждёт подтверждения человека.
  3. Робот выполняет, а результат (снимки, сколько налил) возвращается в AgroPilot.

Здесь — симулированный робот: он ездит с реальной скоростью портала, тратит энергию и воду модели
теплицы. Настоящий (ESP32 + FluidNC для осей, голова на LX-16A) подключится через тот же интерфейс.
"""
from __future__ import annotations

import itertools
import math
from typing import Dict, List, Optional, Tuple

KINDS = ("survey", "photo", "goto", "water", "pollinate", "park")
NAMES = {"survey": {"ru": "обход с камерой", "en": "camera survey"},
         "water": {"ru": "точечный полив", "en": "spot watering"},
         "pollinate": {"ru": "опыление кисточкой", "en": "brush pollination"},
         "photo": {"ru": "снимок куста", "en": "plant photo"},
         "goto": {"ru": "подъехать", "en": "move to"},
         "park": {"ru": "парковка", "en": "park"}}

DEFAULTS = {
    "enabled": False,
    "backend": "sim",
    "field_mm": [850, 850],        # рабочее поле портала, X × Y
    "z_mm": 250,                   # ход вниз к растению
    "speed_mm_s": 60,              # скорость по X/Y (NEMA17 + ремень GT2 — спокойно 50–100)
    "z_speed_mm_s": 15,            # Z на винте T8 медленнее
    "home": [0, 0],
    "keepout": [],                 # запретные зоны: [[x0, y0, x1, y1], …], мм (стойки, светильник, бак)
    "irrigation": "pump",          # pump — поливает насос по датчику почвы; robot — робот под каждый куст
    "water_ml_per_plant_max": 300,  # за один подход к кусту
    "water_ml_day_max": 6000,       # на грядку 1 м² в сутки: клубника летом под плёнкой пьёт 3–5 л
    "nozzle_ml_s": 6,              # сколько даёт носик (клапан 24 В от бака самотёком/насосом)
    "survey_every_h": 24,
    "survey_hours": [10, 16],      # обход, когда светло: снимки лучше, а в «окне» солнца больше энергии
    "pollinate_every_h": 48,       # по профилю клубники: через день
    "pollinate_hours": [11, 14],   # в 11–14 пыльца сухая и летит
    "photo_s": 2.0,
    "brush_s": 6.0,
    "power_move_w": 18,
    "power_idle_w": 2,
    "approve_new_actions": True,
    "approved": ["survey", "photo", "goto", "park"],   # только смотреть и ездить — безопасно сразу
    "max_plants": 25,              # больше растений (микрозелень, редис) — робот работает по зонам
}


def layout(profile, cfg: dict) -> List[dict]:
    """Расставляет растения по полю портала: сетка, как их сажают (у клубники 3×3 через 30 см)."""
    w, h = cfg["field_mm"]
    n = 0
    if profile is not None:
        n = int(round(profile.plants_per_m2 * cfg.get("floor_m2", 1.0)))
    zones = n <= 0 or n > cfg["max_plants"]
    if zones:
        n = 9                                   # грядку сплошного посева осматриваем по 9 зонам
    cols = int(math.ceil(math.sqrt(n)))
    rows = int(math.ceil(n / cols))
    out = []
    for i in range(n):
        r, c = divmod(i, cols)
        out.append({"n": i + 1, "x": round(w * (c + 0.5) / cols), "y": round(h * (r + 0.5) / rows),
                    "zone": zones})
    return out


class Rules:
    """Проверка задания до отправки роботу. Возвращает (решение, причина): ok | approve | reject."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.approved = set(cfg.get("approved") or [])

    def check(self, t: dict, ctx: dict) -> Tuple[str, str]:
        c = self.cfg
        if t["kind"] not in KINDS:
            return "reject", "неизвестное действие"
        if ctx.get("energy_mode") == "critical" and t["kind"] != "park":
            return "reject", "энергии мало — робот стоит"
        if ctx.get("people"):
            return "reject", "в теплице человек — робот ждёт"
        w, h = c["field_mm"]
        for (x, y) in t.get("points", []):
            if not (0 <= x <= w and 0 <= y <= h):
                return "reject", "точка вне грядки (%d, %d)" % (x, y)
            for k in c.get("keepout") or []:
                if k[0] <= x <= k[2] and k[1] <= y <= k[3]:
                    return "reject", "точка в запретной зоне (%d, %d)" % (x, y)
        sp = ctx.get("setpoints")
        if t["kind"] in ("water", "pollinate") and sp is None:
            return "reject", "на грядке ничего не растёт"
        if t["kind"] == "water":
            if sp.kind == "fungus":
                return "reject", "грибы не поливают под корень"
            if ctx.get("soil", 0) >= sp.soil_max:
                return "reject", "почва и так влажная (%.0f%%)" % ctx.get("soil", 0)
            if t["ml"] > c["water_ml_per_plant_max"] * len(t["points"]):
                return "reject", "слишком много воды на куст"
            if ctx.get("water_today_ml", 0) + t["ml"] > c["water_ml_day_max"]:
                return "reject", "дневная норма воды робота исчерпана"
            if ctx.get("tank", 100) < 5:
                return "reject", "бак пуст"
        if t["kind"] == "pollinate" and not sp.pollinate:
            return "reject", "сейчас нечего опылять: культура не цветёт"
        if c.get("approve_new_actions", True) and t["kind"] not in self.approved and t["kind"] != "park":
            return "approve", "новое действие — нужно подтверждение человека"
        return "ok", ""


class SimBackend:
    """Симулированный портал: время в пути, ход Z, расход энергии; вода уходит из бака модели в почву."""

    def __init__(self, cfg: dict, hw=None):
        self.cfg = cfg
        self.hw = hw
        self.x, self.y = cfg["home"]
        self.moving = False

    def duration(self, t: dict) -> float:
        c = self.cfg
        x, y, total = self.x, self.y, 0.0
        for (px, py) in t["points"]:
            total += max(abs(px - x), abs(py - y)) / c["speed_mm_s"]   # X и Y едут одновременно
            x, y = px, py
            if t["kind"] in ("park", "goto"):
                continue
            total += 2 * c["z_mm"] * 0.6 / c["z_speed_mm_s"]          # опуститься к растению и подняться
            if t["kind"] in ("survey", "photo"):
                total += c["photo_s"]
            elif t["kind"] == "pollinate":
                total += c["brush_s"]
            elif t["kind"] == "water":
                total += t["ml"] / len(t["points"]) / c["nozzle_ml_s"]
        return total

    def finish(self, t: dict) -> dict:
        self.x, self.y = t["points"][-1]
        res = {}
        if t["kind"] == "water" and self.hw is not None and hasattr(self.hw, "robot_water"):
            res["ml"] = round(self.hw.robot_water(t["ml"] / 1000.0) * 1000)
        if t["kind"] in ("survey", "photo") and self.hw is not None:
            v = self.hw.vision()
            res["photos"] = len(t["points"])
            res["cover"] = round(v.canopy_cover, 2)
            res["spots"] = round(v.spots, 2)
            res["fruits"] = v.fruits
        return res


class Robot:
    def __init__(self, cfg: dict, hw=None, floor_m2: float = 1.0):
        c = dict(DEFAULTS)
        c.update(cfg.get("robot") or {})
        c["floor_m2"] = floor_m2
        self.cfg = c
        self.enabled = bool(c["enabled"])
        self.rules = Rules(c)
        self.backend = SimBackend(c, hw)
        self.hw = hw
        self.queue: List[dict] = []
        self.log: List[dict] = []          # последние выполненные и отклонённые задания
        self.current: Optional[dict] = None
        self.done_at = 0.0
        self.plants: List[dict] = []
        self._profile_id = None
        self._ids = itertools.count(1)
        self.last: Dict[str, float] = {}   # когда последний раз делали каждое действие
        self.water_day = None
        self.water_today_ml = 0.0
        self.stats = {"survey": 0, "water": 0, "pollinate": 0, "water_ml": 0.0, "busy_s": 0.0, "wh": 0.0,
                      "rejected": 0, "photos": 0, "rescue_s": 0.0}
        self.last_survey: Optional[dict] = None
        self.last_photo: Optional[dict] = None
        self.rescue = False                # робот не успевает: почва ниже нормы на 10 % — поливает насос

    # ---------- задания ----------
    def add(self, kind: str, now: float, ctx: dict, plants: Optional[List[int]] = None, ml: float = 0.0,
            source: str = "ai") -> dict:
        if kind == "park":
            pts = [tuple(self.cfg["home"])]
        else:
            sel = [p for p in self.plants if plants is None or p["n"] in plants]
            pts = [(p["x"], p["y"]) for p in sel]
        t = {"id": next(self._ids), "kind": kind, "plants": plants, "points": pts, "ml": float(ml),
             "source": source, "created": now, "status": "queued", "reason": "", "result": None}
        if not pts:
            t["status"], t["reason"] = "rejected", "нет растений для задания"
        else:
            verdict, why = self.rules.check(t, ctx)
            if verdict == "reject":
                t["status"], t["reason"] = "rejected", why
            elif verdict == "approve":
                t["status"], t["reason"] = "waiting_approval", why
        if t["status"] == "rejected":
            self.stats["rejected"] += 1
            self._log(t)
        else:
            if source == "human":
                # задание человека — сразу после текущего, раньше плановых
                i = next((k for k, q in enumerate(self.queue) if q["status"] != "running" and q["source"] != "human"),
                         len(self.queue))
                self.queue.insert(i, t)
            else:
                self.queue.append(t)
        return t

    def cancel(self, task_id: int) -> bool:
        """Убрать задание из очереди (то, что уже едет, останавливается кнопкой «Стоп»)."""
        for t in self.queue:
            if t["id"] == task_id and t["status"] != "running":
                t["status"], t["reason"] = "rejected", "отменено человеком"
                self.queue.remove(t)
                self._log(t)
                return True
        return False

    def approve(self, kind: str) -> int:
        """Человек разрешил этот вид действий: ждущие задания уходят в работу."""
        self.rules.approved.add(kind)
        n = 0
        for t in self.queue:
            if t["status"] == "waiting_approval" and t["kind"] == kind:
                t["status"], t["reason"] = "queued", ""
                n += 1
        return n

    def stop(self, now: float, ctx: dict) -> None:
        for t in self.queue:
            t["status"], t["reason"] = "rejected", "остановлено человеком"
            self._log(t)
        self.queue = []
        self.current = None
        self.add("park", now, ctx, source="human")

    def _log(self, t: dict) -> None:
        self.log.append({k: t[k] for k in ("id", "kind", "status", "reason", "result", "source", "created")})
        self.log = self.log[-50:]

    # ---------- планировщик: что нужно грядке ----------
    def plan(self, now: float, hour: float, ctx: dict, eng) -> None:
        c = self.cfg
        sp = ctx.get("setpoints")
        if sp is None or self.current is not None or any(t["status"] == "queued" for t in self.queue):
            return
        if ctx.get("energy_mode") == "critical":
            return

        def due(kind, every_h, hours):
            return hours[0] <= hour < hours[1] and now - self.last.get(kind, -1e18) >= every_h * 3600 * 0.95

        if due("survey", c["survey_every_h"], c["survey_hours"]) and not self._waiting("survey"):
            self.last["survey"] = now
            self.add("survey", now, ctx)
            return
        if sp.pollinate and due("pollinate", c["pollinate_every_h"], c["pollinate_hours"]) \
                and not self._waiting("pollinate") and not (self.plants and self.plants[0]["zone"]):
            self.last["pollinate"] = now
            self.add("pollinate", now, ctx)
            return
        if c["irrigation"] == "robot" and sp.kind != "fungus" and ctx.get("soil", 100) < sp.soil_min \
                and now - self.last.get("water", -1e18) > 1800 and not self._waiting("water"):
            # сколько воды до середины нормы: почва грядки ≈ 30 л воды при 100 %
            mid = (sp.soil_min + sp.soil_max) / 2
            need_ml = max(0.0, (mid - ctx["soil"]) / 100 * 30.0 * 1000)
            per = min(c["water_ml_per_plant_max"], need_ml / max(1, len(self.plants)))
            left = c["water_ml_day_max"] - self.water_today_ml
            total = min(per * len(self.plants), left)
            if total >= 20 * len(self.plants):
                self.last["water"] = now
                self.add("water", now, ctx, ml=round(total))

    def _waiting(self, kind: str) -> bool:
        return any(t["kind"] == kind and t["status"] == "waiting_approval" for t in self.queue)

    def sync(self, eng) -> None:
        """Культура сменилась — заново расставить кусты по полю."""
        prof = eng.profile if eng is not None and eng.active else None
        pid = prof.id if prof is not None else None
        if pid != self._profile_id or not self.plants:
            self.plants = layout(prof, self.cfg)
            self._profile_id = pid

    # ---------- один шаг ----------
    def tick(self, now: float, dt: float, hour: float, ctx: dict, eng=None) -> None:
        if not self.enabled:
            return
        self.sync(eng)
        day = int((now + 3 * 3600) // 86400)
        if day != self.water_day:
            self.water_day, self.water_today_ml = day, 0.0
        ctx = dict(ctx, water_today_ml=self.water_today_ml)
        sp = ctx.get("setpoints")
        if self.cfg["irrigation"] == "robot" and sp is not None:
            soil = ctx.get("soil", 100)
            if soil < sp.soil_min - 10:
                self.rescue = True
            elif soil >= sp.soil_min:
                self.rescue = False
        if self.current is None:
            self.plan(now, hour, ctx, eng)
            nxt = next((t for t in self.queue if t["status"] == "queued"), None)
            if nxt is not None:
                # перед стартом правила проверяются ещё раз: за время в очереди всё могло измениться
                verdict, why = self.rules.check(nxt, ctx)
                if verdict != "ok":
                    nxt["status"], nxt["reason"] = ("rejected", why) if verdict == "reject" else ("waiting_approval", why)
                    if verdict == "reject":
                        self.queue.remove(nxt)
                        self.stats["rejected"] += 1
                        self._log(nxt)
                    return
                nxt["status"] = "running"
                nxt["started"] = now
                self.current = nxt
                self.done_at = now + self.backend.duration(nxt)
        if self.rescue:
            self.stats["rescue_s"] += dt
        if self.current is not None:
            self.stats["busy_s"] += dt
            self.stats["wh"] += self.cfg["power_move_w"] * dt / 3600
            if now >= self.done_at:
                t = self.current
                t["result"] = self.backend.finish(t)
                t["status"] = "done"
                t["finished"] = now
                self.queue.remove(t)
                self.current = None
                self._done(t, now, eng)
        else:
            self.stats["wh"] += self.cfg["power_idle_w"] * dt / 3600

    def _done(self, t: dict, now: float, eng) -> None:
        k = t["kind"]
        # ручное задание тоже считается: планировщик не повторит его сразу же
        self.last[k] = max(self.last.get(k, -1e18), t.get("started", now))
        if k in self.stats:
            self.stats[k] += 1
        if k == "water":
            ml = (t["result"] or {}).get("ml", t["ml"])
            self.water_today_ml += ml
            self.stats["water_ml"] += ml
        if k in ("survey", "photo"):
            self.stats["photos"] += (t["result"] or {}).get("photos", 0)
        if k == "survey":
            self.last_survey = dict(t["result"] or {}, t=now)
        if k == "photo":
            self.last_photo = dict(t["result"] or {}, t=now, plants=t["plants"])
        if k == "pollinate" and eng is not None:
            # задача человеку «опылите кисточкой» выполнена роботом
            for task in eng.tasks:
                if not task.done and task.ru.startswith("Опыление") and task.due <= now:
                    eng.complete_task(task.id, now)
        self._log(t)

    def power_w(self) -> float:
        if not self.enabled:
            return 0.0
        return self.cfg["power_move_w"] if self.current is not None else self.cfg["power_idle_w"]

    def pump_allowed(self) -> bool:
        # насос молчит, только пока робот справляется сам; иначе страхует растения
        return not (self.enabled and self.cfg["irrigation"] == "robot") or self.rescue

    def state(self, now: float) -> dict:
        cur = self.current
        return {
            "enabled": self.enabled,
            "backend": self.cfg["backend"],
            "irrigation": self.cfg["irrigation"],
            "pos": [round(self.backend.x), round(self.backend.y)],
            "field_mm": self.cfg["field_mm"],
            "plants": self.plants,
            "current": {"id": cur["id"], "kind": cur["kind"], "left_s": round(max(0.0, self.done_at - now))} if cur else None,
            "queue": [{k: t[k] for k in ("id", "kind", "status", "reason", "ml", "plants", "source")} for t in self.queue],
            "limits": {"water_ml_per_plant_max": self.cfg["water_ml_per_plant_max"]},
            "log": self.log[-12:],
            "approved": sorted(self.rules.approved),
            "water_today_ml": round(self.water_today_ml),
            "rescue": self.rescue,
            "last_survey": self.last_survey,
            "last_photo": self.last_photo,
            "stats": {k: round(v, 1) if isinstance(v, float) else v for k, v in self.stats.items()},
            "names": NAMES,
        }

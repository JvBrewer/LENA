"""Опыт A/B с таймлапсом: доказать, что HELEN растит лучше.

Два одинаковых лотка, одни семена, посеяны в один день:
  A — в теплице, ведёт HELEN;
  B — контроль: обычно подоконник и полив по инструкции на пакете.
Каждые every_min минут (днём) HELEN сохраняет кадр лотка A (камера теплицы) и лотка B (вторая камера по адресу,
например ESP32-CAM, или фото с телефона кнопкой в интерфейсе). В конце взвешиваем урожай — HELEN считает разницу.
Таймлапс «A рядом с B» собирает браузер прямо из кадров и может сохранить его видеофайлом.

В симуляторе лоток B — модель того же растения на подоконнике (комната 22/19 °C, свет из окна, полив раз в два
дня), а вместо фото кадры рисуются по состоянию растений. Это проверка механики опыта, а не результат: настоящий
результат даёт только настоящий опыт.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
import urllib.request
from typing import Optional

from .config import ROOT
from .engine import local

MAX_PHOTO = 8 * 1024 * 1024
SIDES = ("A", "B")


class WindowsillModel:
    """Контрольный лоток в симуляторе: то же растение в обычной комнате у окна."""

    def __init__(self, crop: dict):
        from .sim import Plant
        self.plant = Plant(dict(crop))
        self.soil = 80.0
        self.last_water_day = None

    def step(self, dt: float, now: float, ghi: Optional[float], ctx: dict) -> None:
        lt = local(now)
        day = 7 <= lt.hour < 23
        t = 22.0 if day else 19.0
        ppfd = 2.0 * (ghi or 0.0) * 0.15          # окно: стекло, свет сбоку — около 15 % уличного
        self.soil -= (6.0 if day else 2.0) * dt / 86400 * (1 + 2 * self.plant.cover)
        if lt.hour == 9 and lt.date().toordinal() % 2 == 0 and self.last_water_day != lt.date():
            self.soil, self.last_water_day = 85.0, lt.date()     # «поливать раз в два дня»
        self.soil = max(0.0, min(100.0, self.soil))
        self.plant.step(dt, t, 45.0, ppfd, self.soil, ctx["in_harvest"], ctx["risks"], ctx["soil_range"],
                        ctx.get("light", (0, 0)))


def plant_metrics(p, soil=None) -> dict:
    m = {"cover": round(p.cover, 3), "health": round(p.health, 3), "emerged": p.emerged,
         "etiolation": round(p.etiolation, 3), "yield_kg": round(p.yield_kg, 3), "fruits": p.fruits}
    if soil is not None:
        m["soil"] = round(soil, 1)
    return m


class Experiments:
    def __init__(self, gh, cfg: dict, directory: Optional[str] = None, persist: bool = True):
        self.gh = gh
        self.cfg = cfg
        self.dir = directory or os.path.join(ROOT, "data", "experiments")
        self.persist = persist
        self.lock = threading.Lock()
        self.cur = None                   # активный опыт
        self.past = []                    # завершённые (кратко)
        self.recent = {}                  # завершённые целиком — чтобы посмотреть таймлапс и без диска (симулятор)
        self.control = None               # модель лотка B в симуляторе
        self._next_t = 0.0
        self._last_a_mtime = 0.0
        self._load()

    # ---------- хранение ----------
    def _path(self, eid: str, *rest) -> str:
        return os.path.join(self.dir, eid, *rest)

    def _save(self, exp: dict) -> None:
        if not self.persist:
            return
        os.makedirs(self._path(exp["id"]), exist_ok=True)
        tmp = self._path(exp["id"], "experiment.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(exp, f, ensure_ascii=False)
        os.replace(tmp, self._path(exp["id"], "experiment.json"))

    def _load(self) -> None:
        if not self.persist or not os.path.isdir(self.dir):
            return
        for eid in sorted(os.listdir(self.dir)):
            try:
                with open(self._path(eid, "experiment.json"), encoding="utf-8") as f:
                    e = json.load(f)
            except (OSError, ValueError):
                continue
            if e.get("finished"):
                self.past.append(self.brief(e))
            else:
                self.cur = e

    @staticmethod
    def brief(e: dict) -> dict:
        return {k: e.get(k) for k in ("id", "name", "crop", "started", "finished", "labels", "result")}

    # ---------- ход опыта ----------
    def start(self, name: str, crop: str, b_label: str = "Подоконник", b_url: str = "",
              every_min: float = 60, a_url: str = "") -> dict:
        with self.lock:
            if self.cur:
                raise ValueError("опыт уже идёт — сначала завершите его")
            now = self.gh.hw.now()
            eid = local(now).strftime("%Y%m%d-%H%M") + "-" + secrets.token_hex(2)
            e = {"id": eid, "name": (name or "Опыт A/B").strip()[:80], "crop": crop, "started": now,
                 "finished": None, "labels": {"A": "HELEN", "B": (b_label or "Контроль").strip()[:40]},
                 "sources": {"A": a_url.strip(), "B": b_url.strip()}, "every_min": max(5.0, float(every_min)),
                 "frames": {"A": [], "B": []}, "notes": [], "result": None, "sim": self.gh.mode == "sim"}
            self.cur = e
            self._next_t = 0.0
            self.control = None
            if e["sim"] and getattr(self.gh.hw, "plant", None) is not None:
                self.control = WindowsillModel(self.gh.hw.plant.crop)
            self._save(e)
            return self.brief(e)

    def sim_step(self, dt: float, now: float, r) -> None:
        """Каждый шаг симулятора: растёт и контрольный лоток."""
        if self.control is not None and self.cur:
            self.control.step(dt, now, getattr(r, "ghi", None), self.gh.hw.plant_ctx)

    def tick(self, now: float) -> None:
        """Кадр раз в every_min минут модельного времени, только днём (ночью снимать нечего)."""
        e = self.cur
        if not e or now < self._next_t:
            return
        self._next_t = now + e["every_min"] * 60
        lt = local(now)
        if not 8 <= lt.hour < 20:
            return
        if e["sim"]:
            self._capture(now)
        else:                                            # камера по сети может думать секунды — не держим теплицу
            threading.Thread(target=self._capture, args=(now,), daemon=True).start()

    def _capture(self, now: float) -> None:
        e = self.cur
        if not e:
            return
        for side in SIDES:
            fr = {"t": now, "day": round((now - e["started"]) / 86400, 2)}
            fr.update(self._metrics(side))
            photo = self._grab(side, now)
            if photo:
                fr["photo"] = photo
            if photo or e["sim"]:
                with self.lock:
                    e["frames"][side].append(fr)
        with self.lock:
            self._save(e)

    def _metrics(self, side: str) -> dict:
        if side == "A":
            r = self.gh.hw.read()
            m = {"air_t": round(r.air_temp, 1), "soil": round(r.soil_moisture, 1), "ppfd": round(r.ppfd)}
            p = getattr(self.gh.hw, "plant", None)
            if p is not None:
                m.update(plant_metrics(p))
            else:
                m["cover"] = round(self.gh.vision.canopy_cover, 3)
            return m
        if self.control is not None:
            return plant_metrics(self.control.plant, self.control.soil)
        return {}

    def _grab(self, side: str, now: float) -> Optional[str]:
        """Сохранить свежий кадр стороны: A — камера теплицы или адрес; B — адрес второй камеры."""
        e = self.cur
        url = e["sources"].get(side)
        data = None
        if url:
            try:
                with urllib.request.urlopen(url, timeout=6) as resp:
                    data = resp.read(MAX_PHOTO + 1)
            except Exception:
                data = None
        elif side == "A":
            src = self.gh.latest_photo()
            if src and os.path.exists(src) and os.path.getmtime(src) > self._last_a_mtime:
                self._last_a_mtime = os.path.getmtime(src)
                with open(src, "rb") as f:
                    data = f.read(MAX_PHOTO + 1)
        if not data or len(data) > MAX_PHOTO or not data.startswith(b"\xff\xd8"):
            return None
        return self._store(side, data, now)

    def _store(self, side: str, data: bytes, now: float) -> Optional[str]:
        if not self.persist:
            return None
        e = self.cur
        name = local(now).strftime("%Y%m%d_%H%M%S") + ".jpg"
        os.makedirs(self._path(e["id"], side), exist_ok=True)
        with open(self._path(e["id"], side, name), "wb") as f:
            f.write(data)
        return name

    def upload(self, side: str, data: bytes) -> dict:
        """Фото лотка с телефона (кнопка «Снять лоток» в интерфейсе)."""
        if side not in SIDES:
            raise ValueError("сторона A или B")
        if not self.cur:
            raise ValueError("опыт не идёт")
        if len(data) > MAX_PHOTO or not data.startswith(b"\xff\xd8"):
            raise ValueError("нужно фото JPEG до 8 МБ")
        now = self.gh.hw.now()
        name = self._store(side, data, now)
        fr = {"t": now, "day": round((now - self.cur["started"]) / 86400, 2), "photo": name, "manual": True}
        fr.update(self._metrics(side))
        with self.lock:
            self.cur["frames"][side].append(fr)
            self._save(self.cur)
        return fr

    def note(self, text: str) -> None:
        if self.cur and text.strip():
            with self.lock:
                self.cur["notes"].append({"t": self.gh.hw.now(), "text": text.strip()[:300]})
                self._save(self.cur)

    def finish(self, grams_a: Optional[float] = None, grams_b: Optional[float] = None) -> dict:
        """Завершить: урожай в граммах с весов. В симуляторе, если не введён, — из модели."""
        e = self.cur
        if not e:
            raise ValueError("опыт не идёт")
        if e["sim"] and grams_a is None and getattr(self.gh.hw, "plant", None) is not None:
            grams_a = self._model_grams(self.gh.hw.plant)
        if e["sim"] and grams_b is None and self.control is not None:
            grams_b = self._model_grams(self.control.plant)
        if grams_a is None or grams_b is None:
            raise ValueError("введите урожай обоих лотков в граммах")
        a, b = float(grams_a), float(grams_b)
        if a < 0 or b < 0:
            raise ValueError("урожай не может быть отрицательным")
        now = self.gh.hw.now()
        res = {"grams": {"A": round(a, 1), "B": round(b, 1)}, "days": round((now - e["started"]) / 86400, 1),
               "gain_pct": round((a / b - 1) * 100) if b > 0 else None, "model": bool(e["sim"])}
        res["text"] = self.result_text(e, res)
        with self.lock:
            e["finished"], e["result"] = now, res
            self._save(e)
            self.past.append(self.brief(e))
            self.recent = {k: v for k, v in list(self.recent.items())[-4:]}
            self.recent[e["id"]] = e
            self.cur, self.control = None, None
        return res

    @staticmethod
    def _model_grams(p) -> float:
        """Модель: плодовые — накопленный урожай; листовые и микрозелень — по покрытию лотка."""
        if p.yield_kg > 0:
            return p.yield_kg * 1000
        return round(p.cover * p.health * float(p.crop.get("yield_kg", 0.3)) * 1000, 1)

    @staticmethod
    def result_text(e: dict, res: dict) -> str:
        la, lb = e["labels"]["A"], e["labels"]["B"]
        a, b = round(res["grams"]["A"]), round(res["grams"]["B"])
        if res["gain_pct"] is None:
            s = "%s: %g г, %s: ничего не выросло." % (la, a, lb)
        elif res["gain_pct"] >= 0:
            s = "%s: %g г, %s: %g г — на %d %% больше за %g дн." % (la, a, lb, b, res["gain_pct"], res["days"])
        else:
            s = "%s: %g г, %s: %g г — на %d %% меньше за %g дн." % (la, a, lb, b, -res["gain_pct"], res["days"])
        return s + (" (модель симулятора)" if res.get("model") else "")

    # ---------- для интерфейса ----------
    def get(self, eid: str) -> Optional[dict]:
        if self.cur and self.cur["id"] == eid:
            return self.cur
        if eid in self.recent:
            return self.recent[eid]
        if not re.fullmatch(r"[\w-]{6,40}", eid or ""):
            return None
        try:
            with open(self._path(eid, "experiment.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def photo_path(self, eid: str, side: str, name: str) -> Optional[str]:
        if side not in SIDES or not re.fullmatch(r"\d{8}_\d{6}\.jpg", name or "") or not re.fullmatch(r"[\w-]{6,40}", eid):
            return None
        p = self._path(eid, side, name)
        return p if os.path.exists(p) else None

    def summary(self) -> dict:
        c = self.cur
        out = {"active": self.brief(c) if c else None, "past": self.past[-10:]}
        if c:
            out["active"]["frames"] = {s: len(c["frames"][s]) for s in SIDES}
            out["active"]["day"] = round((self.gh.hw.now() - c["started"]) / 86400, 1)
            out["active"]["last"] = {s: (c["frames"][s][-1] if c["frames"][s] else None) for s in SIDES}
        return out

    def delete(self, eid: str) -> bool:
        if self.cur and self.cur["id"] == eid:
            return False
        if not re.fullmatch(r"[\w-]{6,40}", eid or ""):
            return False
        shutil.rmtree(self._path(eid), ignore_errors=True)
        self.recent.pop(eid, None)
        self.past = [p for p in self.past if p["id"] != eid]
        return True

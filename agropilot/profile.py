"""Загрузка и проверка профилей выращивания культур."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import yaml


@dataclass
class Task:
    day: float
    ru: str
    en: str


@dataclass
class Stage:
    id: str
    name: Dict[str, str]
    days: float
    temp_day: float
    temp_night: float
    rh: List[float]
    soil: List[float]
    photoperiod: float
    dli: float
    dli_min: float
    harvest: bool = False
    vision_check: Optional[str] = None
    tasks: List[Task] = field(default_factory=list)
    co2_max: Optional[float] = None       # выше — проветривать (грибы выделяют много CO2)
    pollinate: bool = False               # цветёт и нуждается в опылении (насекомых в теплице нет)


@dataclass
class CropProfile:
    id: str
    name: Dict[str, str]
    icon: str
    description: Dict[str, str]
    substrate: str
    base_temp: float
    opt_temp: float
    max_temp: float
    stages: List[Stage]
    risks: Dict[str, float]
    expected_yield_kg: float = 0.0
    kind: str = "plant"                   # plant | fungus (грибам свет не нужен для роста)
    plants_per_m2: float = 0.0            # для робота: сколько растений расставлено на грядке
    yield_text: Optional[Dict[str, str]] = None   # если результат не в кг (например, рассада в штуках)

    @property
    def total_days(self) -> float:
        return sum(s.days for s in self.stages)

    def stage_index(self, stage_id: str) -> int:
        for i, s in enumerate(self.stages):
            if s.id == stage_id:
                return i
        raise KeyError(stage_id)

    def summary(self, lang: str = "ru") -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "icon": self.icon,
            "description": self.description,
            "total_days": self.total_days,
            "expected_yield_kg": self.expected_yield_kg,
            "yield_text": self.yield_text,
            "kind": self.kind,
            "stages": [
                {"id": s.id, "name": s.name, "days": s.days, "temp_day": s.temp_day,
                 "temp_night": s.temp_night, "rh": s.rh, "soil": s.soil,
                 "photoperiod": s.photoperiod, "dli": s.dli, "harvest": s.harvest}
                for s in self.stages
            ],
        }


class ProfileError(ValueError):
    pass


def _stage_from_dict(d: dict) -> Stage:
    for key in ("id", "name", "days", "temp_day", "temp_night", "rh", "soil", "photoperiod", "dli"):
        if key not in d:
            raise ProfileError("в стадии нет поля '%s'" % key)
    if d["temp_night"] > d["temp_day"] + 3:
        raise ProfileError("стадия %s: ночная температура заметно выше дневной" % d["id"])
    if not (0 <= d["photoperiod"] <= 24):
        raise ProfileError("стадия %s: фотопериод должен быть 0–24 ч" % d["id"])
    return Stage(
        id=d["id"], name=d["name"], days=float(d["days"]),
        temp_day=float(d["temp_day"]), temp_night=float(d["temp_night"]),
        rh=[float(x) for x in d["rh"]], soil=[float(x) for x in d["soil"]],
        photoperiod=float(d["photoperiod"]), dli=float(d["dli"]),
        dli_min=float(d.get("dli_min", d["dli"])),
        harvest=bool(d.get("harvest", False)),
        vision_check=d.get("vision_check"),
        tasks=[Task(float(t["day"]), t["ru"], t["en"]) for t in d.get("tasks", [])],
        co2_max=float(d["co2_max"]) if d.get("co2_max") is not None else None,
        pollinate=bool(d.get("pollinate", False)),
    )


def load_profile(path: str) -> CropProfile:
    with open(path, encoding="utf-8") as f:
        d = yaml.safe_load(f)
    try:
        stages = [_stage_from_dict(s) for s in d["stages"]]
        if not stages:
            raise ProfileError("нет стадий")
        return CropProfile(
            id=d["id"], name=d["name"], icon=d.get("icon", "🌿"),
            description=d.get("description", {"ru": "", "en": ""}),
            substrate=d.get("substrate", "soil"),
            base_temp=float(d["base_temp"]), opt_temp=float(d["opt_temp"]),
            max_temp=float(d["max_temp"]), stages=stages,
            risks=d.get("risks", {}),
            expected_yield_kg=float(d.get("expected_yield_kg", 0)),
            kind=d.get("kind", "plant"),
            plants_per_m2=float(d.get("plants_per_m2", 0) or 0),
            yield_text=d.get("yield_text"),
        )
    except KeyError as e:
        raise ProfileError("%s: нет поля %s" % (path, e))


def load_all(directory: str) -> Dict[str, CropProfile]:
    profiles = {}
    for fn in sorted(os.listdir(directory)):
        if fn.endswith((".yaml", ".yml")):
            p = load_profile(os.path.join(directory, fn))
            profiles[p.id] = p
    return profiles

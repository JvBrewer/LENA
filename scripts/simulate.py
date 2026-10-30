"""Прогон полного цикла выращивания в симуляторе без веб-интерфейса.

Пример:  python3 scripts/simulate.py --crop cucumber --scenario outdoor_spring
"""
import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import yaml  # noqa: E402

from agropilot.app import Greenhouse, ROOT  # noqa: E402
from agropilot.engine import local  # noqa: E402


def run(crop, scenario, days=None, verbose=True, robot=None):
    with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["mode"] = "sim"
    cfg["sim"]["scenario"] = scenario
    if robot:                                   # robot = "pump" | "robot": робот включён, кто поливает
        cfg["robot"] = dict(cfg.get("robot") or {}, enabled=True, irrigation=robot,
                            approved=["survey", "park", "pollinate", "water"])
    gh = Greenhouse(cfg)
    gh.start(crop)
    p = gh.engine.profile
    limit = (days or p.total_days * 1.8 + 5) * 86400
    t0 = gh.hw.now()
    modes = Counter()
    temps, lows, highs = [], 0, 0
    last_stage = None
    refills = 0
    while gh.hw.now() - t0 < limit and not gh.engine.s.finished:
        gh.step(gh.SUBSTEP)
        r, sp = gh.hw.read(), gh.sp
        modes[gh.energy.policy.mode] += 1
        if sp:
            temps.append(r.air_temp - sp.temp_target)
            lows += r.air_temp < sp.cold_stress
            highs += r.air_temp > sp.heat_stress
        # человек выполняет задачи в течение дня
        for t in list(gh.engine.tasks):
            if not t.done and gh.hw.now() - t.due > 6 * 3600:
                if gh.complete_task(t.id) and t.action == "refill_tank":
                    refills += 1
        st = gh.engine.stage.id
        if st != last_stage and verbose:
            print("  %s  день %5.1f  стадия: %s" % (local(gh.hw.now()).strftime("%d.%m %H:%M"),
                                                    (gh.hw.now() - t0) / 86400, gh.engine.stage.name["ru"]))
            last_stage = st
    pl = gh.hw.plant
    n = max(1, len(temps))
    elog = getattr(gh.hw, "energy_log", [])
    tot = {k: sum(d.get(k, 0) for d in elog) / 1000 for k in ("pv", "wind", "grid", "load", "louver")}
    res = {
        "crop": crop, "scenario": scenario,
        "days": round((gh.hw.now() - t0) / 86400, 1),
        "finished": gh.engine.s.finished,
        "yield_kg": round(pl.yield_kg, 2), "expected_kg": p.expected_yield_kg,
        "health": round(pl.health, 2), "cover": round(pl.cover, 2),
        "temp_mae": round(sum(abs(x) for x in temps) / n, 2),
        "cold_stress_%": round(100 * lows / n, 1), "heat_stress_%": round(100 * highs / n, 1),
        "energy_modes_%": {k: round(100 * v / sum(modes.values()), 1) for k, v in modes.items()},
        "kwh": {k: round(v, 2) for k, v in tot.items()},
        "renewable_share_%": round(100 * (1 - tot["grid"] / max(0.001, tot["load"])), 1),
        "tank_refills": refills,
        "dry_model": gh.agro.summary()["dry_model"],
    }
    if robot:
        st = gh.robot.stats
        res["robot"] = {"surveys": st["survey"], "photos": st["photos"], "pollinations": st["pollinate"],
                        "waterings": st["water"], "water_l": round(st["water_ml"] / 1000, 1),
                        "busy_h": round(st["busy_s"] / 3600, 1), "kwh": round(st["wh"] / 1000, 2),
                        "rejected": st["rejected"], "pump_rescue_h": round(st["rescue_s"] / 3600, 1)}
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--crop", default="all")
    ap.add_argument("--scenario", default="outdoor_spring")
    ap.add_argument("--robot", choices=["pump", "robot"], help="включить робота; кто поливает: насос или робот")
    a = ap.parse_args()
    crops = ["microgreens", "lettuce", "cucumber"] if a.crop == "all" else [a.crop]
    for c in crops:
        print("== %s / %s" % (c, a.scenario))
        r = run(c, a.scenario, robot=a.robot)
        for k, v in r.items():
            print("  %-18s %s" % (k, v))

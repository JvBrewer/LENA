"""HELEN: главный цикл управления и веб-сервер (только стандартная библиотека Python)."""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
import traceback
from collections import deque
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs


from .config import load_config
from .profile import load_all
from .hardware import Commands, VisionResult
from .engine import GrowEngine, local
from .energy import EnergyManager
from .controller import ClimateController
from .ai.agronomist import Agronomist
from .ai.llm import LLMAgronomist
from .aiserver import AIServerManager
from .jobs import JobQueue, PhotoArchive

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Greenhouse:
    SUBSTEP = 30.0          # шаг модели и регулятора, с модельного времени

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.lock = threading.RLock()
        from .settings import Settings
        self.settings = Settings(cfg)        # страница «Настройки»; значения уже наложены в main()
        self.bot = None                      # Telegram-бот (создаётся в main)
        self.restart_pending: list = []
        self.profiles = load_all(os.path.join(ROOT, "profiles"))
        os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
        self.mode = "field" if cfg.get("mode") in ("field", "wirenboard") else "sim"
        if self.mode == "field":
            # реальное железо любого производителя — по описанию из hardware_file
            from .field import FieldHardware
            self.hw = FieldHardware(cfg)
            state_path = os.path.join(ROOT, "data", "state.json")
        else:
            from .sim import SimHardware
            self.hw = SimHardware(cfg)
            state_path = None        # симулятор каждый раз начинает с чистого листа
        self.engine = GrowEngine(self.profiles, state_path)
        self.energy = EnergyManager(cfg)
        self.ctrl = ClimateController(cfg)
        self.agro = Agronomist()
        self.llm = LLMAgronomist(cfg)
        self.ai = AIServerManager(cfg, sim=self.mode == "sim")
        # спрашивать локальную модель имеет смысл, только когда сервер не спит
        self.llm.local_allowed = lambda: self.ai.ready or not self.ai.enabled
        # очередь работы для AI-сервера и архив фото живут на контроллере
        data = os.path.join(ROOT, "data")
        real = self.mode != "sim"
        self.jobs = JobQueue(os.path.join(data, "queue.json") if real else None)
        self.photos = PhotoArchive(os.path.join(data, "photos")) if real else None
        # в симуляторе без настоящего llama-server вместо Qwen отвечает её имитация
        self.sim_llm = not real and not self.llm.local.configured
        self._last_photo_job = -1e18
        from .robot import Robot
        self.robot = Robot(cfg, self.hw if self.mode == "sim" else None,
                           floor_m2=float(cfg["greenhouse"].get("floor_m2", 1.0)))
        from .experiment import Experiments
        self.experiments = Experiments(self, cfg.setdefault("experiment", {}), os.path.join(data, "experiments"),
                                       persist=real)   # опыт A/B с таймлапсом
        from .voice import Voice
        self.voice = Voice(self, cfg.setdefault("voice", {}))   # свой голосовой помощник (спутник на Raspberry Pi)
        self.speed = float(cfg.get("sim", {}).get("speed", 120))
        self.paused = False
        self.history = deque(maxlen=6000)    # точка раз в 10 мин модельного времени ≈ 40 суток
        self._load_history()                  # на настоящей теплице история переживает перезапуск
        self.overrides = {}                   # устройство → (значение, до какого времени)
        self.vision = VisionResult()
        self.forecast = []
        self._fc_t = -1e18
        self._vis_t = -1e18
        self._hist_t = -1e18
        self._save_t = 0.0
        self.sp = None
        self.cmd = Commands()
        self._acc = 0.0
        if self.mode == "sim":
            self.hw.step(self.SUBSTEP)
            if self.engine.active:
                self.hw.start_crop(self.engine.profile)

    # ---------- один шаг управления ----------
    def step(self, dt: float) -> None:
        hw, eng = self.hw, self.engine
        hw.step(dt)
        r = hw.read()
        now = r.time
        if now - self._vis_t >= (600 if self.mode == "sim" else 60):
            self.vision = hw.vision()
            self._vis_t = now
        if now - self._fc_t >= 3600:
            # прогноз погоды из интернета; без сети — «завтра как вчера» по своим замерам
            self.forecast = hw.forecast(24) or self.persistence_forecast(now)
            self._fc_t = now
        sp = eng.setpoints(now) if eng.active else None
        lt = local(now)
        dli_today = eng.s.dli_sun + eng.s.dli_led
        pol = self.energy.plan(r, sp, self.forecast, dli_today, lt.hour + lt.minute / 60)
        # AI-сервер — отложенная нагрузка: будим и выключаем по энергии и наличию работы
        self.schedule_jobs(now)
        pending, oldest_age, report_due, backlog = self.ai_workload(now)
        self.ai.tick(now, dt, pol.mode, r.battery_soc, pending, oldest_age, report_due, backlog)
        if self.mode == "sim":
            hw.extra_load_w = self.ai.power_w() + self.robot.power_w()
        if sp is not None:
            cmd = self.ctrl.compute(now, r, sp, pol, dli_today)
        else:
            # теплица пустая: только защита от перегрева
            cmd = Commands(window=100 if r.air_temp > 30 else 0, fan=r.air_temp > 35)
            self.ctrl.notes = []
        # датчик молчит — не управляем вслепую по последнему известному значению
        if "air_temp" in r.stale:
            cmd.heater, cmd.fan, cmd.window = False, False, 0.0
        if "soil_moisture" in r.stale:
            cmd.pump = False
        # робот: обходы, опыление, точечный полив — каждое задание через правила
        self.robot.tick(now, dt, lt.hour + lt.minute / 60, self.robot_ctx(r, sp, pol), eng)
        if self.mode == "sim":
            self.experiments.sim_step(dt, now, r)
        self.experiments.tick(now)
        if not self.robot.pump_allowed():
            cmd.pump = False                 # поливает робот под каждый куст, а не насос на всю грядку
        # ручное управление поверх автоматики
        for dev, (val, until) in list(self.overrides.items()):
            if now > until:
                del self.overrides[dev]
            else:
                setattr(cmd, dev, val)
        hw.apply(cmd)
        eng.tick(now, dt, r, self.vision)
        self.agro.analyze(now, dt, r, sp, self.vision, eng, pol)
        if self.mode == "sim" and eng.active:
            st = eng.stage
            hw.plant_ctx = {"in_harvest": st.harvest, "risks": eng.profile.risks,
                            "soil_range": (st.soil[0], st.soil[1]), "light": (st.dli, st.photoperiod)}
        if eng.s.finished and self.mode == "sim" and hw.plant:
            eng.s.harvest_kg = round(hw.plant.yield_kg, 2)
        self.sp, self.cmd = sp, cmd
        acc = self.__dict__.setdefault("_pacc", dict.fromkeys(self.ACC_KEYS, 0.0))
        acc["pv"] += r.pv_w; acc["wind"] += r.wind_w; acc["load"] += r.load_w; acc["grid"] += r.grid_w; acc["n"] += 1
        # доли времени работы — для калибровки тепловой модели по ночам (helen/calibrate.py)
        acc["heat"] += 1.0 if cmd.heater else 0.0
        acc["fan"] += 1.0 if cmd.fan else 0.0
        acc["win"] += 1.0 if cmd.window > 0 else 0.0
        acc["ledp"] += cmd.led / 100.0
        if now - self._hist_t >= 600:
            self._hist_t = now
            n = max(1, acc["n"])
            avg = {k: round(acc[k] / n, 1) for k in ("pv", "wind", "load", "grid")}
            duty = {k: round(acc[k] / n, 3) for k in ("heat", "fan", "win", "ledp")}
            self._pacc = dict.fromkeys(self.ACC_KEYS, 0.0)
            point = {
                "t": now, "air": r.air_temp, "rh": r.air_rh, "soil": r.soil_moisture,
                "target": sp.temp_target if sp else None, "out": r.outdoor_temp,
                "ppfd": r.ppfd, "led": r.led, "soc": r.battery_soc, "pv": avg["pv"], "wind": avg["wind"],
                "load": avg["load"], "grid": avg["grid"], "co2": r.co2, "mode": pol.mode,
                "cover": round(self.vision.canopy_cover, 3), **duty,
                "soil_t": r.soil_temp, "mass_t": r.mass_temp,
            }
            self.history.append(point)
            self._save_point(point)
        if self.mode != "sim" and time.time() - self._save_t > 60:
            eng.save()
            self._save_t = time.time()

    ACC_KEYS = ("pv", "wind", "load", "grid", "n", "heat", "fan", "win", "ledp")

    # ---------- история на диске (на настоящей теплице) ----------
    def _history_path(self):
        return os.path.join(ROOT, "data", "history.jsonl") if self.mode != "sim" else None

    def _load_history(self) -> None:
        p = self._history_path()
        if not p or not os.path.exists(p):
            return
        try:
            with open(p, encoding="utf-8") as f:
                for line in f.readlines()[-self.history.maxlen:]:
                    try:
                        self.history.append(json.loads(line))
                    except ValueError:
                        pass            # строка оборвалась при отключении питания — пропускаем
        except OSError:
            pass

    def _save_point(self, point: dict) -> None:
        p = self._history_path()
        if not p:
            return
        try:
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps(point, ensure_ascii=False) + "\n")
            if os.path.getsize(p) > 8 * 1024 * 1024:       # ~60 суток — дальше обрезаем до того, что в памяти
                with open(p + ".tmp", "w", encoding="utf-8") as f:
                    for h in self.history:
                        f.write(json.dumps(h, ensure_ascii=False) + "\n")
                os.replace(p + ".tmp", p)
        except OSError:
            pass

    def calibration(self) -> dict:
        from .calibrate import fit
        with self.lock:
            pts = list(self.history)
        return fit(pts, self.cfg)

    def robot_ctx(self, r, sp, pol) -> dict:
        return {"energy_mode": pol.mode, "setpoints": sp, "soil": r.soil_moisture, "tank": r.tank_level}

    def robot_cmd(self, b: dict) -> dict:
        """Команды роботу из интерфейса: approve <вид> | task <вид> [кусты, мл] | cancel <id> | stop | enable."""
        with self.lock:
            r, now = self.hw.read(), self.hw.read().time
            ctx = self.robot_ctx(r, self.sp, self.energy.policy)
            self.robot.sync(self.engine)
            act = b.get("action")
            if act == "approve":
                return {"ok": True, "released": self.robot.approve(b["kind"])}
            if act == "stop":
                self.robot.stop(now, ctx)
                return {"ok": True}
            if act == "manual":
                return self.robot.manual(b, now, ctx)
            if act == "cancel":
                return {"ok": self.robot.cancel(int(b["id"]))}
            if act == "enable":
                self.robot.enabled = bool(b.get("value", True))
                return {"ok": True}
            if act == "task":
                t = self.robot.add(b["kind"], now, ctx, plants=b.get("plants"), ml=float(b.get("ml", 0)), source="human")
                return {"ok": t["status"] != "rejected", "task": {k: t[k] for k in ("id", "kind", "status", "reason")}}
        raise ValueError("unknown robot action")

    def persistence_forecast(self, now: float) -> list:
        """Прогноз без интернета: каждый час следующих суток ≈ тот же час вчера (по своей истории)."""
        if not self.history or self.history[-1]["t"] - self.history[0]["t"] < 20 * 3600:
            return []
        g = self.cfg["greenhouse"]
        k_pv = self.cfg["energy"]["pv_wp"] * 1.15 * 0.85 / 1000
        out, last_out = [], next((h["out"] for h in reversed(self.history) if h.get("out") is not None), None)
        for i in range(24):
            t0 = now + i * 3600 - 86400
            pts = [h for h in self.history if t0 <= h["t"] < t0 + 3600]
            if not pts:
                continue
            pv = sum(h["pv"] for h in pts) / len(pts)
            outs = [h["out"] for h in pts if h.get("out") is not None]
            temp = sum(outs) / len(outs) if outs else (last_out if last_out is not None else pts[0]["air"] - 5)
            out.append({"hour_offset": i, "pv_w": pv, "wind_w": sum(h["wind"] for h in pts) / len(pts),
                        "ghi": pv / k_pv if k_pv else 0.0, "wind_ms": 0.0, "temp": temp, "source": "history"})
        return out

    def ai_workload(self, now: float):
        """Работа для AI-сервера: (срочные задачи, возраст самой старой, нужен ли отчёт, вся очередь).

        Будят сервер только вопросы людей и отчёт. Фото — «попутная» работа: копятся и разбираются,
        когда сервер всё равно проснулся, поэтому обычно хватает одного сеанса в сутки.
        """
        c = self.jobs.counts()
        return c["question"], self.jobs.oldest_age(now), c["report"] > 0, sum(c.values())

    # ---------- очередь задач для AI-сервера ----------
    PHOTO_EVERY_S = 3 * 3600

    def schedule_jobs(self, now: float) -> None:
        """Ставит в очередь фото на разбор (раз в 3 часа днём) и ежедневный отчёт."""
        if not self.ai.enabled:
            return
        eng = self.engine
        if self.photos is not None and self.vision.image_path:
            self.photos.add_if_new(self.vision.image_path, now)
        if not eng.active:
            return
        lt = local(now)
        if 9 <= lt.hour < 18 and now - self._last_photo_job >= self.PHOTO_EVERY_S:
            path = self.photos.latest() if self.photos is not None else None
            if path or self.sim_llm:
                self.jobs.add("photo", {"path": path}, now)
                self._last_photo_job = now
        if lt.hour >= self.ai.c["report_hour"]:
            dk = int((now + 3 * 3600) // 86400)
            self.jobs.add("report", {"day": dk}, now, dedupe_key="report-%d" % dk)

    def worker_loop(self) -> None:
        """Отдельный поток: пока AI-сервер не спит, отдаёт ему задачи по одной."""
        while True:
            time.sleep(0.3 if self.mode == "sim" else 2)
            if self.sim_llm:
                continue        # в симуляторе задачи обрабатываются в такте модели (см. run_forever)
            try:
                self.work_once()
            except Exception:
                traceback.print_exc()

    def work_once(self) -> bool:
        with self.lock:
            if not self.ai.ready:
                return False
            job = self.jobs.take()
            if not job:
                return False
            self.ai.job_started(self.hw.now())
        # обращение к модели — без блокировки: управление теплицей не ждёт ответа
        state = self.state()
        ok, result = self.process_job(job, state)
        with self.lock:
            now = self.hw.now()
            self.jobs.finish(job, result, ok, now)
            if ok and job["kind"] == "photo" and result:
                result["applied"] = self.agro.apply_finding(result, self.engine, now)
            self.ai.job_finished(now)
        return True

    def process_job(self, job: dict, state: dict):
        kind, p = job["kind"], job["payload"]
        lang = p.get("lang", "ru")
        sim_note = ("\n\n(симуляция: на реальном сервере здесь ответит Qwen)" if lang == "ru"
                    else "\n\n(simulation: on the real server Qwen answers here)")
        if kind == "question":
            if self.sim_llm:
                return True, {"q": p["q"], "a": self.llm._expert(p["q"], state, lang) + sim_note, "source": "sim"}
            res = self.llm.ask(p["q"], state, lang, image_path=self.latest_photo(), prefer="local")
            return res["source"] != "expert", {"q": p["q"], "a": res["answer"], "source": res["source"]}
        if kind == "photo":
            if self.sim_llm:
                return True, self.sim_photo_finding(state)
            f = self.llm.analyze_photo(p.get("path"), state) if p.get("path") else None
            return f is not None, f
        if kind == "report":
            summary = self.day_summary()
            if self.sim_llm:
                return True, {"text": self.sim_report(summary, state), "source": "sim", "summary": summary}
            text = self.llm.daily_report(state, summary)
            return text is not None, {"text": text, "source": self.llm.provider_now(), "summary": summary}
        return False, None

    def latest_photo(self):
        return (self.photos.latest() if self.photos is not None else None) or self.vision.image_path

    def sim_photo_finding(self, state: dict) -> dict:
        """Имитация разбора фото в симуляторе: «видит» то же, что модель камеры симулятора."""
        v = state.get("vision") or {}
        if v.get("spots", 0) > 0.15:
            return {"plant_visible": True, "condition": "disease", "symptoms": ["бурые пятна на листьях"],
                    "suspected": "грибковая болезнь (симуляция)", "confidence": 0.75,
                    "advice_ru": "Удалите поражённые листья и проветрите теплицу.",
                    "advice_en": "Remove affected leaves and ventilate.", "source": "sim"}
        if v.get("yellowing", 0) > 0.3:
            return {"plant_visible": True, "condition": "stress", "symptoms": ["пожелтение листьев"],
                    "suspected": "нехватка азота или света (симуляция)", "confidence": 0.65,
                    "advice_ru": "Проверьте подкормку и досветку.", "advice_en": "Check feeding and lighting.",
                    "source": "sim"}
        return {"plant_visible": bool(v.get("emerged")), "condition": "healthy", "symptoms": [],
                "suspected": None, "confidence": 0.8, "advice_ru": "", "advice_en": "", "source": "sim"}

    def day_summary(self) -> dict:
        """Сводка последних суток из истории — основа ежедневного отчёта."""
        with self.lock:
            if not self.history:
                return {}
            t_end = self.history[-1]["t"]
            pts = [h for h in self.history if h["t"] >= t_end - 86400]
            events = [e["ru"] for e in self.engine.s.events if e["t"] >= t_end - 86400]
            dli = self.engine.s.dli_history[-1] if self.engine.s.dli_history else None

        def stat(key):
            v = [h[key] for h in pts if h.get(key) is not None]
            return {"min": round(min(v), 1), "max": round(max(v), 1), "avg": round(sum(v) / len(v), 1)} if v else None
        kwh = {k: round(sum(h.get(k, 0) for h in pts) / 6 / 1000, 2) for k in ("pv", "wind", "load", "grid")}
        modes = {}
        for h in pts:
            modes[h["mode"]] = modes.get(h["mode"], 0) + 1
        return {"температура": stat("air"), "влажность": stat("rh"), "почва": stat("soil"),
                "снаружи": stat("out"), "кВт·ч": kwh,
                "режимы_энергии_%": {k: round(100 * v / len(pts)) for k, v in modes.items()},
                "свет_вчера_DLI": dli, "события": events[-15:]}

    def sim_report(self, s: dict, state: dict) -> str:
        if not s:
            return "Данных за сутки пока мало."
        g = state.get("grow") or {}
        t, soil, k = s["температура"], s["почва"], s["кВт·ч"]
        tasks = [x["ru"].rstrip(".") for x in g.get("tasks", []) if not x.get("done")][:3]
        alerts = [a["ru"].rstrip(".") for a in (state.get("ai") or {}).get("alerts", [])][:3]
        return ("%s, стадия «%s», день %.0f. За сутки воздух %.1f–%.1f°C (в среднем %.1f), почва %.0f–%.0f%%. "
                "Энергия: солнце %.2f кВт·ч, ветер %.2f, потребление %.2f, сеть %.2f. %s %s"
                "\n\n(симуляция: на реальном сервере отчёт пишет Qwen)") % (
            g["crop"]["name"]["ru"], g["stage"]["name"]["ru"], g.get("day", 0),
            t["min"], t["max"], t["avg"], soil["min"], soil["max"],
            k["pv"], k["wind"], k["load"], k["grid"],
            ("Внимание: " + "; ".join(alerts) + ".") if alerts else "Отклонений нет.",
            ("Задачи на завтра: " + "; ".join(tasks)) if tasks else "Задач для вас нет.")

    def run_forever(self) -> None:
        last = time.time()
        while True:
            time.sleep(0.25 if self.mode == "sim" else 5)
            t = time.time()
            real_dt, last = t - last, t
            try:
                with self.lock:
                    if self.mode == "sim":
                        if self.paused:
                            continue
                        self._acc += real_dt * self.speed
                        n = 0
                        while self._acc >= self.SUBSTEP and n < 400:
                            self.step(self.SUBSTEP)
                            # виртуальная Qwen отвечает мгновенно — обрабатываем в такте модели,
                            # чтобы при ускорении времени очередь не отставала
                            while self.sim_llm and self.work_once():
                                pass
                            self._acc -= self.SUBSTEP
                            n += 1
                        if n >= 400:
                            self._acc = 0.0
                    else:
                        self.step(real_dt)
            except Exception:
                traceback.print_exc()

    # ---------- действия ----------
    def start(self, crop_id: str) -> None:
        with self.lock:
            now = self.hw.now()
            self.engine.start(crop_id, now)
            self.agro = Agronomist()
            self.history.clear()
            self._hist_t = -1e18
            if self.mode == "sim":
                self.hw.start_crop(self.engine.profile)
            self.engine.save()

    def stop(self) -> None:
        with self.lock:
            self.engine.stop(self.hw.now())
            if self.mode == "sim":
                self.hw.stop_crop()

    def complete_task(self, task_id: int) -> bool:
        with self.lock:
            t = self.engine.complete_task(task_id, self.hw.now())
            if t and t.action == "refill_tank" and self.mode == "sim":
                self.hw.refill_tank()
            self.engine.save()
            return t is not None

    def set_sim(self, speed=None, scenario=None, paused=None) -> None:
        if self.mode != "sim":
            return
        with self.lock:
            if speed is not None:
                self.speed = max(1.0, min(20000.0, float(speed)))
            if paused is not None:
                self.paused = bool(paused)
            if scenario and scenario != self.hw.scenario:
                crop = self.engine.s.crop_id
                self.hw.set_scenario(scenario)
                self.hw.step(self.SUBSTEP)
                self.history.clear()
                self._hist_t = self._fc_t = self._vis_t = -1e18
                if crop:
                    self.start(crop)

    def set_energy(self, grid_only_for_survival=None) -> None:
        with self.lock:
            if grid_only_for_survival is not None:
                self.cfg["energy"]["grid_only_for_survival"] = bool(grid_only_for_survival)

    def override(self, device: str, value, minutes: float) -> None:
        if device not in ("window", "fan", "heater", "pump", "led", "screen", "humidifier", "shade"):
            raise ValueError(device)
        with self.lock:
            if value is None:
                self.overrides.pop(device, None)
            else:
                if device in ("fan", "heater", "pump", "screen", "humidifier"):
                    value = bool(value)
                else:
                    value = float(value)
                self.overrides[device] = (value, self.hw.now() + minutes * 60)

    # ---------- состояние для интерфейса ----------
    def state(self) -> dict:
        llm_status = self.llm.status()       # может сходить в сеть — делаем это без блокировки
        if self.sim_llm and self.ai.ready:
            llm_status["provider"] = "sim"
        with self.lock:
            r = self.hw.read()
            now = r.time
            pol = self.energy.policy
            d = {
                "mode": self.mode,
                "hardware_name": getattr(self.hw, "title", None),
                "safety": self.safety_status(),
                "io": self.hw.status() if hasattr(self.hw, "status") else None,
                "time": now,
                "readings": r.to_dict(),
                "setpoints": self.sp.to_dict() if self.sp else None,
                "commands": self.cmd.to_dict(),
                "energy": pol.to_dict(),
                "decisions": self.ctrl.notes,
                "grow": self.engine.summary(now),
                "ai": self.agro.summary(),
                "vision": self.vision.to_dict(),
                "overrides": {k: {"value": v, "until": u} for k, (v, u) in self.overrides.items()},
                "llm_online": llm_status["provider"] in ("local", "cloud"),
                "llm": llm_status,
                "ai_server": self.ai.summary(),
                "jobs": self.jobs.counts(),
                "reports": [{"t": j["finished"], "text": j["result"]["text"], "source": j["result"]["source"]}
                            for j in self.jobs.done("report", 3)][::-1],
                "chat_answers": [{"id": j["id"], "t": j["finished"], **j["result"]}
                                 for j in self.jobs.done("question", 10)],
                "vlm": self.agro.vlm_finding,
                "robot": self.robot.state(now) if self.robot.enabled else {"enabled": False},
                "energy_cfg": {k: self.cfg["energy"][k] for k in ("pv_wp", "wind_rated_w", "battery_wh",
                                                                  "battery_min_soc", "grid_backup", "grid_only_for_survival")},
                "greenhouse_cfg": {k: self.cfg["greenhouse"].get(k) for k in ("led_watts", "heater_watts",
                                                                             "thermal_mass_liters", "night_screen", "roller_shade", "tank_liters",
                                                                             "humidifier")},
                "forecast": [{"h": f["hour_offset"], "ghi": round(f["ghi"]), "wind": round(f["wind_ms"], 1),
                              "temp": round(f["temp"], 1)} for f in self.forecast[:24]],
            }
            if self.mode == "sim":
                d["sim"] = {"speed": self.speed, "paused": self.paused, "scenario": self.hw.scenario,
                            "wind_ms": round(getattr(self.hw, "wind_ms", 0.0), 1),
                            "energy_today": {k: round(v, 1) for k, v in self.hw.energy_today.items()},
                            "plant": None if not self.hw.plant else {
                                "cover": round(self.hw.plant.cover, 3), "health": round(self.hw.plant.health, 3),
                                "yield_kg": round(self.hw.plant.yield_kg, 2), "emerged": self.hw.plant.emerged,
                                "fruits": self.hw.plant.fruits}}
            return d

    # ---------- настройки из веб-интерфейса ----------
    def update_settings(self, changes: dict) -> dict:
        res = self.settings.update(changes)
        if not res.get("ok"):
            return res
        with self.lock:
            self.ctrl.refresh(self.cfg)                       # жалюзи, координаты
            rb = self.cfg.get("robot") or {}
            self.robot.enabled = bool(rb.get("enabled", self.robot.enabled))
            self.robot.cfg["irrigation"] = rb.get("irrigation", self.robot.cfg["irrigation"])
            for k in ("camera_url", "overview_url"):
                self.robot.cfg[k] = rb.get(k, self.robot.cfg.get(k, ""))
        if any(k.startswith("telegram.") for k in res["changed"]):
            self.restart_bot()
        self.restart_pending = sorted(set(self.restart_pending) | set(res["restart_needed"]))
        res["restart_pending"] = self.restart_pending
        return res

    def restart_bot(self) -> None:
        from .notify.telegram import TelegramBot
        if self.bot is not None:
            self.bot.stop_ev.set()
        self.bot = TelegramBot(self.cfg, self)
        self.bot.start()

    def settings_page(self) -> dict:
        tg = self.bot
        return {"schema": self.settings.schema(), "values": self.settings.values(),
                "restart_pending": self.restart_pending,
                "telegram": {"running": bool(tg and tg.enabled), "owners": len(tg.chat_ids) if tg else 0,
                             "last_error": getattr(tg, "last_error", None)}}

    def safety_status(self):
        """Состояние независимого защитного слоя (helen-safety), если он запущен."""
        if self.mode != "field":
            return None
        try:
            with open(os.path.join(ROOT, "data", "safety_state.json"), encoding="utf-8") as f:
                s = json.load(f)
            s["online"] = time.time() - s.get("t", 0) < 60
            return s
        except (OSError, ValueError):
            return {"online": False}

    def history_since(self, hours: float, raw: bool = False) -> list:
        with self.lock:
            if not self.history:
                return []
            t_end = self.history[-1]["t"]
            pts = [h for h in self.history if h["t"] >= t_end - hours * 3600]
        if raw:
            return pts                       # все десятиминутки — для калибровки
        step = max(1, len(pts) // 400)
        return pts[::step]

    def chat(self, q: str, lang: str) -> dict:
        """Вопрос из чата. Сервер не спит — отвечает модель; спит — эксперт сразу, а вопрос в очередь."""
        ctx = self.state()
        ctx.pop("forecast", None)
        ctx["grow"].pop("events", None)
        if self.llm.provider_now() in ("local", "cloud"):
            res = self.llm.ask(q, ctx, lang, image_path=self.latest_photo())
            if res["source"] != "expert":
                return res
        if self.sim_llm and self.ai.ready:
            note = ("\n\n(симуляция: на реальном сервере здесь ответит Qwen)" if lang == "ru"
                    else "\n\n(simulation: on the real server Qwen answers here)")
            return {"answer": self.llm._expert(q, ctx, lang) + note, "source": "sim"}
        res = {"answer": self.llm._expert(q, ctx, lang), "source": "expert"}
        if self.ai.enabled:
            with self.lock:
                j = self.jobs.add("question", {"q": q, "lang": lang}, self.hw.now())
            res["queued"] = j["id"]
            res["answer"] += ("\n\nAI-сервер сейчас спит, вопрос поставлен в очередь: подробный ответ Qwen "
                              "появится здесь, когда сервер проснётся." if lang == "ru" else
                              "\n\nThe AI server is asleep; your question is queued and Qwen's detailed answer "
                              "will appear here when it wakes.")
        return res


# Файлы интерфейса, которые сервер отдаёт как есть: путь → (файл в web/, тип, кэширование)
STATIC = {
    "/fonts/Nunito.ttf": ("fonts/Nunito.ttf", "font/ttf", "max-age=604800"),
    "/fonts/PlayfairDisplay.ttf": ("fonts/PlayfairDisplay.ttf", "font/ttf", "max-age=604800"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json", "no-cache"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8", "no-cache"),
    "/icons/icon-192.png": ("icons/icon-192.png", "image/png", "max-age=604800"),
    "/icons/icon-512.png": ("icons/icon-512.png", "image/png", "max-age=604800"),
    "/icons/maskable-512.png": ("icons/maskable-512.png", "image/png", "max-age=604800"),
    "/icons/apple-touch-icon.png": ("icons/apple-touch-icon.png", "image/png", "max-age=604800"),
    "/icons/favicon-32.png": ("icons/favicon-32.png", "image/png", "max-age=604800"),
    "/favicon.ico": ("icons/favicon-32.png", "image/png", "max-age=604800"),
}


def make_handler(gh: Greenhouse):
    web_dir = os.path.join(ROOT, "web")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path in ("/", "/index.html"):
                with open(os.path.join(web_dir, "index.html"), "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif u.path in STATIC:
                # шрифты, иконки, манифест и сервис-воркер лежат в проекте: всё работает без интернета
                rel, ctype, cache = STATIC[u.path]
                with open(os.path.join(web_dir, rel), "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", cache)
                if u.path == "/sw.js":
                    self.send_header("Service-Worker-Allowed", "/")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/api/settings":
                self._json(gh.settings_page())
            elif u.path == "/api/state":
                self._json(gh.state())
            elif u.path == "/api/profiles":
                self._json([p.summary() for p in gh.profiles.values()])
            elif u.path == "/api/robot":
                with gh.lock:
                    self._json(gh.robot.state(gh.hw.read().time))
            elif u.path in ("/api/robot/stream/head", "/api/robot/stream/overview"):
                # видео камер робота идёт через HELEN: один адрес для телефона и планшета,
                # работает и там, где сама камера в другой подсети или недоступна напрямую
                key = "camera_url" if u.path.endswith("head") else "overview_url"
                self._proxy_stream(gh.robot.cfg.get(key) or "", gh.robot.video_seen, key)
            elif u.path == "/api/robot/live":
                with gh.lock:
                    self._json(gh.robot.live_state())
            elif u.path == "/api/experiments":
                with gh.lock:
                    self._json(gh.experiments.summary())
            elif u.path.startswith("/api/experiments/"):
                parts = u.path.split("/")[3:]
                if len(parts) == 4 and parts[1] == "photo":
                    p = gh.experiments.photo_path(parts[0], parts[2], parts[3])
                    if not p:
                        self._json({"error": "not found"}, 404)
                        return
                    with open(p, "rb") as f:
                        body = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Cache-Control", "max-age=86400")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                with gh.lock:
                    e = gh.experiments.get(parts[0])
                    self._json(json.loads(json.dumps(e)) if e else {"error": "not found"}, 200 if e else 404)
            elif u.path == "/api/voice":
                self._json(gh.voice.status())
            elif u.path == "/api/voice/announce":
                self._json(gh.voice.announcements(int(q.get("after", ["0"])[0])))
            elif u.path == "/api/calibration":
                self._json(gh.calibration())
            elif u.path == "/api/history":
                self._json(gh.history_since(float(q.get("hours", ["48"])[0]), raw=q.get("raw", ["0"])[0] == "1"))
            else:
                self._json({"error": "not found"}, 404)

        def _proxy_stream(self, url: str, seen: dict, key: str):
            import urllib.request
            if not url.startswith(("http://", "https://")):
                self._json({"error": "camera not configured"}, 404)
                return
            try:
                src = urllib.request.urlopen(url, timeout=5)
            except Exception as e:                 # камера выключена или адрес неверный
                self._json({"error": "camera unreachable: %s" % e}, 502)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", src.headers.get("Content-Type", "multipart/x-mixed-replace"))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                while True:
                    chunk = src.read1(65536) if hasattr(src, "read1") else src.read(4096)
                    if not chunk:
                        break
                    seen[key] = time.monotonic()        # пульт видит, если кадры перестали идти
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass                                # человек закрыл пульт
            finally:
                src.close()

        def do_POST(self):
            u = urlparse(self.path)
            if u.path == "/api/experiments/upload":       # фото лотка с телефона: тело — сам JPEG
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 0 or n > 8 * 1024 * 1024:
                    self._json({"error": "нужно фото JPEG до 8 МБ"}, 400)
                    return
                data = self.rfile.read(n)
                try:
                    side = parse_qs(u.query).get("side", ["B"])[0]
                    self._json({"ok": True, "frame": gh.experiments.upload(side, data)})
                except ValueError as e:
                    self._json({"error": str(e)}, 400)
                return
            try:
                b = self._body()
                if u.path == "/api/start":
                    gh.start(b["crop"])
                    self._json({"ok": True})
                elif u.path == "/api/stop":
                    gh.stop()
                    self._json({"ok": True})
                elif u.path.startswith("/api/task/") and u.path.endswith("/done"):
                    self._json({"ok": gh.complete_task(int(u.path.split("/")[3]))})
                elif u.path == "/api/chat":
                    self._json(gh.chat(b.get("q", ""), b.get("lang", "ru")))
                elif u.path == "/api/sim":
                    gh.set_sim(b.get("speed"), b.get("scenario"), b.get("paused"))
                    self._json({"ok": True})
                elif u.path == "/api/ai/wake":
                    gh.ai.request_wake()
                    self._json({"ok": True})
                elif u.path == "/api/energy":
                    gh.set_energy(b.get("grid_only_for_survival"))
                    self._json({"ok": True})
                elif u.path == "/api/settings":
                    self._json(gh.update_settings(b.get("changes") or {}))
                elif u.path == "/api/settings/reset":
                    gh.settings.reset()
                    gh.restart_pending = ["*"]
                    self._json({"ok": True, "restart_pending": gh.restart_pending})
                elif u.path.startswith("/api/telegram/"):
                    from .notify import telegram as tgm
                    self._json(tgm.wizard(gh, u.path.rsplit("/", 1)[-1], b))
                elif u.path == "/api/robot":
                    self._json(gh.robot_cmd(b))
                elif u.path == "/api/experiments":
                    act, ex = b.get("action"), gh.experiments
                    if act == "start":
                        crop = b.get("crop") or (gh.engine.profile.id if gh.engine.active else "")
                        self._json({"ok": True, "experiment": ex.start(b.get("name", ""), crop, b.get("b_label", "Подоконник"),
                                                                      b.get("b_url", ""), float(b.get("every_min", 60)),
                                                                      b.get("a_url", ""))})
                    elif act == "finish":
                        g = lambda k: None if b.get(k) in (None, "") else float(str(b[k]).replace(",", "."))
                        self._json({"ok": True, "result": ex.finish(g("grams_a"), g("grams_b"))})
                    elif act == "note":
                        ex.note(str(b.get("text", "")))
                        self._json({"ok": True})
                    elif act == "delete":
                        self._json({"ok": ex.delete(str(b.get("id", "")))})
                    else:
                        raise ValueError("unknown experiment action")
                elif u.path == "/api/voice":
                    if not gh.voice.enabled:
                        self._json({"error": "voice disabled"}, 403)
                    else:
                        self._json(gh.voice.respond(str(b.get("text", ""))[:500], b.get("state") or {},
                                                    str(b.get("satellite", "voice"))[:40]))
                elif u.path == "/api/override":
                    gh.override(b["device"], b.get("value"), float(b.get("minutes", 30)))
                    self._json({"ok": True})
                else:
                    self._json({"error": "not found"}, 404)
            except (KeyError, ValueError) as e:
                self._json({"error": str(e)}, 400)

    return H


def main():
    ap = argparse.ArgumentParser(description="HELEN — автономная AI-теплица")
    ap.add_argument("--config", default=os.path.join(ROOT, "config.yaml"))
    ap.add_argument("--mode", choices=["sim", "field", "wirenboard"])
    ap.add_argument("--hardware", help="файл описания железа, например hardware/raspberrypi-modbus.yaml")
    ap.add_argument("--port", type=int)
    a = ap.parse_args()
    cfg = load_config(a.config, a.hardware)
    if a.mode:
        cfg["mode"] = "field" if a.mode == "wirenboard" else a.mode
    from .settings import Settings
    Settings(cfg).apply_saved()          # изменения со страницы «Настройки» — поверх config.yaml
    gh = Greenhouse(cfg)
    threading.Thread(target=gh.run_forever, daemon=True).start()
    threading.Thread(target=gh.worker_loop, daemon=True).start()
    gh.restart_bot()
    if gh.bot.enabled:
        print("Telegram-бот включён: чатов-хозяев %d" % len(gh.bot.chat_ids))
    host = cfg["http"].get("host", "0.0.0.0")
    port = a.port or cfg["http"].get("port", 8090)
    srv = ThreadingHTTPServer((host, port), make_handler(gh))
    print("HELEN (%s) — http://%s:%d" % (gh.mode, "localhost" if host == "0.0.0.0" else host, port))
    srv.serve_forever()


if __name__ == "__main__":
    main()

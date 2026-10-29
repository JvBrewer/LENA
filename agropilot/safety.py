"""agropilot-safety — независимый защитный слой (отдельный процесс, любой Linux).

Работает параллельно с основной программой AgroPilot, но не зависит от неё:
у него свои подключения к датчикам и реле через те же драйверы (MQTT, Modbus, 1-Wire).

1. Аварийные пороги — действуют всегда:
   перегрев → обогрев выкл, вентилятор вкл, форточка открыта;
   заморозок → обогрев вкл, форточка закрыта;
   насос работает дольше лимита → выключить.
2. Сторожевой таймер: AgroPilot каждые несколько секунд обновляет файл-пульс.
   Если пульса нет дольше heartbeat_s (основная программа упала, зависла, обновляется),
   включается простой резервный режим: термостат и полив по порогу.
3. Состояние пишется в data/safety_state.json — основная программа показывает его в интерфейсе.

Запуск:  python3 -m agropilot.safety [--config config.yaml] [--hardware hardware/xxx.yaml]
Для Wiren Board дополнительно можно включить правила WB-Rules (wb-rules/) — ещё один
уровень защиты внутри самого контроллера.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .config import load_config, ROOT
from .io import Point, make_driver

LIMITS = {
    "overheat_c": 38.0, "frost_c": 5.0, "pump_max_s": 120, "heartbeat_s": 300,
    "fb_heat_below_c": 12.0, "fb_vent_above_c": 28.0, "fb_soil_below": 50.0,
    "fb_pump_s": 20, "fb_pump_every_s": 1800,
}


@dataclass
class SafetyState:
    pump_on_since: Optional[float] = None
    last_fb_pump: float = -1e18
    fallback: bool = False
    alarm: str = ""
    events: List[dict] = field(default_factory=list)


def decide(now: float, v: Dict[str, Optional[float]], heartbeat_age: float, st: SafetyState,
           lim: dict) -> Dict[str, object]:
    """Чистая функция: по показаниям решает, какие команды принудительно отдать.

    v — показания: air_temp, soil_moisture и (если удаётся прочитать) состояние насоса pump_state.
    Возвращает {точка: значение}; 'window' — желаемое открытие 0/100.
    """
    out: Dict[str, object] = {}
    t, soil = v.get("air_temp"), v.get("soil_moisture")
    st.alarm = ""

    # насос: сколько уже работает
    pump = v.get("pump_state")
    if pump is not None:
        if pump > 0 and st.pump_on_since is None:
            st.pump_on_since = now
        elif pump <= 0:
            st.pump_on_since = None
    if st.pump_on_since is not None and now - st.pump_on_since > lim["pump_max_s"]:
        out["pump"] = False
        st.alarm = "Насос выключен: работал дольше %d с" % lim["pump_max_s"]
        st.pump_on_since = None

    st.fallback = heartbeat_age > lim["heartbeat_s"]

    if t is not None and t > lim["overheat_c"]:
        out.update(heater=False, fan=True, window=100)
        st.alarm = "Перегрев %.1f°C" % t
    elif t is not None and t < lim["frost_c"]:
        out.update(heater=True, window=0)
        st.alarm = "Угроза заморозка %.1f°C" % t
    elif st.fallback and t is not None:
        # резервный режим: простой термостат
        out["heater"] = t < lim["fb_heat_below_c"]
        out["fan"] = t > lim["fb_vent_above_c"] + 3
        if t > lim["fb_vent_above_c"]:
            out["window"] = 100
        elif t < lim["fb_vent_above_c"] - 3:
            out["window"] = 0

    if st.fallback:
        if soil is not None and soil < lim["fb_soil_below"] and now - st.last_fb_pump > lim["fb_pump_every_s"]:
            out["pump"] = True
            out["_pump_off_after"] = lim["fb_pump_s"]
            st.last_fb_pump = now
        if t is None:
            st.alarm = st.alarm or "Нет данных о температуре воздуха"
    return out


class SafetyService:
    def __init__(self, cfg: dict):
        hw = cfg["hardware"]
        self.lim = dict(LIMITS, **(cfg.get("safety") or {}))
        self.heartbeat_file = os.path.join(ROOT, (hw.get("heartbeat") or {}).get("file", "data/heartbeat"))
        self.state_file = os.path.join(ROOT, "data", "safety_state.json")
        self.sensors = {k: Point.from_cfg(k, "sensor", c) for k, c in (hw.get("sensors") or {}).items()
                        if k in ("air_temp", "soil_moisture")}
        self.act = {k: Point.from_cfg(k, "actuator", c) for k, c in (hw.get("actuators") or {}).items()}
        self.window_type = (hw.get("window") or {}).get("type", "two_relays" if "window_open" in self.act else "position")
        self.travel = float((hw.get("window") or {}).get("travel_s", 20))
        self.drivers = {}
        for n, c in (hw.get("drivers") or {}).items():
            c = dict(c, client_id="agropilot-safety-" + n, read_actuators=True)
            self.drivers[n] = make_driver(n, c)
        for n, d in self.drivers.items():
            d.start([p for p in list(self.sensors.values()) + list(self.act.values()) if p.driver == n])
        self.st = SafetyState()
        self._off_at: Dict[str, float] = {}

    def _read(self, p: Point, max_age: float = 300) -> Optional[float]:
        got = self.drivers[p.driver].read(p)
        return got[0] if got and time.time() - got[1] <= max_age else None

    def _write(self, key: str, value) -> None:
        p = self.act.get(key)
        if p is None:
            return
        try:
            if p.spec.get("binary") and not isinstance(value, bool):
                value = float(value) > 0
            self.drivers[p.driver].write(p, value)
        except Exception:
            pass

    def _window(self, target: int) -> None:
        if self.window_type == "position":
            self._write("window", target)
        elif self.window_type == "two_relays":
            self._write("window_close" if target else "window_open", False)
            self._write("window_open" if target else "window_close", True)
            self._off_at["window_open" if target else "window_close"] = time.time() + self.travel + 2

    def heartbeat_age(self) -> float:
        try:
            with open(self.heartbeat_file) as f:
                return time.time() - float(f.read().strip() or 0)
        except (OSError, ValueError):
            return 1e9

    def step(self) -> dict:
        now = time.time()
        for d in self.drivers.values():
            if hasattr(d, "poll_once"):
                d.poll_once()
        v = {k: self._read(p) for k, p in self.sensors.items()}
        if "pump" in self.act:
            v["pump_state"] = self._read(self.act["pump"], 60)
        out = decide(now, v, self.heartbeat_age(), self.st, self.lim)
        for key, val in out.items():
            if key == "window":
                self._window(int(val))
            elif key == "_pump_off_after":
                self._off_at["pump"] = now + float(val)
            else:
                self._write(key, val)
        for key, t_off in list(self._off_at.items()):
            if now >= t_off:
                self._write(key, False)
                del self._off_at[key]
        status = {"t": now, "fallback": self.st.fallback, "alarm": self.st.alarm, "values": v,
                  "forced": {k: val for k, val in out.items() if not k.startswith("_")}}
        try:
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            with open(self.state_file + ".tmp", "w", encoding="utf-8") as f:
                json.dump(status, f, ensure_ascii=False)
            os.replace(self.state_file + ".tmp", self.state_file)
        except OSError:
            pass
        return status

    def run(self, every_s: float = 5.0) -> None:
        print("agropilot-safety: защитный слой запущен")
        while True:
            try:
                s = self.step()
                if s["alarm"] or s["fallback"]:
                    print(time.strftime("%H:%M:%S"), "резервный режим" if s["fallback"] else "", s["alarm"])
            except Exception as e:
                print("agropilot-safety: ошибка шага:", e)
            time.sleep(every_s)


def main():
    ap = argparse.ArgumentParser(description="AgroPilot — независимый защитный слой")
    ap.add_argument("--config")
    ap.add_argument("--hardware")
    a = ap.parse_args()
    cfg = load_config(a.config, a.hardware)
    if not cfg.get("hardware"):
        raise SystemExit("нет описания железа: укажите hardware_file в config.yaml или --hardware")
    SafetyService(cfg).run()


if __name__ == "__main__":
    main()

"""LLM-агроном: отвечает на вопросы человеческим языком по данным теплицы.

С ключом API работает через Claude (Anthropic Messages API, без SDK — только urllib).
Без ключа отвечает встроенный экспертный режим по шаблонам — для выставок без интернета.
"""
from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime, timezone, timedelta

MSK = timezone(timedelta(hours=3))

SYSTEM_RU = """Ты — AI-агроном автономной умной теплицы AgroPilot (макет 1×1 м, грунт, энергия от солнца, ветра и АКБ).
Тебе передают текущие данные датчиков, профиль культуры, стадию, энергобаланс, тревоги и задачи.
Отвечай кратко и по делу, как опытный агроном: что происходит, почему, что сделать человеку.
Опирайся только на переданные данные; если данных не хватает — так и скажи.
Не выдумывай показания. Числа бери из контекста."""

SYSTEM_EN = """You are the AI agronomist of AgroPilot, an autonomous smart greenhouse (1×1 m model, soil, powered by solar, wind and battery).
You receive live sensor data, the crop profile, current stage, energy balance, alerts and tasks.
Answer briefly like an experienced grower: what is happening, why, what the human should do.
Use only the given data; say so if it is insufficient. Never invent readings."""


def _fmt_date(t, lang):
    if not t:
        return "—"
    d = datetime.fromtimestamp(t, MSK)
    return d.strftime("%d.%m %H:%M") if lang == "ru" else d.strftime("%b %d %H:%M")


class LLMAgronomist:
    def __init__(self, cfg: dict):
        c = cfg.get("llm", {})
        self.model = c.get("model", "claude-sonnet-5-5")
        self.key = os.environ.get(c.get("api_key_env", "ANTHROPIC_API_KEY"))

    @property
    def online(self) -> bool:
        return bool(self.key)

    def ask(self, question: str, ctx: dict, lang: str = "ru") -> dict:
        if self.key:
            try:
                return {"answer": self._ask_claude(question, ctx, lang), "source": "llm"}
            except Exception as e:  # сеть пропала — не оставляем человека без ответа
                ans = self._expert(question, ctx, lang)
                note = "\n\n(LLM недоступна: %s — ответ встроенного эксперта)" % e if lang == "ru" \
                    else "\n\n(LLM unavailable: %s — built-in expert answer)" % e
                return {"answer": ans + note, "source": "expert"}
        return {"answer": self._expert(question, ctx, lang), "source": "expert"}

    def _ask_claude(self, question: str, ctx: dict, lang: str) -> str:
        body = {
            "model": self.model,
            "max_tokens": 700,
            "system": SYSTEM_RU if lang == "ru" else SYSTEM_EN,
            "messages": [{"role": "user", "content":
                          "Данные теплицы (JSON):\n" + json.dumps(ctx, ensure_ascii=False)[:12000]
                          + "\n\nВопрос: " + question}],
        }
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
            headers={"x-api-key": self.key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=40) as resp:
            data = json.loads(resp.read())
        return "".join(b.get("text", "") for b in data.get("content", []))

    # ---------- встроенный экспертный режим ----------
    def _expert(self, q: str, ctx: dict, lang: str) -> str:
        ql = q.lower()
        ru = lang == "ru"
        grow = ctx.get("grow", {})
        r = ctx.get("readings", {})
        sp = ctx.get("setpoints") or {}
        en = ctx.get("energy", {})
        ai = ctx.get("ai", {})
        if not grow.get("active") and not grow.get("finished"):
            return "Сейчас ничего не выращивается. Выберите культуру и нажмите «Начать»." if ru \
                else "Nothing is growing now. Pick a crop and press Start."
        crop = grow["crop"]["name"]["ru" if ru else "en"]
        stage = grow["stage"]["name"]["ru" if ru else "en"]
        fc = grow.get("forecast", {})
        parts = []

        def has(*words):
            return any(w in ql for w in words)

        if has("урож", "собир", "когда", "harvest", "when", "ready"):
            if ru:
                parts.append("%s, стадия «%s», день %.0f. Начало сбора по прогнозу: %s, конец цикла: %s. "
                             "Скорость развития %.0f%% от оптимума — прогноз пересчитывается по фактической температуре."
                             % (crop, stage, grow["day"], _fmt_date(fc.get("harvest_start"), lang),
                                _fmt_date(fc.get("finish"), lang), fc.get("rate", 1) * 100))
            else:
                parts.append("%s, stage “%s”, day %.0f. Harvest expected from %s, cycle ends %s. "
                             "Development speed %.0f%% of optimum; the forecast follows actual temperature."
                             % (crop, stage, grow["day"], _fmt_date(fc.get("harvest_start"), lang),
                                _fmt_date(fc.get("finish"), lang), fc.get("rate", 1) * 100))
        if has("энерг", "акб", "батар", "солн", "ветер", "energy", "battery", "solar", "wind", "power"):
            mode = en.get("mode_name", {}).get("ru" if ru else "en", "")
            reasons = "; ".join(x["ru" if ru else "en"] for x in en.get("reasons", []))
            if ru:
                parts.append("Энергия: режим «%s». АКБ %.0f%% (%.0f Вт·ч), сейчас солнце %.0f Вт, ветер %.0f Вт, нагрузка %.0f Вт. %s."
                             % (mode, r.get("battery_soc", 0), en.get("battery_wh", 0), r.get("pv_w", 0),
                                r.get("wind_w", 0), r.get("load_w", 0), reasons))
            else:
                parts.append("Energy: mode “%s”. Battery %.0f%% (%.0f Wh), solar %.0f W, wind %.0f W, load %.0f W. %s."
                             % (mode, r.get("battery_soc", 0), en.get("battery_wh", 0), r.get("pv_w", 0),
                                r.get("wind_w", 0), r.get("load_w", 0), reasons))
        if has("дела", "состоян", "как ", "здоров", "status", "how", "health") or not parts:
            alerts = ai.get("alerts", [])
            if ru:
                s = ("%s, стадия «%s», день %.0f. Воздух %.1f°C (цель %.1f), влажность %.0f%%, почва %.0f%%, свет за сутки %.1f моль/м². "
                     "Индекс здоровья %.0f/100." % (crop, stage, grow["day"], r.get("air_temp", 0), sp.get("temp_target", 0),
                                                    r.get("air_rh", 0), r.get("soil_moisture", 0),
                                                    grow["dli"]["sun"] + grow["dli"]["led"], ai.get("health_index", 0)))
                s += (" Внимание: " + "; ".join(a["ru"] for a in alerts[:3]) + ".") if alerts else " Отклонений нет."
            else:
                s = ("%s, stage “%s”, day %.0f. Air %.1f°C (target %.1f), RH %.0f%%, soil %.0f%%, light today %.1f mol/m². "
                     "Health index %.0f/100." % (crop, stage, grow["day"], r.get("air_temp", 0), sp.get("temp_target", 0),
                                                 r.get("air_rh", 0), r.get("soil_moisture", 0),
                                                 grow["dli"]["sun"] + grow["dli"]["led"], ai.get("health_index", 0)))
                s += (" Attention: " + "; ".join(a["en"] for a in alerts[:3]) + ".") if alerts else " No issues."
            parts.append(s)
        if has("делать", "задач", "нужно", "todo", "task", "should", "do "):
            open_t = [t for t in grow.get("tasks", []) if not t["done"]]
            if open_t:
                parts.append(("Задачи для вас: " if ru else "Your tasks: ")
                             + " ".join("%d) %s" % (i + 1, t["ru" if ru else "en"]) for i, t in enumerate(open_t[:4])))
            else:
                parts.append("Сейчас от вас ничего не требуется, теплица справляется сама." if ru
                             else "Nothing needed from you right now; the greenhouse is handling it.")
        if has("полив", "вод", "water", "irrigat"):
            nh = ai.get("next_irrigation_h")
            parts.append(("Почва %.0f%%, норма %.0f–%.0f%%. Следующий полив примерно через %.1f ч (модель высыхания обучена на %d замерах)."
                          if ru else "Soil %.0f%%, target %.0f–%.0f%%. Next irrigation in about %.1f h (drying model trained on %d samples).")
                         % (r.get("soil_moisture", 0), sp.get("soil_min", 0), sp.get("soil_max", 0), nh or 0,
                            ai.get("dry_model", {}).get("samples", 0)))
        return " ".join(parts)

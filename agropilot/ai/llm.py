"""LLM-агроном: отвечает на вопросы человеческим языком и разбирает фото растений.

Кто отвечает (порядок задаётся в config.yaml → llm.order):
  local  — локальная модель (Qwen3.5 на сервере с V100) через llama.cpp `llama-server`.
           API совместим с OpenAI: POST /v1/chat/completions, картинки — как data:URL.
  cloud  — Claude API (Anthropic). По умолчанию выключено: теплица автономная.
  expert — встроенный экспертный режим по шаблонам. Работает всегда, без сети.

Всё на стандартной библиотеке Python (urllib), без SDK: на Wiren Board ничего ставить не нужно.

Принцип безопасности: модель только советует. Её ответ превращается в текст для
человека или в структурированную находку (analyze_photo), которую дальше
обрабатывает AI-агроном с жёсткими ограничениями. Реле модель не трогает.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from typing import Callable, List, Optional

MSK = timezone(timedelta(hours=3))

SYSTEM_RU = """Ты — AI-агроном автономной умной теплицы AgroPilot (макет 1×1 м, грунт, энергия от солнца, ветра и АКБ).
Тебе передают текущие данные датчиков, профиль культуры, стадию, энергобаланс, тревоги и задачи, иногда — фото с камеры.
Отвечай по-русски, кратко и по делу, как опытный агроном: что происходит, почему, что сделать человеку.
Опирайся только на переданные данные; если данных не хватает — так и скажи. Не выдумывай показания."""

SYSTEM_EN = """You are the AI agronomist of AgroPilot, an autonomous smart greenhouse (1×1 m model, soil, powered by solar, wind and battery).
You receive live sensor data, the crop profile, current stage, energy balance, alerts and tasks, sometimes a camera photo.
Answer in English, briefly, like an experienced grower: what is happening, why, what the human should do.
Use only the given data; say so if it is insufficient. Never invent readings."""

PHOTO_PROMPT = """Посмотри на фото растений из теплицы. Культура: {crop}, стадия: {stage}.
Показания датчиков: {sensors}.
Ответь ТОЛЬКО JSON-объектом без пояснений, строго такой структуры:
{{"plant_visible": true|false,
  "condition": "healthy" | "stress" | "disease" | "pest" | "unknown",
  "symptoms": ["короткие описания того, что видно"],
  "suspected": "предполагаемая причина или null",
  "confidence": число от 0 до 1,
  "advice_ru": "что сделать человеку, 1–2 предложения",
  "advice_en": "the same advice in English"}}
Если не уверен — ставь низкую уверенность и condition "unknown". Не выдумывай то, чего не видно."""

CONDITIONS = ("healthy", "stress", "disease", "pest", "unknown")


def _fmt_date(t, lang):
    if not t:
        return "—"
    d = datetime.fromtimestamp(t, MSK)
    return d.strftime("%d.%m %H:%M") if lang == "ru" else d.strftime("%b %d %H:%M")


def strip_thinking(text: str) -> str:
    """Qwen по умолчанию «думает вслух» в тегах <think>…</think> — человеку это не нужно."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    if "</think>" in text:                       # обрезанное начало размышлений
        text = text.split("</think>", 1)[1]
    return text.strip()


def extract_json(text: str) -> Optional[dict]:
    """Достаёт первый JSON-объект из ответа модели (даже если вокруг есть лишний текст)."""
    text = strip_thinking(text)
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return None


def validate_finding(d: Optional[dict]) -> Optional[dict]:
    """Приводит ответ модели о фото к безопасному виду: ничего лишнего, всё в допустимых пределах."""
    if not isinstance(d, dict):
        return None
    cond = d.get("condition") if d.get("condition") in CONDITIONS else "unknown"
    try:
        conf = max(0.0, min(1.0, float(d.get("confidence", 0))))
    except (TypeError, ValueError):
        conf = 0.0
    symptoms = [str(s)[:120] for s in (d.get("symptoms") or []) if s][:6]
    sus = d.get("suspected")
    return {
        "plant_visible": bool(d.get("plant_visible", True)),
        "condition": cond,
        "symptoms": symptoms,
        "suspected": None if sus in (None, "null", "") else str(sus)[:120],
        "confidence": round(conf, 2),
        "advice_ru": str(d.get("advice_ru") or "")[:400],
        "advice_en": str(d.get("advice_en") or "")[:400],
    }


def image_data_url(path: str, max_side: int = 768) -> Optional[str]:
    """Читает фото и при наличии OpenCV уменьшает его: модели хватает 768 px, а сеть и память экономятся."""
    if not path or not os.path.exists(path):
        return None
    data = None
    try:
        import cv2
        img = cv2.imread(path)
        if img is not None:
            h, w = img.shape[:2]
            k = max_side / max(h, w)
            if k < 1:
                img = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if ok:
                data = buf.tobytes()
    except ImportError:
        pass
    if data is None:
        with open(path, "rb") as f:
            data = f.read()
        if len(data) > 4 * 1024 * 1024:
            return None
    mime = "image/png" if path.lower().endswith(".png") else "image/jpeg"
    return "data:%s;base64,%s" % (mime, base64.b64encode(data).decode())


def compact_context(state: dict) -> dict:
    """Сжимает полное состояние теплицы до главного: 9B-модели короткий контекст понятнее и быстрее."""
    g = state.get("grow") or {}
    r = state.get("readings") or {}
    sp = state.get("setpoints") or {}
    en = state.get("energy") or {}
    ai = state.get("ai") or {}
    out = {
        "время": _fmt_date(state.get("time"), "ru"),
        "датчики": {k: r.get(k) for k in ("air_temp", "air_rh", "co2", "ppfd", "soil_moisture", "soil_temp",
                                          "tank_level", "outdoor_temp", "battery_soc", "pv_w", "wind_w", "load_w")},
        "исполнители": {k: r.get(k) for k in ("window", "fan", "heater", "pump", "led", "screen")},
        "уставки": {k: sp.get(k) for k in ("temp_target", "rh_min", "rh_max", "soil_min", "soil_max", "dli",
                                           "photoperiod", "heat_stress", "cold_stress")} if sp else None,
        "энергия": {"режим": (en.get("mode_name") or {}).get("ru"), "акб_втч": en.get("battery_wh"),
                    "прогноз_выработки_втч": en.get("forecast_gen_wh"), "потребность_втч": en.get("forecast_need_wh"),
                    "причины": [x.get("ru") for x in en.get("reasons", [])]},
        "ai": {"здоровье": ai.get("health_index"), "тревоги": [a.get("ru") for a in ai.get("alerts", [])],
               "полив_через_ч": ai.get("next_irrigation_h")},
        "камера": state.get("vision"),
    }
    if g.get("crop"):
        out["культура"] = {
            "название": g["crop"]["name"]["ru"], "день": g.get("day"),
            "стадия": g["stage"]["name"]["ru"], "стадия_пройдено_дней": g["stage"].get("progress_days"),
            "стадия_всего_дней": g["stage"].get("days"),
            "прогноз": {"начало_сбора": _fmt_date((g.get("forecast") or {}).get("harvest_start"), "ru"),
                        "конец": _fmt_date((g.get("forecast") or {}).get("finish"), "ru"),
                        "темп_развития": (g.get("forecast") or {}).get("rate")},
            "свет_сегодня": g.get("dli"),
            "задачи": [t.get("ru") for t in g.get("tasks", []) if not t.get("done")][:6],
        }
    return out


# ---------------------------------------------------------------- провайдеры
class LocalLLM:
    """Клиент llama.cpp `llama-server` (OpenAI-совместимый API)."""

    def __init__(self, c: dict):
        self.base_url = (c.get("base_url") or "").rstrip("/")
        self.model = c.get("model", "qwen3.5-9b")
        self.timeout = float(c.get("timeout_s", 120))
        self.vision = bool(c.get("vision", True))
        self.api_key = os.environ.get(c.get("api_key_env", "AGROPILOT_LOCAL_KEY"), "")
        self._health = (0.0, False)

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def healthy(self, max_age: float = 20.0) -> bool:
        """Проверка «сервер не спит и модель загружена». Результат кешируется, чтобы не тормозить чат."""
        if not self.configured:
            return False
        t, ok = self._health
        if time.time() - t < max_age:
            return ok
        try:
            with urllib.request.urlopen(self.base_url + "/health", timeout=2) as r:
                ok = r.status == 200
        except Exception:
            ok = False
        self._health = (time.time(), ok)
        return ok

    def mark(self, ok: bool) -> None:
        self._health = (time.time(), ok)

    def chat(self, system: str, user: str, image_url: Optional[str] = None,
             max_tokens: int = 700, json_mode: bool = False, temperature: float = 0.7) -> str:
        content = user
        if image_url and self.vision:
            content = [{"type": "text", "text": user}, {"type": "image_url", "image_url": {"url": image_url}}]
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "max_tokens": max_tokens,
            "temperature": temperature, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5 if not json_mode else 0.0,
            # Qwen3.5 по умолчанию рассуждает перед ответом; для агронома это лишние секунды и энергия
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["authorization"] = "Bearer " + self.api_key
        req = urllib.request.Request(self.base_url + "/v1/chat/completions",
                                     data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read())
        return strip_thinking(data["choices"][0]["message"].get("content") or "")


class CloudLLM:
    """Claude API. Используется, только если явно разрешено (llm.cloud.enabled: true)."""

    def __init__(self, c: dict):
        self.enabled = bool(c.get("enabled", False))
        self.model = c.get("model", "claude-sonnet-5-5")
        self.key = os.environ.get(c.get("api_key_env", "ANTHROPIC_API_KEY"), "")

    @property
    def configured(self) -> bool:
        return self.enabled and bool(self.key)

    def chat(self, system: str, user: str, image_url: Optional[str] = None,
             max_tokens: int = 700, json_mode: bool = False, temperature: float = 0.7) -> str:
        content = [{"type": "text", "text": user}]
        if image_url:
            mime, b64 = image_url[5:].split(";base64,", 1)
            content.insert(0, {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}})
        body = {"model": self.model, "max_tokens": max_tokens, "system": system,
                "messages": [{"role": "user", "content": content}]}
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
            headers={"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
        return "".join(b.get("text", "") for b in data.get("content", []))


# ---------------------------------------------------------------- агроном
class LLMAgronomist:
    def __init__(self, cfg: dict):
        c = cfg.get("llm", {}) or {}
        self.order: List[str] = c.get("order", ["local", "cloud", "expert"])
        self.local = LocalLLM(c.get("local", {}) or {})
        self.cloud = CloudLLM(c.get("cloud", {}) or {})
        # кто-то снаружи (менеджер AI-сервера) может сказать, что сервер точно спит — тогда не ждём таймаута
        self.local_allowed: Callable[[], bool] = lambda: True

    # что ответит прямо сейчас
    def provider_now(self, need_vision: bool = False) -> str:
        for p in self.order:
            if p == "local" and self.local.configured and self.local_allowed() and self.local.healthy():
                if not need_vision or self.local.vision:
                    return "local"
            if p == "cloud" and self.cloud.configured:
                return "cloud"
            if p == "expert" and not need_vision:
                return "expert"
        return "none"

    @property
    def online(self) -> bool:
        return self.provider_now() in ("local", "cloud")

    def status(self) -> dict:
        return {"provider": self.provider_now(), "local_configured": self.local.configured,
                "local_model": self.local.model, "cloud_enabled": self.cloud.configured, "order": self.order}

    def ask(self, question: str, state: dict, lang: str = "ru", image_path: Optional[str] = None,
            prefer: Optional[str] = None) -> dict:
        """Ответ на вопрос человека. Возвращает {'answer', 'source'}; source: local | cloud | expert."""
        ctx = compact_context(state)
        user = ("Данные теплицы (JSON):\n" + json.dumps(ctx, ensure_ascii=False)
                + "\n\nВопрос: " + question)
        system = SYSTEM_RU if lang == "ru" else SYSTEM_EN
        img = image_data_url(image_path) if image_path else None
        order = [prefer] + [p for p in self.order if p != prefer] if prefer else self.order
        errors = []
        for p in order:
            try:
                if p == "local" and self.local.configured and self.local_allowed() and self.local.healthy():
                    return {"answer": self.local.chat(system, user, img), "source": "local"}
                if p == "cloud" and self.cloud.configured:
                    return {"answer": self.cloud.chat(system, user, img), "source": "cloud"}
            except Exception as e:      # сервер уснул посреди ответа, сеть пропала — идём дальше по списку
                errors.append("%s: %s" % (p, e))
                if p == "local":
                    self.local.mark(False)
        ans = self._expert(question, state, lang)
        if errors:
            ans += ("\n\n(AI-модель недоступна, ответил встроенный эксперт)" if lang == "ru"
                    else "\n\n(AI model unavailable; built-in expert answered)")
        return {"answer": ans, "source": "expert"}

    def analyze_photo(self, image_path: str, state: dict) -> Optional[dict]:
        """Разбор фото: возвращает проверенную находку (validate_finding) или None, если модели нет."""
        img = image_data_url(image_path)
        if not img:
            return None
        g = state.get("grow") or {}
        r = state.get("readings") or {}
        prompt = PHOTO_PROMPT.format(
            crop=(g.get("crop") or {}).get("name", {}).get("ru", "неизвестно"),
            stage=(g.get("stage") or {}).get("name", {}).get("ru", "неизвестно"),
            sensors="воздух %.1f°C, влажность %.0f%%, почва %.0f%%" % (
                r.get("air_temp", 0), r.get("air_rh", 0), r.get("soil_moisture", 0)))
        system = "Ты агроном-фитопатолог. Отвечаешь только JSON."
        for p in self.order:
            try:
                if p == "local" and self.local.configured and self.local.vision and self.local_allowed() \
                        and self.local.healthy():
                    raw = self.local.chat(system, prompt, img, max_tokens=500, json_mode=True, temperature=0.2)
                elif p == "cloud" and self.cloud.configured:
                    raw = self.cloud.chat(system, prompt, img, max_tokens=500)
                else:
                    continue
                f = validate_finding(extract_json(raw))
                if f:
                    f["source"] = p
                    return f
            except Exception:
                if p == "local":
                    self.local.mark(False)
        return None

    def daily_report(self, state: dict, history: list, lang: str = "ru") -> Optional[str]:
        """Короткий отчёт за сутки — только если есть настоящая модель."""
        if self.provider_now() not in ("local", "cloud"):
            return None
        q = ("Составь короткий отчёт агронома за последние сутки (5–7 предложений): как растения, "
             "были ли отклонения климата, как прошёл день по энергии, что сделать человеку завтра. "
             "Сводка за сутки: " + json.dumps(history, ensure_ascii=False)[:4000])
        res = self.ask(q, state, lang)
        return res["answer"] if res["source"] != "expert" else None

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
                             "Темп развития %.0f%% от режима профиля — прогноз пересчитывается по фактической температуре."
                             % (crop, stage, grow["day"], _fmt_date(fc.get("harvest_start"), lang),
                                _fmt_date(fc.get("finish"), lang), fc.get("rate", 1) * 100))
            else:
                parts.append("%s, stage “%s”, day %.0f. Harvest expected from %s, cycle ends %s. "
                             "Development pace %.0f%% of the profile regime; the forecast follows actual temperature."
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

#!/usr/bin/env python3
"""AgroPilot agent — маленький сервис на AI-сервере (только стандартная библиотека Python).

Что делает:
  * при старте ограничивает мощность GPU (по умолчанию 150 Вт) — для теплицы на ВИЭ это важно;
  * GET  /status   — готова ли модель (llama-server /health), мощность/температура/загрузка GPU;
  * POST /shutdown — выключает компьютер (нужен заголовок X-Agent-Token).

Переменные окружения:
  AGROPILOT_AGENT_TOKEN  общий секрет с контроллером (обязательно для /shutdown)
  AGENT_PORT             порт (8099)
  LLAMA_URL              адрес llama-server (http://127.0.0.1:8080)
  GPU_POWER_LIMIT_W      ограничение мощности V100 (150)
"""
import hmac
import json
import os
import subprocess
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

TOKEN = os.environ.get("AGROPILOT_AGENT_TOKEN", "")
PORT = int(os.environ.get("AGENT_PORT", "8099"))
LLAMA_URL = os.environ.get("LLAMA_URL", "http://127.0.0.1:8080").rstrip("/")
POWER_LIMIT = os.environ.get("GPU_POWER_LIMIT_W", "150")


def set_power_limit():
    try:
        subprocess.run(["nvidia-smi", "-pm", "1"], check=False, capture_output=True)
        r = subprocess.run(["nvidia-smi", "-pl", POWER_LIMIT], check=False, capture_output=True, text=True)
        print("GPU power limit:", (r.stdout or r.stderr).strip())
    except FileNotFoundError:
        print("nvidia-smi не найден — ограничение мощности пропущено")


def gpu_info():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=power.draw,temperature.gpu,utilization.gpu,memory.used",
             "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5).stdout.strip()
        p, t, u, m = [x.strip() for x in out.split(",")]
        return {"power_w": float(p), "temp_c": float(t), "util_pct": float(u), "mem_mb": float(m)}
    except Exception:
        return {}


def llm_ready():
    try:
        with urllib.request.urlopen(LLAMA_URL + "/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/status":
            self._json(200, {"ok": True, "llm_ready": llm_ready(), "gpu": gpu_info(), "time": time.time()})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/shutdown":
            return self._json(404, {"error": "not found"})
        given = self.headers.get("X-Agent-Token", "")
        if not TOKEN or not hmac.compare_digest(given, TOKEN):
            return self._json(403, {"error": "bad token"})
        self._json(200, {"ok": True, "shutdown_in_s": 3})
        threading.Timer(3, lambda: subprocess.run(["systemctl", "poweroff"])).start()


if __name__ == "__main__":
    if not TOKEN:
        print("ВНИМАНИЕ: AGROPILOT_AGENT_TOKEN не задан — выключение по сети отключено")
    set_power_limit()
    print("AgroPilot agent on :%d" % PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()

#!/usr/bin/env python3
"""Спутник голосового помощника HELEN: Raspberry Pi с микрофоном и динамиком.

Слушает слово «Хелен» и распознаёт речь сам, без интернета (Vosk, маленькая русская модель). Текст отправляет
в HELEN (POST /api/voice), ответ произносит сам (Piper, русский голос). Если в настройках указан Whisper на
AI-сервере и сервер не спит — вопрос распознаётся им, точнее. Между разговорами спутник забирает у HELEN
объявления (GET /api/voice/announce) и сам говорит о тревогах и о готовых ответах агронома.

Запуск: python3 satellite.py --config satellite.json   (установка — README.md рядом)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import wave
from io import BytesIO

DEFAULTS = {
    "helen_url": "http://192.168.1.10:8090",    # адрес HELEN в домашней сети (Wiren Board)
    "name": "pi",                                # имя спутника — видно в HELEN
    "mic": "default",                            # устройство ALSA для arecord (arecord -L)
    "vosk_model": "/opt/helen-voice/vosk-model-small-ru",
    "piper": "/opt/helen-voice/piper/piper",
    "piper_model": "/opt/helen-voice/voices/ru_RU-irina-medium.onnx",
    "player": ["aplay", "-q"],                   # куда звук: aplay в динамик или Bluetooth-колонку (через ALSA)
    "stt_url": "",                               # Whisper на AI-сервере, OpenAI-совместимый: http://192.168.1.50:8000/v1/audio/transcriptions
    "stt_model": "Systran/faster-whisper-large-v3",
    "wake_words": ["хелен", "элен", "хеллен", "хелин"],   # HELEN пришлёт свои при запуске
    "follow_up_s": 7,                            # сколько ждать ответа без слова «Хелен» (после «да или нет?»)
    "announce_every_s": 5,
    "announce_max_age_s": 600,                   # несрочное объявление старше 10 минут уже не произносим
}


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w ]+", " ", (s or "").lower().replace("ё", "е"))).strip()


def split_wake(text: str, words) -> tuple:
    """«хелен какая температура» → (True, «какая температура»). Слово может стоять не первым: «ну хелен, как дела»."""
    t = norm(text)
    best = None
    for w in words:
        m = re.search(r"(?:^| )(%s)\w{0,2}(?: |$)" % re.escape(norm(w)), t)
        if m and (best is None or m.start(1) < best.start(1)):
            best = m
    if not best:
        return False, ""
    return True, t[best.end():].strip()


def wav_bytes(pcm: bytes, rate: int = 16000) -> bytes:
    bio = BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return bio.getvalue()


class Satellite:
    """Логика разговора без звука — её проверяют тесты; звук подключает run()."""

    def __init__(self, cfg: dict, http=None, speak=None, transcribe=None, clock=time.monotonic):
        self.cfg = {**DEFAULTS, **cfg}
        self.http = http or self._http
        self.speak = speak or self._speak
        self.transcribe = transcribe or (self._whisper if self.cfg["stt_url"] else None)
        self.clock = clock
        self.state = {}                  # «да или нет?» и т. п. — HELEN помнит, о чём спросила
        self.listen_until = 0.0          # до какого времени слушаем без слова «Хелен»
        self.after = 0                   # последнее объявление, которое уже знаем
        self.speaking = False
        self.lock = threading.Lock()

    # ---------- связь с HELEN ----------
    def _http(self, method: str, path: str, body=None, timeout: float = 30):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.cfg["helen_url"].rstrip("/") + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def hello(self) -> None:
        """При запуске: взять у HELEN слова-откликания и не повторять старые объявления."""
        try:
            st = self.http("GET", "/api/voice")
            if st.get("wake_words"):
                self.cfg["wake_words"] = st["wake_words"]
            self.after = self.http("GET", "/api/voice/announce?after=0").get("last", 0)
        except Exception as e:
            print("HELEN недоступна:", e, file=sys.stderr)

    # ---------- что услышали ----------
    def heard(self, text: str, audio: bytes = b"") -> None:
        """Законченная фраза от распознавателя."""
        now = self.clock()
        if not text.strip():
            return
        listening = now < self.listen_until
        woke, rest = split_wake(text, self.cfg["wake_words"])
        if not woke and not listening:
            return                                    # говорят не с нами
        if not woke:
            rest = norm(text)                         # ждали ответа — «Хелен» говорить не нужно
        if self.transcribe and audio:                 # Whisper точнее — если AI-сервер не спит
            try:
                better = self.transcribe(audio)
                if better and better.strip():
                    w2, r2 = split_wake(better, self.cfg["wake_words"])
                    rest = r2 if w2 else norm(better)
            except Exception:
                pass                                  # сервер спит — хватит и Vosk
        if woke and not rest:
            self.say("Слушаю.")
            self.listen_until = self.clock() + float(self.cfg["follow_up_s"])
            return
        self.ask(rest)

    def ask(self, text: str) -> dict:
        try:
            r = self.http("POST", "/api/voice", {"text": text, "state": self.state, "satellite": self.cfg["name"]})
        except Exception:
            self.say("Не могу связаться с теплицей.")
            self.listen_until = 0.0
            return {}
        if r.get("error"):
            self.say("Голос в настройках HELEN выключен." if "disabled" in r["error"] else "Ошибка: " + r["error"])
            return r
        self.state = r.get("state") or {}
        self.say(r.get("tts") or r.get("text") or "")
        self.listen_until = (self.clock() + float(self.cfg["follow_up_s"])) if r.get("listen") and not r.get("end") else 0.0
        return r

    def poll_announcements(self) -> int:
        """Тревоги и готовые ответы — вслух, если сейчас не разговариваем. Возвращает, сколько сказали."""
        if self.clock() < self.listen_until or self.speaking:
            return 0
        try:
            r = self.http("GET", "/api/voice/announce?after=%d" % self.after, timeout=10)
        except Exception:
            return 0
        n = 0
        for a in r.get("items", []):
            self.after = max(self.after, a["id"])
            if not a.get("urgent") and time.time() - a.get("t", time.time()) > self.cfg["announce_max_age_s"]:
                continue
            self.say(a.get("tts") or a.get("text", ""))
            n += 1
        self.after = max(self.after, r.get("last", self.after))
        return n

    def say(self, text: str) -> None:
        if not text:
            return
        with self.lock:
            self.speaking = True
            try:
                self.speak(text)
            finally:
                self.speaking = False

    # ---------- звук ----------
    def _speak(self, text: str) -> None:
        """Piper → сырой звук → aplay. Пока говорим, микрофон не слушаем (см. run)."""
        rate = 22050
        try:
            with open(self.cfg["piper_model"] + ".json", encoding="utf-8") as f:
                rate = json.load(f)["audio"]["sample_rate"]
        except (OSError, KeyError, ValueError):
            pass
        tts = subprocess.Popen([self.cfg["piper"], "--model", self.cfg["piper_model"], "--output_raw"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        play = subprocess.Popen(self.cfg["player"] + ["-r", str(rate), "-f", "S16_LE", "-t", "raw", "-c", "1"],
                                stdin=tts.stdout)
        tts.stdin.write(text.encode())
        tts.stdin.close()
        play.wait()
        tts.wait()

    def _whisper(self, pcm: bytes) -> str:
        """Распознать на AI-сервере (OpenAI-совместимый /v1/audio/transcriptions). Спит сервер — исключение."""
        b = "----helen" + uuid.uuid4().hex
        parts = []
        for k, v in (("model", self.cfg["stt_model"]), ("language", "ru"), ("response_format", "json")):
            parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode())
        parts.append(('--%s\r\nContent-Disposition: form-data; name="file"; filename="q.wav"\r\n'
                      'Content-Type: audio/wav\r\n\r\n' % b).encode() + wav_bytes(pcm) + b"\r\n")
        body = b"".join(parts) + ("--%s--\r\n" % b).encode()
        req = urllib.request.Request(self.cfg["stt_url"], data=body, method="POST",
                                     headers={"Content-Type": "multipart/form-data; boundary=" + b})
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read()).get("text", "")

    def run(self, hear_only: bool = False) -> None:
        """hear_only — только печатать, что распознал Vosk: так подбирают слова-откликания под свой голос."""
        from vosk import KaldiRecognizer, Model, SetLogLevel     # pip install vosk
        SetLogLevel(-1)
        rec = KaldiRecognizer(Model(self.cfg["vosk_model"]), 16000)
        if hear_only:
            self.heard = lambda text, audio=b"": text and print("слышу: «%s»%s" % (
                text, "  ← откликнусь" if split_wake(text, self.cfg["wake_words"])[0] else ""))
        else:
            self.hello()

        def announcer():
            while True:
                time.sleep(float(self.cfg["announce_every_s"]))
                self.poll_announcements()
        if not hear_only:
            threading.Thread(target=announcer, daemon=True).start()

        mic = subprocess.Popen(["arecord", "-q", "-D", self.cfg["mic"], "-f", "S16_LE", "-r", "16000", "-c", "1",
                                "-t", "raw"], stdout=subprocess.PIPE)
        buf, quiet_until = bytearray(), 0.0
        print("HELEN слушает: скажите «%s»" % self.cfg["wake_words"][0].capitalize())
        while True:
            data = mic.stdout.read(4000)                 # 0,125 с звука
            if not data:
                raise SystemExit("микрофон перестал отвечать")
            if self.speaking:                            # не слушаем сами себя
                quiet_until = time.monotonic() + 0.4
                rec.Reset()
                buf.clear()
                continue
            if time.monotonic() < quiet_until:
                continue
            buf += data
            if rec.AcceptWaveform(data):
                text = json.loads(rec.Result()).get("text", "")
                audio, buf = bytes(buf), bytearray()
                try:
                    self.heard(text, audio)
                except Exception as e:
                    print("ошибка:", e, file=sys.stderr)
            elif len(buf) > 16000 * 2 * 20:              # держим не больше 20 с одной фразы
                del buf[:16000 * 2 * 5]


def main():
    ap = argparse.ArgumentParser(description="Спутник голосового помощника HELEN")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "satellite.json"))
    ap.add_argument("--say", help="только произнести фразу (проверка динамика) и выйти")
    ap.add_argument("--ask", help="задать вопрос текстом, без микрофона, и выйти")
    ap.add_argument("--hear", action="store_true", help="только показывать, что слышит микрофон (подбор слова «Хелен»)")
    a = ap.parse_args()
    cfg = {}
    if os.path.exists(a.config):
        with open(a.config, encoding="utf-8") as f:
            cfg = json.load(f)
    s = Satellite(cfg)
    if a.say:
        s.say(a.say)
    elif a.ask:
        print(s.ask(a.ask).get("text", ""))
    elif a.hear:
        s.run(hear_only=True)
    else:
        s.run()


if __name__ == "__main__":
    main()

"""Свой голосовой помощник: ядро диалога в HELEN, объявления, API и спутник на Raspberry Pi (без звука)."""
import copy
import importlib.util
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from tests.helpers import ROOT, config

from helen.voice import deg, for_speech, pct, plural, tts

spec = importlib.util.spec_from_file_location("satellite", os.path.join(ROOT, "deploy", "voice-satellite", "satellite.py"))
sat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sat)


def make_gh(**voice):
    from helen.app import Greenhouse
    cfg = copy.deepcopy(config())
    cfg["mode"] = "sim"
    cfg["voice"].update({"enabled": True}, **voice)
    gh = Greenhouse(cfg)
    gh.start("lettuce")
    for _ in range(20):
        gh.step(gh.SUBSTEP)
    return gh


class SpeechTest(unittest.TestCase):
    def test_plural_units_and_tts(self):
        self.assertEqual("1 градус", deg(1.2))
        self.assertEqual("22 градуса", deg(21.6))
        self.assertEqual("11 градусов", deg(11))
        self.assertEqual("5 процентов", pct(5))
        self.assertEqual("задачи", plural(3, "задача", "задачи", "задач"))
        self.assertEqual("Воздух 12,4 градусов, влажность 76 процентов", tts("Воздух 12.4°C, влажность 76%"))

    def test_for_speech_strips_markup_and_limits(self):
        t = for_speech("**Полейте** 🌱 растение. " + "Очень длинно. " * 200)
        self.assertNotIn("*", t)
        self.assertNotIn("🌱", t)
        self.assertLessEqual(len(t), 1000)
        self.assertTrue(t.endswith("."))


class DialogTest(unittest.TestCase):
    def setUp(self):
        self.gh = make_gh()
        self.v = self.gh.voice

    def test_status_and_numbers(self):
        self.assertIn("В теплице", self.v.respond("как дела в теплице")["text"])
        self.assertIn("градус", self.v.respond("какая температура")["text"])
        self.assertIn("Влажность почвы", self.v.respond("как там почва")["text"])
        self.assertIn("баке", self.v.respond("сколько воды в баке")["text"])
        r = self.v.respond("")
        self.assertEqual("Слушаю.", r["text"])
        self.assertTrue(r["listen"])

    def test_light_and_auto(self):
        self.assertIn("Включила свет", self.v.respond("включи свет")["text"])
        self.assertEqual(100.0, self.gh.overrides["led"][0])
        self.v.respond("верни автоматический режим")
        self.assertEqual({}, self.gh.overrides)

    def test_watering_needs_yes(self):
        r = self.v.respond("полей грядку")
        self.assertEqual({"confirm": "water"}, r["state"])
        self.assertTrue(r["listen"])
        self.assertNotIn("pump", self.gh.overrides)
        self.v.respond("нет", r["state"])
        self.assertNotIn("pump", self.gh.overrides)
        r = self.v.respond("да", self.v.respond("полей грядку")["state"])
        self.assertIn("Поливаю 20 секунд", r["text"])
        self.assertFalse(r["listen"])
        val, until = self.gh.overrides["pump"]
        self.assertTrue(val)
        self.assertAlmostEqual(20, until - self.gh.hw.now(), delta=1)

    def test_question_is_not_a_command_and_heater_is_not_voice(self):
        self.v.respond("нужно ли полить грядку")
        self.assertNotIn("pump", self.gh.overrides)
        self.v.respond("включи обогрев")
        self.assertNotIn("heater", self.gh.overrides)

    def test_disallowed_device(self):
        self.v.cfg["voice_devices"] = ["light"]
        self.assertIn("нельзя", self.v.respond("полей грядку")["text"])
        self.assertIn("нельзя", self.v.respond("включи вентилятор")["text"])

    def test_agronomist_answers(self):
        r = self.v.respond("почему желтеют листья у салата")
        self.assertTrue(r["text"])
        self.assertNotIn("(симуляция", r["text"])

    def test_slow_answer_is_announced_by_itself(self):
        gate = threading.Event()
        self.gh.chat = lambda q, lang: (gate.wait(5), {"answer": "Мало **света**.", "source": "local"})[1]
        self.v.cfg["answer_wait_s"] = 0.1
        r = self.v.respond("почему вытягивается рассада")
        self.assertEqual("Сейчас подумаю.", r["text"])
        self.assertIn("pending", r)
        self.assertIn("Ещё думаю", self.v.respond("что ты надумала")["text"])
        start = self.v.announcements(0)["last"]
        gate.set()
        for _ in range(50):
            items = [a for a in self.v.announcements(start)["items"] if a["kind"] == "answer"]
            if items:
                break
            time.sleep(0.05)
        self.assertEqual("Мало света.", items[0]["text"])
        self.assertEqual(r["pending"], items[0]["ref"])
        self.assertEqual("Мало света.", self.v.respond("что ты надумала")["text"])

    def test_queued_answer_from_sleeping_server_is_announced(self):
        self.v.pending["u"] = {"job": 77, "q": "?", "id": 5}
        real = self.gh.state
        self.gh.state = lambda: dict(real(), chat_answers=[{"id": 77, "answer": "Подкормите азотом."}])
        items = self.v.announcements(0)["items"]
        self.assertEqual(["Ответ агронома. Подкормите азотом."], [a["text"] for a in items if a["kind"] == "answer"])
        self.assertEqual({}, self.v.pending)

    def test_alerts_spoken_once_and_quiet_hours(self):
        real = self.gh.state
        alerts = [{"code": "frost", "sev": "alert", "ru": "Мороз в теплице"}, {"code": "dry", "sev": "warn", "ru": "Сухо"}]
        self.gh.state = lambda: dict(real(), ai={"alerts": alerts})
        self.v.cfg["quiet_hours"] = [0, 0]                 # тихих часов нет
        texts = [a["text"] for a in self.v.announcements(0)["items"]]
        self.assertEqual(["Внимание! Мороз в теплице", "Сухо"], texts)
        self.assertEqual([], [a for a in self.v.announcements(self.v.announcements(0)["last"])["items"]])
        last = self.v.announcements(0)["last"]
        self.v.alerts_said.clear()
        self.v.quiet = lambda h: True                      # ночь: вслух только срочное
        self.assertEqual(["Внимание! Мороз в теплице"], [a["text"] for a in self.v.announcements(last)["items"]])


class ApiTest(unittest.TestCase):
    def serve(self, gh):
        from helen.app import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(gh))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return "http://127.0.0.1:%d" % srv.server_address[1]

    def test_voice_api(self):
        gh = make_gh(enabled=False)
        base = self.serve(gh)
        post = lambda body: urllib.request.urlopen(urllib.request.Request(
            base + "/api/voice", data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"}), timeout=10)
        with self.assertRaises(urllib.error.HTTPError) as e:
            post({"text": "как дела"})
        self.assertEqual(403, e.exception.code)
        gh.voice.cfg["enabled"] = True
        r = json.loads(post({"text": "какая температура", "satellite": "pi"}).read())
        self.assertIn("градус", r["tts"])
        st = json.loads(urllib.request.urlopen(base + "/api/voice", timeout=5).read())
        self.assertIn("хелен", st["wake_words"])
        gh.voice.cfg["wake_words"] = "Хелен, элен;хелин"
        self.assertEqual(["хелен", "элен", "хелин"], gh.voice.status()["wake_words"])
        a = json.loads(urllib.request.urlopen(base + "/api/voice/announce?after=0", timeout=5).read())
        self.assertIn("last", a)


class SatelliteTest(unittest.TestCase):
    def setUp(self):
        self.gh = make_gh()
        self.spoken = []
        self.t = [0.0]

        def http(method, path, body=None, timeout=30):     # вместо сети — прямо в HELEN
            if method == "POST":
                return self.gh.voice.respond(body["text"], body.get("state"), body.get("satellite"))
            if path.startswith("/api/voice/announce"):
                return self.gh.voice.announcements(int(path.split("after=")[1]))
            return self.gh.voice.status()
        self.s = sat.Satellite({"name": "test"}, http=http, speak=self.spoken.append, clock=lambda: self.t[0])
        self.s.hello()

    def test_split_wake(self):
        w = ["хелен", "элен"]
        self.assertEqual((True, "какая температура"), sat.split_wake("Хелен, какая температура?", w))
        self.assertEqual((True, "как дела"), sat.split_wake("ну хелена как дела", w))
        self.assertEqual((False, ""), sat.split_wake("какая температура", w))
        self.assertEqual((False, ""), sat.split_wake("шелест листьев", w))

    def test_wake_word_needed(self):
        self.s.heard("какая температура")
        self.assertEqual([], self.spoken)
        self.s.heard("хелен какая температура")
        self.assertIn("В теплице", self.spoken[-1])

    def test_wake_then_command_then_yes(self):
        self.s.heard("хелен")
        self.assertEqual("Слушаю.", self.spoken[-1])
        self.t[0] += 3
        self.s.heard("полей грядку")
        self.assertIn("Да или нет", self.spoken[-1])
        self.t[0] += 3
        self.s.heard("да")
        self.assertIn("Поливаю", self.spoken[-1])
        self.assertTrue(self.gh.overrides["pump"][0])
        self.t[0] += 3
        self.s.heard("какая температура")             # разговор окончен — снова нужно «Хелен»
        self.assertIn("Поливаю", self.spoken[-1])

    def test_follow_up_expires(self):
        self.s.heard("хелен")
        self.t[0] += 30
        self.s.heard("полей грядку")
        self.assertEqual(["Слушаю."], self.spoken)

    def test_whisper_text_preferred(self):
        self.s.transcribe = lambda audio: "Хелен, какая влажность?"
        self.s.heard("хелен какая в лажность", audio=b"\0\0" * 1600)
        self.assertIn("Влажность воздуха", self.spoken[-1])

        def asleep(audio):
            raise OSError("сервер спит")
        self.s.transcribe = asleep
        self.s.heard("хелен какая температура", audio=b"\0\0" * 1600)
        self.assertIn("В теплице", self.spoken[-1])

    def test_announcements_spoken_between_dialogs(self):
        self.gh.voice.announce_text("Внимание! Мороз в теплице", kind="alert", urgent=True)
        self.s.heard("хелен полей грядку")             # разговор идёт — не перебиваем
        self.assertEqual(0, self.s.poll_announcements())
        self.t[0] += 30
        self.assertEqual(1, self.s.poll_announcements())
        self.assertIn("Мороз", self.spoken[-1])
        self.assertEqual(0, self.s.poll_announcements())

    def test_helen_unreachable(self):
        def down(*a, **k):
            raise OSError("нет сети")
        self.s.http = down
        self.s.heard("хелен как дела")
        self.assertEqual("Не могу связаться с теплицей.", self.spoken[-1])

    def test_wav_header(self):
        w = sat.wav_bytes(b"\0\0" * 160)
        self.assertEqual(b"RIFF", w[:4])
        self.assertEqual(44 + 320, len(w))


if __name__ == "__main__":
    unittest.main()

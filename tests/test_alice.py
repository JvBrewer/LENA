"""Голос через Яндекс Станцию: навык-диалог, умный дом, привязка OAuth, уведомления, отдельный порт."""
import copy
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

from tests.helpers import config

from helen.alice import Alice, deg, for_speech, make_alice_handler, pct, plural


def make_gh(**alice):
    from helen.app import Greenhouse
    cfg = copy.deepcopy(config())
    cfg["mode"] = "sim"
    cfg["alice"].update({"enabled": True}, **alice)
    gh = Greenhouse(cfg)
    gh.start("lettuce")
    for _ in range(20):
        gh.step(gh.SUBSTEP)
    gh.alice.dir = tempfile.mkdtemp()
    return gh


def ask(gh, text, state=None, user="u1"):
    req = {"request": {"command": text.lower(), "original_utterance": text, "type": "SimpleUtterance"},
           "session": {"new": False, "user": {"user_id": user}}, "version": "1.0"}
    if state is not None:
        req["state"] = {"session": state}
    return gh.alice.dialog(req)


class SpeechTest(unittest.TestCase):
    def test_plural_and_units(self):
        self.assertEqual("1 градус", deg(1.2))
        self.assertEqual("22 градуса", deg(21.6))
        self.assertEqual("11 градусов", deg(11))
        self.assertEqual("5 процентов", pct(5))
        self.assertEqual("задачи", plural(3, "задача", "задачи", "задач"))

    def test_for_speech_strips_markup_and_limits(self):
        t = for_speech("**Полейте** 🌱 растение. " + "Очень длинно. " * 200)
        self.assertNotIn("*", t)
        self.assertNotIn("🌱", t)
        self.assertLessEqual(len(t), 1000)
        self.assertTrue(t.endswith("."))


class DialogTest(unittest.TestCase):
    def setUp(self):
        self.gh = make_gh()

    def say(self, *a, **k):
        r = ask(self.gh, *a, **k)
        self.assertLessEqual(len(r["response"]["text"]), 1024)
        return r

    def test_ping_and_greeting(self):
        self.assertEqual("pong", self.say("ping")["response"]["text"])
        r = self.gh.alice.dialog({"request": {"command": "", "original_utterance": ""}, "session": {"new": True}})
        self.assertIn("HELEN", r["response"]["text"])

    def test_status_and_numbers(self):
        self.assertIn("В теплице", self.say("Как дела в теплице?")["response"]["text"])
        self.assertIn("градус", self.say("Какая температура?")["response"]["text"])
        self.assertIn("Влажность почвы", self.say("Как там почва?")["response"]["text"])
        self.assertIn("баке", self.say("Сколько воды в баке?")["response"]["text"])

    def test_light_command_overrides_for_a_while(self):
        r = self.say("Включи свет")
        self.assertIn("Включила свет", r["response"]["text"])
        self.assertEqual(100.0, self.gh.overrides["led"][0])
        self.say("Верни автоматический режим")
        self.assertEqual({}, self.gh.overrides)

    def test_watering_needs_confirmation(self):
        r = self.say("Полей грядку")
        self.assertEqual({"confirm": "water"}, r["session_state"])
        self.assertNotIn("pump", self.gh.overrides)
        r = self.say("нет", state=r["session_state"])
        self.assertNotIn("pump", self.gh.overrides)
        r = self.say("Полей грядку")
        r = self.say("да", state=r["session_state"])
        self.assertIn("Поливаю 20 секунд", r["response"]["text"])
        val, until = self.gh.overrides["pump"]
        self.assertTrue(val)
        self.assertAlmostEqual(20, until - self.gh.hw.now(), delta=1)

    def test_question_about_watering_is_not_a_command(self):
        self.say("Нужно ли полить грядку?")
        self.assertNotIn("pump", self.gh.overrides)

    def test_disallowed_device(self):
        self.gh.alice.cfg["voice_devices"] = ["light"]
        self.assertIn("нельзя", self.say("Полей грядку")["response"]["text"])
        self.assertIn("нельзя", self.say("Включи вентилятор")["response"]["text"])

    def test_agronomist_question_answers(self):
        r = self.say("Почему желтеют листья у салата?")
        self.assertTrue(r["response"]["text"])
        self.assertNotIn("(симуляция", r["response"]["text"])

    def test_slow_model_says_think_then_answers(self):
        import helen.alice as al
        gate = threading.Event()
        orig = self.gh.chat
        self.gh.chat = lambda q, lang: (gate.wait(5), {"answer": "Мало света.", "source": "local"})[1]
        old, al.DIALOG_BUDGET_S = al.DIALOG_BUDGET_S, 0.1
        try:
            self.assertIn("думаю", self.say("Почему вытягивается рассада?")["response"]["text"])
            self.assertIn("Ещё думаю", self.say("Что ты надумала?")["response"]["text"])
            gate.set()
            import time
            time.sleep(0.2)
            self.assertEqual("Мало света.", self.say("Что ты надумала?")["response"]["text"])
        finally:
            al.DIALOG_BUDGET_S = old
            self.gh.chat = orig

    def test_allowed_users(self):
        self.gh.alice.cfg["allowed_users"] = ["owner"]
        self.assertTrue(ask(self.gh, "как дела", user="stranger")["response"]["end_session"])
        self.assertIn("В теплице", ask(self.gh, "как дела", user="owner")["response"]["text"])


class OAuthAndHomeTest(unittest.TestCase):
    def setUp(self):
        self.gh = make_gh()
        self.a = self.gh.alice

    def link(self):
        pin = self.a.new_pin()
        url, err = self.a.authorize({"client_id": "helen", "redirect_uri": "https://social.yandex.net/broker/redirect",
                                     "state": "xyz", "pin": pin})
        self.assertIsNone(err)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        self.assertEqual("xyz", q["state"])
        code, tok = self.a.token({"grant_type": "authorization_code", "code": q["code"], "client_id": "helen",
                                  "client_secret": self.a.data["client_secret"]})
        self.assertEqual(200, code)
        return tok

    def test_authorize_rejects_bad_pin_and_foreign_redirect(self):
        pin = self.a.new_pin()
        _, err = self.a.authorize({"client_id": "helen", "redirect_uri": "https://evil.example/cb", "pin": pin})
        self.assertIn("Яндекс", err)
        _, err = self.a.authorize({"client_id": "helen", "redirect_uri": "https://social.yandex.net/x", "pin": "000000"
                                   if pin != "000000" else "111111"})
        self.assertIn("Код", err)

    def test_pin_and_code_are_one_time(self):
        tok = self.link()
        _, err = self.a.authorize({"client_id": "helen", "redirect_uri": "https://social.yandex.net/x", "pin": "123456"})
        self.assertIsNotNone(err)
        self.assertTrue(self.a.check_bearer("Bearer " + tok["access_token"]))
        self.assertEqual(401, self.a.token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                            "client_id": "helen", "client_secret": "wrong"})[0])
        code, new = self.a.token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                  "client_id": "helen", "client_secret": self.a.data["client_secret"]})
        self.assertEqual(200, code)
        self.assertEqual(400, self.a.token({"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                            "client_id": "helen", "client_secret": self.a.data["client_secret"]})[0])

    def test_home_protocol(self):
        self.assertEqual(401, self.a.home("GET", "/alice/home/v1.0/user/devices", "", "r1", {})[0])
        self.assertEqual(200, self.a.home("HEAD", "/alice/home/v1.0", "", "r0", {})[0])
        auth = "Bearer " + self.link()["access_token"]
        code, d = self.a.home("GET", "/alice/home/v1.0/user/devices", auth, "r2", {})
        ids = [x["id"] for x in d["payload"]["devices"]]
        self.assertEqual(["climate", "soil", "tank", "light", "fan", "window", "pump"], ids)
        code, q = self.a.home("POST", "/alice/home/v1.0/user/devices/query", auth, "r3",
                              {"devices": [{"id": "climate"}, {"id": "nope"}]})
        props = {p["state"]["instance"]: p["state"]["value"] for p in q["payload"]["devices"][0]["properties"]}
        self.assertAlmostEqual(self.gh.hw.read().air_temp, props["temperature"], delta=0.1)
        self.assertEqual("DEVICE_NOT_FOUND", q["payload"]["devices"][1]["error_code"])
        body = {"payload": {"devices": [
            {"id": "light", "capabilities": [{"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": True}}]},
            {"id": "window", "capabilities": [{"type": "devices.capabilities.range", "state": {"instance": "open", "value": 40}}]},
            {"id": "climate", "capabilities": [{"type": "devices.capabilities.on_off", "state": {"instance": "on", "value": True}}]}]}}
        code, res = self.a.home("POST", "/alice/home/v1.0/user/devices/action", auth, "r4", body)
        st = [c["capabilities"][0]["state"]["action_result"]["status"] for c in res["payload"]["devices"]]
        self.assertEqual(["DONE", "DONE", "ERROR"], st)
        self.assertEqual(100.0, self.gh.overrides["led"][0])
        self.assertEqual(40.0, self.gh.overrides["window"][0])
        self.assertEqual(200, self.a.home("POST", "/alice/home/v1.0/user/unlink", auth, "r5", {})[0])
        self.assertFalse(self.a.check_bearer(auth))

    def test_notify_sends_on_change_only(self):
        self.link()
        self.a.cfg.update(skill_id="sk1", oauth_token="tok")
        sent = []
        post = lambda req: sent.append(json.loads(req.data))
        self.assertTrue(self.a.notify_once(now=1000, post=post))
        self.assertFalse(self.a.notify_once(now=1060, post=post))
        self.gh.hw.air_t += 2
        self.gh.step(self.gh.SUBSTEP)
        self.assertTrue(self.a.notify_once(now=1120, post=post))
        self.assertEqual("helen-owner", sent[0]["payload"]["user_id"])
        self.assertEqual(["climate", "soil", "tank"], [d["id"] for d in sent[0]["payload"]["devices"]])

        def fail(req):
            raise OSError("нет сети")
        self.gh.hw.air_t += 2
        self.gh.step(self.gh.SUBSTEP)
        self.assertFalse(self.a.notify_once(now=1200, post=fail))
        self.assertIn("нет сети", self.a.last["notify_error"])


class VoicePortTest(unittest.TestCase):
    def test_only_voice_routes_and_secret_dialog(self):
        gh = make_gh()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_alice_handler(gh.alice))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        try:
            def post(path, obj):
                req = urllib.request.Request(base + path, data=json.dumps(obj).encode(), method="POST",
                                             headers={"Content-Type": "application/json"})
                return urllib.request.urlopen(req, timeout=10)
            for bad in ("/alice/dialog/wrong", "/api/state", "/api/override"):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    post(bad, {"request": {"command": "как дела"}})
                self.assertEqual(404, e.exception.code)
            r = json.loads(post("/alice/dialog/" + gh.alice.data["secret"],
                                {"request": {"command": "ping"}, "session": {}}).read())
            self.assertEqual("pong", r["response"]["text"])
            page = urllib.request.urlopen(base + "/alice/oauth/authorize?client_id=helen&state=s", timeout=5).read().decode()
            self.assertIn("Код привязки", page)
        finally:
            srv.shutdown()

    def test_lan_api_status_has_no_tokens(self):
        gh = make_gh()
        st = gh.alice.status()
        self.assertIn("/alice/dialog/" + gh.alice.data["secret"], st["urls"]["dialog"])
        self.assertNotIn("access", json.dumps(st))


if __name__ == "__main__":
    unittest.main()

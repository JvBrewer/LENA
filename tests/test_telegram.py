"""Telegram-бот: фальшивый сервер Telegram API вместо настоящего, теплица — в симуляторе."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.helpers import config

from agropilot.notify.telegram import TelegramBot

OWNER, STRANGER = 111, 999


class FakeTelegram:
    def __init__(self):
        self.calls, self.updates, self.down = [], [], False
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                if outer.down:
                    self.send_response(502); self.end_headers(); return
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n)
                method = self.path.rsplit("/", 1)[-1]
                payload = json.loads(body) if self.headers.get("Content-Type", "").startswith("application/json") else {"raw": len(body)}
                outer.calls.append((method, payload))
                result = True
                if method == "getUpdates":
                    result, outer.updates = outer.updates, []
                elif method == "getMe":
                    result = {"id": 1, "is_bot": True, "first_name": "Теплица", "username": "my_greenhouse_bot"}
                out = json.dumps({"ok": True, "result": result}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def sent(self, chat=None):
        return [p for m, p in self.calls if m == "sendMessage" and (chat is None or p["chat_id"] == chat)]


class TelegramBotTest(unittest.TestCase):
    def setUp(self):
        from agropilot.app import Greenhouse
        self.tg = FakeTelegram()
        cfg = config()
        cfg["mode"] = "sim"
        cfg["telegram"] = {"enabled": True, "token": "TEST", "chat_ids": [OWNER], "api_base": self.tg.url,
                           "quiet_hours": [0, 0]}
        self.gh = Greenhouse(cfg)
        self.gh.start("lettuce")
        self.bot = TelegramBot(cfg, self.gh)

    def tearDown(self):
        self.tg.srv.shutdown()
        self.tg.srv.server_close()

    def update(self, text=None, chat=OWNER, data=None, uid=[1]):
        uid[0] += 1
        if data:
            return {"update_id": uid[0], "callback_query": {"id": "cb%d" % uid[0], "data": data,
                    "message": {"message_id": 5, "chat": {"id": chat}, "text": "📝 задача"}}}
        return {"update_id": uid[0], "message": {"chat": {"id": chat}, "text": text}}

    def test_stranger_gets_only_chat_id(self):
        self.tg.updates = [self.update("/status", chat=STRANGER)]
        self.bot.poll_once(timeout=0)
        msgs = self.tg.sent(STRANGER)
        self.assertEqual(len(msgs), 1)
        self.assertIn(str(STRANGER), msgs[0]["text"])
        self.assertNotIn("Салат", msgs[0]["text"])

    def test_status_and_help(self):
        self.tg.updates = [self.update("/start"), self.update("/status")]
        self.bot.poll_once(timeout=0)
        texts = [m["text"] for m in self.tg.sent(OWNER)]
        self.assertIn("/status", texts[0])
        self.assertIn("Салат", texts[1])
        self.assertIn("АКБ", texts[1])

    def test_task_notification_and_done_button(self):
        self.bot.watch(self.gh.state())                         # первая задача салата — посев, сразу
        tasks = [m for m in self.tg.sent(OWNER) if m.get("reply_markup")]
        self.assertTrue(tasks)
        cb = tasks[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.bot.watch(self.gh.state())
        self.assertEqual(len([m for m in self.tg.sent(OWNER) if m.get("reply_markup")]), len(tasks))   # без повторов
        self.tg.updates = [self.update(data=cb)]
        self.bot.poll_once(timeout=0)
        tid = int(cb.split(":")[1])
        self.assertTrue(next(t for t in self.gh.engine.tasks if t.id == tid).done)
        self.assertIn("answerCallbackQuery", [m for m, _ in self.tg.calls])
        self.assertIn("editMessageText", [m for m, _ in self.tg.calls])

    def test_stranger_cannot_press_buttons(self):
        self.bot.watch(self.gh.state())
        tid = next(t.id for t in self.gh.engine.tasks if not t.done)
        self.tg.updates = [self.update(data="done:%d" % tid, chat=STRANGER)]
        self.bot.poll_once(timeout=0)
        self.assertFalse(next(t for t in self.gh.engine.tasks if t.id == tid).done)

    def test_alerts_dedup_and_recovery(self):
        s = self.gh.state()
        s["ai"] = {"alerts": [{"sev": "alert", "code": "frost", "ru": "Холодно: 3 °C", "en": "Cold"}]}
        self.bot.watch(s)
        self.bot.watch(s)
        alerts = [m for m in self.tg.sent(OWNER) if "Холодно" in m["text"]]
        self.assertEqual(len(alerts), 1)
        s["ai"] = {"alerts": []}
        self.bot.watch(s)
        self.assertTrue(any("В норме" in m["text"] for m in self.tg.sent(OWNER)))

    def test_question_goes_to_agronomist(self):
        self.tg.updates = [self.update("Почему желтеют листья?")]
        self.bot.poll_once(timeout=0)
        self.assertTrue(self.tg.sent(OWNER) and len(self.tg.sent(OWNER)[-1]["text"]) > 20)

    def test_offline_queue(self):
        self.tg.down = True
        self.bot.send("тест связи", urgent=True)
        self.assertEqual(len(self.bot.outbox), 1)
        self.tg.down = False
        self.bot.flush()
        self.assertEqual(len(self.bot.outbox), 0)
        self.assertTrue(any(m["text"] == "тест связи" for m in self.tg.sent(OWNER)))

    def test_quiet_hours_hold_non_urgent(self):
        self.bot.quiet = [0, 24]                                # «ночь» весь день
        self.bot.send("несрочное")
        self.bot.send("срочное", urgent=True)
        texts = [m["text"] for m in self.tg.sent(OWNER)]
        self.assertIn("срочное", texts)
        self.assertNotIn("несрочное", texts)
        self.assertEqual(len(self.bot.outbox), 1)

    def test_setup_wizard(self):
        from agropilot.notify.telegram import wizard
        self.gh.cfg["telegram"] = {"api_base": self.tg.url, "chat_ids": [], "token_env": "NO_SUCH_VAR"}
        self.assertFalse(wizard(self.gh, "check", {})["ok"])                     # токена ещё нет
        self.assertTrue(wizard(self.gh, "check", {"token": "NEW"})["ok"])
        self.tg.updates = [{"update_id": 50, "message": {"chat": {"id": 777, "first_name": "Иван"}, "text": "привет"}}]
        r = wizard(self.gh, "chats", {"token": "NEW"})
        self.assertEqual([{"id": 777, "name": "Иван", "owner": False}], r["chats"])
        self.assertFalse(wizard(self.gh, "test", {"token": "NEW"})["ok"])        # хозяев ещё нет
        self.gh.cfg["telegram"]["chat_ids"] = [777]
        self.assertEqual(1, wizard(self.gh, "test", {"token": "NEW"})["sent"])
        self.assertTrue(self.tg.sent(777))

    def test_disabled_without_token(self):
        cfg = config()
        cfg["telegram"] = {"enabled": True, "token_env": "NO_SUCH_VAR", "chat_ids": [OWNER]}
        self.assertFalse(TelegramBot(cfg, self.gh).enabled)


if __name__ == "__main__":
    unittest.main()

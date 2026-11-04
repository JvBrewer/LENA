"""Опыт A/B с таймлапсом: кадры, контрольный лоток в симуляторе, фото с телефона, итог, API."""
import copy
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from tests.helpers import config

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 200 + b"\xff\xd9"


def make_gh(crop="microgreens", start="2026-05-10 07:00"):
    from helen.app import Greenhouse
    cfg = copy.deepcopy(config())
    cfg["mode"] = "sim"
    cfg["sim"]["start"] = start
    gh = Greenhouse(cfg)
    gh.start(crop)
    return gh


def run(gh, days):
    t0 = gh.hw.now()
    while gh.hw.now() - t0 < days * 86400:
        gh.step(gh.SUBSTEP)
        for t in list(gh.engine.tasks):              # человек делает задачи — как в scripts/simulate.py
            if not t.done and gh.hw.now() - t.due > 6 * 3600:
                gh.complete_task(t.id)


class SimTrialTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gh = make_gh()
        cls.gh.experiments.start("Микрозелень", "microgreens", "Подоконник", every_min=60)
        run(cls.gh, 11)

    def test_frames_daytime_hourly_both_sides(self):
        e = self.gh.experiments.cur
        a, b = e["frames"]["A"], e["frames"]["B"]
        self.assertEqual(len(a), len(b))
        self.assertTrue(100 < len(a) < 150, len(a))         # 11 дней × 12 дневных часов
        from helen.engine import local
        self.assertTrue(all(8 <= local(f["t"]).hour < 20 for f in a))
        self.assertTrue(a[-1]["emerged"] and b[-1]["emerged"])

    def test_greenhouse_beats_windowsill_and_window_stretches(self):
        e = self.gh.experiments.cur
        a, b = e["frames"]["A"][-1], e["frames"]["B"][-1]
        self.assertGreater(a["cover"], b["cover"])
        self.assertGreater(b["etiolation"], a["etiolation"])  # у окна света мало — вытягивается

    def test_summary(self):
        s = self.gh.experiments.summary()["active"]
        self.assertEqual("HELEN", s["labels"]["A"])
        self.assertAlmostEqual(11, s["day"], delta=0.2)


class FinishTest(unittest.TestCase):
    def test_finish_with_scale_grams(self):
        gh = make_gh()
        ex = gh.experiments
        ex.start("Салат", "microgreens", "Подоконник")
        with self.assertRaises(ValueError):
            ex.start("Ещё", "microgreens")
        run(gh, 1)
        res = ex.finish(182, 121)
        self.assertEqual(50, res["gain_pct"])
        self.assertIn("на 50 % больше", res["text"])
        self.assertIsNone(ex.cur)
        self.assertEqual(res, ex.get(ex.past[-1]["id"])["result"])
        with self.assertRaises(ValueError):
            ex.finish(1, 1)

    def test_finish_sim_from_model_and_negative(self):
        gh = make_gh()
        ex = gh.experiments
        ex.start("Модель", "microgreens")
        run(gh, 9)
        with self.assertRaises(ValueError):
            ex.finish(-1, 5)
        res = ex.finish()
        self.assertTrue(res["model"])
        self.assertGreater(res["grams"]["A"], res["grams"]["B"])
        self.assertIn("модель симулятора", res["text"])

    def test_zero_control(self):
        gh = make_gh()
        gh.experiments.start("Ноль", "microgreens")
        self.assertIn("ничего не выросло", gh.experiments.finish(50, 0)["text"])


class FieldPhotosTest(unittest.TestCase):
    """Настоящая теплица: кадры — файлы на диске, B — фото с телефона или камера по адресу."""

    def setUp(self):
        self.gh = make_gh()
        from helen.experiment import Experiments
        self.dir = tempfile.mkdtemp()
        self.gh.mode = "field"                           # опыт ведём как на железе, но на модели
        self.ex = Experiments(self.gh, {}, self.dir, persist=True)
        self.gh.experiments = self.ex

    def test_upload_store_reload(self):
        e = self.ex.start("Фото", "microgreens", "Подоконник")
        with self.assertRaises(ValueError):
            self.ex.upload("B", b"not a jpeg")
        with self.assertRaises(ValueError):
            self.ex.upload("C", JPEG)
        fr = self.ex.upload("B", JPEG)
        p = self.ex.photo_path(e["id"], "B", fr["photo"])
        with open(p, "rb") as f:
            self.assertEqual(JPEG, f.read())
        self.assertIsNone(self.ex.photo_path(e["id"], "B", "../../secrets.json"))
        self.assertIsNone(self.ex.photo_path("../x", "B", fr["photo"]))
        from helen.experiment import Experiments
        again = Experiments(self.gh, {}, self.dir, persist=True)   # перезапуск HELEN — опыт продолжается
        self.assertEqual(e["id"], again.cur["id"])
        self.assertEqual(1, len(again.cur["frames"]["B"]))

    def test_camera_url_for_tray_b(self):
        from http.server import BaseHTTPRequestHandler

        class Cam(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.end_headers()
                self.wfile.write(JPEG)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Cam)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.ex.start("Камера", "microgreens", "Подоконник", b_url="http://127.0.0.1:%d/capture" % srv.server_address[1])
        noon = self.gh.hw.now() + 4 * 3600                  # старт в 7:00 → 11:00 — день
        self.ex._capture(noon)
        b = self.ex.cur["frames"]["B"]
        self.assertEqual(1, len(b))
        self.assertTrue(b[0]["photo"].endswith(".jpg"))
        self.assertEqual([], self.ex.cur["frames"]["A"])    # у теплицы в этом тесте камеры нет — кадра A нет

    def test_delete_past_only(self):
        e = self.ex.start("Удалить", "microgreens")
        self.assertFalse(self.ex.delete(e["id"]))
        self.ex.finish(1, 1)
        self.assertTrue(self.ex.delete(e["id"]))
        self.assertFalse(os.path.exists(os.path.join(self.dir, e["id"])))
        self.assertEqual([], self.ex.past)


class ApiTest(unittest.TestCase):
    def test_api(self):
        from helen.app import make_handler
        gh = make_gh()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(gh))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d" % srv.server_address[1]

        def post(path, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            return json.loads(urllib.request.urlopen(urllib.request.Request(
                base + path, data=data, method="POST", headers={"Content-Type": ctype}), timeout=10).read())
        r = post("/api/experiments", {"action": "start", "name": "API", "b_label": "Окно"})
        eid = r["experiment"]["id"]
        self.assertEqual("microgreens", r["experiment"]["crop"])   # культура — текущая
        self.assertTrue(post("/api/experiments/upload?side=B", JPEG, "image/jpeg")["ok"])
        e = json.loads(urllib.request.urlopen(base + "/api/experiments/" + eid, timeout=5).read())
        self.assertEqual("Окно", e["labels"]["B"])
        self.assertEqual(1, len(e["frames"]["B"]))
        with self.assertRaises(urllib.error.HTTPError) as er:
            post("/api/experiments/upload?side=B", b"xx", "image/jpeg")
        self.assertEqual(400, er.exception.code)
        r = post("/api/experiments", {"action": "finish", "grams_a": "30,5", "grams_b": "20"})
        self.assertEqual(52, r["result"]["gain_pct"])
        s = json.loads(urllib.request.urlopen(base + "/api/experiments", timeout=5).read())
        self.assertIsNone(s["active"])
        self.assertEqual(eid, s["past"][-1]["id"])


if __name__ == "__main__":
    unittest.main()

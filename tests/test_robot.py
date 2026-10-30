"""Робот над грядкой: расстановка, правила, планировщик, симулированный портал, связь с задачами человеку."""
import copy
import unittest

from tests.helpers import config, profiles, ts

from agropilot.engine import GrowEngine
from agropilot.robot import Robot, Rules, DEFAULTS, layout


def setpoints(crop="strawberry", stage=0, **over):
    eng = GrowEngine(profiles(), state_path=None)
    eng.start(crop, ts(hour=6))
    for _ in range(stage):
        eng._enter_stage(eng.s.stage_idx + 1, ts(hour=6))
    sp = eng.setpoints(ts(hour=12))
    for k, v in over.items():
        setattr(sp, k, v)
    return eng, sp


def robot(**over):
    cfg = {"robot": dict(DEFAULTS, enabled=True, **over)}
    return Robot(cfg)


class LayoutTest(unittest.TestCase):
    def test_strawberry_grid_and_zones(self):
        p = profiles()
        pts = layout(p["strawberry"], dict(DEFAULTS, floor_m2=1.0))
        self.assertEqual(9, len(pts))                                     # 3×3, как в профиле
        self.assertTrue(all(0 < q["x"] < 850 and 0 < q["y"] < 850 and not q["zone"] for q in pts))
        xs = sorted({q["x"] for q in pts})
        self.assertAlmostEqual(283, xs[1] - xs[0], delta=2)               # ≈ 30 см между кустами
        zones = layout(p["microgreens"], dict(DEFAULTS, floor_m2=1.0))
        self.assertEqual(9, len(zones))                                   # сплошной посев — 9 зон осмотра
        self.assertTrue(all(q["zone"] for q in zones))


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.eng, self.sp = setpoints("strawberry", stage=2)              # цветение
        self.rules = Rules(dict(DEFAULTS, keepout=[[700, 700, 850, 850]], approved=["survey", "water", "pollinate"]))
        self.ctx = {"setpoints": self.sp, "soil": 50, "tank": 80, "energy_mode": "normal", "water_today_ml": 0}

    def task(self, kind, pts=((100, 100),), ml=0):
        return {"kind": kind, "points": list(pts), "ml": ml}

    def test_ok_and_rejects(self):
        self.assertEqual("ok", self.rules.check(self.task("water", ml=200), self.ctx)[0])
        self.assertEqual("reject", self.rules.check(self.task("survey", [(900, 100)]), self.ctx)[0])      # вне грядки
        self.assertEqual("reject", self.rules.check(self.task("survey", [(750, 780)]), self.ctx)[0])      # запретная зона
        self.assertEqual("reject", self.rules.check(self.task("survey"), dict(self.ctx, energy_mode="critical"))[0])
        self.assertEqual("ok", self.rules.check(self.task("park"), dict(self.ctx, energy_mode="critical"))[0])
        self.assertEqual("reject", self.rules.check(self.task("survey"), dict(self.ctx, people=True))[0])

    def test_water_rules(self):
        v, why = self.rules.check(self.task("water", ml=200), dict(self.ctx, soil=90))
        self.assertEqual("reject", v)
        self.assertIn("влажная", why)
        self.assertEqual("reject", self.rules.check(self.task("water", ml=400), self.ctx)[0])            # > 300 мл на куст
        self.assertEqual("reject", self.rules.check(self.task("water", ml=200), dict(self.ctx, water_today_ml=5900))[0])
        self.assertEqual("reject", self.rules.check(self.task("water", ml=200), dict(self.ctx, tank=2))[0])
        self.assertEqual("reject", self.rules.check(self.task("water", ml=200), dict(self.ctx, setpoints=None))[0])

    def test_pollinate_only_when_flowering(self):
        _, veg = setpoints("strawberry", stage=1)
        self.assertEqual("ok", self.rules.check(self.task("pollinate"), self.ctx)[0])
        self.assertEqual("reject", self.rules.check(self.task("pollinate"), dict(self.ctx, setpoints=veg))[0])

    def test_new_action_needs_approval(self):
        r = Rules(dict(DEFAULTS))                                         # по умолчанию разрешены только обход и парковка
        self.assertEqual("ok", r.check(self.task("survey"), self.ctx)[0])
        self.assertEqual("approve", r.check(self.task("pollinate"), self.ctx)[0])


class RobotTest(unittest.TestCase):
    def test_approval_flow_and_execution(self):
        eng, sp = setpoints("strawberry", stage=2)
        rb = robot()
        ctx = {"setpoints": sp, "soil": 70, "tank": 80, "energy_mode": "normal"}
        now = ts(hour=12)
        rb.tick(now, 30, 12.0, ctx, eng)                                  # расставил кусты и запланировал обход
        self.assertEqual(9, len(rb.plants))
        t = rb.add("pollinate", now, ctx)
        self.assertEqual("waiting_approval", t["status"])
        self.assertEqual(1, rb.approve("pollinate"))
        # человеку задача «Опыление…» должна закрыться, когда робот опылит
        task = eng.add_task(now, "Опыление: кисточкой по цветкам", "Pollinate", due=now - 60)
        for i in range(400):
            rb.tick(now + i * 30, 30, 12.0, ctx, eng)
        self.assertEqual(1, rb.stats["pollinate"])
        self.assertTrue(task.done)
        self.assertGreaterEqual(rb.stats["survey"], 1)
        # время: 9 кустов, кисточка 6 с, подъём/опускание Z — минуты, а не секунды и не часы
        self.assertTrue(60 < rb.stats["busy_s"] < 3600, rb.stats["busy_s"])

    def test_queue_rechecked_before_start(self):
        eng, sp = setpoints("strawberry", stage=2)
        rb = robot(approved=["survey", "water"])
        ctx = {"setpoints": sp, "soil": 40, "tank": 80, "energy_mode": "normal"}
        now = ts(hour=20)                                                 # вне часов обхода
        rb.tick(now, 30, 20.0, ctx, eng)
        rb.add("water", now, ctx, ml=900)
        rb.add("survey", now, ctx)
        rb.tick(now + 30, 30, 20.0, ctx, eng)                             # полив поехал
        # пока поливал — почву залили из шланга: следующее задание всё равно проверяется заново
        rb.add("water", now, ctx, ml=900)
        wet = dict(ctx, soil=95)
        for i in range(200):
            rb.tick(now + 60 + i * 30, 30, 20.0, wet, eng)
        reasons = [x["reason"] for x in rb.log if x["status"] == "rejected"]
        self.assertTrue(any("влажная" in r for r in reasons), reasons)

    def test_stop_parks(self):
        eng, sp = setpoints("lettuce", stage=1)
        rb = robot()
        ctx = {"setpoints": sp, "soil": 70, "tank": 80, "energy_mode": "normal"}
        now = ts(hour=12)
        rb.tick(now, 30, 12.0, ctx, eng)
        rb.stop(now, ctx)
        for i in range(100):
            rb.tick(now + i * 30, 30, 12.0, ctx, eng)
        self.assertEqual([0, 0], rb.state(now)["pos"])


class ManualControlTest(unittest.TestCase):
    def test_human_first_cancel_and_safe_defaults(self):
        eng, sp = setpoints("strawberry", stage=2)
        rb = robot()
        ctx = {"setpoints": sp, "soil": 50, "tank": 80, "energy_mode": "normal"}
        now = ts(hour=20)
        rb.sync(eng)
        planned = rb.add("survey", now, ctx)                              # плановый обход
        mine = rb.add("photo", now, ctx, plants=[5], source="human")
        self.assertEqual("queued", mine["status"])                        # снимок и «подъехать» — без разрешения
        self.assertEqual("queued", rb.add("goto", now, ctx, plants=[1], source="human")["status"])
        self.assertEqual(mine["id"], rb.queue[0]["id"])                    # задание человека — раньше планового
        self.assertEqual("waiting_approval", rb.add("water", now, ctx, plants=[2], ml=100, source="human")["status"])
        self.assertTrue(rb.cancel(planned["id"]))
        self.assertFalse(rb.cancel(planned["id"]))
        self.assertTrue(any(x["reason"] == "отменено человеком" for x in rb.log))
        for i in range(60):
            rb.tick(now + i * 30, 30, 20.0, ctx, eng)
        self.assertEqual([5], rb.last_photo["plants"])
        # «подъехать» к кусту 1 — робот стоит над ним
        p1 = next(p for p in rb.plants if p["n"] == 1)
        self.assertEqual([p1["x"], p1["y"]], rb.state(now)["pos"])

    def test_water_limit_per_plant_counts_selection(self):
        eng, sp = setpoints("strawberry", stage=2)
        rb = robot(approved=["water"])
        ctx = {"setpoints": sp, "soil": 50, "tank": 80, "energy_mode": "normal"}
        rb.sync(eng)
        self.assertEqual("queued", rb.add("water", ts(), ctx, plants=[1, 2, 3], ml=900)["status"])   # 3 × 300
        self.assertEqual("rejected", rb.add("water", ts(), ctx, plants=[1], ml=400)["status"])


class TeleopTest(unittest.TestCase):
    """Ручное подруливание в реальном времени: держишь — едет, отпустил или пропала связь — стоп."""
    def setUp(self):
        self.eng, self.sp = setpoints("strawberry", stage=2)
        self.rb = robot(keepout=[[400, 0, 500, 100]], approved=["water", "survey"])
        self.T = [1000.0]
        self.rb.clock = lambda: self.T[0]
        self.rb.live_t = self.T[0]
        self.rb.sync(self.eng)
        self.ctx = {"setpoints": self.sp, "soil": 50, "tank": 80, "energy_mode": "normal"}

    def run_for(self, secs, hold=None):
        for _ in range(int(secs / 0.1)):
            self.T[0] += 0.1
            if hold:
                self.rb.manual(dict(hold, op="drive"), 0, self.ctx)
            self.rb.live()

    def test_drive_deadman_and_bounds(self):
        rb = self.rb
        self.run_for(1.0, hold={"vx": 1})
        self.assertAlmostEqual(60, rb.backend.x, delta=7)                  # 60 мм/с
        self.run_for(1.0)                                                  # кнопку отпустили
        x = rb.backend.x
        self.run_for(1.0)
        self.assertAlmostEqual(x, rb.backend.x, delta=1)                   # стоит: сработала «кнопка мёртвого человека»
        self.assertTrue(rb.manual_active())
        self.run_for(2.0, hold={"vx": -1, "vy": -1})
        self.assertEqual((0.0, 0.0), (rb.backend.x, rb.backend.y))          # за край грядки не уехал

    def test_keepout_and_leaf_guard(self):
        rb = self.rb
        rb.backend.x, rb.backend.y = 380, 50
        self.run_for(1.0, hold={"vx": 1})
        self.assertLess(rb.backend.x, 400)
        self.assertIn("запретная", rb.warn)
        # над кустом 5 опускаемся — голова останавливается над листьями
        p5 = next(p for p in rb.plants if p["n"] == 5)
        rb.manual({"op": "plant", "n": 5}, 0, self.ctx)
        self.run_for(10)
        self.assertEqual([p5["x"], p5["y"]], rb.live_state()["pos"])
        self.run_for(30, hold={"vz": 1})
        st = rb.live_state()
        self.assertLessEqual(st["z"], st["z_mm"] - st["plant_h"] + 1)
        self.assertIn("листьев", rb.warn)

    def test_head_and_water_and_priority(self):
        rb = self.rb
        rb.manual({"op": "head", "pan": 500, "tilt": 100}, 0, self.ctx)
        self.run_for(0.5)
        self.assertLess(rb.head["pan"], 220)                               # едет плавно, 90°/с
        self.run_for(3)
        self.assertEqual(220, rb.head["pan"])                              # и не дальше предела
        self.assertEqual(100, rb.head["tilt"])
        self.assertTrue(rb.manual({"op": "water", "ml": 100}, 0, self.ctx)["ok"])
        self.assertFalse(rb.manual({"op": "water", "ml": 100}, 0, dict(self.ctx, soil=95))["ok"])
        self.assertFalse(rb.manual({"op": "drive", "vx": 1}, 0, dict(self.ctx, energy_mode="critical"))["ok"])
        # пока человек рулит, плановые задания не стартуют
        rb.add("survey", ts(hour=12), self.ctx)
        rb.tick(ts(hour=12), 30, 12.0, self.ctx, self.eng)
        self.assertIsNone(rb.current)
        rb.manual({"op": "release"}, 0, self.ctx)
        rb.tick(ts(hour=12), 30, 12.0, self.ctx, self.eng)
        self.assertEqual("survey", rb.current["kind"])
        self.assertEqual(0, rb.backend.z)                                # голову подняли перед заданием
        self.assertFalse(rb.manual({"op": "drive", "vx": 1}, 0, self.ctx)["ok"])   # занят заданием


class GreenhouseRobotTest(unittest.TestCase):
    def make(self, **robot_over):
        from agropilot.app import Greenhouse
        cfg = copy.deepcopy(config())
        cfg["mode"] = "sim"
        cfg["robot"] = dict(cfg.get("robot") or {}, enabled=True, approved=["survey", "park", "water", "pollinate"],
                            **robot_over)
        gh = Greenhouse(cfg)
        gh.start("strawberry")
        return gh

    def run_days(self, gh, days):
        t0 = gh.hw.now()
        while gh.hw.now() - t0 < days * 86400:
            gh.step(gh.SUBSTEP)

    def test_surveys_and_robot_watering(self):
        gh = self.make(irrigation="robot")
        self.run_days(gh, 6)
        st = gh.robot.stats
        self.assertGreaterEqual(st["survey"], 5)                          # раз в день
        self.assertIsNotNone(gh.robot.last_survey)
        s = gh.state()["robot"]
        self.assertTrue(s["enabled"] and len(s["plants"]) == 9)
        self.assertGreater(gh.hw.plant.health, 0.9)
        self.assertFalse(gh.cmd.pump and not gh.robot.rescue)             # насос молчит, пока робот справляется

    def test_api_commands(self):
        gh = self.make()
        gh.robot.rules.approved.discard("water")
        r = gh.robot_cmd({"action": "task", "kind": "survey"})
        self.assertTrue(r["ok"])
        r = gh.robot_cmd({"action": "task", "kind": "water", "ml": 200})
        self.assertIn(r["task"]["status"], ("waiting_approval", "rejected"))
        q = gh.robot_cmd({"action": "task", "kind": "photo", "plants": [3]})
        self.assertTrue(q["ok"])
        self.assertTrue(gh.robot_cmd({"action": "cancel", "id": q["task"]["id"]})["ok"])
        self.assertTrue(gh.robot_cmd({"action": "stop"})["ok"])
        with self.assertRaises(ValueError):
            gh.robot_cmd({"action": "dance"})

    def test_settings_switch(self):
        gh = self.make()
        res = gh.update_settings({"robot.irrigation": "robot"})
        self.assertTrue(res["ok"])
        self.assertEqual("robot", gh.robot.cfg["irrigation"])


if __name__ == "__main__":
    unittest.main()


class CameraProxyTest(unittest.TestCase):
    """Видео камеры робота идёт через AgroPilot, а пульт знает, когда кадры перестали приходить."""
    def test_stream_proxied_and_age_tracked(self):
        import threading
        import time as _t
        import urllib.request
        from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
        from agropilot.app import Greenhouse, make_handler

        class Cam(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                for i in range(5):
                    body = b"\xff\xd8fake-jpeg-%d\xff\xd9" % i
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + body + b"\r\n")
                    self.wfile.flush()
                    _t.sleep(0.05)

        cam = ThreadingHTTPServer(("127.0.0.1", 0), Cam)
        threading.Thread(target=cam.serve_forever, daemon=True).start()
        cfg = copy.deepcopy(config())
        cfg["mode"] = "sim"
        cfg["robot"] = dict(cfg.get("robot") or {}, enabled=True,
                            camera_url="http://127.0.0.1:%d/stream" % cam.server_address[1])
        gh = Greenhouse(cfg)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(gh))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = "http://127.0.0.1:%d" % srv.server_address[1]
            r = urllib.request.urlopen(base + "/api/robot/stream/head", timeout=5)
            self.assertIn("multipart/x-mixed-replace", r.headers["Content-Type"])
            data = r.read()
            self.assertIn(b"fake-jpeg-4", data)                           # все кадры дошли через AgroPilot
            age = gh.robot.live_state()["video_age"]["camera_url"]
            self.assertLess(age, 2.0)
            _t.sleep(0.3)
            self.assertGreater(gh.robot.live_state()["video_age"]["camera_url"], age)   # кадров нет — возраст растёт
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(base + "/api/robot/stream/overview", timeout=5)      # обзорная не настроена
            self.assertEqual(404, e.exception.code)
        finally:
            srv.shutdown()
            cam.shutdown()

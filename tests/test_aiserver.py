"""Решения «будить / выключать AI-сервер» и виртуальный сервер."""
import unittest

from tests.helpers import config, ts

from agropilot.aiserver import decide, ServerStatus, DEFAULTS, AIServerManager

C = dict(DEFAULTS)


def st(state="off", since=0.0, **kw):
    s = ServerStatus(state=state, since=since)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class DecideTest(unittest.TestCase):
    def d(self, state="off", mode="normal", soc=80, pending=0, age=0.0, report=False, manual=False,
          backlog=None, now=None, **kw):
        now = now if now is not None else ts(hour=12)
        return decide(now, st(state, **kw), C, mode, soc, pending, age, report, manual, backlog)

    # --- пробуждение ---
    def test_manual_wake_in_normal_mode(self):
        self.assertEqual("wake", self.d(manual=True).action)

    def test_manual_wake_refused_when_energy_low(self):
        for mode in ("saving", "critical"):
            r = self.d(mode=mode, manual=True)
            self.assertIsNone(r.action)
            self.assertTrue(r.ru, "отказ должен быть объяснён")

    def test_surplus_with_question_wakes(self):
        self.assertEqual("wake", self.d(mode="surplus", pending=1).action)

    def test_photos_alone_do_not_wake(self):
        self.assertIsNone(self.d(mode="surplus", pending=0, backlog=3).action)

    def test_daily_report_after_report_hour_with_enough_battery(self):
        self.assertEqual("wake", self.d(report=True, now=ts(hour=13, minute=5)).action)
        self.assertIsNone(self.d(report=True, now=ts(hour=10)).action)          # рано
        self.assertIsNone(self.d(report=True, soc=40, now=ts(hour=14)).action)  # мало заряда

    def test_old_backlog_wakes_in_normal_mode(self):
        self.assertEqual("wake", self.d(pending=0, backlog=2, age=25 * 3600).action)

    def test_cooldown_blocks_automatic_wake(self):
        now = ts(hour=12)
        r = self.d(mode="surplus", pending=1, now=now, last_session_end=now - 600)
        self.assertIsNone(r.action)

    # --- выключение ---
    def test_low_energy_shuts_down(self):
        self.assertEqual("shutdown", self.d(state="online", mode="saving", session_start=ts(hour=11, minute=50)).action)

    def test_idle_shuts_down_after_grace(self):
        now = ts(hour=12)
        self.assertEqual("shutdown", self.d(state="online", now=now, since=now - 600, session_start=now - 600).action)
        self.assertIsNone(self.d(state="online", now=now, since=now - 30, session_start=now - 30).action)

    def test_backlog_keeps_server_on(self):
        now = ts(hour=12)
        self.assertIsNone(self.d(state="online", backlog=2, now=now, since=now - 600, session_start=now - 600).action)

    def test_manual_window_keeps_server_on(self):
        now = ts(hour=12)
        r = self.d(state="online", now=now, since=now - 600, session_start=now - 600, manual_until=now + 300)
        self.assertIsNone(r.action)

    def test_session_limit(self):
        now = ts(hour=12)
        r = self.d(state="busy", backlog=5, now=now, since=now - 60, session_start=now - 50 * 60)
        self.assertEqual("shutdown", r.action)


class ManagerSimTest(unittest.TestCase):
    def test_virtual_server_cycle_and_energy(self):
        cfg = config()
        m = AIServerManager(cfg, sim=True)
        t = ts(hour=12)
        m.request_wake()
        m.tick(t, 30, "normal", 80, 0, 0, False)
        self.assertEqual("waking", m.st.state)
        for _ in range(10):                      # 5 минут
            t += 30
            m.tick(t, 30, "normal", 80, 0, 0, False)
        self.assertEqual("online", m.st.state)
        for _ in range(40):                      # ручное окно 15 мин + простой → выключение
            t += 30
            m.tick(t, 30, "normal", 80, 0, 0, False)
        self.assertEqual("off", m.st.state)
        self.assertGreater(m.st.energy_wh_today, 10)
        self.assertTrue(any("выключ" in e["ru"] for e in m.events))

    def test_disabled_without_host_on_real_hardware(self):
        cfg = config()
        cfg["ai_server"]["host"] = ""
        m = AIServerManager(cfg, sim=False)
        self.assertFalse(m.enabled)
        self.assertEqual(0, m.power_w())

    def test_wol_packet_format(self):
        cfg = config()
        cfg["ai_server"].update(mac="00:1a:2b:3c:4d:5e", host="10.0.0.5")
        m = AIServerManager(cfg, sim=False)
        sent = []

        class FakeSock:
            def __init__(self, *a): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def setsockopt(self, *a): pass
            def sendto(self, data, addr): sent.append((data, addr))

        import agropilot.aiserver as mod
        orig = mod.socket.socket
        mod.socket.socket = FakeSock
        try:
            m.send_wol()
        finally:
            mod.socket.socket = orig
        data, addr = sent[0]
        self.assertEqual(102, len(data))                 # 6 × FF + 16 × MAC
        self.assertEqual(b"\xff" * 6, data[:6])
        self.assertEqual(bytes.fromhex("001a2b3c4d5e"), data[6:12])
        self.assertEqual(9, addr[1])


if __name__ == "__main__":
    unittest.main()

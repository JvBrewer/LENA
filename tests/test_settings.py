"""Страница «Настройки»: проверка значений, хранение отдельно от config.yaml, секреты, применение на лету."""
import json
import os
import stat
import tempfile
import unittest

from tests.helpers import config

from agropilot.settings import Settings, validate, FIELDS


class ValidateTest(unittest.TestCase):
    def test_types(self):
        self.assertEqual(80, validate("greenhouse.led_watts", "80"))
        self.assertEqual(55.5, validate("site.latitude", "55,5"))          # запятая — тоже число
        self.assertIs(True, validate("greenhouse.humidifier", "true"))
        self.assertEqual([1, 22], validate("telegram.chat_ids", "1, 22"))
        self.assertEqual([22, 6], validate("telegram.quiet_hours", ["22", "6"]))
        self.assertEqual("dual", validate("energy.pv_tracking", "dual"))

    def test_errors_are_readable(self):
        with self.assertRaisesRegex(ValueError, "от 5 до 60"):
            validate("energy.battery_min_soc", 99)
        with self.assertRaisesRegex(ValueError, "нужно число"):
            validate("energy.pv_wp", "много")
        with self.assertRaises(ValueError):
            validate("energy.pv_tracking", "rocket")
        with self.assertRaises(ValueError):
            validate("mode", "field")                                       # режим работы — не со страницы

    def test_every_field_has_labels(self):
        for f in FIELDS.values():
            self.assertTrue(f["ru"] and f["en"], f["key"])


class SettingsStoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cfg = config()
        self.st = Settings(self.cfg, self.dir)

    def test_update_applies_in_place_and_persists(self):
        g = self.cfg["greenhouse"]                                         # модули держат ссылку на этот словарь
        res = self.st.update({"greenhouse.led_watts": 90, "site.latitude": 59.9})
        self.assertTrue(res["ok"])
        self.assertEqual(90, g["led_watts"])
        self.assertEqual(59.9, self.cfg["sim"]["latitude"])                # симулятор тоже переехал
        cfg2 = config()
        Settings(cfg2, self.dir).apply_saved()
        self.assertEqual(90, cfg2["greenhouse"]["led_watts"])

    def test_one_bad_field_saves_nothing(self):
        res = self.st.update({"greenhouse.led_watts": 90, "energy.battery_min_soc": 1})
        self.assertFalse(res["ok"])
        self.assertIn("energy.battery_min_soc", res["errors"])
        self.assertNotEqual(90, self.cfg["greenhouse"]["led_watts"])

    def test_secret_is_private_and_never_returned(self):
        self.st.update({"telegram.token": "123:ABC"})
        self.assertEqual("123:ABC", self.cfg["telegram"]["token"])
        v = self.st.values()["telegram.token"]
        self.assertEqual(True, v["set"])
        self.assertNotIn("123:ABC", json.dumps(self.st.values()))
        mode = stat.S_IMODE(os.stat(os.path.join(self.dir, "secrets.json")).st_mode)
        self.assertEqual(0o600, mode)
        self.assertNotIn("123:ABC", open(os.path.join(self.dir, "settings.json")).read())

    def test_restart_flag_and_reset(self):
        res = self.st.update({"ai_server.host": "192.168.1.50"})
        self.assertEqual(["ai_server.host"], res["restart_needed"])
        self.st.reset()
        cfg2 = config()
        Settings(cfg2, self.dir).apply_saved()
        self.assertEqual(config()["ai_server"]["host"], cfg2["ai_server"]["host"])

    def test_corrupted_file_is_ignored(self):
        with open(os.path.join(self.dir, "settings.json"), "w") as f:
            f.write('{"greenhouse.led_watts": "много", "energy.pv_wp": 500')
        Settings(self.cfg, self.dir).apply_saved()                          # не падаем
        with open(os.path.join(self.dir, "settings.json"), "w") as f:
            json.dump({"greenhouse.led_watts": "много", "energy.pv_wp": 500}, f)
        Settings(self.cfg, self.dir).apply_saved()
        self.assertEqual(500, self.cfg["energy"]["pv_wp"])


class GreenhouseSettingsTest(unittest.TestCase):
    def test_live_update_reaches_controller_and_bot(self):
        from agropilot.app import Greenhouse
        cfg = config()
        cfg["mode"] = "sim"
        gh = Greenhouse(cfg)
        gh.settings = Settings(cfg, tempfile.mkdtemp())
        gh.restart_bot()
        self.assertFalse(gh.bot.enabled)
        res = gh.update_settings({"louvers.enabled": True, "site.longitude": 30.3,
                                  "telegram.enabled": True, "telegram.token": "1:X", "telegram.chat_ids": "5"})
        self.assertTrue(res["ok"])
        self.assertTrue(gh.ctrl.lv["enabled"])
        self.assertEqual(30.3, gh.ctrl.lon)
        self.assertTrue(gh.bot.enabled)
        self.assertEqual({5}, gh.bot.chat_ids)
        gh.bot.stop_ev.set()
        page = gh.settings_page()
        self.assertTrue(page["telegram"]["running"])
        self.assertNotIn("1:X", json.dumps(page))


if __name__ == "__main__":
    unittest.main()

"""Очередь задач, архив фото, клиент Qwen и защита от «фантазий» модели."""
import os
import shutil
import struct
import tempfile
import time
import unittest
import zlib

from tests.helpers import profiles, ts
from tests.fake_llama import FakeLlama

from agropilot.jobs import JobQueue, PhotoArchive
from agropilot.ai.llm import LLMAgronomist, validate_finding, extract_json, strip_thinking
from agropilot.ai.agronomist import Agronomist
from agropilot.engine import GrowEngine


def tiny_png(path):
    raw = b"".join(b"\x00" + b"\x20\xa0\x30" * 2 for _ in range(2))

    def ch(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
                + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b""))


STATE = {"time": 0, "readings": {"air_temp": 21, "air_rh": 70, "soil_moisture": 66},
         "grow": {"active": True, "day": 5, "crop": {"name": {"ru": "Салат", "en": "Lettuce"}},
                  "stage": {"name": {"ru": "Рассада", "en": "Seedling"}}, "dli": {"sun": 3, "led": 2},
                  "forecast": {}, "tasks": []}}


class JobQueueTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "q.json")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_questions_first_then_photos_then_report(self):
        q = JobQueue(self.path)
        q.add("report", {}, 1)
        q.add("photo", {}, 2)
        q.add("question", {"q": "?"}, 3)
        self.assertEqual(["question", "photo", "report"], [q.take()["kind"] for _ in range(3)])

    def test_survives_restart_and_requeues_running(self):
        q = JobQueue(self.path)
        q.add("question", {"q": "a"}, 1)
        q.take()                                   # «перезагрузка» посреди работы
        q2 = JobQueue(self.path)
        self.assertEqual(1, q2.counts()["question"])
        self.assertEqual(2, q2.add("photo", {}, 2)["id"])   # нумерация продолжается

    def test_retries_then_fails(self):
        q = JobQueue(self.path)
        q.add("photo", {}, 1)
        for _ in range(JobQueue.MAX_ATTEMPTS):
            j = q.take()
            q.finish(j, None, ok=False, now=2)
        self.assertEqual("failed", j["status"])
        self.assertIsNone(q.take())

    def test_dedupe_key(self):
        q = JobQueue(None)
        self.assertIsNotNone(q.add("report", {}, 1, dedupe_key="report-1"))
        self.assertIsNone(q.add("report", {}, 2, dedupe_key="report-1"))


class PhotoArchiveTest(unittest.TestCase):
    def test_copies_only_new_and_prunes_by_size(self):
        d = tempfile.mkdtemp()
        try:
            src = os.path.join(d, "latest.jpg")
            arch = PhotoArchive(os.path.join(d, "photos"), max_mb=0)
            arch.max_bytes = 2500
            for i in range(4):
                with open(src, "wb") as f:
                    f.write(b"x" * 1000)
                os.utime(src, (time.time() + i, time.time() + i))
                self.assertIsNotNone(arch.add_if_new(src, now=ts(hour=10, minute=i)))
            self.assertIsNone(arch.add_if_new(src))          # тот же снимок второй раз не копируется
            self.assertLessEqual(len(arch.files()), 2)       # лишнее удалено
        finally:
            shutil.rmtree(d)


class LocalLLMTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeLlama(answer="Растения в норме.")
        self.llm = LLMAgronomist({"llm": {"local": {"base_url": self.fake.url}}})
        self.dir = tempfile.mkdtemp()
        self.img = os.path.join(self.dir, "leaf.png")
        tiny_png(self.img)

    def tearDown(self):
        self.fake.close()
        shutil.rmtree(self.dir)

    def test_answer_from_local_model_with_photo_and_no_thinking(self):
        r = self.llm.ask("Как дела?", STATE, "ru", image_path=self.img)
        self.assertEqual("local", r["source"])
        self.assertEqual("Растения в норме.", r["answer"])
        req = self.fake.requests[-1]
        self.assertIsInstance(req["messages"][1]["content"], list)        # фото отправлено
        self.assertFalse(req["chat_template_kwargs"]["enable_thinking"])

    def test_photo_analysis_returns_validated_finding(self):
        f = self.llm.analyze_photo(self.img, STATE)
        self.assertEqual("disease", f["condition"])
        self.assertEqual("local", f["source"])

    def test_garbage_from_model_gives_no_finding(self):
        self.fake.finding = "это не json"
        self.assertIsNone(self.llm.analyze_photo(self.img, STATE))

    def test_server_down_falls_back_to_expert(self):
        self.fake.up = False
        self.llm.local.mark(False)
        self.assertEqual("expert", self.llm.ask("Когда урожай?", STATE, "ru")["source"])

    def test_sleeping_server_is_not_called(self):
        self.llm.local_allowed = lambda: False
        n = len(self.fake.requests)
        self.assertEqual("expert", self.llm.ask("?", STATE, "ru")["source"])
        self.assertEqual(n, len(self.fake.requests))


class ModelOutputSafetyTest(unittest.TestCase):
    def test_validate_clamps_and_whitelists(self):
        f = validate_finding({"condition": "zombie", "confidence": 5, "symptoms": ["a"] * 20,
                              "advice_ru": "x" * 1000, "extra": "drop me"})
        self.assertEqual("unknown", f["condition"])
        self.assertEqual(1.0, f["confidence"])
        self.assertEqual(6, len(f["symptoms"]))
        self.assertEqual(400, len(f["advice_ru"]))
        self.assertNotIn("extra", f)
        self.assertIsNone(validate_finding("строка"))

    def test_extract_json_with_noise_and_thinking(self):
        raw = '<think>хм</think>Вот ответ:\n```json\n{"condition": "healthy", "confidence": 0.9}\n```'
        self.assertEqual("healthy", extract_json(raw)["condition"])
        self.assertEqual("ответ", strip_thinking("<think>a</think>ответ"))


class ApplyFindingTest(unittest.TestCase):
    def setUp(self):
        self.eng = GrowEngine(profiles(), state_path=None)
        self.eng.start("lettuce", ts(hour=6))
        self.agro = Agronomist()
        self.n0 = len(self.eng.tasks)

    def finding(self, cond, conf):
        return validate_finding({"condition": cond, "confidence": conf, "advice_ru": "Осмотрите листья."})

    def test_low_confidence_is_only_logged(self):
        self.assertEqual("logged", self.agro.apply_finding(self.finding("disease", 0.4), self.eng, ts()))
        self.assertEqual(self.n0, len(self.eng.tasks))
        self.assertEqual({}, self.eng.s.adjust)

    def test_disease_creates_task_and_bounded_humidity_change(self):
        for i in range(5):
            self.agro.apply_finding(self.finding("disease", 0.8), self.eng, ts() + i)
        self.assertGreater(len(self.eng.tasks), self.n0)
        self.assertEqual(-10, self.eng.s.adjust["rh_max"])        # не ниже −10 % при повторах

    def test_healthy_changes_nothing(self):
        self.agro.apply_finding(self.finding("healthy", 0.95), self.eng, ts())
        self.assertEqual(self.n0, len(self.eng.tasks))


if __name__ == "__main__":
    unittest.main()

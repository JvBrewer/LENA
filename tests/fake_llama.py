"""Поддельный llama-server для тестов: отвечает как OpenAI-совместимый API Qwen."""
import json
import threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler


class FakeLlama:
    def __init__(self, answer="Всё хорошо.", finding=None):
        self.answer = answer
        self.finding = finding or {"plant_visible": True, "condition": "disease", "symptoms": ["бурые пятна"],
                                   "suspected": "пероноспороз", "confidence": 0.7,
                                   "advice_ru": "Удалите поражённые листья.", "advice_en": "Remove affected leaves."}
        self.requests = []
        self.up = True
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if not fake.up:
                    return self._send(503, {"status": "loading"})
                self._send(200, {"status": "ok"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n))
                fake.requests.append(body)
                if body.get("response_format", {}).get("type") == "json_object":
                    text = "<think>смотрю на листья</think>" + json.dumps(fake.finding, ensure_ascii=False)
                else:
                    text = "<think>размышляю</think>" + fake.answer
                self._send(200, {"choices": [{"message": {"role": "assistant", "content": text}}]})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()

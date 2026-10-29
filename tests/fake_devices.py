"""Поддельные устройства для тестов драйверов: Modbus TCP сервер и MQTT-клиент."""
import socketserver
import struct
import sys
import threading
import types


class FakeModbus:
    """Минимальный Modbus TCP сервер: holding/input-регистры и катушки в словарях."""

    def __init__(self):
        self.holding, self.input, self.coils = {}, {}, {}
        self.writes = []
        dev = self

        class H(socketserver.BaseRequestHandler):
            def handle(self):
                while True:
                    head = self._recv(7)
                    if not head:
                        return
                    tid, _, length, unit = struct.unpack(">HHHB", head)
                    pdu = self._recv(length - 1)
                    resp = dev.answer(unit, pdu)
                    self.request.sendall(struct.pack(">HHHB", tid, 0, len(resp) + 1, unit) + resp)

            def _recv(self, n):
                buf = b""
                while len(buf) < n:
                    c = self.request.recv(n - len(buf))
                    if not c:
                        return None
                    buf += c
                return buf

        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def answer(self, unit, pdu):
        fc = pdu[0]
        if fc in (3, 4):
            addr, count = struct.unpack(">HH", pdu[1:5])
            table = self.holding if fc == 3 else self.input
            if (unit, addr) not in table:
                return bytes([fc | 0x80, 2])        # нет такого регистра
            regs = [table.get((unit, addr + i), 0) for i in range(count)]
            return bytes([fc, 2 * count]) + b"".join(struct.pack(">H", r) for r in regs)
        if fc == 1:
            addr, count = struct.unpack(">HH", pdu[1:5])
            return bytes([1, 1, 1 if self.coils.get((unit, addr)) else 0])
        if fc == 5:
            addr, val = struct.unpack(">HH", pdu[1:5])
            self.coils[(unit, addr)] = val == 0xFF00
            self.writes.append(("coil", unit, addr, val == 0xFF00))
            return pdu
        if fc == 6:
            addr, val = struct.unpack(">HH", pdu[1:5])
            self.holding[(unit, addr)] = val
            self.writes.append(("reg", unit, addr, val))
            return pdu
        return bytes([fc | 0x80, 1])

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class FakeMqttBroker:
    """Подменяет paho.mqtt.client: запоминает публикации и позволяет «прислать» сообщение."""

    def __init__(self):
        self.published = []
        self.clients = []
        broker = self

        class Client:
            def __init__(self, *a, **k):
                self.subs = []
                broker.clients.append(self)

            def username_pw_set(self, *a):
                pass

            def connect_async(self, *a):
                pass

            def loop_start(self):
                self.on_connect(self, None, None, 0)

            def loop_stop(self):
                pass

            def subscribe(self, topic):
                self.subs.append(topic)

            def publish(self, topic, payload, retain=False):
                broker.published.append((topic, payload))

        mod = types.ModuleType("paho.mqtt.client")
        mod.Client = Client
        self.modules = {"paho": types.ModuleType("paho"), "paho.mqtt": types.ModuleType("paho.mqtt"),
                        "paho.mqtt.client": mod}
        self._saved = {}

    def install(self):
        for k, v in self.modules.items():
            self._saved[k] = sys.modules.get(k)
            sys.modules[k] = v

    def uninstall(self):
        for k, v in self._saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    def send(self, topic, payload: str):
        class Msg:
            pass
        m = Msg()
        m.topic, m.payload = topic, payload.encode()
        for c in self.clients:
            c.on_message(c, None, m)

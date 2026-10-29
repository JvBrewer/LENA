"""Modbus TCP и Modbus RTU (RS-485) — главный открытый стандарт промышленной автоматики.

Modbus TCP реализован на стандартной библиотеке. Для RTU нужен только pyserial
(`apt install python3-serial` или `pip install pyserial`).

Настройка драйвера:
  type: modbus
  transport: tcp | rtu
  host: 192.168.1.20  port: 502                  (tcp)
  serial: /dev/ttyUSB0  baudrate: 9600  parity: N  stopbits: 1   (rtu)
  timeout_s: 1.0
  poll_s: 5

Точка:
  unit: 1                          адрес устройства на шине
  table: holding | input | coil | discrete
  address: 0                       номер регистра с нуля (как в документации «0x0000»)
  dtype: u16 | s16 | u32 | s32 | f32        (для регистров)
  word_order: big | little                  (для 32-битных значений)
  scale / offset                            пересчёт: value = raw*scale + offset
"""
from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Optional

from .base import PollingDriver, Point, register

class bus_lock:
    """Межпроцессная блокировка последовательного порта (fcntl на Linux; на других ОС — без блокировки)."""

    def __init__(self, port: str):
        import os
        import tempfile
        self.path = os.path.join(tempfile.gettempdir(), "agropilot-bus-%s.lock" % os.path.basename(port))
        self.f = None

    def __enter__(self):
        try:
            import fcntl
            self.f = open(self.path, "a")
            fcntl.flock(self.f, fcntl.LOCK_EX)
        except (ImportError, OSError):
            self.f = None
        return self

    def __exit__(self, *a):
        if self.f:
            import fcntl
            fcntl.flock(self.f, fcntl.LOCK_UN)
            self.f.close()


READ_FC = {"coil": 1, "discrete": 2, "holding": 3, "input": 4}
WORDS = {"u16": 1, "s16": 1, "u32": 2, "s32": 2, "f32": 2}


class ModbusError(Exception):
    pass


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def read_pdu(fc: int, address: int, count: int) -> bytes:
    return struct.pack(">BHH", fc, address, count)


def write_pdu(table: str, address: int, words) -> bytes:
    if table == "coil":
        return struct.pack(">BHH", 5, address, 0xFF00 if words else 0x0000)
    if len(words) == 1:
        return struct.pack(">BHH", 6, address, words[0])
    return struct.pack(">BHHB", 16, address, len(words), 2 * len(words)) + b"".join(struct.pack(">H", w) for w in words)


def check_response(pdu: bytes, fc: int) -> bytes:
    if not pdu:
        raise ModbusError("пустой ответ")
    if pdu[0] == fc | 0x80:
        raise ModbusError("устройство вернуло ошибку Modbus %d" % pdu[1])
    if pdu[0] != fc:
        raise ModbusError("неожиданная функция в ответе: %d" % pdu[0])
    return pdu


def decode(table: str, pdu: bytes, dtype: str = "u16", word_order: str = "big") -> float:
    if table in ("coil", "discrete"):
        return float(pdu[2] & 1)
    regs = [struct.unpack(">H", pdu[2 + 2 * i:4 + 2 * i])[0] for i in range(pdu[1] // 2)]
    if WORDS.get(dtype, 1) == 2:
        hi, lo = (regs[0], regs[1]) if word_order == "big" else (regs[1], regs[0])
        raw = struct.pack(">HH", hi, lo)
        return float({"u32": struct.unpack(">I", raw)[0], "s32": struct.unpack(">i", raw)[0],
                      "f32": struct.unpack(">f", raw)[0]}[dtype])
    return float(struct.unpack(">h", struct.pack(">H", regs[0]))[0] if dtype == "s16" else regs[0])


def encode(value: float, dtype: str = "u16", word_order: str = "big"):
    if dtype == "f32":
        raw = struct.pack(">f", value)
    elif dtype in ("u32", "s32"):
        raw = struct.pack(">i" if dtype == "s32" else ">I", int(round(value)))
    else:
        v = int(round(value))
        return [v & 0xFFFF]
    hi, lo = struct.unpack(">HH", raw)
    return [hi, lo] if word_order == "big" else [lo, hi]


@register
class ModbusDriver(PollingDriver):
    type = "modbus"

    def __init__(self, name: str, cfg: dict):
        super().__init__(name, cfg)
        self.transport = cfg.get("transport", "tcp")
        self.timeout = float(cfg.get("timeout_s", 1.0))
        self._io = threading.Lock()        # одна шина — один запрос за раз
        self._sock = None
        self._serial = None
        self._tid = 0

    # ---------- транспорт ----------
    def _tcp(self, unit: int, pdu: bytes) -> bytes:
        if self._sock is None:
            self._sock = socket.create_connection((self.cfg["host"], int(self.cfg.get("port", 502))), self.timeout)
            self._sock.settimeout(self.timeout)
        self._tid = (self._tid + 1) & 0xFFFF
        frame = struct.pack(">HHHB", self._tid, 0, len(pdu) + 1, unit) + pdu
        try:
            self._sock.sendall(frame)
            head = self._recv(7)
            tid, _, length, _ = struct.unpack(">HHHB", head)
            body = self._recv(length - 1)
        except Exception:
            self._sock.close()
            self._sock = None
            raise
        if tid != self._tid:
            raise ModbusError("перепутан ответ (transaction id)")
        return body

    def _recv(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ModbusError("соединение закрыто")
            buf += chunk
        return buf

    def _rtu(self, unit: int, pdu: bytes) -> bytes:
        if self._serial is None:
            import serial
            self._serial = serial.Serial(self.cfg.get("serial", "/dev/ttyUSB0"), int(self.cfg.get("baudrate", 9600)),
                                         parity=self.cfg.get("parity", "N"), stopbits=int(self.cfg.get("stopbits", 1)),
                                         timeout=self.timeout)
        frame = bytes([unit]) + pdu
        frame += struct.pack("<H", crc16(frame))
        s = self._serial
        s.reset_input_buffer()
        s.write(frame)
        head = s.read(3)
        if len(head) < 3:
            raise ModbusError("нет ответа от устройства %d" % unit)
        if head[1] & 0x80:
            rest = s.read(2)
        elif head[1] in (5, 6, 16):
            rest = s.read(5)
        else:
            rest = s.read(head[2] + 2)
        resp = head + rest
        if crc16(resp[:-2]) != struct.unpack("<H", resp[-2:])[0]:
            raise ModbusError("ошибка контрольной суммы")
        time.sleep(0.005)                  # пауза между кадрами на шине
        return resp[1:-2]

    def transact(self, unit: int, pdu: bytes) -> bytes:
        with self._io:
            if self.transport == "tcp":
                return self._tcp(unit, pdu)
            # шина RS-485 одна на все процессы (AgroPilot и agropilot-safety) — блокировка между процессами
            with bus_lock(self.cfg.get("serial", "/dev/ttyUSB0")):
                return self._rtu(unit, pdu)

    # ---------- чтение и запись точек ----------
    def read_raw(self, p: Point) -> Optional[float]:
        table = p.spec.get("table", "holding")
        fc = READ_FC[table]
        dtype = p.spec.get("dtype", "u16")
        count = 1 if table in ("coil", "discrete") else WORDS.get(dtype, 1)
        pdu = check_response(self.transact(int(p.spec.get("unit", 1)), read_pdu(fc, int(p.spec["address"]), count)), fc)
        return decode(table, pdu, dtype, p.spec.get("word_order", "big"))

    def write(self, p: Point, value) -> None:
        table = p.spec.get("table", "coil" if isinstance(value, bool) else "holding")
        if table == "coil":
            words = bool(value)
        else:
            words = encode(p.to_raw(float(value)), p.spec.get("dtype", "u16"), p.spec.get("word_order", "big"))
        pdu = write_pdu(table, int(p.spec["address"]), words)
        try:
            check_response(self.transact(int(p.spec.get("unit", 1)), pdu), pdu[0])
        except Exception as e:
            self._fail(e)
            raise

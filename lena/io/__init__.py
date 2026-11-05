"""Слой ввода-вывода: независимые от производителя драйверы датчиков и исполнительных устройств.

Логика теплицы знает только имена «точек» (air_temp, heater, pump…). Какой драйвер и по какому
адресу их читает — задаётся в конфигурации. Поддерживаются открытые стандарты:
  mqtt    — любой брокер: Wiren Board, Home Assistant, Node-RED, ESPHome, Tasmota…
  modbus  — Modbus TCP (стандартная библиотека) и Modbus RTU / RS-485 (нужен pyserial):
            модули ввода-вывода любого производителя, контроллеры заряда, BMS, счётчики
  onewire — датчики DS18B20 напрямую через Linux (Raspberry Pi и любые одноплатники)
  vedirect — Victron: контроллеры заряда MPPT и мониторы батареи по VE.Direct (кабель VE.Direct–USB)
"""
from .base import Point, Driver, make_driver, DRIVERS  # noqa: F401

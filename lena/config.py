"""Загрузка конфигурации: config.yaml + файл описания железа (hardware_file)."""
from __future__ import annotations

import os

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(path: str = None, hardware_file: str = None) -> dict:
    path = path or os.path.join(ROOT, "config.yaml")
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    if cfg.get("mode") == "wirenboard":        # старое название режима
        cfg["mode"] = "field"
    hw_file = hardware_file or cfg.get("hardware_file")
    if hw_file and "hardware" not in cfg:
        full = hw_file if os.path.isabs(hw_file) else os.path.join(ROOT, hw_file)
        with open(full, encoding="utf-8") as f:
            cfg["hardware"] = yaml.safe_load(f)
        cfg["hardware_file"] = hw_file
    return cfg

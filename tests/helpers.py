"""Общие заготовки для тестов."""
import os
import sys
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import yaml  # noqa: E402

MSK = timezone(timedelta(hours=3))


def config() -> dict:
    with open(os.path.join(ROOT, "config.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def ts(month=5, day=10, hour=12, minute=0) -> float:
    """Unix-время для заданной даты и часа по Москве."""
    return datetime(2026, month, day, hour, minute, tzinfo=MSK).timestamp()


def profiles():
    from agropilot.profile import load_all
    return load_all(os.path.join(ROOT, "profiles"))

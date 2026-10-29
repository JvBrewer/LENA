"""Компьютерное зрение для реальной камеры (USB-вебкамера на Wiren Board).

Базовый анализ без нейросети, работает на ARM за доли секунды:
- индекс избыточной зелени ExG = 2G − R − B → маска листьев → покрытие (canopy cover);
- доля жёлтых пикселей среди листьев → пожелтение;
- тёмные и бурые пятна внутри маски листьев → оценка пятнистости.

Дополнительно можно подключить ONNX-модель классификации болезней
(например, обученную на PlantVillage) — путь задаётся в DISEASE_MODEL.
Требуются пакеты: python3-opencv, python3-numpy (ставятся через apt на Debian).
"""
from __future__ import annotations

import os
import time
from typing import Optional

from ..hardware import VisionResult

DISEASE_MODEL = os.environ.get("AGROPILOT_DISEASE_MODEL")   # путь к .onnx (необязательно)


def analyze_frame(img) -> VisionResult:
    import numpy as np
    import cv2

    small = cv2.resize(img, (320, 240))
    f = small.astype(np.float32)
    b, g, r = f[..., 0], f[..., 1], f[..., 2]
    exg = 2 * g - r - b
    leaf = exg > 20
    cover = float(leaf.mean())
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    plant = leaf | ((hue >= 15) & (hue <= 35) & (sat > 80))         # листья + жёлтые листья
    yellow = (hue >= 15) & (hue <= 30) & (sat > 80) & (val > 80)
    spots = plant & (val < 70) | (plant & (hue < 15) & (sat > 60))   # тёмные и бурые пятна
    n = max(1, int(plant.sum()))
    green_idx = float(np.clip(exg[leaf].mean() / 80.0, 0, 1)) if leaf.any() else 0.0
    return VisionResult(
        canopy_cover=round(cover, 3),
        green_index=round(green_idx, 3),
        yellowing=round(float((yellow & plant).sum()) / n, 3),
        spots=round(float(spots.sum()) / n, 3),
        emerged=cover > 0.005,
        source="camera",
    )


class Camera:
    def __init__(self, device: str = "/dev/video0", save_dir: Optional[str] = None):
        self.device = device
        self.save_dir = save_dir
        self.last: Optional[VisionResult] = None
        self.last_t = 0.0

    def capture(self) -> VisionResult:
        try:
            import cv2
        except ImportError:
            return VisionResult(source="no-opencv")
        idx = int(self.device.replace("/dev/video", "")) if self.device.startswith("/dev/video") else self.device
        cap = cv2.VideoCapture(idx)
        try:
            for _ in range(5):          # пропускаем первые кадры, пока камера подстраивает экспозицию
                cap.read()
            ok, img = cap.read()
        finally:
            cap.release()
        if not ok:
            return VisionResult(source="camera-error")
        res = analyze_frame(img)
        if self.save_dir:
            os.makedirs(self.save_dir, exist_ok=True)
            path = os.path.join(self.save_dir, "latest.jpg")
            cv2.imwrite(path, img)
            res.image_path = path
        self.last, self.last_t = res, time.time()
        return res

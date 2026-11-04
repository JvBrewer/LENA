#!/bin/sh
# Установка спутника HELEN на Raspberry Pi (Raspberry Pi OS). Запуск: sudo sh install.sh
# Нужен интернет один раз — скачать распознаватель речи (45 МБ) и голос (60 МБ). Дальше всё работает без него.
set -e
D=/opt/helen-voice
HERE=$(cd "$(dirname "$0")" && pwd)
apt-get update -q && apt-get install -y -q python3-venv alsa-utils unzip curl
mkdir -p $D/voices
cp "$HERE/satellite.py" $D/
[ -f $D/satellite.json ] || cp "$HERE/satellite.example.json" $D/satellite.json
python3 -m venv $D/venv && $D/venv/bin/pip install -q vosk

# распознавание речи: маленькая русская модель Vosk (работает на Pi 3 в реальном времени)
if [ ! -d $D/vosk-model-small-ru ]; then
  curl -L -o /tmp/vosk.zip https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip
  unzip -q /tmp/vosk.zip -d $D && mv $D/vosk-model-small-ru-0.22 $D/vosk-model-small-ru && rm /tmp/vosk.zip
fi

# голос: Piper (armv7l — 32-битная система, aarch64 — 64-битная)
if [ ! -x $D/piper/piper ]; then
  ARCH=$(uname -m); [ "$ARCH" = "armv7l" ] || ARCH=aarch64
  curl -L https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_$ARCH.tar.gz | tar xz -C $D
fi
V=https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx
[ -f $D/voices/ru_RU-irina-medium.onnx ] || { curl -L -o $D/voices/ru_RU-irina-medium.onnx $V; curl -L -o $D/voices/ru_RU-irina-medium.onnx.json $V.json; }

chown -R pi:pi $D 2>/dev/null || true
cp "$HERE/helen-voice.service" /etc/systemd/system/
systemctl daemon-reload
echo
echo "Готово. Впишите адрес HELEN в $D/satellite.json, проверьте динамик:"
echo "  $D/venv/bin/python $D/satellite.py --config $D/satellite.json --say 'Привет, я Хелен'"
echo "и включите: sudo systemctl enable --now helen-voice"

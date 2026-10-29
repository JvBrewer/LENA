#!/bin/sh
# Установка AgroPilot на любой Linux с apt: Debian, Ubuntu, Raspberry Pi OS, Armbian,
# Wiren Board (Debian 11) и т. п. Запускать от root из папки проекта.
#
#   sh deploy/install.sh                                   # описание железа из config.yaml
#   sh deploy/install.sh hardware/raspberrypi-modbus.yaml  # выбрать своё железо
set -e
DIR=/opt/agropilot
HW="${1:-}"

echo "== Пакеты (только стандартные из репозитория дистрибутива)"
apt-get update
apt-get install -y python3 python3-yaml
apt-get install -y python3-paho-mqtt   || echo "  paho-mqtt не установлен — нужен только для MQTT"
apt-get install -y python3-serial      || echo "  pyserial не установлен — нужен только для Modbus RTU"
apt-get install -y python3-opencv python3-numpy || echo "  OpenCV не установлен — без анализа фото"

echo "== Файлы в $DIR"
mkdir -p "$DIR"
cp -r agropilot profiles web scripts hardware config.yaml "$DIR"/
sed -i 's/^mode: sim/mode: field/' "$DIR/config.yaml"
if [ -n "$HW" ]; then
  sed -i "s#^hardware_file: .*#hardware_file: $HW#" "$DIR/config.yaml"
fi

echo "== Службы: основная программа + независимый защитный слой"
cp deploy/agropilot.service deploy/agropilot-safety.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now agropilot-safety agropilot

# Дополнительный уровень защиты внутри контроллера — только на Wiren Board
if [ -d /etc/wb-rules ]; then
  cp wb-rules/agropilot_safety.js /etc/wb-rules/
  echo "  Wiren Board: добавлены правила WB-Rules (ещё один уровень защиты)"
fi

echo
echo "Готово. Интерфейс: http://<IP-этого-компьютера>:8090"
echo "Проверьте адреса датчиков и реле в $DIR/$(grep '^hardware_file:' $DIR/config.yaml | cut -d' ' -f2)"
echo "и перезапустите: systemctl restart agropilot agropilot-safety"

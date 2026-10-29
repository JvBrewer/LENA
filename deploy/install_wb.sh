#!/bin/sh
# Установка AgroPilot на Wiren Board 8 (Debian 11). Запускать от root на контроллере.
set -e
DIR=/opt/agropilot
apt-get update
apt-get install -y python3 python3-yaml python3-paho-mqtt python3-opencv python3-numpy
mkdir -p "$DIR"
cp -r agropilot profiles web scripts config.yaml "$DIR"/
cp wb-rules/agropilot_safety.js /etc/wb-rules/
sed -i 's/^mode: sim/mode: wirenboard/' "$DIR/config.yaml"
cp deploy/agropilot.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now agropilot
echo "Готово. Откройте http://<IP-контроллера>:8090"
echo "Проверьте имена устройств в $DIR/config.yaml (раздел wirenboard) и перезапустите: systemctl restart agropilot"

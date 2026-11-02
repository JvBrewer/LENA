# Phytonom в контейнере: работает на любом x86-64 или ARM64 Linux с Docker.
#   docker build -t phytonom .
#   docker run -p 8090:8090 phytonom                                   # симулятор
#   docker run -p 8090:8090 --device /dev/ttyUSB0 -v $PWD/data:/app/data \
#      phytonom --mode field --hardware hardware/raspberrypi-modbus.yaml
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir pyyaml paho-mqtt pyserial
COPY phytonom ./phytonom
COPY profiles ./profiles
COPY web ./web
COPY hardware ./hardware
COPY scripts ./scripts
COPY config.yaml ./
EXPOSE 8090
ENTRYPOINT ["python", "-m", "phytonom.app"]

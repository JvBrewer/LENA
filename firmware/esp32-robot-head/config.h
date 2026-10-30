// AgroPilot Robot Head — заводские настройки. Сеть, номера приводов и пределы потом меняются с телефона (/setup).
#pragma once

// ---------- сеть ----------
#define WIFI_SSID     ""                       // пусто — голова поднимет свою точку Wi-Fi для настройки
#define WIFI_PASS     ""
#define MQTT_HOST     "192.168.1.10"           // Wiren Board / компьютер с AgroPilot и Mosquitto
#define MQTT_PORT     1883
#define MQTT_USER     ""
#define MQTT_PASS     ""
#define MQTT_BASE     "agropilot/robot/head"   // <base>/cmd, <base>/state, <base>/reply, <base>/online
#define HTTP_TOKEN    "change-me"              // для команд через веб-страницу и пароль обновления по Wi-Fi

// ---------- шина LX-16A ----------
// Одна сигнальная линия на все приводы. ESP32 подключается через полудуплексный переходник
// (BusLinker / Debug Board Hiwonder или схема на 74HC126 — см. README).
#define PIN_BUS_RX    16
#define PIN_BUS_TX    17
#define PIN_BUS_DIR   -1     // вывод «передача/приём» для схемы на 74HC126; -1 — переходник переключается сам
#define BUS_ECHO      1      // 1 — свой переданный кадр возвращается эхом (обычно так), 0 — нет
#define BUS_BAUD      115200
#define REPLY_TIMEOUT_MS 15

// Реле или MOSFET питания приводов: при аварии питания и при загрузке приводы обесточены. -1 — нет.
#define PIN_SERVO_PWR -1
#define PIN_LED       2

// ---------- приводы: номер на шине, пределы хода, положение парковки, скорость ----------
// Номера по умолчанию у всех новых LX-16A — 1. Перед сборкой каждому дайте свой: команда «setid 1 2»
// при одном подключённом приводе (страница головы или MQTT).
#define PAN_ID        1
#define PAN_MIN       20.0
#define PAN_MAX       220.0
#define PAN_PARK      120.0
#define TILT_ID       2
#define TILT_MIN      60.0      // 60° — камера смотрит вперёд, 150° — вниз на грядку (зависит от сборки)
#define TILT_MAX      170.0
#define TILT_PARK     150.0
#define BRUSH_ID      3         // кисточка — в режиме мотора (непрерывное вращение)
#define NOZZLE_ID     4
#define NOZZLE_MIN    40.0
#define NOZZLE_MAX    140.0
#define NOZZLE_PARK   90.0
#define SPEED_DPS     90.0      // плавно: камера не дёргается, стебли не хлещет

#define TEMP_LIMIT_C  65

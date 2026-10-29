// AgroPilot Tracker — настройки. Меняйте здесь под свою конструкцию и проводку.
// Всё, кроме выводов и тонких настроек, можно задать потом с телефона на странице /setup трекера.
#pragma once

// ---------- сеть ----------
#define WIFI_SSID        ""                  // пусто — трекер сам поднимет точку Wi-Fi для настройки
#define WIFI_PASS        ""
#define MQTT_HOST        "192.168.1.10"     // компьютер с AgroPilot и MQTT-брокером (Mosquitto)
#define MQTT_PORT        1883
#define MQTT_USER        ""
#define MQTT_PASS        ""
#define MQTT_BASE        "agropilot/tracker" // топики: <base>/state, <base>/cmd, <base>/online
#define HTTP_TOKEN       "change-me"         // для команд через веб-страницу: /cmd?c=stow&t=<токен>
// пароль обновления по Wi-Fi (OTA) — тот же токен
#define NTP_SERVER       "pool.ntp.org"      // без интернета время пришлёт AgroPilot по MQTT

// ---------- место установки ----------
#define SITE_LAT   55.75
#define SITE_LON   37.62

// ---------- конструкция ----------
// TRACKER_KIND 2 — двухосевой (азимут + наклон), 1 — одноосевой с горизонтальной осью север–юг
#define TRACKER_KIND     2
#define AZ_MIN           70.0     // двухосевой: пределы поворота по азимуту (90 — восток, 180 — юг, 270 — запад)
#define AZ_MAX           290.0
#define TILT_MIN         10.0     // наклон панели от горизонта
#define TILT_MAX         75.0
#define ROT_LIMIT        50.0     // одноосевой: ± предел поворота
#define MIN_SUN_EL       4.0      // ниже — не следим
#define STOW_TILT        10.0     // при сильном ветре — почти горизонтально
#define SNOW_TILT        75.0     // при снегопаде — круто
#define AZ_OFFSET        0.0      // если «юг» конструкции смотрит не точно на юг: на сколько градусов к западу

// ---------- ветер ----------
#define WIND_STOW_MS     14.0     // порыв, при котором панель уходит во «флюгер»
#define WIND_RELEASE_MS  9.0
#define WIND_HOLD_S      600
#define ANEMO_MS_PER_HZ  0.667    // чашечный анемометр с герконом: 1 Гц = 2,4 км/ч = 0,667 м/с
#define EXT_WIND_TTL_S   300      // сколько секунд верим ветру, присланному AgroPilot

// ---------- выводы ESP32 (ESP32-DevKitC с модулем WROOM-32E) ----------
// Моторы через драйверы BTS7960 (IBT-2): RPWM — движение «угол растёт», LPWM — «угол уменьшается».
#define PIN_MOTOR_EN     23       // общий EN обоих драйверов (R_EN и L_EN); при загрузке — LOW, моторы обесточены
#define PIN_A0_RPWM      25
#define PIN_A0_LPWM      26
#define PIN_A1_RPWM      18
#define PIN_A1_LPWM      19
// Датчики положения — только входы ADC1 (ADC2 не работает, когда включён Wi-Fi)
#define PIN_A0_POS       34
#define PIN_A1_POS       35
// Концевики: нормально замкнутые на GND. Разомкнут (или оборван провод) — значит «упёрлись». -1 — нет.
#define PIN_A0_LIM_LOW   16
#define PIN_A0_LIM_HIGH  17
#define PIN_A1_LIM_LOW   4
#define PIN_A1_LIM_HIGH  13
// Анемометр (геркон на GND), -1 — нет
#define PIN_ANEMO        27
// Фоторезисторы для подстройки (делители 10 кОм), -1 — не установлены
#define PIN_LDR_EAST     32
#define PIN_LDR_WEST     33
#define PIN_LDR_TOP      36
#define PIN_LDR_BOTTOM   39
#define PIN_LED          2

// ---------- калибровка датчиков положения ----------
// Как калибровать: откройте страницу трекера, режим «manual», подведите ось в два известных
// положения (по угломеру) и запишите показания raw. Углы оси 0 — азимут (DUAL) или поворот (SINGLE).
#define A0_ADC_A   400
#define A0_ANGLE_A 70.0
#define A0_ADC_B   3700
#define A0_ANGLE_B 290.0
#define A1_ADC_A   400
#define A1_ANGLE_A 10.0
#define A1_ADC_B   3700
#define A1_ANGLE_B 75.0

// ---------- моторы ----------
#define PWM_FREQ_HZ      20000    // выше слышимого — без писка
#define TRACK_INTERVAL_S 60       // как часто пересчитывать цель (сам ход — только если ошибка > 2°)

// AgroPilot Tracker — прошивка ESP32 для солнечного трекера панелей.
//
// Что делает:
//  • считает положение солнца сам (время — из интернета, а без него — от AgroPilot по MQTT);
//  • поворачивает панель моторами по датчикам положения, с концевиками и защитой от заклинивания;
//  • при сильном ветре уводит панель во «флюгер», ночью заранее разворачивает её на восход;
//  • по желанию подстраивается по четырём фоторезисторам (исправляет неточную установку);
//  • отчитывается в MQTT и на своей веб-странице, принимает команды от AgroPilot и человека.
//
// Логика — в tracker_core.h (проверяется тестами на компьютере). Здесь — только железо.
#include <WiFi.h>
#include <WebServer.h>
#include <ArduinoOTA.h>
#include <PubSubClient.h>
#include <esp_task_wdt.h>
#include <time.h>

#include "config.h"
#include "tracker_core.h"

static tc::Planner planner;
static tc::Axis axis[2];
static tc::Feedback fb[2] = {
    {A0_ADC_A, A0_ADC_B, A0_ANGLE_A, A0_ANGLE_B},
    {A1_ADC_A, A1_ADC_B, A1_ANGLE_A, A1_ANGLE_B},
};
static const int N_AXES = (TRACKER_KIND == 2) ? 2 : 1;
static const int PIN_RPWM[2] = {PIN_A0_RPWM, PIN_A1_RPWM};
static const int PIN_LPWM[2] = {PIN_A0_LPWM, PIN_A1_LPWM};
static const int PIN_POS[2] = {PIN_A0_POS, PIN_A1_POS};
static const int PIN_LIM_LOW[2] = {PIN_A0_LIM_LOW, PIN_A1_LIM_LOW};
static const int PIN_LIM_HIGH[2] = {PIN_A0_LIM_HIGH, PIN_A1_LIM_HIGH};

static WiFiClient net;
static PubSubClient mqtt(net);
static WebServer http(80);

static double pos[2] = {0, 0};
static int raw[2] = {0, 0};
static bool sens_ok[2] = {true, true};
static tc::Decision dec;
static double time_offset = 0;         // поправка, если время пришло от AgroPilot, а не по NTP
static bool time_from_agropilot = false;
static volatile uint32_t anemo_pulses = 0;
static double wind_local = -1, wind_ext = -1, wind_ext_t = -1e9;
static double ldr_v[4] = {0, 0, 0, 0};

// ---------------- время ----------------
static double now_unix() {
  time_t t = time(nullptr);
  if (t > 1700000000) return (double)t + (millis() % 1000) / 1000.0;
  if (time_from_agropilot) return millis() / 1000.0 + time_offset;
  return 0;
}
static bool time_ok() { return now_unix() > 1700000000; }

// ---------------- моторы ----------------
static void pwm_attach(int pin) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(pin, PWM_FREQ_HZ, 10);
#else
  static int ch = 0;
  ledcSetup(ch, PWM_FREQ_HZ, 10);
  ledcAttachPin(pin, ch);
  ch++;
#endif
}
static void pwm_write(int pin, int ch_index, int duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  (void)ch_index;
  ledcWrite(pin, duty);
#else
  (void)pin;
  ledcWrite(ch_index, duty);
#endif
}
static void drive(int i, int dir, double pwm) {
  int duty = (int)(pwm * 1023);
  // сначала гасим «чужое» направление — никогда оба плеча сразу
  pwm_write(PIN_RPWM[i], i * 2, dir > 0 ? duty : 0);
  pwm_write(PIN_LPWM[i], i * 2 + 1, dir < 0 ? duty : 0);
}

// ---------------- датчики ----------------
static int adc_avg(int pin) {
  uint32_t s = 0;
  for (int k = 0; k < 16; k++) s += analogRead(pin);
  return (int)(s / 16);
}
static bool limit_hit(int pin) { return pin >= 0 && digitalRead(pin) == HIGH; }   // NC на GND: HIGH = разомкнут

static void IRAM_ATTR on_anemo() { anemo_pulses = anemo_pulses + 1; }

static void read_sensors() {
  for (int i = 0; i < N_AXES; i++) {
    raw[i] = adc_avg(PIN_POS[i]);
    sens_ok[i] = fb[i].ok(raw[i]);
    pos[i] = fb[i].angle(raw[i]);
  }
  const int ldr_pins[4] = {PIN_LDR_EAST, PIN_LDR_WEST, PIN_LDR_TOP, PIN_LDR_BOTTOM};
  for (int k = 0; k < 4; k++) ldr_v[k] = ldr_pins[k] >= 0 ? adc_avg(ldr_pins[k]) / 4095.0 : 0;
}

static double gust() {
  double now = millis() / 1000.0;
  double w = wind_local;
  if (now - wind_ext_t < EXT_WIND_TTL_S && wind_ext > w) w = wind_ext;   // берём больший — безопаснее
  return w;
}

// ---------------- команды ----------------
// auto | stow | snow | park | manual <a0> [a1] | wind <м/с> | ghi <Вт/м²> | time <unix> | reboot
static String handle_cmd(String c) {
  c.trim();
  c.toLowerCase();
  double now = now_unix() > 0 ? now_unix() : millis() / 1000.0;
  if (c == "auto") planner.mode = tc::AUTO;
  else if (c == "stow") planner.mode = tc::STOW;
  else if (c == "snow") planner.mode = tc::SNOW;
  else if (c == "park") planner.mode = tc::PARK;
  else if (c.startsWith("manual")) {
    float a = pos[0], b = pos[1];
    sscanf(c.c_str() + 6, "%f %f", &a, &b);
    planner.manual.a[0] = a;
    planner.manual.a[1] = b;
    planner.mode = tc::MANUAL;
    planner.manual_until = now + 1800;          // через 30 минут — снова «авто»
  } else if (c.startsWith("wind")) {
    wind_ext = atof(c.c_str() + 4);
    wind_ext_t = millis() / 1000.0;
  } else if (c.startsWith("ghi")) {
    planner.ghi = atof(c.c_str() + 3);
    planner.ghi_t = now;
  } else if (c.startsWith("time")) {
    double t = atof(c.c_str() + 4);
    if (t > 1700000000 && time(nullptr) < 1700000000) {
      time_offset = t - millis() / 1000.0;
      time_from_agropilot = true;
    }
  } else if (c == "reboot") {
    ESP.restart();
  } else {
    return "unknown command";
  }
  for (int i = 0; i < 2; i++) axis[i].fault = tc::F_NONE;   // новая команда — повторить попытку сразу
  return "ok";
}

static String state_json() {
  double t = now_unix();
  tc::Sun s = tc::sun_position(t, SITE_LAT, SITE_LON);
  char buf[900];
  snprintf(buf, sizeof(buf),
           "{\"kind\":%d,\"mode\":\"%s\",\"reason\":\"%s\",\"time_ok\":%s,\"time_src\":\"%s\","
           "\"sun_el\":%.2f,\"sun_az\":%.2f,"
           "\"target\":[%.1f,%.1f],\"pos\":[%.1f,%.1f],\"raw\":[%d,%d],\"dir\":[%d,%d],"
           "\"fault\":[\"%s\",\"%s\"],\"limits\":[[%d,%d],[%d,%d]],"
           "\"wind\":%.1f,\"wind_local\":%.1f,\"ldr_corr\":[%.2f,%.2f],\"ldr\":[%.2f,%.2f,%.2f,%.2f],"
           "\"uptime_s\":%lu,\"rssi\":%d,\"heap\":%u}",
           TRACKER_KIND, tc::mode_name(planner.mode), tc::reason_name(dec.reason), time_ok() ? "true" : "false",
           time(nullptr) > 1700000000 ? "ntp" : (time_from_agropilot ? "agropilot" : "none"),
           time_ok() ? s.el : 0.0, time_ok() ? s.az : 0.0,
           dec.t.a[0], dec.t.a[1], pos[0], pos[1], raw[0], raw[1], axis[0].dir, axis[1].dir,
           tc::fault_name(axis[0].fault), tc::fault_name(axis[1].fault),
           limit_hit(PIN_LIM_LOW[0]), limit_hit(PIN_LIM_HIGH[0]), limit_hit(PIN_LIM_LOW[1]), limit_hit(PIN_LIM_HIGH[1]),
           gust(), wind_local, planner.ldr[0], planner.ldr[1], ldr_v[0], ldr_v[1], ldr_v[2], ldr_v[3],
           (unsigned long)(millis() / 1000), WiFi.RSSI(), (unsigned)ESP.getFreeHeap());
  return String(buf);
}

static const char PAGE[] PROGMEM = R"HTML(<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AgroPilot Tracker</title>
<style>body{font:15px system-ui;margin:16px;max-width:560px;background:#f6f7f2;color:#1d2a1d}
pre{background:#fff;padding:12px;border-radius:8px;overflow:auto}button{margin:3px;padding:8px 12px}</style>
<h2>☀️ AgroPilot Tracker</h2><pre id="s">…</pre>
<p>Токен: <input id="t" size="10"> <button onclick="c('auto')">Авто</button><button onclick="c('stow')">Флюгер</button>
<button onclick="c('snow')">Снег</button><button onclick="c('park')">Парковка</button></p>
<p>Вручную: <input id="m" size="10" placeholder="180 40"> <button onclick="c('manual '+m.value)">Повернуть</button></p>
<script>async function u(){try{s.textContent=JSON.stringify(await(await fetch('/state')).json(),null,1)}catch(e){}}
async function c(x){await fetch('/cmd?t='+encodeURIComponent(t.value)+'&c='+encodeURIComponent(x));u()}
setInterval(u,2000);u()</script></html>)HTML";

// ---------------- сеть ----------------
static void on_mqtt(char* topic, byte* payload, unsigned int len) {
  String s;
  for (unsigned int k = 0; k < len; k++) s += (char)payload[k];
  handle_cmd(s);
}

static void mqtt_loop() {
  static uint32_t last_try = 0, last_pub = 0;
  if (WiFi.status() != WL_CONNECTED) return;
  if (!mqtt.connected()) {
    if (millis() - last_try < 5000) return;
    last_try = millis();
    String id = "agropilot-tracker-" + String((uint32_t)ESP.getEfuseMac(), HEX);
    if (mqtt.connect(id.c_str(), MQTT_USER, MQTT_PASS, MQTT_BASE "/online", 0, true, "0")) {
      mqtt.publish(MQTT_BASE "/online", "1", true);
      mqtt.subscribe(MQTT_BASE "/cmd");
    }
    return;
  }
  mqtt.loop();
  if (millis() - last_pub > 10000) {
    last_pub = millis();
    String js = state_json();
    mqtt.publish(MQTT_BASE "/state", js.c_str(), true);
  }
}

void setup() {
  pinMode(PIN_MOTOR_EN, OUTPUT);
  digitalWrite(PIN_MOTOR_EN, LOW);               // моторы обесточены, пока всё не настроено
  Serial.begin(115200);
  pinMode(PIN_LED, OUTPUT);
  for (int i = 0; i < 2; i++) {
    pwm_attach(PIN_RPWM[i]);
    pwm_attach(PIN_LPWM[i]);
    drive(i, 0, 0);
    if (PIN_LIM_LOW[i] >= 0) pinMode(PIN_LIM_LOW[i], INPUT_PULLUP);
    if (PIN_LIM_HIGH[i] >= 0) pinMode(PIN_LIM_HIGH[i], INPUT_PULLUP);
  }
  analogReadResolution(12);
  if (PIN_ANEMO >= 0) {
    pinMode(PIN_ANEMO, INPUT_PULLUP);
    attachInterrupt(digitalPinToInterrupt(PIN_ANEMO), on_anemo, FALLING);
  }

  tc::Geometry g = {TRACKER_KIND, AZ_MIN, AZ_MAX, TILT_MIN, TILT_MAX, ROT_LIMIT, MIN_SUN_EL,
                    STOW_TILT, SNOW_TILT, AZ_OFFSET};
  planner.g = g;
  planner.lat = SITE_LAT;
  planner.lon = SITE_LON;
  planner.wind.stow_ms = WIND_STOW_MS;
  planner.wind.release_ms = WIND_RELEASE_MS;
  planner.wind.hold_s = WIND_HOLD_S;

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  configTime(0, 0, NTP_SERVER);                  // всё время внутри — UTC
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(on_mqtt);
  mqtt.setBufferSize(1024);

  http.on("/", []() { http.send_P(200, "text/html; charset=utf-8", PAGE); });
  http.on("/state", []() { http.send(200, "application/json", state_json()); });
  http.on("/cmd", []() {
    if (http.arg("t") != HTTP_TOKEN) { http.send(403, "text/plain", "bad token"); return; }
    http.send(200, "text/plain", handle_cmd(http.arg("c")));
  });
  http.begin();

  ArduinoOTA.setHostname("agropilot-tracker");
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.onStart([]() { for (int i = 0; i < 2; i++) drive(i, 0, 0); digitalWrite(PIN_MOTOR_EN, LOW); });
  ArduinoOTA.begin();

  // сторожевой таймер: если программа зависнет, ESP32 перезагрузится, а моторы при загрузке выключены
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  esp_task_wdt_config_t wdt = {.timeout_ms = 8000, .idle_core_mask = 0, .trigger_panic = true};
  esp_task_wdt_reconfigure(&wdt);
#else
  esp_task_wdt_init(8, true);
#endif
  esp_task_wdt_add(NULL);
  digitalWrite(PIN_MOTOR_EN, HIGH);
}

void loop() {
  esp_task_wdt_reset();
  ArduinoOTA.handle();
  http.handleClient();
  mqtt_loop();

  static uint32_t t_ctrl = 0, t_plan = 0, t_wind = 0;
  static bool first = true;
  uint32_t ms = millis();

  // ветер: импульсы анемометра за 3 секунды — это и есть «порыв» по метеостандарту
  if (PIN_ANEMO >= 0 && ms - t_wind >= 3000) {
    noInterrupts();
    uint32_t p = anemo_pulses;
    anemo_pulses = 0;
    interrupts();
    wind_local = p / ((ms - t_wind) / 1000.0) * ANEMO_MS_PER_HZ;
    t_wind = ms;
  }

  if (ms - t_ctrl < 50) return;                    // управление моторами 20 раз в секунду
  double dt = (ms - t_ctrl) / 1000.0;
  t_ctrl = ms;
  read_sensors();
  double now = time_ok() ? now_unix() : ms / 1000.0;

  bool moving = axis[0].dir != 0 || axis[1].dir != 0;
  if (first || ms - t_plan >= TRACK_INTERVAL_S * 1000UL || gust() >= WIND_STOW_MS) {
    first = false;
    t_plan = ms;
    dec = planner.plan(now, time_ok(), gust(), pos);
  }
  // фоторезисторы: свет одинаков со всех сторон — значит, солнца не видно (сплошная облачность)
  if (PIN_LDR_EAST >= 0) {
    double mx = 0, mn = 1, sum = 0;
    for (int k = 0; k < 4; k++) { mx = ldr_v[k] > mx ? ldr_v[k] : mx; mn = ldr_v[k] < mn ? ldr_v[k] : mn; sum += ldr_v[k]; }
    double mean = sum / 4;
    planner.ldr_diffuse = mean > 0.05 && (mx - mn) / (mean + 1e-6) < 0.08;
  }
  // фоторезисторы подстраивают цель, только пока следим за солнцем и стоим на месте
  if (PIN_LDR_EAST >= 0 && dec.reason == tc::R_TRACK && !moving)
    planner.ldr_update(ldr_v[0], ldr_v[1], ldr_v[2], ldr_v[3], dt);

  // ось наклона двигаем после того, как доехал азимут: меньше одновременный ток
  for (int i = 0; i < N_AXES; i++) {
    double tgt = dec.t.a[i];
    if (i == 1 && axis[0].dir != 0 && dec.reason != tc::R_WIND) tgt = pos[1];
    int d = axis[i].step(now, pos[i], tgt, sens_ok[i], limit_hit(PIN_LIM_LOW[i]), limit_hit(PIN_LIM_HIGH[i]));
    drive(i, d, axis[i].pwm);
  }
  digitalWrite(PIN_LED, (axis[0].fault || axis[1].fault) ? (ms / 200) % 2 : (moving ? HIGH : LOW));
}

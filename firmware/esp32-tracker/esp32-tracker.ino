// AgroPilot Tracker — прошивка ESP32 для солнечного трекера панелей.
//
// Что делает:
//  • считает положение солнца сам (время — из интернета, а без него — от AgroPilot по MQTT);
//  • поворачивает панель моторами по датчикам положения, с концевиками и защитой от заклинивания;
//  • при сильном ветре уводит панель во «флюгер», ночью заранее разворачивает её на восход,
//    в сплошную облачность кладёт почти горизонтально;
//  • по желанию подстраивается по четырём фоторезисторам (исправляет неточную установку);
//  • отчитывается в MQTT и на своей веб-странице, принимает команды от AgroPilot и человека.
//
// Настройка — с телефона: при первом включении трекер поднимает свою точку Wi-Fi
// «AgroPilot-Tracker-XXXX» (пароль agropilot), страница настроек открывается сама.
// Значения из config.h — только заводские; всё, что задано на странице, хранится во флеш-памяти.
//
// Логика — в tracker_core.h (проверяется тестами на компьютере). Здесь — только железо.
#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <ArduinoOTA.h>
#include <PubSubClient.h>
#include <esp_task_wdt.h>
#include <time.h>

#include "config.h"
#include "tracker_core.h"

#define FW_VERSION "1.1.0"
#define AP_PASSWORD "agropilot"

// ---------------- настройки (флеш-память) ----------------
struct Settings {
  String ssid, pass, mqtt_host, mqtt_user, mqtt_pass, token;
  int mqtt_port;
  float lat, lon;
  int kind;
  float az_min, az_max, tilt_min, tilt_max, rot_limit, az_offset, wind_stow;
  int adc_a[2], adc_b[2];
  float ang_a[2], ang_b[2];
};
static Settings S;
static Preferences prefs;

static void load_settings() {
  prefs.begin("tracker", true);
  S.ssid = prefs.getString("ssid", WIFI_SSID);
  S.pass = prefs.getString("pass", WIFI_PASS);
  S.mqtt_host = prefs.getString("mqtt", MQTT_HOST);
  S.mqtt_port = prefs.getInt("mport", MQTT_PORT);
  S.mqtt_user = prefs.getString("muser", MQTT_USER);
  S.mqtt_pass = prefs.getString("mpass", MQTT_PASS);
  S.token = prefs.getString("token", HTTP_TOKEN);
  S.lat = prefs.getFloat("lat", SITE_LAT);
  S.lon = prefs.getFloat("lon", SITE_LON);
  S.kind = prefs.getInt("kind", TRACKER_KIND);
  S.az_min = prefs.getFloat("azmin", AZ_MIN);
  S.az_max = prefs.getFloat("azmax", AZ_MAX);
  S.tilt_min = prefs.getFloat("tmin", TILT_MIN);
  S.tilt_max = prefs.getFloat("tmax", TILT_MAX);
  S.rot_limit = prefs.getFloat("rot", ROT_LIMIT);
  S.az_offset = prefs.getFloat("azoff", AZ_OFFSET);
  S.wind_stow = prefs.getFloat("wind", WIND_STOW_MS);
  const int da[2] = {A0_ADC_A, A1_ADC_A}, db[2] = {A0_ADC_B, A1_ADC_B};
  const float fa[2] = {A0_ANGLE_A, A1_ANGLE_A}, fb_[2] = {A0_ANGLE_B, A1_ANGLE_B};
  for (int i = 0; i < 2; i++) {
    String k = String(i);
    S.adc_a[i] = prefs.getInt(("adca" + k).c_str(), da[i]);
    S.adc_b[i] = prefs.getInt(("adcb" + k).c_str(), db[i]);
    S.ang_a[i] = prefs.getFloat(("anga" + k).c_str(), fa[i]);
    S.ang_b[i] = prefs.getFloat(("angb" + k).c_str(), fb_[i]);
  }
  prefs.end();
}

static void save_settings() {
  prefs.begin("tracker", false);
  prefs.putString("ssid", S.ssid);
  prefs.putString("pass", S.pass);
  prefs.putString("mqtt", S.mqtt_host);
  prefs.putInt("mport", S.mqtt_port);
  prefs.putString("muser", S.mqtt_user);
  prefs.putString("mpass", S.mqtt_pass);
  prefs.putString("token", S.token);
  prefs.putFloat("lat", S.lat);
  prefs.putFloat("lon", S.lon);
  prefs.putInt("kind", S.kind);
  prefs.putFloat("azmin", S.az_min);
  prefs.putFloat("azmax", S.az_max);
  prefs.putFloat("tmin", S.tilt_min);
  prefs.putFloat("tmax", S.tilt_max);
  prefs.putFloat("rot", S.rot_limit);
  prefs.putFloat("azoff", S.az_offset);
  prefs.putFloat("wind", S.wind_stow);
  for (int i = 0; i < 2; i++) {
    String k = String(i);
    prefs.putInt(("adca" + k).c_str(), S.adc_a[i]);
    prefs.putInt(("adcb" + k).c_str(), S.adc_b[i]);
    prefs.putFloat(("anga" + k).c_str(), S.ang_a[i]);
    prefs.putFloat(("angb" + k).c_str(), S.ang_b[i]);
  }
  prefs.end();
}

// ---------------- состояние ----------------
static tc::Planner planner;
static tc::Axis axis[2];
static tc::Feedback fb[2];
static int n_axes = 2;
static const int PIN_RPWM[2] = {PIN_A0_RPWM, PIN_A1_RPWM};
static const int PIN_LPWM[2] = {PIN_A0_LPWM, PIN_A1_LPWM};
static const int PIN_POS[2] = {PIN_A0_POS, PIN_A1_POS};
static const int PIN_LIM_LOW[2] = {PIN_A0_LIM_LOW, PIN_A1_LIM_LOW};
static const int PIN_LIM_HIGH[2] = {PIN_A0_LIM_HIGH, PIN_A1_LIM_HIGH};

static WiFiClient net;
static PubSubClient mqtt(net);
static WebServer http(80);
static DNSServer dns;
static bool ap_on = false;
static String ap_name;

static double pos[2] = {0, 0};
static int raw[2] = {0, 0};
static bool sens_ok[2] = {true, true};
static tc::Decision dec;
static double time_offset = 0;         // если время пришло от AgroPilot, а не по NTP
static bool time_from_agropilot = false;
static volatile uint32_t anemo_pulses = 0;
static double wind_local = -1, wind_ext = -1, wind_ext_t = -1e9;
static double ldr_v[4] = {0, 0, 0, 0};

static void apply_settings() {
  n_axes = S.kind == 1 ? 1 : 2;
  tc::Geometry g = {S.kind == 1 ? tc::SINGLE : tc::DUAL, S.az_min, S.az_max, S.tilt_min, S.tilt_max, S.rot_limit,
                    MIN_SUN_EL, STOW_TILT, SNOW_TILT, S.az_offset};
  planner.g = g;
  planner.lat = S.lat;
  planner.lon = S.lon;
  planner.wind.stow_ms = S.wind_stow;
  planner.wind.release_ms = WIND_RELEASE_MS;
  planner.wind.hold_s = WIND_HOLD_S;
  for (int i = 0; i < 2; i++) {
    fb[i].adc_a = S.adc_a[i];
    fb[i].adc_b = S.adc_b[i];
    fb[i].angle_a = S.ang_a[i];
    fb[i].angle_b = S.ang_b[i];
  }
}

// ---------------- время ----------------
static double mono() { return millis() / 1000.0; }     // для таймеров: не прыгает, когда приходит точное время
static double now_unix() {
  time_t t = time(nullptr);
  if (t > 1700000000) return (double)t + (millis() % 1000) / 1000.0;
  if (time_from_agropilot) return mono() + time_offset;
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
  // никогда оба плеча сразу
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
  for (int i = 0; i < n_axes; i++) {
    raw[i] = adc_avg(PIN_POS[i]);
    sens_ok[i] = fb[i].ok(raw[i]);
    pos[i] = fb[i].angle(raw[i]);
  }
  const int ldr_pins[4] = {PIN_LDR_EAST, PIN_LDR_WEST, PIN_LDR_TOP, PIN_LDR_BOTTOM};
  for (int k = 0; k < 4; k++) ldr_v[k] = ldr_pins[k] >= 0 ? adc_avg(ldr_pins[k]) / 4095.0 : 0;
}

static double gust() {
  double w = wind_local;
  if (mono() - wind_ext_t < EXT_WIND_TTL_S && wind_ext > w) w = wind_ext;   // берём больший — безопаснее
  return w;
}

// ---------------- команды ----------------
// auto | stow | snow | park | manual <a0> [a1] | wind <м/с> | ghi <Вт/м²> | time <unix> | reboot
static String handle_cmd(String c) {
  c.trim();
  c.toLowerCase();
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
    planner.manual_until = mono() + 1800;       // через 30 минут — снова «авто»
  } else if (c.startsWith("wind")) {
    wind_ext = atof(c.c_str() + 4);
    wind_ext_t = mono();
    return "ok";                                // служебные данные: аварию оси не сбрасываем
  } else if (c.startsWith("ghi")) {
    planner.ghi = atof(c.c_str() + 3);
    planner.ghi_t = mono();
    return "ok";
  } else if (c.startsWith("time")) {
    double t = atof(c.c_str() + 4);
    if (t > 1700000000 && time(nullptr) < 1700000000) {
      time_offset = t - mono();
      time_from_agropilot = true;
    }
    return "ok";
  } else if (c == "reboot") {
    ESP.restart();
  } else {
    return "unknown command";
  }
  for (int i = 0; i < 2; i++) axis[i].fault = tc::F_NONE;   // новая команда человека — повторить попытку сразу
  return "ok";
}

static String state_json() {
  double t = now_unix();
  tc::Sun s = tc::sun_position(t, S.lat, S.lon);
  char buf[1100];
  snprintf(buf, sizeof(buf),
           "{\"fw\":\"%s\",\"kind\":%d,\"mode\":\"%s\",\"reason\":\"%s\",\"reason_code\":%d,"
           "\"time_ok\":%s,\"time_src\":\"%s\",\"sun_el\":%.2f,\"sun_az\":%.2f,"
           "\"target\":[%.1f,%.1f],\"pos\":[%.1f,%.1f],\"raw\":[%d,%d],\"dir\":[%d,%d],"
           "\"fault\":[\"%s\",\"%s\"],\"fault_code\":%d,\"limits\":[[%d,%d],[%d,%d]],"
           "\"wind\":%.1f,\"wind_local\":%.1f,\"ldr_corr\":[%.2f,%.2f],\"ldr\":[%.2f,%.2f,%.2f,%.2f],"
           "\"uptime_s\":%lu,\"rssi\":%d,\"heap\":%u,\"ip\":\"%s\"}",
           FW_VERSION, S.kind, tc::mode_name(planner.mode), tc::reason_name(dec.reason), dec.reason,
           time_ok() ? "true" : "false",
           time(nullptr) > 1700000000 ? "ntp" : (time_from_agropilot ? "agropilot" : "none"),
           time_ok() ? s.el : 0.0, time_ok() ? s.az : 0.0,
           dec.t.a[0], dec.t.a[1], pos[0], pos[1], raw[0], raw[1], axis[0].dir, axis[1].dir,
           tc::fault_name(axis[0].fault), tc::fault_name(axis[1].fault), axis[0].fault * 10 + axis[1].fault,
           limit_hit(PIN_LIM_LOW[0]), limit_hit(PIN_LIM_HIGH[0]), limit_hit(PIN_LIM_LOW[1]), limit_hit(PIN_LIM_HIGH[1]),
           gust(), wind_local, planner.ldr[0], planner.ldr[1], ldr_v[0], ldr_v[1], ldr_v[2], ldr_v[3],
           (unsigned long)(millis() / 1000), WiFi.RSSI(), (unsigned)ESP.getFreeHeap(),
           WiFi.localIP().toString().c_str());
  return String(buf);
}

// ---------------- веб-страницы ----------------
static const char PAGE[] PROGMEM = R"HTML(<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AgroPilot Tracker</title>
<style>body{font:15px system-ui;margin:16px;max-width:560px;background:#f6f7f2;color:#1d2a1d}
pre{background:#fff;padding:12px;border-radius:8px;overflow:auto;font-size:13px}button{margin:3px;padding:8px 12px}
.big{font-size:20px;margin:8px 0}a{color:#2f6b2f}</style>
<h2>☀️ AgroPilot Tracker</h2><div class="big" id="h">…</div>
<p>Токен: <input id="t" size="10"> <button onclick="c('auto')">Авто</button><button onclick="c('stow')">Флюгер</button>
<button onclick="c('snow')">Снег</button><button onclick="c('park')">Парковка</button></p>
<p>Вручную: <input id="m" size="10" placeholder="180 40"> <button onclick="c('manual '+m.value)">Повернуть</button></p>
<p><a href="/setup">⚙️ Настройки и калибровка</a></p><pre id="s">…</pre>
<script>const R={tracking:'следит за солнцем',night:'ночь: развёрнут к восходу',low_sun:'солнце низко',wind_stow:'сильный ветер: флюгер',
stow_cmd:'флюгер по команде',snow:'снег: крутой наклон',park:'парковка',manual:'ручное управление',no_time:'нет точного времени',overcast:'облачно: лежит горизонтально'};
async function u(){try{const j=await(await fetch('/state')).json();s.textContent=JSON.stringify(j,null,1);
h.textContent=(R[j.reason]||j.reason)+' · '+j.pos.slice(0,j.kind).map(x=>x.toFixed(1)+'°').join(' / ')+(j.fault_code?' · ⚠ авария '+j.fault.join(' '):'')}catch(e){}}
async function c(x){const r=await fetch('/cmd?t='+encodeURIComponent(t.value)+'&c='+encodeURIComponent(x));if(!r.ok)alert(await r.text());u()}
t.value=localStorage.tok||'';t.onchange=()=>localStorage.tok=t.value;setInterval(u,2000);u()</script></html>)HTML";

static String esc(const String& v) {
  String o = v;
  o.replace("&", "&amp;");
  o.replace("\"", "&quot;");
  o.replace("<", "&lt;");
  return o;
}
static String field(const char* name, const char* label, const String& val, const char* type = "text") {
  return String("<label>") + label + "<br><input name=\"" + name + "\" type=\"" + type + "\" value=\"" + esc(val) + "\"></label>";
}
static bool authorized() {
  // пока токен заводской — пускаем без него (первая настройка), потом только с токеном
  return S.token == "change-me" || http.arg("t") == S.token;
}

static void page_setup() {
  String h = F("<!doctype html><html lang=ru><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
               "<title>Настройки трекера</title><style>body{font:15px system-ui;margin:16px;max-width:560px;background:#f6f7f2}"
               "label{display:block;margin:8px 0}input,select{width:100%;padding:6px;box-sizing:border-box}"
               "fieldset{border:1px solid #cfd8c4;border-radius:8px;margin:12px 0}button{padding:10px 16px;margin:4px 0}</style>"
               "<h2>⚙️ Настройки трекера</h2><form method=post action=/save>");
  h += "<input type=hidden name=t value=\"" + esc(http.arg("t")) + "\">";
  h += "<fieldset><legend>Wi-Fi</legend>" + field("ssid", "Сеть", S.ssid) + field("pass", "Пароль", S.pass, "password") + "</fieldset>";
  h += "<fieldset><legend>AgroPilot (MQTT)</legend>" + field("mqtt", "Адрес брокера", S.mqtt_host) +
       field("mport", "Порт", String(S.mqtt_port), "number") + field("muser", "Пользователь", S.mqtt_user) +
       field("mpass", "Пароль", S.mqtt_pass, "password") + "</fieldset>";
  h += "<fieldset><legend>Место и конструкция</legend>" + field("lat", "Широта", String(S.lat, 4)) +
       field("lon", "Долгота", String(S.lon, 4)) +
       "<label>Тип<select name=kind><option value=2" + String(S.kind == 2 ? " selected" : "") +
       ">двухосевой (азимут + наклон)</option><option value=1" + String(S.kind == 1 ? " selected" : "") +
       ">одноосевой (ось север–юг)</option></select></label>" +
       field("azmin", "Азимут, минимум °", String(S.az_min, 1)) + field("azmax", "Азимут, максимум °", String(S.az_max, 1)) +
       field("tmin", "Наклон, минимум °", String(S.tilt_min, 1)) + field("tmax", "Наклон, максимум °", String(S.tilt_max, 1)) +
       field("rot", "Одноосевой: предел поворота ±°", String(S.rot_limit, 1)) +
       field("azoff", "Поправка ориентации, ° (к западу +)", String(S.az_offset, 1)) +
       field("wind", "Флюгер при порыве, м/с", String(S.wind_stow, 1)) + "</fieldset>";
  h += "<fieldset><legend>Защита</legend>" + field("token", "Токен для команд (смените заводской!)", S.token) + "</fieldset>";
  h += F("<button>Сохранить и перезагрузить</button></form>");
  // калибровка
  h += "<fieldset><legend>Калибровка датчиков положения</legend><p>Сейчас: ось 0 — АЦП " + String(raw[0]) +
       ", ось 1 — АЦП " + String(raw[1]) + ".</p><p>Подведите ось (кнопкой «Вручную» на главной или рукой при снятом питании моторов) "
       "к известному углу, впишите его и нажмите «точка A». Затем к другому углу — «точка B».</p>";
  for (int i = 0; i < 2; i++) {
    h += "<p><b>Ось " + String(i) + (i == 0 ? (S.kind == 2 ? " (азимут)" : " (поворот)") : " (наклон)") + "</b>: A — АЦП " +
         String(S.adc_a[i]) + " = " + String(S.ang_a[i], 1) + "°, B — АЦП " + String(S.adc_b[i]) + " = " + String(S.ang_b[i], 1) + "°</p>";
    for (int p = 0; p < 2; p++) {
      h += "<form method=post action=/cal><input type=hidden name=t value=\"" + esc(http.arg("t")) + "\"><input type=hidden name=axis value=" +
           String(i) + "><input type=hidden name=pt value=" + String(p ? "b" : "a") + "><label>Угол сейчас, °<input name=angle></label>"
           "<button>Запомнить как точку " + String(p ? "B" : "A") + "</button></form>";
    }
  }
  h += F("</fieldset><p><a href=/>← назад</a></p></html>");
  http.send(200, "text/html; charset=utf-8", h);
}

static void page_save() {
  if (!authorized()) { http.send(403, "text/plain", "bad token"); return; }
  S.ssid = http.arg("ssid");
  S.pass = http.arg("pass");
  S.mqtt_host = http.arg("mqtt");
  S.mqtt_port = http.arg("mport").toInt() > 0 ? http.arg("mport").toInt() : 1883;
  S.mqtt_user = http.arg("muser");
  S.mqtt_pass = http.arg("mpass");
  S.lat = http.arg("lat").toFloat();
  S.lon = http.arg("lon").toFloat();
  S.kind = http.arg("kind").toInt() == 1 ? 1 : 2;
  S.az_min = http.arg("azmin").toFloat();
  S.az_max = http.arg("azmax").toFloat();
  S.tilt_min = http.arg("tmin").toFloat();
  S.tilt_max = http.arg("tmax").toFloat();
  S.rot_limit = http.arg("rot").toFloat();
  S.az_offset = http.arg("azoff").toFloat();
  S.wind_stow = http.arg("wind").toFloat() > 3 ? http.arg("wind").toFloat() : WIND_STOW_MS;
  if (http.arg("token").length() >= 4) S.token = http.arg("token");
  save_settings();
  http.send(200, "text/html; charset=utf-8",
            "<meta charset=utf-8><p>Сохранено. Трекер перезагружается и подключится к сети «" + esc(S.ssid) + "».</p>");
  delay(500);
  ESP.restart();
}

static void page_cal() {
  if (!authorized()) { http.send(403, "text/plain", "bad token"); return; }
  int i = http.arg("axis").toInt() == 1 ? 1 : 0;
  float ang = http.arg("angle").toFloat();
  read_sensors();
  if (http.arg("pt") == "b") { S.adc_b[i] = raw[i]; S.ang_b[i] = ang; }
  else { S.adc_a[i] = raw[i]; S.ang_a[i] = ang; }
  save_settings();
  apply_settings();
  http.sendHeader("Location", "/setup?t=" + http.arg("t"));
  http.send(303);
}

// ---------------- сеть ----------------
static void on_mqtt(char* topic, byte* payload, unsigned int len) {
  (void)topic;
  String s;
  for (unsigned int k = 0; k < len; k++) s += (char)payload[k];
  handle_cmd(s);
}

static void mqtt_loop() {
  static uint32_t last_try = 0, last_pub = 0;
  if (WiFi.status() != WL_CONNECTED || S.mqtt_host.length() == 0) return;
  if (!mqtt.connected()) {
    if (millis() - last_try < 5000) return;
    last_try = millis();
    String id = "agropilot-tracker-" + String((uint32_t)ESP.getEfuseMac(), HEX);
    if (mqtt.connect(id.c_str(), S.mqtt_user.c_str(), S.mqtt_pass.c_str(), MQTT_BASE "/online", 0, true, "0")) {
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

// Своя точка доступа: при первой настройке или если домашний Wi-Fi недоступен.
// Как только трекер 5 минут подряд в сети — точка выключается.
static void wifi_loop() {
  static uint32_t lost_since = 0, ok_since = 0;
  uint32_t ms = millis();
  bool ok = WiFi.status() == WL_CONNECTED;
  if (ok) { lost_since = 0; if (!ok_since) ok_since = ms; }
  else { ok_since = 0; if (!lost_since) lost_since = ms; }
  bool need_ap = S.ssid.length() == 0 || (!ok && ms - lost_since > 30000);
  if (need_ap && !ap_on) {
    WiFi.mode(WIFI_AP_STA);
    WiFi.softAP(ap_name.c_str(), AP_PASSWORD);
    dns.start(53, "*", WiFi.softAPIP());          // любая страница открывает настройки
    ap_on = true;
  } else if (ap_on && ok && ms - ok_since > 300000) {
    dns.stop();
    WiFi.softAPdisconnect(true);
    WiFi.mode(WIFI_STA);
    ap_on = false;
  }
  if (ap_on) dns.processNextRequest();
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

  load_settings();
  apply_settings();
  ap_name = "AgroPilot-Tracker-" + String((uint32_t)ESP.getEfuseMac() & 0xFFFF, HEX);

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  if (S.ssid.length()) WiFi.begin(S.ssid.c_str(), S.pass.c_str());
  configTime(0, 0, NTP_SERVER);                  // всё время внутри — UTC
  mqtt.setServer(S.mqtt_host.c_str(), S.mqtt_port);
  mqtt.setCallback(on_mqtt);
  mqtt.setBufferSize(1280);

  http.on("/", []() { http.send_P(200, "text/html; charset=utf-8", PAGE); });
  http.on("/state", []() { http.send(200, "application/json", state_json()); });
  http.on("/cmd", []() {
    if (http.arg("t") != S.token) { http.send(403, "text/plain", "bad token"); return; }
    http.send(200, "text/plain", handle_cmd(http.arg("c")));
  });
  http.on("/setup", HTTP_GET, page_setup);
  http.on("/save", HTTP_POST, page_save);
  http.on("/cal", HTTP_POST, page_cal);
  http.onNotFound([]() {                         // «авторизация» в точке доступа: телефон сам откроет настройки
    http.sendHeader("Location", "http://" + WiFi.softAPIP().toString() + "/setup");
    http.send(302);
  });
  http.begin();

  ArduinoOTA.setHostname("agropilot-tracker");
  ArduinoOTA.setPassword(S.token.c_str());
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
  wifi_loop();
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
  double now = mono();

  bool moving = axis[0].dir != 0 || axis[1].dir != 0;
  if (first || ms - t_plan >= TRACK_INTERVAL_S * 1000UL || gust() >= S.wind_stow) {
    first = false;
    t_plan = ms;
    dec = planner.plan2(now, now_unix(), time_ok(), gust(), pos);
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
  for (int i = 0; i < n_axes; i++) {
    double tgt = dec.t.a[i];
    if (i == 1 && axis[0].dir != 0 && dec.reason != tc::R_WIND) tgt = pos[1];
    int d = axis[i].step(now, pos[i], tgt, sens_ok[i], limit_hit(PIN_LIM_LOW[i]), limit_hit(PIN_LIM_HIGH[i]));
    drive(i, d, axis[i].pwm);
  }
  if (n_axes == 1) drive(1, 0, 0);
  // светодиод: мигает — авария, горит — едет, редкие вспышки — своя точка Wi-Fi включена
  bool led = (axis[0].fault || axis[1].fault) ? (ms / 200) % 2 : moving;
  if (!led && ap_on) led = (ms % 2000) < 100;
  digitalWrite(PIN_LED, led ? HIGH : LOW);
}

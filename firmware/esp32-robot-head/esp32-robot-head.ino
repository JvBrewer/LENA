// LENA Robot Head — прошивка ESP32 для головы малого робота: поворот и наклон камеры, кисточка для опыления,
// носик полива. Приводы — обычные PWM-серво (LD-2015 и подобные, кисточка — вибромотор) или шинные LX-16A:
// выбор в config.h (SERVO_PWM).
// Команды приходят от LENA по MQTT (<base>/cmd) или со своей веб-страницы, состояние уходит в <base>/state.
//
//   look <pan> <tilt>   — навести камеру (градусы, режутся до пределов хода)
//   pan|tilt|nozzle <°> — один привод
//   brush <с> [скорость]— покрутить кисточкой (не дольше 20 с), brush 0 — стоп
//   park | relax | hold | reset | ping
//   scan                — найти приводы на шине (номера 0–30), только LX-16A
//   setid <старый> <новый> — сменить номер привода (подключите один!), только LX-16A
//
// Настройка с телефона: точка Wi-Fi «LENA-Head-XXXX», пароль lena.
// Логика и защиты — в head_core.h и lx16a.h (проверены тестами на компьютере).
#include <WiFi.h>
#include <WebServer.h>
#include <DNSServer.h>
#include <Preferences.h>
#include <ArduinoOTA.h>
#include <PubSubClient.h>
#include <esp_task_wdt.h>

#include "config.h"
#include "head_core.h"

#define FW_VERSION "1.1.0"
#define AP_PASSWORD "lena-setup"

// ---------------- настройки ----------------
struct Settings {
  String ssid, pass, mqtt_host, mqtt_user, mqtt_pass, token;
  int mqtt_port;
  int id[hc::N_JOINTS];
  float mn[hc::N_JOINTS], mx[hc::N_JOINTS], park[hc::N_JOINTS];
  float speed;
};
static Settings S;
static Preferences prefs;

static void load_settings() {
  const int did[4] = {PAN_ID, TILT_ID, BRUSH_ID, NOZZLE_ID};
#if SERVO_PWM
  const float dmn[4] = {PWM_PAN_MIN, PWM_TILT_MIN, 0, PWM_NOZZLE_MIN}, dmx[4] = {PWM_PAN_MAX, PWM_TILT_MAX, 180, PWM_NOZZLE_MAX};
  const float dpk[4] = {PWM_PAN_PARK, PWM_TILT_PARK, 0, PWM_NOZZLE_PARK};
#else
  const float dmn[4] = {PAN_MIN, TILT_MIN, 0, NOZZLE_MIN}, dmx[4] = {PAN_MAX, TILT_MAX, 240, NOZZLE_MAX};
  const float dpk[4] = {PAN_PARK, TILT_PARK, 0, NOZZLE_PARK};
#endif
  prefs.begin("head", true);
  S.ssid = prefs.getString("ssid", WIFI_SSID);
  S.pass = prefs.getString("pass", WIFI_PASS);
  S.mqtt_host = prefs.getString("mqtt", MQTT_HOST);
  S.mqtt_port = prefs.getInt("mport", MQTT_PORT);
  S.mqtt_user = prefs.getString("muser", MQTT_USER);
  S.mqtt_pass = prefs.getString("mpass", MQTT_PASS);
  S.token = prefs.getString("token", HTTP_TOKEN);
  S.speed = prefs.getFloat("speed", SPEED_DPS);
  for (int i = 0; i < hc::N_JOINTS; i++) {
    String k = String(i);
    S.id[i] = prefs.getInt(("id" + k).c_str(), did[i]);
    S.mn[i] = prefs.getFloat(("mn" + k).c_str(), dmn[i]);
    S.mx[i] = prefs.getFloat(("mx" + k).c_str(), dmx[i]);
    S.park[i] = prefs.getFloat(("pk" + k).c_str(), dpk[i]);
  }
  prefs.end();
}

static void save_settings() {
  prefs.begin("head", false);
  prefs.putString("ssid", S.ssid);
  prefs.putString("pass", S.pass);
  prefs.putString("mqtt", S.mqtt_host);
  prefs.putInt("mport", S.mqtt_port);
  prefs.putString("muser", S.mqtt_user);
  prefs.putString("mpass", S.mqtt_pass);
  prefs.putString("token", S.token);
  prefs.putFloat("speed", S.speed);
  for (int i = 0; i < hc::N_JOINTS; i++) {
    String k = String(i);
    prefs.putInt(("id" + k).c_str(), S.id[i]);
    prefs.putFloat(("mn" + k).c_str(), S.mn[i]);
    prefs.putFloat(("mx" + k).c_str(), S.mx[i]);
    prefs.putFloat(("pk" + k).c_str(), S.park[i]);
  }
  prefs.end();
}

// ---------------- состояние ----------------
static hc::Head head;
static lx::Parser rx;
static HardwareSerial& bus = Serial2;
static WiFiClient net;
static PubSubClient mqtt(net);
static WebServer http(80);
static DNSServer dns;
static bool ap_on = false;
static String ap_name;
static String last_reply = "";

static double mono() { return millis() / 1000.0; }

static void apply_settings() {
  hc::JointCfg cfg[hc::N_JOINTS];
  for (int i = 0; i < hc::N_JOINTS; i++)
    cfg[i] = {(uint8_t)S.id[i], S.mn[i], S.mx[i], S.park[i], i == hc::BRUSH ? 300.0 : (double)S.speed};
  head.configure(cfg, SERVO_PWM);
  head.lim.temp_c = TEMP_LIMIT_C;
}

// ---------------- шина ----------------
static void bus_send(const uint8_t* f, size_t len) {
  if (PIN_BUS_DIR >= 0) digitalWrite(PIN_BUS_DIR, HIGH);
  bus.write(f, len);
  bus.flush();                                    // ждём, пока последний байт уйдёт в линию
  if (PIN_BUS_DIR >= 0) digitalWrite(PIN_BUS_DIR, LOW);
  if (BUS_ECHO) rx.expect_echo(len);
}

static bool bus_wait(uint8_t id, uint8_t cmd, uint32_t ms) {   // только для scan/setid: ждём один ответ
  uint32_t t0 = millis();
  while (millis() - t0 < ms) {
    while (bus.available()) if (rx.feed(bus.read()) && rx.id == id && rx.cmd == cmd) return true;
    delay(1);
  }
  return false;
}

static void bus_loop() {
  static bool waiting = false;
  static uint32_t sent_at = 0;
  while (bus.available()) {
    if (rx.feed(bus.read())) {
      head.on_reply(rx.id, rx.cmd, rx, mono());
      waiting = false;
    }
  }
  if (waiting && millis() - sent_at > REPLY_TIMEOUT_MS) {
    head.on_no_reply();
    rx.reset();
    waiting = false;
  }
  if (!waiting) {
    uint8_t f[16], reply = 0;
    size_t len = head.next(f, mono(), &reply);
    if (len) {
      bus_send(f, len);
      sent_at = millis();
      waiting = reply != 0;
      if (!reply) delay(2);                       // команде без ответа даём «пролететь» по линии
    }
  }
  head.tick(mono());
  if (PIN_SERVO_PWR >= 0) digitalWrite(PIN_SERVO_PWR, head.vin_ok || head.vin < 1 ? HIGH : LOW);
}

// ---------------- PWM-серво ----------------
// 50 Гц, 16 бит: импульс 0,5–2,5 мс из 20 мс. Вибромотор кисточки — 20 кГц, 10 бит (не пищит).
static const int PWM_PINS[hc::N_JOINTS] = {PIN_PWM_PAN, PIN_PWM_TILT, PIN_BRUSH_MOTOR, PIN_PWM_NOZZLE};

static void pwm_attach(int i, int pin) {
  if (pin < 0) return;
  bool motor = i == hc::BRUSH;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(pin, motor ? 20000 : 50, motor ? 10 : 16);
#else
  ledcSetup(i, motor ? 20000 : 50, motor ? 10 : 16);
  ledcAttachPin(pin, i);
#endif
}
static void pwm_write(int i, uint32_t duty) {
  if (PWM_PINS[i] < 0) return;
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(PWM_PINS[i], duty);
#else
  ledcWrite(i, duty);
#endif
}
static void pwm_off() { for (int i = 0; i < hc::N_JOINTS; i++) pwm_write(i, 0); }

static void pwm_loop() {
  head.tick(mono());
  for (int i = 0; i < hc::N_JOINTS; i++) {
    if (i == hc::BRUSH) pwm_write(i, (uint32_t)head.brush_power() * 1023 / 1000);
    else pwm_write(i, (uint32_t)head.pulse_us(i) * 65535UL / 20000UL);    // 0 — сигнала нет, привод отпущен
  }
  if (PIN_SERVO_PWR >= 0) digitalWrite(PIN_SERVO_PWR, HIGH);
}

static String scan() {
  String found;
  for (int id = 0; id <= 30; id++) {
    uint8_t f[8];
    bus_send(f, lx::read(f, id, lx::POS_READ));
    if (bus_wait(id, lx::POS_READ, 20)) found += (found.length() ? "," : "") + String(id);
    esp_task_wdt_reset();
  }
  return found.length() ? "found: " + found : "found: none";
}

static String handle_cmd(String c) {
  c.trim();
  c.toLowerCase();
  if (SERVO_PWM && (c == "scan" || c.startsWith("setid"))) return "only for LX-16A bus servos";
  if (c == "scan") return scan();
  if (c.startsWith("setid")) {
    int a = -1, b = -1;
    sscanf(c.c_str() + 5, "%d %d", &a, &b);
    if (a < 0 || a > 253 || b < 0 || b > 253) return "usage: setid <old> <new>";
    uint8_t f[8];
    bus_send(f, lx::id_write(f, a, b));
    delay(30);
    bus_send(f, lx::read(f, b, lx::POS_READ));
    return bus_wait(b, lx::POS_READ, 30) ? "ok: id " + String(b) : "no answer from new id";
  }
  if (c == "reboot") ESP.restart();
  char buf[64];
  return String(head.command(c.c_str(), mono(), buf, sizeof buf));
}

static String state_json() {
  String js = "{\"fw\":\"" FW_VERSION "\",\"mode\":\"" + String(SERVO_PWM ? "pwm" : "lx16a") + "\",\"vin\":" + String(head.vin, 2) + ",\"vin_ok\":" + (head.vin_ok ? "true" : "false") +
              ",\"busy\":" + (head.busy(mono()) ? "true" : "false") + ",\"bad_frames\":" + String(rx.bad) +
              ",\"frames\":" + String(head.frames) + ",\"replies\":" + String(head.replies) + ",\"joints\":{";
  for (int i = 0; i < hc::N_JOINTS; i++) {
    const hc::Joint& x = head.j[i];
    js += String(i ? "," : "") + "\"" + hc::joint_name(i) + "\":{\"id\":" + String(x.c.id) + ",\"pos\":" +
          (x.pos_ok ? String(x.pos, 1) : String("null")) + ",\"target\":" + String(x.target, 1) + ",\"temp\":" + String(x.temp) +
          ",\"loaded\":" + (x.loaded ? "true" : "false") + ",\"spinning\":" + (x.spinning ? "true" : "false") +
          ",\"fault\":\"" + hc::fault_name(x.fault) + "\"}";
  }
  js += "},\"last_reply\":\"" + last_reply + "\",\"uptime_s\":" + String(millis() / 1000) + ",\"rssi\":" + String(WiFi.RSSI()) +
        ",\"ip\":\"" + WiFi.localIP().toString() + "\"}";
  return js;
}

// ---------------- веб ----------------
static const char PAGE[] PROGMEM = R"HTML(<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>LENA Head</title>
<style>body{font:15px system-ui;margin:16px;max-width:560px;background:#f6f2e9;color:#1b2a20}
pre{background:#fff;padding:12px;border-radius:10px;overflow:auto;font-size:13px}button{margin:3px;padding:9px 12px;border-radius:10px;border:0;background:#e3eddc}
input{padding:7px;border-radius:8px;border:1px solid #cfc6af}a{color:#1f5c3a}</style>
<h2>🌱 Голова робота</h2>
<p>Токен: <input id="t" size="10"></p>
<p>Камера: <input id="p" size="4" value="120">° <input id="l" size="4" value="150">° <button onclick="c('look '+p.value+' '+l.value)">Навести</button></p>
<p><button onclick="c('brush 3')">Кисточка 3 с</button><button onclick="c('nozzle 60')">Носик ←</button><button onclick="c('nozzle 120')">Носик →</button>
<button onclick="c('park')">Парковка</button><button onclick="c('relax')">Отпустить</button><button onclick="c('reset')">Сброс аварий</button><button onclick="c('scan')">Найти приводы (LX-16A)</button></p>
<p id="r"></p><p><a href="/setup">⚙️ Настройки</a></p><pre id="s">…</pre>
<script>async function u(){try{s.textContent=JSON.stringify(await(await fetch('/state')).json(),null,1)}catch(e){}}
async function c(x){const q=await fetch('/cmd?t='+encodeURIComponent(t.value)+'&c='+encodeURIComponent(x));r.textContent=await q.text();u()}
t.value=localStorage.tok||'';t.onchange=()=>localStorage.tok=t.value;setInterval(u,1500);u()</script></html>)HTML";

static String esc(const String& v) {
  String o = v;
  o.replace("&", "&amp;");
  o.replace("\"", "&quot;");
  o.replace("<", "&lt;");
  return o;
}
static String field(const String& name, const String& label, const String& val, const char* type = "text") {
  return "<label>" + label + "<br><input name=\"" + name + "\" type=\"" + type + "\" value=\"" + esc(val) + "\"></label>";
}
static bool authorized() { return S.token == "change-me" || http.arg("t") == S.token; }

static void page_setup() {
  static const char* nm[4] = {"Камера: поворот", "Камера: наклон", "Кисточка", "Носик полива"};
  String h = F("<!doctype html><html lang=ru><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
               "<title>Настройки головы</title><style>body{font:15px system-ui;margin:16px;max-width:560px;background:#f6f2e9}"
               "label{display:block;margin:8px 0}input{width:100%;padding:6px;box-sizing:border-box}"
               "fieldset{border:1px solid #cfc6af;border-radius:10px;margin:12px 0}button{padding:10px 16px}</style>"
               "<h2>⚙️ Настройки головы</h2><form method=post action=/save>");
  h += "<input type=hidden name=t value=\"" + esc(http.arg("t")) + "\">";
  h += "<fieldset><legend>Wi-Fi</legend>" + field("ssid", "Сеть", S.ssid) + field("pass", "Пароль", S.pass, "password") + "</fieldset>";
  h += "<fieldset><legend>LENA (MQTT)</legend>" + field("mqtt", "Адрес брокера", S.mqtt_host) +
       field("mport", "Порт", String(S.mqtt_port), "number") + field("muser", "Пользователь", S.mqtt_user) +
       field("mpass", "Пароль", S.mqtt_pass, "password") + "</fieldset>";
  for (int i = 0; i < hc::N_JOINTS; i++) {
    String k = String(i);
    h += "<fieldset><legend>" + String(nm[i]) + "</legend>";
    if (!SERVO_PWM) h += field("id" + k, "Номер на шине", String(S.id[i]), "number");
    if (i != hc::BRUSH)
      h += field("mn" + k, "Предел, минимум °", String(S.mn[i], 1)) + field("mx" + k, "Предел, максимум °", String(S.mx[i], 1)) +
           field("pk" + k, "Парковка °", String(S.park[i], 1));
    h += "</fieldset>";
  }
  h += "<fieldset><legend>Движение и защита</legend>" + field("speed", "Скорость поворота, °/с", String(S.speed, 0)) +
       field("token", "Токен для команд (смените заводской!)", S.token) + "</fieldset>";
  h += F("<button>Сохранить и перезагрузить</button></form><p><a href=/>← назад</a></p></html>");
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
  for (int i = 0; i < hc::N_JOINTS; i++) {
    String k = String(i);
    int id = http.arg("id" + k).toInt();
    if (!SERVO_PWM && id >= 0 && id <= 253) S.id[i] = id;
    if (i != hc::BRUSH) {
      float a = http.arg("mn" + k).toFloat(), b = http.arg("mx" + k).toFloat(), p = http.arg("pk" + k).toFloat();
      if (a >= 0 && b <= (SERVO_PWM ? 180 : 240) && a < b) { S.mn[i] = a; S.mx[i] = b; }
      if (p >= S.mn[i] && p <= S.mx[i]) S.park[i] = p;
    }
  }
  float sp = http.arg("speed").toFloat();
  if (sp >= 10 && sp <= 400) S.speed = sp;
  if (http.arg("token").length() >= 4) S.token = http.arg("token");
  save_settings();
  http.send(200, "text/html; charset=utf-8", "<meta charset=utf-8><p>Сохранено, перезагрузка…</p>");
  delay(500);
  ESP.restart();
}

// ---------------- сеть ----------------
static void on_mqtt(char* topic, byte* payload, unsigned int len) {
  (void)topic;
  String s;
  for (unsigned int k = 0; k < len; k++) s += (char)payload[k];
  last_reply = handle_cmd(s);
  mqtt.publish(MQTT_BASE "/reply", last_reply.c_str());
}

static void mqtt_loop() {
  static uint32_t last_try = 0, last_pub = 0;
  if (WiFi.status() != WL_CONNECTED || S.mqtt_host.length() == 0) return;
  if (!mqtt.connected()) {
    if (millis() - last_try < 5000) return;
    last_try = millis();
    String id = "lena-head-" + String((uint32_t)ESP.getEfuseMac(), HEX);
    if (mqtt.connect(id.c_str(), S.mqtt_user.c_str(), S.mqtt_pass.c_str(), MQTT_BASE "/online", 0, true, "0")) {
      mqtt.publish(MQTT_BASE "/online", "1", true);
      mqtt.subscribe(MQTT_BASE "/cmd");
    }
    return;
  }
  mqtt.loop();
  // пока голова двигается — чаще, чтобы LENA видела, когда она доехала
  if (millis() - last_pub > (head.busy(mono()) ? 500UL : 5000UL)) {
    last_pub = millis();
    String js = state_json();
    mqtt.publish(MQTT_BASE "/state", js.c_str(), true);
  }
}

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
    dns.start(53, "*", WiFi.softAPIP());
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
  if (PIN_SERVO_PWR >= 0) { pinMode(PIN_SERVO_PWR, OUTPUT); digitalWrite(PIN_SERVO_PWR, LOW); }
  if (PIN_BUS_DIR >= 0) { pinMode(PIN_BUS_DIR, OUTPUT); digitalWrite(PIN_BUS_DIR, LOW); }
  pinMode(PIN_LED, OUTPUT);
  Serial.begin(115200);
  if (SERVO_PWM) { for (int i = 0; i < hc::N_JOINTS; i++) pwm_attach(i, PWM_PINS[i]); pwm_off(); }
  else bus.begin(BUS_BAUD, SERIAL_8N1, PIN_BUS_RX, PIN_BUS_TX);

  load_settings();
  apply_settings();
  ap_name = "LENA-Head-" + String((uint32_t)ESP.getEfuseMac() & 0xFFFF, HEX);

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  if (S.ssid.length()) WiFi.begin(S.ssid.c_str(), S.pass.c_str());
  mqtt.setServer(S.mqtt_host.c_str(), S.mqtt_port);
  mqtt.setCallback(on_mqtt);
  mqtt.setBufferSize(1280);

  http.on("/", []() { http.send_P(200, "text/html; charset=utf-8", PAGE); });
  http.on("/state", []() { http.send(200, "application/json", state_json()); });
  http.on("/cmd", []() {
    if (http.arg("t") != S.token) { http.send(403, "text/plain", "bad token"); return; }
    last_reply = handle_cmd(http.arg("c"));
    http.send(200, "text/plain", last_reply);
  });
  http.on("/setup", HTTP_GET, page_setup);
  http.on("/save", HTTP_POST, page_save);
  http.onNotFound([]() {
    http.sendHeader("Location", "http://" + WiFi.softAPIP().toString() + "/setup");
    http.send(302);
  });
  http.begin();

  ArduinoOTA.setHostname("lena-head");
  ArduinoOTA.setPassword(S.token.c_str());
  ArduinoOTA.onStart([]() {
    if (SERVO_PWM) { pwm_off(); return; }
    uint8_t f[8];
    bus_send(f, lx::load(f, lx::BROADCAST, false));
  });
  ArduinoOTA.begin();

#if ESP_ARDUINO_VERSION_MAJOR >= 3
  esp_task_wdt_config_t wdt = {.timeout_ms = 8000, .idle_core_mask = 0, .trigger_panic = true};
  esp_task_wdt_reconfigure(&wdt);
#else
  esp_task_wdt_init(8, true);
#endif
  esp_task_wdt_add(NULL);
  if (PIN_SERVO_PWR >= 0) digitalWrite(PIN_SERVO_PWR, HIGH);
}

void loop() {
  esp_task_wdt_reset();
  wifi_loop();
  ArduinoOTA.handle();
  http.handleClient();
  mqtt_loop();
  if (SERVO_PWM) pwm_loop(); else bus_loop();
  bool fault = false;
  for (int i = 0; i < hc::N_JOINTS; i++) fault |= head.j[i].fault != hc::F_NONE;
  uint32_t ms = millis();
  bool led = fault ? (ms / 200) % 2 : head.busy(mono());
  if (!led && ap_on) led = (ms % 2000) < 100;
  digitalWrite(PIN_LED, led ? HIGH : LOW);
}

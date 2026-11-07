// Голова малого робота LENA: камера на повороте и наклоне, кисточка для опыления, носик полива.
// Здесь только логика, без Arduino (тесты: test/test_head.cpp). Два вида приводов:
//   • шинные LX-16A — все четыре на одной шине, сообщают положение, температуру и напряжение;
//   • обычные PWM-серво (LD-2015, LD-20MG, MG996R…) — поворот, наклон и носик, по проводу на привод;
//     кисточка — вибромоторчик через MOSFET. Обратной связи нет: голова сама плавно ведёт угол
//     к цели (pwm_deg) и считает его положением, а защиты от заклинивания и упора заменяет
//     ограничение хода, плавность и таймауты.
//
// Защиты:
//   • команды за пределами хода режутся до пределов (камера не упрётся в раму);
//   • привод не дошёл до цели за время хода + 0,6 с → «заклинило»: усилие снимается, чтобы не ломать стебель и мотор;
//   • кисточка крутится, а вал стоит → упёрлась: останавливаем;
//   • перегрев привода → усилие снимается до остывания;
//   • напряжение питания вне 6,0–8,6 В → все приводы отпускаются;
//   • привод не отвечает 5 раз подряд → «нет связи»;
//   • кисточка крутится не дольше 20 с и останавливается, если от LENA 15 с нет команд.
#pragma once
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "lx16a.h"

namespace hc {

enum JointId { PAN = 0, TILT = 1, BRUSH = 2, NOZZLE = 3, N_JOINTS = 4 };
enum Fault { F_NONE = 0, F_OFFLINE, F_STALL, F_OVERHEAT, F_VOLTAGE };

inline const char* fault_name(int f) {
  switch (f) {
    case F_OFFLINE: return "offline";
    case F_STALL: return "stall";
    case F_OVERHEAT: return "overheat";
    case F_VOLTAGE: return "voltage";
    default: return "";
  }
}
inline const char* joint_name(int j) {
  static const char* n[N_JOINTS] = {"pan", "tilt", "brush", "nozzle"};
  return j >= 0 && j < N_JOINTS ? n[j] : "?";
}

struct JointCfg {
  uint8_t id;          // номер на шине
  double min_deg, max_deg, park_deg;
  double speed_dps;    // скорость поворота, °/с (от неё считается время хода)
};

struct Joint {
  JointCfg c;
  double target = 0, pos = 0;
  bool pos_ok = false;
  int temp = 0;
  bool loaded = false;
  bool spinning = false;           // режим мотора (кисточка)
  int spin_speed = 0;              // для PWM: скорость вибромотора 0..1000
  double pwm_deg = NAN;            // для PWM: угол, который сейчас подаётся на привод (едет к target)
  double move_end = -1;            // когда должен доехать
  double spin_until = -1;
  double spin_started = -1, spin_last_pos = -1, spin_still_since = -1;
  int fault = F_NONE;
  int misses = 0;
};

struct Limits {
  int temp_c = 65;
  double vin_min = 6.0, vin_max = 8.6;
  double stall_tol_deg = 4.0;
  double stall_grace_s = 0.6;
  double brush_max_s = 20;
  double keepalive_s = 15;
  int max_misses = 5;
};

class Head {
 public:
  Joint j[N_JOINTS];
  Limits lim;
  double vin = 0;                  // В
  bool vin_ok = true;
  double last_cmd = 0;             // когда последний раз приходила команда (для кисточки)
  uint32_t frames = 0, replies = 0;
  bool pwm = false;                // true — обычные PWM-серво, без шины и без обратной связи

  void configure(const JointCfg cfg[N_JOINTS], bool pwm_mode = false) {
    pwm = pwm_mode;
    for (int i = 0; i < N_JOINTS; i++) {
      j[i] = Joint();
      j[i].c = cfg[i];
      j[i].target = cfg[i].park_deg;
    }
    nq = 0;
    poll_i = 0;
    last_tick = -1;
    vin_ok = true;
  }

  // Для PWM: длина импульса привода в микросекундах, 0 — сигнала нет (привод отпущен).
  // 0° = 500 мкс, 180° = 2500 мкс (LD-2015, LD-20MG и большинство цифровых серво).
  int pulse_us(int i) const {
    const Joint& x = j[i];
    if (!pwm || i == BRUSH || !x.loaded || isnan(x.pwm_deg)) return 0;
    double d = x.pwm_deg < 0 ? 0 : (x.pwm_deg > 180 ? 180 : x.pwm_deg);
    return (int)lround(500 + d / 180.0 * 2000);
  }
  // Для PWM: мощность вибромотора кисточки 0..1000.
  int brush_power() const { return pwm && j[BRUSH].spinning ? j[BRUSH].spin_speed : 0; }

  // ---------- команды ----------
  // look <pan> <tilt> | pan <°> | tilt <°> | nozzle <°> | brush <с> [скорость] | brush stop
  // park | relax | hold | reset | ping
  // Возвращает «ok» или текст ошибки (в buf).
  const char* command(const char* text, double now, char* buf, size_t bufn) {
    last_cmd = now;
    char w[16] = {0};
    double a = NAN, b = NAN;
    int n = sscanf(text, "%15s %lf %lf", w, &a, &b);
    if (n < 1) return "empty";
    if (!strcmp(w, "ping")) return "ok";
    if (!strcmp(w, "reset")) {
      for (int i = 0; i < N_JOINTS; i++) if (j[i].fault != F_VOLTAGE) { j[i].fault = F_NONE; j[i].misses = 0; }
      return "ok";
    }
    if (!strcmp(w, "relax")) { for (int i = 0; i < N_JOINTS; i++) release(i); return "ok"; }
    if (!strcmp(w, "hold")) {
      for (int i = 0; i < N_JOINTS; i++) if (usable(i)) { push_load(i, true); j[i].loaded = true; }
      return "ok";
    }
    if (!strcmp(w, "park")) {
      stop_brush();
      int ok = 0;
      for (int i = 0; i < N_JOINTS; i++) if (i != BRUSH && go(i, j[i].c.park_deg, now)) ok++;
      return ok ? "ok" : refuse(buf, bufn);
    }
    if (!strcmp(w, "look")) {
      if (n < 3) return "usage: look <pan> <tilt>";
      bool p = go(PAN, a, now), t = go(TILT, b, now);
      return p && t ? "ok" : refuse(buf, bufn);
    }
    if (!strcmp(w, "pan") || !strcmp(w, "tilt") || !strcmp(w, "nozzle")) {
      if (n < 2) return "usage: <joint> <deg>";
      int i = !strcmp(w, "pan") ? PAN : (!strcmp(w, "tilt") ? TILT : NOZZLE);
      return go(i, a, now) ? "ok" : refuse(buf, bufn);
    }
    if (!strcmp(w, "brush")) {
      if (n >= 2 && !isnan(a)) {
        double secs = a > lim.brush_max_s ? lim.brush_max_s : a;
        int speed = n >= 3 ? (int)b : 400;
        if (secs <= 0) { stop_brush(); return "ok"; }
        return spin(secs, speed, now) ? "ok" : refuse(buf, bufn);
      }
      if (strstr(text, "stop")) { stop_brush(); return "ok"; }
      return "usage: brush <seconds> [speed]";
    }
    return "unknown command";
  }

  bool busy(double now) const {
    for (int i = 0; i < N_JOINTS; i++) if ((j[i].move_end > now) || j[i].spinning) return true;
    return false;
  }

  // ---------- обмен с шиной ----------
  // Следующий кадр для отправки. *reply — какой ответ ждать (0 — никакого). Возвращает длину, 0 — нечего слать.
  size_t next(uint8_t* out, double now, uint8_t* reply) {
    *reply = 0;
    if (pwm) { nq = 0; return 0; }                 // у PWM-серво шины нет
    if (nq) {
      size_t len = q[0].len;
      memcpy(out, q[0].b, len);
      for (int k = 1; k < nq; k++) q[k - 1] = q[k];
      nq--;
      frames++;
      return len;
    }
    // опрос по кругу: положение всех, а реже — температура и напряжение
    if (now - last_poll < 0.04) return 0;
    last_poll = now;
    int step = poll_i++ % (N_JOINTS * 3);
    int i = step % N_JOINTS;
    uint8_t cmd = lx::POS_READ;
    if (step >= N_JOINTS * 2) cmd = (i == 0) ? lx::VIN_READ : lx::TEMP_READ;
    if (j[i].fault == F_OFFLINE && (poll_i % 25) != 0) return 0;  // молчащих спрашиваем редко
    waiting = i;
    *reply = cmd;
    frames++;
    return lx::read(out, j[i].c.id, cmd);
  }

  void on_reply(uint8_t id, uint8_t cmd, const lx::Parser& p, double now) {
    int i = by_id(id);
    if (i < 0) return;
    replies++;
    Joint& x = j[i];
    x.misses = 0;
    if (x.fault == F_OFFLINE) x.fault = F_NONE;
    if (cmd == lx::POS_READ && p.np >= 2) {
      x.pos = lx::pos_to_deg(p.s16());
      x.pos_ok = true;
    } else if (cmd == lx::TEMP_READ && p.np >= 1) {
      x.temp = p.p[0];
      if (x.temp >= lim.temp_c && x.fault != F_OVERHEAT) { release(i); x.fault = F_OVERHEAT; }
      else if (x.fault == F_OVERHEAT && x.temp <= lim.temp_c - 10) x.fault = F_NONE;
    } else if (cmd == lx::VIN_READ && p.np >= 2) {
      vin = p.u16() / 1000.0;
      bool ok = vin >= lim.vin_min && vin <= lim.vin_max;
      if (!ok && vin_ok) for (int k = 0; k < N_JOINTS; k++) { release(k); j[k].fault = F_VOLTAGE; }
      if (ok && !vin_ok) for (int k = 0; k < N_JOINTS; k++) if (j[k].fault == F_VOLTAGE) j[k].fault = F_NONE;
      vin_ok = ok;
    }
    (void)now;
  }

  void on_no_reply() {
    if (waiting < 0) return;
    Joint& x = j[waiting];
    if (++x.misses >= lim.max_misses && x.fault == F_NONE) { x.fault = F_OFFLINE; x.loaded = false; x.spinning = false; }
    waiting = -1;
  }

  // ---------- контроль, вызывать часто ----------
  void tick(double now) {
    double dt = last_tick < 0 ? 0 : now - last_tick;
    last_tick = now;
    if (pwm) { tick_pwm(now, dt); return; }
    for (int i = 0; i < N_JOINTS; i++) {
      Joint& x = j[i];
      if (x.spinning) {
        bool over = now >= x.spin_until || now - last_cmd > lim.keepalive_s;
        // вал кисточки должен вращаться: положение стоит на месте секунду — упёрлась
        if (x.pos_ok) {
          if (x.spin_last_pos < 0 || fabs(x.pos - x.spin_last_pos) > 2.0) { x.spin_last_pos = x.pos; x.spin_still_since = now; }
          else if (now - x.spin_still_since > 1.0 && now - x.spin_started > 1.5) { stop_brush(); x.fault = F_STALL; continue; }
        }
        if (over) stop_brush();
        continue;
      }
      if (x.move_end > 0 && now > x.move_end + lim.stall_grace_s) {
        if (x.pos_ok && fabs(x.pos - x.target) > lim.stall_tol_deg) { release(i); x.fault = F_STALL; }
        x.move_end = -1;
      }
    }
  }

 private:
  struct Frame { uint8_t b[12]; size_t len; };
  Frame q[12];
  int nq = 0;
  double last_tick = -1;
  unsigned poll_i = 0;
  double last_poll = -1;
  int waiting = -1;

  int by_id(uint8_t id) const {
    for (int i = 0; i < N_JOINTS; i++) if (j[i].c.id == id) return i;
    return -1;
  }
  bool usable(int i) const { return j[i].fault == F_NONE && vin_ok; }

  // PWM: угол едет к цели со скоростью speed_dps — так серво не дёргается на полной скорости и не хлещет стебли.
  void tick_pwm(double now, double dt) {
    for (int i = 0; i < N_JOINTS; i++) {
      Joint& x = j[i];
      if (i == BRUSH) {
        if (x.spinning && (now >= x.spin_until || now - last_cmd > lim.keepalive_s)) stop_brush();
        continue;
      }
      if (!x.loaded) continue;
      if (isnan(x.pwm_deg)) x.pwm_deg = x.target;   // первый импульс: положение до включения неизвестно
      double step = x.c.speed_dps * dt, d = x.target - x.pwm_deg;
      x.pwm_deg = fabs(d) <= step ? x.target : x.pwm_deg + (d > 0 ? step : -step);
      x.pos = x.pwm_deg;
      x.pos_ok = true;
      if (x.move_end > 0 && x.pwm_deg == x.target) x.move_end = -1;
    }
  }
  void push(const uint8_t* b, size_t len) {
    if (nq >= 12) return;
    memcpy(q[nq].b, b, len);
    q[nq].len = len;
    nq++;
  }
  void push_load(int i, bool on) {
    if (pwm) { if (!on) j[i].pwm_deg = NAN; return; }
    uint8_t b[12];
    push(b, lx::load(b, j[i].c.id, on));
  }
  void release(int i) {
    Joint& x = j[i];
    if (pwm) {                                    // сигнал пропадает — привод отпущен; потом снова с известной цели
      x.loaded = x.spinning = false;
      x.spin_speed = 0;
      x.move_end = -1;
      x.pwm_deg = NAN;
      return;
    }
    uint8_t b[12];
    if (x.spinning) push(b, lx::motor(b, x.c.id, 0));
    push(b, lx::load(b, x.c.id, false));
    x.loaded = false;
    x.spinning = false;
    x.move_end = -1;
  }
  const char* refuse(char* buf, size_t n) {
    for (int i = 0; i < N_JOINTS; i++) if (j[i].fault) {
      snprintf(buf, n, "refused: %s %s", joint_name(i), fault_name(j[i].fault));
      return buf;
    }
    snprintf(buf, n, "refused");
    return buf;
  }
  bool go(int i, double deg, double now) {
    if (!usable(i) || isnan(deg)) return false;
    Joint& x = j[i];
    if (deg < x.c.min_deg) deg = x.c.min_deg;
    if (deg > x.c.max_deg) deg = x.c.max_deg;
    double from = x.pos_ok ? x.pos : x.target;
    int ms = (int)(fabs(deg - from) / x.c.speed_dps * 1000) + 100;
    if (pwm) {
      if (!x.loaded) x.pwm_deg = NAN;               // после «отпустить» положение неизвестно — встанет сразу в цель
    } else {
      uint8_t b[12];
      push(b, lx::move(b, x.c.id, lx::deg_to_pos(deg), ms));
    }
    x.target = deg;
    x.loaded = true;
    x.move_end = now + ms / 1000.0;
    return true;
  }
  bool spin(double secs, int speed, double now) {
    Joint& x = j[BRUSH];
    if (!usable(BRUSH)) return false;
    if (pwm) {
      x.spin_speed = speed < 0 ? -speed : speed;
      if (x.spin_speed > 1000) x.spin_speed = 1000;
    } else {
      uint8_t b[12];
      push(b, lx::motor(b, x.c.id, speed));
    }
    x.spinning = true;
    x.loaded = true;
    x.spin_until = now + secs;
    x.spin_started = now;
    x.spin_last_pos = -1;
    return true;
  }
  void stop_brush() {
    Joint& x = j[BRUSH];
    if (!x.spinning) return;
    x.spinning = false;
    if (pwm) { x.spin_speed = 0; return; }
    uint8_t b[12];
    push(b, lx::motor(b, x.c.id, 0));
  }
};

}  // namespace hc

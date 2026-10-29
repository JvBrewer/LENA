// AgroPilot Tracker — ядро логики солнечного трекера.
//
// Здесь нет ничего от Arduino: только математика и решения. Поэтому этот файл
// компилируется и проверяется тестами на обычном компьютере (test/test_core.cpp),
// а прошивка (esp32-tracker.ino) лишь читает датчики и крутит моторы по его ответам.
//
// Углы — в градусах. Время — секунды Unix (UTC).
#pragma once
#include <math.h>
#include <string.h>

namespace tc {

static const double DEG = M_PI / 180.0;

inline double clampd(double v, double lo, double hi) { return v < lo ? lo : (v > hi ? hi : v); }

// ---------------------------------------------------------------------------
// Положение солнца: алгоритм NOAA, точность ~0,01° (с учётом рефракции у горизонта).
// ---------------------------------------------------------------------------
struct Sun { double el; double az; };   // высота над горизонтом; азимут от севера по часовой

inline Sun sun_position(double unix_utc, double lat, double lon) {
  double jd = unix_utc / 86400.0 + 2440587.5;
  double jc = (jd - 2451545.0) / 36525.0;
  double L0 = fmod(280.46646 + jc * (36000.76983 + jc * 0.0003032), 360.0);
  double M = 357.52911 + jc * (35999.05029 - 0.0001537 * jc);
  double e = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc);
  double C = sin(M * DEG) * (1.914602 - jc * (0.004817 + 0.000014 * jc)) +
             sin(2 * M * DEG) * (0.019993 - 0.000101 * jc) + sin(3 * M * DEG) * 0.000289;
  double omega = 125.04 - 1934.136 * jc;
  double app_long = L0 + C - 0.00569 - 0.00478 * sin(omega * DEG);
  double obliq = 23.0 + (26.0 + (21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813))) / 60.0) / 60.0;
  obliq += 0.00256 * cos(omega * DEG);
  double decl = asin(sin(obliq * DEG) * sin(app_long * DEG));
  double y = tan(obliq * DEG / 2); y *= y;
  double eot = 4.0 / DEG * (y * sin(2 * L0 * DEG) - 2 * e * sin(M * DEG) +
                            4 * e * y * sin(M * DEG) * cos(2 * L0 * DEG) -
                            0.5 * y * y * sin(4 * L0 * DEG) - 1.25 * e * e * sin(2 * M * DEG));
  double minutes = fmod(unix_utc, 86400.0) / 60.0;
  double tst = fmod(minutes + eot + 4.0 * lon + 1440.0, 1440.0);
  double ha = tst / 4.0 - 180.0;
  double la = lat * DEG;
  double cos_zen = clampd(sin(la) * sin(decl) + cos(la) * cos(decl) * cos(ha * DEG), -1.0, 1.0);
  double zen = acos(cos_zen);
  double el = 90.0 - zen / DEG;
  double az;
  double den = cos(la) * sin(zen);
  if (fabs(den) < 1e-9) {
    az = 180.0;
  } else {
    double a = acos(clampd((sin(la) * cos_zen - sin(decl)) / den, -1.0, 1.0)) / DEG;
    az = ha > 0 ? fmod(a + 180.0, 360.0) : fmod(540.0 - a, 360.0);
  }
  if (el > -0.575) {   // атмосферная рефракция приподнимает солнце у горизонта
    double r = 1.02 / tan((el + 10.3 / (el + 5.11)) * DEG) / 60.0;
    el += r;
  }
  Sun s = {el, az};
  return s;
}

// ---------------------------------------------------------------------------
// Конструкция трекера
// ---------------------------------------------------------------------------
enum Kind { DUAL = 2, SINGLE = 1 };
// DUAL   — две оси: ось 0 — азимут (поворот по компасу), ось 1 — наклон панели от горизонта (0 — лёжа).
// SINGLE — одна горизонтальная ось север–юг: ось 0 — поворот панели, + на восток, − на запад, 0 — горизонтально.

struct Geometry {
  int kind;
  double az_min, az_max;        // DUAL: пределы азимута
  double tilt_min, tilt_max;    // DUAL: пределы наклона
  double rot_limit;             // SINGLE: ± предел поворота
  double min_sun_el;            // ниже этой высоты не следим (солнце слабое, тени от соседей)
  double stow_tilt;             // DUAL: «флюгер» при ветре — панель почти горизонтально
  double snow_tilt;             // DUAL: при снегопаде — круто, чтобы снег сползал
  double az_offset;             // поправка ориентации, если ось установлена не точно по компасу
};

struct Target { double a[2]; };

// Куда смотреть, чтобы солнце падало на панель перпендикулярно
inline Target track(const Sun& s, const Geometry& g) {
  Target t;
  t.a[0] = t.a[1] = 0;
  if (g.kind == DUAL) {
    t.a[0] = clampd(s.az - g.az_offset, g.az_min, g.az_max);
    t.a[1] = clampd(90.0 - s.el, g.tilt_min, g.tilt_max);
  } else {
    double az = (s.az - g.az_offset) * DEG, el = s.el * DEG;
    double east = cos(el) * sin(az), up = sin(el);
    t.a[0] = clampd(atan2(east, up) / DEG, -g.rot_limit, g.rot_limit);
  }
  return t;
}

// Положение на утро: развернуться к востоку заранее, ночью (меньше ходов днём)
inline Target morning(const Geometry& g, double sunrise_az) {
  Target t;
  if (g.kind == DUAL) {
    t.a[0] = clampd(sunrise_az - g.az_offset, g.az_min, g.az_max);
    t.a[1] = g.tilt_max;
  } else {
    t.a[0] = g.rot_limit;
    t.a[1] = 0;
  }
  return t;
}

inline Target stow(const Geometry& g, const double cur0) {
  Target t;
  if (g.kind == DUAL) { t.a[0] = cur0; t.a[1] = g.stow_tilt; }   // азимут не трогаем — меньше ходов
  else { t.a[0] = 0; t.a[1] = 0; }
  return t;
}

inline Target snow(const Geometry& g, const double cur0) {
  Target t;
  if (g.kind == DUAL) { t.a[0] = cur0; t.a[1] = g.snow_tilt; }
  else { t.a[0] = g.rot_limit; t.a[1] = 0; }
  return t;
}

// Азимут восхода сегодня (ищем момент, когда высота переходит через 0)
inline double sunrise_azimuth(double unix_utc, double lat, double lon) {
  double day0 = floor((unix_utc + lon / 15.0 * 3600.0) / 86400.0) * 86400.0 - lon / 15.0 * 3600.0;
  Sun prev = sun_position(day0, lat, lon);
  for (int m = 10; m <= 24 * 60; m += 10) {
    Sun s = sun_position(day0 + m * 60.0, lat, lon);
    if (prev.el <= 0 && s.el > 0) return s.az;
    prev = s;
  }
  return 90.0;   // полярный день/ночь — просто восток
}

// ---------------------------------------------------------------------------
// Облачность: в сплошную облачность света «с направления солнца» нет, а рассеянный
// свет приходит со всего неба — его больше всего ловит горизонтальная панель.
// ---------------------------------------------------------------------------
// Доля рассеянного света по освещённости (корреляция Эрбса по индексу ясности)
inline double diffuse_fraction(double ghi, double el) {
  if (el <= 1 || ghi <= 0) return 1.0;
  double kt = ghi / (1361.0 * sin(el * DEG));
  if (kt > 1) kt = 1;
  if (kt <= 0.22) return 1 - 0.09 * kt;
  if (kt <= 0.8) return 0.9511 - 0.1604 * kt + 4.388 * kt * kt - 16.638 * kt * kt * kt + 12.336 * kt * kt * kt * kt;
  return 0.165;
}

// Освещённость в плоскости панели (наклон tilt, азимут paz), модель изотропного неба
inline double poa(double ghi, double kd, const Sun& s, double tilt, double paz, double albedo = 0.2) {
  if (ghi <= 0) return 0;
  double dif = ghi * kd, beam_h = ghi - dif, beam = 0;
  if (s.el > 1) {
    double ci = sin(s.el * DEG) * cos(tilt * DEG) + cos(s.el * DEG) * sin(tilt * DEG) * cos((s.az - paz) * DEG);
    beam = beam_h / sin(s.el * DEG) * (ci > 0 ? ci : 0);
    if (beam > beam_h * 12) beam = beam_h * 12;
  }
  return beam + dif * (1 + cos(tilt * DEG)) / 2 + ghi * albedo * (1 - cos(tilt * DEG)) / 2;
}

// Наклон и азимут панели для цели t (для оценки выработки)
inline void panel_of(const Target& t, const Geometry& g, double* tilt, double* paz) {
  if (g.kind == DUAL) { *tilt = t.a[1]; *paz = t.a[0] + g.az_offset; }
  else { *tilt = fabs(t.a[0]); *paz = (t.a[0] >= 0 ? 90.0 : 270.0) + g.az_offset; }
}

inline Target flat(const Geometry& g, double cur0) {
  Target t;
  if (g.kind == DUAL) { t.a[0] = cur0; t.a[1] = g.tilt_min; }
  else { t.a[0] = 0; t.a[1] = 0; }
  return t;
}

// ---------------------------------------------------------------------------
// Режимы и защита от ветра
// ---------------------------------------------------------------------------
enum Mode { AUTO = 0, STOW, SNOW, PARK, MANUAL };
enum Reason { R_TRACK = 0, R_NIGHT, R_LOW_SUN, R_WIND, R_CMD_STOW, R_SNOW, R_PARK, R_MANUAL, R_NO_TIME, R_OVERCAST };

inline const char* mode_name(int m) {
  static const char* n[] = {"auto", "stow", "snow", "park", "manual"};
  return (m >= 0 && m <= 4) ? n[m] : "?";
}
inline const char* reason_name(int r) {
  static const char* n[] = {"tracking", "night", "low_sun", "wind_stow", "stow_cmd", "snow", "park",
                            "manual", "no_time", "overcast"};
  return (r >= 0 && r <= 9) ? n[r] : "?";
}

struct WindGuard {
  double stow_ms = 14.0;       // порыв, при котором панель уходит во «флюгер»
  double release_ms = 9.0;     // ниже этого ветра…
  double hold_s = 600;         // …столько секунд подряд — и снова следим
  double stow_until = 0;
  // gust < 0 — ветер неизвестен (нет датчика и нет данных от AgroPilot)
  bool update(double now, double gust) {
    if (gust >= stow_ms) stow_until = now + hold_s;
    else if (gust >= release_ms && now < stow_until) stow_until = now + hold_s;
    return now < stow_until;
  }
};

struct Decision { Target t; int reason; };

struct Planner {
  Geometry g;
  double lat, lon;
  WindGuard wind;
  int mode = AUTO;
  double manual_until = 0;     // ручной режим сам возвращается в «авто»
  Target manual;
  double ldr[2] = {0, 0};      // поправка по датчикам света, градусы
  double ghi = -1, ghi_t = -1e9;   // солнечная радиация от AgroPilot (датчик или прогноз), Вт/м²
  bool ldr_diffuse = false;        // фоторезисторы видят одинаковый свет со всех сторон — сплошная облачность
  double overcast_since = -1;
  double overcast_hold_s = 600;    // облачность должна продержаться 10 минут — не мечемся в рваных облаках

  // Выгоднее ли сейчас лечь горизонтально, чем смотреть на солнце
  bool overcast_better(double now, const Sun& s, const Target& trk, double cur0) {
    bool now_flat;
    if (now - ghi_t < 900 && ghi >= 0) {
      double kd = diffuse_fraction(ghi, s.el), t1, a1, t2, a2;
      panel_of(trk, g, &t1, &a1);
      panel_of(flat(g, cur0), g, &t2, &a2);
      now_flat = poa(ghi, kd, s, t2, a2) > 1.05 * poa(ghi, kd, s, t1, a1);
    } else {
      now_flat = ldr_diffuse;
    }
    if (!now_flat) { overcast_since = -1; return false; }
    if (overcast_since < 0) overcast_since = now;
    return now - overcast_since >= overcast_hold_s;
  }

  // now — монотонные секунды (таймеры ветра, ручного режима, облачности);
  // unix — время UTC для положения солнца (может появиться позже, когда придёт по сети)
  Decision plan(double now, bool time_ok, double gust, const double cur[2]) { return plan2(now, now, time_ok, gust, cur); }

  Decision plan2(double now, double unix, bool time_ok, double gust, const double cur[2]) {
    Decision d;
    d.t.a[0] = cur[0]; d.t.a[1] = cur[1];
    bool windy = wind.update(now, gust);
    if (mode == MANUAL && now > manual_until) mode = AUTO;
    // защита от ветра важнее любых команд, кроме ручной
    if (windy && mode != MANUAL) { d.t = stow(g, cur[0]); d.reason = R_WIND; return d; }
    switch (mode) {
      case STOW: d.t = stow(g, cur[0]); d.reason = R_CMD_STOW; return d;
      case SNOW: d.t = snow(g, cur[0]); d.reason = R_SNOW; return d;
      case PARK: d.t = stow(g, cur[0]); if (g.kind == DUAL) d.t.a[0] = 180; d.reason = R_PARK; return d;
      case MANUAL: d.t = manual; d.reason = R_MANUAL; return d;
      default: break;
    }
    if (!time_ok) { d.reason = R_NO_TIME; return d; }     // без времени не знаем, где солнце — стоим
    Sun s = sun_position(unix, lat, lon);
    if (s.el < -2) { d.t = morning(g, sunrise_azimuth(unix + 12 * 3600, lat, lon)); d.reason = R_NIGHT; return d; }
    if (s.el < g.min_sun_el) { d.reason = R_LOW_SUN; return d; }
    d.t = track(s, g);
    if (overcast_better(now, s, d.t, cur[0])) { d.t = flat(g, cur[0]); d.reason = R_OVERCAST; return d; }
    d.t.a[0] += ldr[0]; d.t.a[1] += ldr[1];
    if (g.kind == DUAL) {
      d.t.a[0] = clampd(d.t.a[0], g.az_min, g.az_max);
      d.t.a[1] = clampd(d.t.a[1], g.tilt_min, g.tilt_max);
    } else {
      d.t.a[0] = clampd(d.t.a[0], -g.rot_limit, g.rot_limit);
    }
    d.reason = R_TRACK;
    return d;
  }

  // Подстройка по четырём фоторезисторам (восток/запад, верх/низ), если они установлены.
  // Исправляет неточную установку по компасу и уровню. Медленно и в узких пределах (±max_deg).
  void ldr_update(double east, double west, double top, double bottom, double dt,
                  double max_deg = 6.0, double rate_deg_s = 0.02) {
    double sum = east + west + top + bottom;
    if (sum < 0.4) return;                         // пасмурно — фоторезисторам нельзя верить
    double ew = (east - west) / (east + west + 1e-6);
    double tb = (top - bottom) / (top + bottom + 1e-6);
    if (fabs(ew) > 0.05) ldr[0] += (ew > 0 ? -1 : 1) * rate_deg_s * dt;   // светлее с востока — довернуть к востоку
    if (fabs(tb) > 0.05) ldr[1] += (tb > 0 ? -1 : 1) * rate_deg_s * dt;   // светлее сверху — поднять панель
    ldr[0] = clampd(ldr[0], -max_deg, max_deg);
    ldr[1] = clampd(ldr[1], -max_deg, max_deg);
  }
};

// ---------------------------------------------------------------------------
// Ось с мотором (линейный актуатор или мотор-редуктор) и датчиком положения
// ---------------------------------------------------------------------------
struct AxisCfg {
  double start_deg = 2.0;      // начинаем движение, если ошибка больше (меньше ходов — дольше живёт актуатор)
  double stop_deg = 0.4;       // останавливаемся, когда ошибка меньше
  double stall_deg = 0.3;      // за stall_s секунд должно сдвинуться хотя бы на столько…
  double stall_s = 4.0;        // …иначе заклинило или упёрлось — стоп
  double max_run_s = 120.0;    // один ход не дольше
  double retry_s = 600.0;      // после аварии повторить через
  double ramp_s = 1.0;         // плавный пуск
  double pwm_min = 0.35, pwm_max = 1.0;
  double slow_zone_deg = 3.0;  // у цели — медленнее, чтобы не проскочить
};

enum Fault { F_NONE = 0, F_SENSOR, F_STALL, F_TIMEOUT };
inline const char* fault_name(int f) {
  static const char* n[] = {"", "sensor", "stall", "timeout"};
  return (f >= 0 && f <= 3) ? n[f] : "?";
}

struct Axis {
  AxisCfg c;
  int dir = 0;                 // −1, 0, +1 (+1 — угол растёт)
  double pwm = 0;              // 0–1
  int fault = F_NONE;
  double fault_until = 0;
  double run_start = 0, prog_t = 0, prog_pos = 0;

  void stop() { dir = 0; pwm = 0; }

  // Один шаг управления: вызывается часто (10–20 раз в секунду)
  int step(double now, double pos, double target, bool sensor_ok, bool lim_low, bool lim_high) {
    if (!sensor_ok) { fault = F_SENSOR; fault_until = now + c.retry_s; stop(); return 0; }
    if (fault != F_NONE) {
      if (now < fault_until) { stop(); return 0; }
      fault = F_NONE;
    }
    double err = target - pos;
    if (dir == 0) {
      if (fabs(err) > c.start_deg) {
        dir = err > 0 ? 1 : -1;
        run_start = prog_t = now;
        prog_pos = pos;
      }
    } else if ((dir > 0 && err <= c.stop_deg) || (dir < 0 && err >= -c.stop_deg)) {
      stop();
      return 0;
    }
    if ((dir > 0 && lim_high) || (dir < 0 && lim_low)) { stop(); return 0; }   // концевик — дальше нельзя
    if (dir == 0) { pwm = 0; return 0; }
    if (fabs(pos - prog_pos) >= c.stall_deg) { prog_pos = pos; prog_t = now; }
    else if (now - prog_t > c.stall_s) { fault = F_STALL; fault_until = now + c.retry_s; stop(); return 0; }
    if (now - run_start > c.max_run_s) { fault = F_TIMEOUT; fault_until = now + c.retry_s; stop(); return 0; }
    double p = c.pwm_min + (c.pwm_max - c.pwm_min) * clampd((now - run_start) / c.ramp_s, 0, 1);
    if (fabs(err) < c.slow_zone_deg) p = c.pwm_min + (p - c.pwm_min) * fabs(err) / c.slow_zone_deg;
    pwm = clampd(p, c.pwm_min, c.pwm_max);
    return dir;
  }
};

// Датчик положения — потенциометр актуатора (или датчик угла) на входе АЦП.
// Калибровка: показания АЦП в двух крайних положениях и соответствующие им углы.
struct Feedback {
  int adc_a, adc_b;            // АЦП в положениях angle_a и angle_b
  double angle_a, angle_b;
  int adc_lo_ok = 60, adc_hi_ok = 4035;   // за этими пределами — обрыв или замыкание провода
  bool ok(int adc) const { return adc >= adc_lo_ok && adc <= adc_hi_ok; }
  double angle(int adc) const {
    if (adc_b == adc_a) return angle_a;
    return angle_a + (angle_b - angle_a) * (double)(adc - adc_a) / (double)(adc_b - adc_a);
  }
};

}  // namespace tc

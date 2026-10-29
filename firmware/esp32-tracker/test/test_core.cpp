// Тесты ядра трекера на обычном компьютере:  g++ -std=c++17 -O2 test/test_core.cpp -o t && ./t
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include "../tracker_core.h"

static int fails = 0, checks = 0;
#define CHECK(cond, ...) do { checks++; if (!(cond)) { fails++; printf("FAIL %s:%d  ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)
#define NEAR(a, b, tol) (fabs((a) - (b)) <= (tol))

static double utc(int y, int mo, int d, int h, int mi) {
  struct tm t = {};
  t.tm_year = y - 1900; t.tm_mon = mo - 1; t.tm_mday = d; t.tm_hour = h; t.tm_min = mi;
  return (double)timegm(&t);
}

static tc::Geometry dual() { tc::Geometry g = {tc::DUAL, 70, 290, 10, 75, 50, 4, 10, 75, 0}; return g; }
static tc::Geometry single() { tc::Geometry g = {tc::SINGLE, 0, 0, 0, 0, 50, 4, 0, 0, 0}; return g; }

void test_sun() {
  // Москва, 21 июня, солнечный полдень ≈ 09:30 UTC: высота 90 − 55,75 + 23,44 ≈ 57,7°, азимут ≈ 180°
  tc::Sun s = tc::sun_position(utc(2026, 6, 21, 9, 30), 55.75, 37.62);
  CHECK(NEAR(s.el, 57.7, 0.4), "summer noon el %.2f", s.el);
  CHECK(NEAR(s.az, 180, 3), "summer noon az %.2f", s.az);
  // Москва, 21 декабря, полдень: 90 − 55,75 − 23,44 ≈ 10,8°
  s = tc::sun_position(utc(2026, 12, 21, 9, 30), 55.75, 37.62);
  CHECK(NEAR(s.el, 10.9, 0.5), "winter noon el %.2f", s.el);
  // утро — солнце на востоке, вечер — на западе, ночь — под горизонтом
  s = tc::sun_position(utc(2026, 6, 21, 3, 0), 55.75, 37.62);
  CHECK(s.el > 5 && s.az > 45 && s.az < 110, "morning el %.1f az %.1f", s.el, s.az);
  s = tc::sun_position(utc(2026, 6, 21, 16, 0), 55.75, 37.62);
  CHECK(s.el > 5 && s.az > 250 && s.az < 315, "evening el %.1f az %.1f", s.el, s.az);
  s = tc::sun_position(utc(2026, 6, 21, 22, 0), 55.75, 37.62);
  CHECK(s.el < 0, "night el %.1f", s.el);
  // восход 21 июня в Москве: cos(Az) = sin(23,44°)/cos(55,75°) → азимут ≈ 45° (северо-восток)
  double sr = tc::sunrise_azimuth(utc(2026, 6, 21, 9, 0), 55.75, 37.62);
  CHECK(NEAR(sr, 45, 3), "sunrise az %.1f", sr);
}

void test_track() {
  tc::Sun s = {40, 200};
  tc::Target t = tc::track(s, dual());
  CHECK(NEAR(t.a[0], 200, 1e-9) && NEAR(t.a[1], 50, 1e-9), "dual %.1f %.1f", t.a[0], t.a[1]);
  s.az = 40;   // северо-восток — за пределом поворота
  t = tc::track(s, dual());
  CHECK(NEAR(t.a[0], 70, 1e-9), "dual az clamp %.1f", t.a[0]);
  s.el = 80; s.az = 180;
  t = tc::track(s, dual());
  CHECK(NEAR(t.a[1], 10, 1e-9), "dual tilt clamp %.1f", t.a[1]);
  // одноосевой: в полдень — горизонтально, утром — на восток (+), вечером — на запад (−)
  tc::Sun noon = {50, 180}, morn = {20, 90}, eve = {20, 270};
  CHECK(NEAR(tc::track(noon, single()).a[0], 0, 1e-6), "single noon");
  CHECK(NEAR(tc::track(morn, single()).a[0], 50, 1e-6), "single morning clamp %.1f", tc::track(morn, single()).a[0]);
  CHECK(tc::track(eve, single()).a[0] < 0, "single evening");
  tc::Sun mid = {45, 135};
  double r = tc::track(mid, single()).a[0];
  CHECK(r > 0 && r < 50, "single mid %.1f", r);
}

void test_planner() {
  tc::Planner p;
  p.g = dual(); p.lat = 55.75; p.lon = 37.62;
  double cur[2] = {180, 40};
  tc::Decision d = p.plan(utc(2026, 6, 21, 9, 30), true, 3.0, cur);
  CHECK(d.reason == tc::R_TRACK && NEAR(d.t.a[0], 180, 3) && NEAR(d.t.a[1], 32.3, 0.6), "track %s %.1f %.1f",
        tc::reason_name(d.reason), d.t.a[0], d.t.a[1]);
  d = p.plan(utc(2026, 6, 21, 22, 0), true, 3.0, cur);
  CHECK(d.reason == tc::R_NIGHT && d.t.a[0] < 75 && NEAR(d.t.a[1], 75, 1e-9), "night %.1f %.1f", d.t.a[0], d.t.a[1]);
  d = p.plan(utc(2026, 6, 21, 9, 30), false, 3.0, cur);
  CHECK(d.reason == tc::R_NO_TIME && d.t.a[0] == 180, "no time");
  // ветер: порыв 15 м/с → флюгер; держится 10 минут после того, как ветер стих ниже 9
  double t0 = utc(2026, 6, 21, 9, 30);
  d = p.plan(t0, true, 15.0, cur);
  CHECK(d.reason == tc::R_WIND && NEAR(d.t.a[1], 10, 1e-9) && d.t.a[0] == 180, "wind stow");
  d = p.plan(t0 + 300, true, 11.0, cur);
  CHECK(d.reason == tc::R_WIND, "wind hold while > release");
  d = p.plan(t0 + 600, true, 5.0, cur);
  CHECK(d.reason == tc::R_WIND, "wind hold 10 min");
  d = p.plan(t0 + 901, true, 5.0, cur);
  CHECK(d.reason == tc::R_TRACK, "wind released");
  // команды
  p.mode = tc::SNOW;
  d = p.plan(t0 + 1000, true, 1.0, cur);
  CHECK(d.reason == tc::R_SNOW && NEAR(d.t.a[1], 75, 1e-9), "snow");
  p.mode = tc::MANUAL; p.manual.a[0] = 120; p.manual.a[1] = 30; p.manual_until = t0 + 2000;
  d = p.plan(t0 + 1100, true, 20.0, cur);
  CHECK(d.reason == tc::R_MANUAL && d.t.a[0] == 120, "manual overrides wind");
  d = p.plan(t0 + 2100, true, 1.0, cur);
  CHECK(d.reason == tc::R_TRACK && p.mode == tc::AUTO, "manual expires");
}

void test_overcast() {
  tc::Planner p;
  p.g = dual(); p.lat = 55.75; p.lon = 37.62;
  double cur[2] = {180, 40};
  double t0 = utc(2026, 6, 21, 9, 30);
  // ясно (700 Вт/м² при высоте 58°): следим за солнцем
  p.ghi = 700; p.ghi_t = t0;
  CHECK(p.plan(t0, true, 1, cur).reason == tc::R_TRACK, "clear → track");
  // сплошная облачность (120 Вт/м²): через 10 минут ложимся горизонтально
  p.ghi = 120; p.ghi_t = t0 + 60;
  CHECK(p.plan(t0 + 60, true, 1, cur).reason == tc::R_TRACK, "overcast not yet");
  tc::Decision d = p.plan(t0 + 700, true, 1, cur);
  CHECK(d.reason == tc::R_OVERCAST && NEAR(d.t.a[1], 10, 1e-9), "overcast → flat %s", tc::reason_name(d.reason));
  // выглянуло солнце — сразу снова следим
  p.ghi = 750; p.ghi_t = t0 + 760;
  CHECK(p.plan(t0 + 760, true, 1, cur).reason == tc::R_TRACK, "sun again → track");
  // без данных о радиации — по фоторезисторам
  tc::Planner q;
  q.g = dual(); q.lat = 55.75; q.lon = 37.62;
  q.ldr_diffuse = true;
  q.plan(t0, true, 1, cur);
  CHECK(q.plan(t0 + 601, true, 1, cur).reason == tc::R_OVERCAST, "ldr diffuse → flat");
  // и ровно то же решение даёт сравнение выработки
  tc::Sun s = tc::sun_position(t0, 55.75, 37.62);
  double kd = tc::diffuse_fraction(120, s.el);
  CHECK(kd > 0.9, "kd overcast %.2f", kd);
  CHECK(tc::poa(120, kd, s, 10, 180) > tc::poa(120, kd, s, 32, 180), "flat beats tilted under overcast");
}

void test_clock_jump() {
  // ветер начался, когда точного времени ещё не было; потом пришло время по сети — удержание не сбрасывается
  tc::Planner p;
  p.g = dual(); p.lat = 55.75; p.lon = 37.62;
  double cur[2] = {180, 40};
  double unix = utc(2026, 6, 21, 9, 30);
  tc::Decision d = p.plan2(100, 0, false, 16.0, cur);
  CHECK(d.reason == tc::R_WIND, "wind without time");
  d = p.plan2(160, unix, true, 4.0, cur);
  CHECK(d.reason == tc::R_WIND, "wind hold survives clock sync");
  d = p.plan2(800, unix + 640, true, 4.0, cur);
  CHECK(d.reason == tc::R_TRACK, "released after hold");
}

void test_ldr() {
  tc::Planner p;
  for (int i = 0; i < 1000; i++) p.ldr_update(0.8, 0.6, 0.7, 0.7, 1.0);
  CHECK(NEAR(p.ldr[0], -6, 1e-9) && NEAR(p.ldr[1], 0, 1e-9), "ldr east brighter %.2f %.2f", p.ldr[0], p.ldr[1]);
  tc::Planner q;
  q.ldr_update(0.05, 0.02, 0.05, 0.05, 100);
  CHECK(q.ldr[0] == 0, "ldr ignores overcast");
}

void test_axis() {
  tc::Axis a;
  double t = 0, pos = 100;
  // едем к цели 110°: 2°/с
  int moves = 0;
  for (int k = 0; k < 200; k++) {
    int d = a.step(t, pos, 110, true, false, false);
    if (d) moves++;
    pos += d * 2.0 * 0.05;
    t += 0.05;
  }
  CHECK(NEAR(pos, 110, 0.6) && a.dir == 0 && a.fault == tc::F_NONE, "reach pos %.2f", pos);
  // малая ошибка — не дёргаемся
  CHECK(a.step(t, 109, 110, true, false, false) == 0, "deadband");
  // плавный пуск
  tc::Axis b;
  b.step(0, 0, 50, true, false, false);
  double p0 = b.pwm;
  b.step(0.5, 1, 50, true, false, false);
  CHECK(p0 < b.pwm && NEAR(p0, b.c.pwm_min, 1e-9), "ramp %.2f→%.2f", p0, b.pwm);
  // заклинивание: мотор крутится, положение не меняется
  tc::Axis c;
  int last = 1;
  for (double tt = 0; tt < 6; tt += 0.05) last = c.step(tt, 0, 50, true, false, false);
  CHECK(last == 0 && c.fault == tc::F_STALL, "stall fault %d", c.fault);
  CHECK(c.step(100, 0, 50, true, false, false) == 0, "stall wait retry");
  CHECK(c.step(700, 0, 50, true, false, false) == 1, "stall retry after 10 min");
  // концевик
  tc::Axis e;
  CHECK(e.step(0, 0, 50, true, false, true) == 0, "limit high stops +");
  CHECK(e.step(0.1, 0, -50, true, false, true) == -1, "limit high allows -");
  // обрыв датчика
  tc::Axis f;
  CHECK(f.step(0, 0, 50, false, false, false) == 0 && f.fault == tc::F_SENSOR, "sensor fault");
  // калибровка
  tc::Feedback fb = {400, 3700, 70, 290};
  CHECK(NEAR(fb.angle(400), 70, 1e-9) && NEAR(fb.angle(3700), 290, 1e-9) && NEAR(fb.angle(2050), 180, 1e-9), "feedback");
  CHECK(!fb.ok(10) && !fb.ok(4095) && fb.ok(2000), "feedback wire break");
}

void test_day_moves() {
  // Целый летний день двухосевого трекера: сколько раз включаются моторы и насколько точно смотрим на солнце
  tc::Planner p;
  p.g = dual(); p.lat = 55.75; p.lon = 37.62;
  tc::Axis ax[2];
  double pos[2] = {180, 40};
  double t0 = utc(2026, 6, 21, 0, 0);
  int starts = 0, prev[2] = {0, 0};
  double worst = 0;
  tc::Decision d;
  for (double t = t0; t < t0 + 86400; t += 0.5) {
    if (fmod(t - t0, 60) == 0) d = p.plan(t, true, 2.0, pos);
    for (int i = 0; i < 2; i++) {
      int dir = ax[i].step(t, pos[i], d.t.a[i], true, false, false);
      if (dir && !prev[i]) starts++;
      prev[i] = dir;
      pos[i] += dir * 1.5 * 0.5 * ax[i].pwm;
    }
    tc::Sun s = tc::sun_position(t, 55.75, 37.62);
    if (d.reason == tc::R_TRACK && s.el > 15) {
      // угол между нормалью панели и солнцем
      double pa = pos[0] * tc::DEG, pt = pos[1] * tc::DEG, sa = s.az * tc::DEG, se = s.el * tc::DEG;
      double nx = sin(pt) * sin(pa), ny = sin(pt) * cos(pa), nz = cos(pt);
      double sx = cos(se) * sin(sa), sy = cos(se) * cos(sa), sz = sin(se);
      double ang = acos(tc::clampd(nx * sx + ny * sy + nz * sz, -1, 1)) / tc::DEG;
      if (ang > worst) worst = ang;
    }
  }
  CHECK(starts < 400, "too many motor starts: %d", starts);
  CHECK(worst < 4.5, "pointing error %.2f deg", worst);
  printf("  летний день: включений моторов %d, худшая ошибка наведения %.1f° (потери < %.1f%%)\n",
         starts, worst, 100 * (1 - cos(worst * tc::DEG)));
}

int main() {
  test_sun(); test_track(); test_planner(); test_overcast(); test_clock_jump(); test_ldr(); test_axis(); test_day_moves();
  printf("%d проверок, %d ошибок\n", checks, fails);
  return fails ? 1 : 0;
}

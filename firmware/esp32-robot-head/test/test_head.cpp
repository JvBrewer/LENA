// Тесты протокола LX-16A и логики головы робота на обычном компьютере, с имитатором приводов на шине:
//   g++ -std=c++17 -O2 -Wall test/test_head.cpp -o t && ./t
#include <cstdio>
#include <cmath>
#include <vector>
#include "../head_core.h"

static int fails = 0, checks = 0;
#define CHECK(cond, ...) do { checks++; if (!(cond)) { fails++; printf("FAIL %s:%d  ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

// ---------- имитатор привода ----------
struct FakeServo {
  uint8_t id;
  double pos = 500;               // единицы 0..1000
  double from = 500, to = 500, t0 = 0, t1 = 0;
  bool loaded = false, motor = false, blocked = false, offline = false;
  int speed = 0;
  int temp = 30;
  int vin_mv = 7400;

  void update(double now, double dt) {
    if (blocked) return;
    if (motor && loaded) { pos += speed * dt * 0.5; while (pos > 1000) pos -= 1000; while (pos < 0) pos += 1000; return; }
    if (!loaded) return;
    if (now >= t1) pos = to;
    else pos = from + (to - from) * (now - t0) / (t1 - t0);
  }
  // принимает кадр, может вернуть ответ
  std::vector<uint8_t> handle(const lx::Parser& f, double now) {
    std::vector<uint8_t> out;
    if (offline || (f.id != id && f.id != lx::BROADCAST)) return out;
    uint8_t b[16];
    size_t n = 0;
    switch (f.cmd) {
      case lx::MOVE_TIME_WRITE: {
        from = pos; to = f.p[0] | (f.p[1] << 8); t0 = now; t1 = now + (f.p[2] | (f.p[3] << 8)) / 1000.0;
        loaded = true; motor = false; break;
      }
      case lx::MOTOR_MODE_WRITE: motor = f.p[0] == 1; speed = (int16_t)(f.p[2] | (f.p[3] << 8)); loaded = true; break;
      case lx::LOAD_WRITE: loaded = f.p[0] == 1; if (!loaded) motor = false; break;
      case lx::POS_READ: { int v = (int)lround(pos); uint8_t p[2] = {(uint8_t)(v & 0xFF), (uint8_t)(v >> 8)}; n = lx::build(b, id, lx::POS_READ, p, 2); break; }
      case lx::TEMP_READ: { uint8_t p[1] = {(uint8_t)temp}; n = lx::build(b, id, lx::TEMP_READ, p, 1); break; }
      case lx::VIN_READ: { uint8_t p[2] = {(uint8_t)(vin_mv & 0xFF), (uint8_t)(vin_mv >> 8)}; n = lx::build(b, id, lx::VIN_READ, p, 2); break; }
      default: break;
    }
    out.assign(b, b + n);
    return out;
  }
};

// ---------- стенд: голова + шина + приводы ----------
struct Bench {
  hc::Head head;
  lx::Parser rx;          // то, что видит ESP32 на линии
  FakeServo s[4];
  double now = 0;
  bool noise = false;     // портить каждый 7-й ответ

  Bench() {
    hc::JointCfg cfg[4] = {{1, 0, 240, 120, 120}, {2, 60, 180, 120, 120}, {3, 0, 240, 0, 300}, {4, 30, 150, 90, 120}};
    head.configure(cfg);
    for (int i = 0; i < 4; i++) s[i].id = i + 1;
  }
  void run(double secs) {
    static int k = 0;
    const double dt = 0.005;
    for (double t = 0; t < secs; t += dt) {
      now += dt;
      for (auto& x : s) x.update(now, dt);
      uint8_t f[16], reply = 0;
      size_t len = head.next(f, now, &reply);
      if (len) {
        rx.expect_echo(len);                       // своё эхо — мимо разбора
        for (size_t i = 0; i < len; i++) rx.feed(f[i]);
        lx::Parser bus;                            // что «слышат» приводы
        bool got = false;
        for (size_t i = 0; i < len; i++) if (bus.feed(f[i])) got = true;
        CHECK(got, "кадр не разобрался приводом");
        bool answered = false;
        for (auto& x : s) {
          auto r = x.handle(bus, now);
          if (r.empty()) continue;
          if (noise && (++k % 7) == 0) r[r.size() - 1] ^= 0x5A;   // испорченная контрольная сумма
          for (uint8_t b : r) if (rx.feed(b)) { head.on_reply(rx.id, rx.cmd, rx, now); answered = true; }
        }
        if (reply && !answered) head.on_no_reply();
      }
      head.tick(now);
    }
  }
  const char* cmd(const char* c) { static char buf[64]; return head.command(c, now, buf, sizeof buf); }
};

void test_protocol() {
  uint8_t b[16];
  size_t n = lx::move(b, 1, 500, 1000);
  // эталон из описания протокола: переместить привод 1 в 500 за 1000 мс
  const uint8_t ref[] = {0x55, 0x55, 0x01, 0x07, 0x01, 0xF4, 0x01, 0xE8, 0x03, 0x16};
  CHECK(n == sizeof ref, "len %zu", n);
  bool same = n == sizeof ref;
  for (size_t i = 0; same && i < n; i++) same = b[i] == ref[i];
  CHECK(same, "кадр движения не совпал с эталоном");
  CHECK(lx::deg_to_pos(120) == 500 && lx::deg_to_pos(-5) == 0 && lx::deg_to_pos(300) == 1000, "deg_to_pos");
  CHECK(fabs(lx::pos_to_deg(1000) - 240) < 1e-9, "pos_to_deg");
  // разбор: мусор, эхо и испорченный кадр не мешают
  lx::Parser p;
  uint8_t q[16];
  size_t m = lx::read(q, 3, lx::POS_READ);
  p.expect_echo(m);
  for (size_t i = 0; i < m; i++) CHECK(!p.feed(q[i]), "эхо принято за ответ");
  uint8_t pr[2] = {0x2C, 0x01};
  size_t r = lx::build(q, 3, lx::POS_READ, pr, 2);
  p.feed(0x00); p.feed(0x55); p.feed(0x13);         // мусор
  bool done = false;
  for (size_t i = 0; i < r; i++) done = p.feed(q[i]);
  CHECK(done && p.id == 3 && p.cmd == lx::POS_READ && p.s16() == 300, "разбор ответа");
  q[r - 1] ^= 1;
  done = false;
  for (size_t i = 0; i < r; i++) done = p.feed(q[i]);
  CHECK(!done && p.bad >= 1, "кадр с неверной суммой принят");
  // скорость мотора со знаком
  m = lx::motor(q, 2, -300);
  CHECK(q[5] == 1 && (int16_t)(q[7] | (q[8] << 8)) == -300, "motor speed");
}

void test_look_and_limits() {
  Bench b;
  b.run(0.5);
  CHECK(b.head.j[hc::PAN].pos_ok, "положение не прочитано");
  CHECK(!strcmp(b.cmd("look 200 40"), "ok"), "look");
  CHECK(b.head.j[hc::TILT].target == 60, "наклон не обрезан до предела: %.1f", b.head.j[hc::TILT].target);
  b.run(2.0);
  CHECK(fabs(b.head.j[hc::PAN].pos - 200) < 1.5, "pan %.1f", b.head.j[hc::PAN].pos);
  CHECK(fabs(b.head.j[hc::TILT].pos - 60) < 1.5, "tilt %.1f", b.head.j[hc::TILT].pos);
  CHECK(!b.head.busy(b.now), "всё ещё занят");
  CHECK(b.head.j[hc::PAN].fault == 0 && b.head.j[hc::TILT].fault == 0, "ложная авария");
  CHECK(fabs(b.head.vin - 7.4) < 0.01, "vin %.2f", b.head.vin);
}

void test_stall() {
  Bench b;
  b.run(0.3);
  b.s[0].blocked = true;               // камера упёрлась в стебель
  b.cmd("pan 30");
  b.run(2.5);
  CHECK(b.head.j[hc::PAN].fault == hc::F_STALL, "заклинивание не замечено: %d", b.head.j[hc::PAN].fault);
  CHECK(!b.s[0].loaded, "с заклинившего привода не сняли усилие");
  CHECK(strncmp(b.cmd("pan 100"), "refused", 7) == 0, "команда к аварийному приводу принята");
  b.s[0].blocked = false;
  b.cmd("reset");
  CHECK(!strcmp(b.cmd("pan 100"), "ok"), "после reset не работает");
  b.run(2.0);
  CHECK(fabs(b.head.j[hc::PAN].pos - 100) < 1.5, "pan after reset %.1f", b.head.j[hc::PAN].pos);
}

void test_brush() {
  Bench b;
  b.run(0.3);
  CHECK(!strcmp(b.cmd("brush 3"), "ok"), "brush");
  b.run(1.0);
  CHECK(b.s[2].motor, "кисточка не крутится");
  b.run(2.5);
  CHECK(!b.s[2].motor && !b.head.j[hc::BRUSH].spinning, "кисточка не остановилась по времени");
  // упёрлась
  b.cmd("brush 10");
  b.run(0.5);
  b.s[2].blocked = true;
  b.run(2.5);
  CHECK(b.head.j[hc::BRUSH].fault == hc::F_STALL && !b.s[2].motor, "упор кисточки не замечен");
  b.s[2].blocked = false;
  b.cmd("reset");
  // LENA пропал: кисточка не крутится вечно
  b.cmd("brush 20");
  b.head.lim.keepalive_s = 2;
  b.run(3.0);
  CHECK(!b.s[2].motor, "кисточка крутится без связи с LENA");
  // предел 20 с
  b.cmd("brush 999");
  CHECK(b.head.j[hc::BRUSH].spin_until - b.now <= 20.01, "предел времени кисточки");
}

void test_overheat_voltage_offline() {
  Bench b;
  b.run(0.3);
  b.cmd("look 150 100");
  b.run(1.0);
  b.s[1].temp = 70;
  b.run(1.0);
  CHECK(b.head.j[hc::TILT].fault == hc::F_OVERHEAT && !b.s[1].loaded, "перегрев не отработан");
  b.s[1].temp = 50;
  b.run(1.0);
  CHECK(b.head.j[hc::TILT].fault == 0, "после остывания авария не снялась");
  // просело питание
  for (auto& x : b.s) x.vin_mv = 5200;
  b.run(1.0);
  CHECK(!b.head.vin_ok && !b.s[0].loaded && !b.s[3].loaded, "низкое напряжение: приводы не отпущены");
  CHECK(strncmp(b.cmd("look 100 100"), "refused", 7) == 0, "движение при низком напряжении");
  for (auto& x : b.s) x.vin_mv = 7400;
  b.run(1.0);
  CHECK(b.head.vin_ok && !strcmp(b.cmd("look 100 100"), "ok"), "питание вернулось, а движения нет");
  // привод отключился
  b.s[3].offline = true;
  b.run(2.0);
  CHECK(b.head.j[hc::NOZZLE].fault == hc::F_OFFLINE, "молчащий привод не замечен");
  b.s[3].offline = false;
  b.run(3.0);
  CHECK(b.head.j[hc::NOZZLE].fault == 0, "привод вернулся, а авария висит");
}

void test_noise() {
  Bench b;
  b.noise = true;                       // каждый 7-й ответ испорчен
  b.run(0.3);
  b.cmd("look 60 150");
  b.run(3.0);
  CHECK(fabs(b.head.j[hc::PAN].pos - 60) < 1.5, "при помехах pan %.1f", b.head.j[hc::PAN].pos);
  for (int i = 0; i < 4; i++) CHECK(b.head.j[i].fault == 0, "помехи дали ложную аварию на %s", hc::joint_name(i));
  CHECK(b.rx.bad > 0, "помехи не учтены");
}

void test_park() {
  Bench b;
  b.run(0.3);
  b.cmd("look 30 170");
  b.cmd("brush 5");
  b.run(1.0);
  CHECK(!strcmp(b.cmd("park"), "ok"), "park");
  b.run(2.5);
  CHECK(fabs(b.head.j[hc::PAN].pos - 120) < 1.5 && !b.s[2].motor, "парковка");
  b.cmd("relax");
  b.run(0.2);
  CHECK(!b.s[0].loaded && !b.s[1].loaded, "relax не отпустил приводы");
}

// ---------- PWM-серво (LD-2015 и подобные): без шины и без обратной связи ----------
struct PwmBench {
  hc::Head head;
  double now = 0;
  PwmBench() {
    hc::JointCfg cfg[4] = {{0, 10, 170, 90, 90}, {0, 40, 170, 150, 90}, {0, 0, 0, 0, 0}, {0, 40, 140, 90, 90}};
    head.configure(cfg, true);
  }
  void run(double secs) { for (double t = 0; t < secs; t += 0.01) { now += 0.01; head.tick(now); } }
  const char* cmd(const char* c) { static char buf[64]; return head.command(c, now, buf, sizeof buf); }
};

void test_pwm() {
  PwmBench b;
  uint8_t f[16], reply;
  CHECK(b.head.pulse_us(hc::PAN) == 0, "до первой команды сигнала быть не должно");
  CHECK(!strcmp(b.cmd("look 90 150"), "ok"), "look");
  b.run(0.05);
  CHECK(b.head.pulse_us(hc::PAN) == 1500, "90° = 1500 мкс, а %d", b.head.pulse_us(hc::PAN));
  CHECK(b.head.next(f, b.now, &reply) == 0, "в режиме PWM кадров шины быть не должно");
  // плавный ход: 90°/с, от 90 до 170 — около 0,9 с, а не рывком
  b.cmd("pan 200");                                     // режется до 170
  b.run(0.5);
  double mid = b.head.j[hc::PAN].pwm_deg;
  CHECK(mid > 125 && mid < 145, "через 0,5 с pan %.1f (ожидали ~135)", mid);
  CHECK(b.head.busy(b.now), "в пути, а busy=false");
  b.run(0.6);
  CHECK(fabs(b.head.j[hc::PAN].pwm_deg - 170) < 1e-6, "предел хода 170, а %.1f", b.head.j[hc::PAN].pwm_deg);
  CHECK(b.head.pulse_us(hc::PAN) == 2389, "170° = 2389 мкс, а %d", b.head.pulse_us(hc::PAN));
  CHECK(!b.head.busy(b.now), "доехал, а busy");
  // кисточка — вибромотор: таймаут и «нет команд от LENA»
  b.cmd("brush 30 700");
  CHECK(b.head.brush_power() == 700, "мощность кисточки %d", b.head.brush_power());
  for (int k = 0; k < 3; k++) { b.run(6.5); b.cmd("ping"); }   // LENA на связи: ping каждые 6,5 с
  CHECK(b.head.brush_power() == 700, "кисточка остановилась раньше 20 с");
  b.run(1.0);
  CHECK(b.head.brush_power() == 0, "кисточка дольше 20 с");
  b.cmd("brush 10");
  b.now += 16; b.head.tick(b.now);                      // LENA молчит 16 с
  CHECK(b.head.brush_power() == 0, "без связи с LENA кисточка не остановилась");
  // отпустить: сигнала нет, потом команда — сразу в цель, без поездки «из ниоткуда»
  b.cmd("relax");
  b.run(0.05);
  CHECK(b.head.pulse_us(hc::PAN) == 0 && b.head.pulse_us(hc::TILT) == 0, "relax не снял сигнал");
  b.cmd("park");
  b.run(0.02);
  CHECK(b.head.pulse_us(hc::PAN) == 1500, "после relax park должен сразу встать в 90°, а %d", b.head.pulse_us(hc::PAN));
  CHECK(b.head.pulse_us(hc::BRUSH) == 0, "у кисточки нет серво-сигнала");
  // ложных аварий без обратной связи нет
  b.run(5);
  for (int i = 0; i < 4; i++) CHECK(b.head.j[i].fault == 0, "ложная авария %s в режиме PWM", hc::joint_name(i));
}

int main() {
  test_pwm();
  test_protocol();
  test_look_and_limits();
  test_stall();
  test_brush();
  test_overheat_voltage_offline();
  test_noise();
  test_park();
  printf("%d checks, %d failed\n", checks, fails);
  return fails ? 1 : 0;
}

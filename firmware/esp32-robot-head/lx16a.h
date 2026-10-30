// Протокол шинных сервоприводов Hiwonder/LewanSoul LX-16A (и совместимых LX-224, LX-15D).
// Без Arduino: проверяется тестами на компьютере.
//
// Кадр:  0x55 0x55 ID LEN CMD P1..Pn CHK
//   ID   — номер привода 0..253, 254 — «всем сразу»;
//   LEN  — число байт от LEN до CHK включительно = n + 3;
//   CHK  — ~(ID + LEN + CMD + P1 + … + Pn) & 0xFF.
// Положение 0..1000 соответствует 0..240°. Скорость обмена 115200 бод, одна сигнальная линия на всех.
#pragma once
#include <stdint.h>
#include <stddef.h>

namespace lx {

enum Cmd : uint8_t {
  MOVE_TIME_WRITE = 1,     // положение (2 байта) + время хода, мс (2 байта)
  MOVE_STOP = 12,
  ID_WRITE = 13,
  ID_READ = 14,
  ANGLE_LIMIT_WRITE = 20,
  TEMP_MAX_LIMIT_WRITE = 24,
  TEMP_READ = 26,          // ответ: 1 байт, °C
  VIN_READ = 27,           // ответ: 2 байта, мВ
  POS_READ = 28,           // ответ: 2 байта со знаком
  MOTOR_MODE_WRITE = 29,   // режим: 0 — сервопривод, 1 — мотор; скорость −1000..1000
  LOAD_WRITE = 31,         // 0 — снять усилие (вал свободен), 1 — держать
};

const uint8_t BROADCAST = 254;
const double DEG_PER_UNIT = 240.0 / 1000.0;

inline int deg_to_pos(double deg) {
  int p = (int)(deg / DEG_PER_UNIT + 0.5);
  return p < 0 ? 0 : (p > 1000 ? 1000 : p);
}
inline double pos_to_deg(int pos) { return pos * DEG_PER_UNIT; }

inline uint8_t checksum(uint8_t id, uint8_t len, uint8_t cmd, const uint8_t* p, uint8_t n) {
  unsigned s = id + len + cmd;
  for (uint8_t i = 0; i < n; i++) s += p[i];
  return (uint8_t)(~s & 0xFF);
}

// Собирает кадр в out (не меньше 6 + n байт). Возвращает длину.
inline size_t build(uint8_t* out, uint8_t id, uint8_t cmd, const uint8_t* p = nullptr, uint8_t n = 0) {
  out[0] = 0x55;
  out[1] = 0x55;
  out[2] = id;
  out[3] = n + 3;
  out[4] = cmd;
  for (uint8_t i = 0; i < n; i++) out[5 + i] = p[i];
  out[5 + n] = checksum(id, n + 3, cmd, p, n);
  return 6 + n;
}

inline size_t move(uint8_t* out, uint8_t id, int pos, int ms) {
  if (pos < 0) pos = 0;
  if (pos > 1000) pos = 1000;
  if (ms < 0) ms = 0;
  if (ms > 30000) ms = 30000;
  uint8_t p[4] = {(uint8_t)(pos & 0xFF), (uint8_t)(pos >> 8), (uint8_t)(ms & 0xFF), (uint8_t)(ms >> 8)};
  return build(out, id, MOVE_TIME_WRITE, p, 4);
}
inline size_t motor(uint8_t* out, uint8_t id, int speed) {      // speed 0 — обратно в режим сервопривода
  if (speed > 1000) speed = 1000;
  if (speed < -1000) speed = -1000;
  uint16_t s = (uint16_t)(int16_t)speed;
  uint8_t p[4] = {(uint8_t)(speed != 0), 0, (uint8_t)(s & 0xFF), (uint8_t)(s >> 8)};
  return build(out, id, MOTOR_MODE_WRITE, p, 4);
}
inline size_t load(uint8_t* out, uint8_t id, bool on) {
  uint8_t p[1] = {(uint8_t)(on ? 1 : 0)};
  return build(out, id, LOAD_WRITE, p, 1);
}
inline size_t stop(uint8_t* out, uint8_t id) { return build(out, id, MOVE_STOP); }
inline size_t read(uint8_t* out, uint8_t id, uint8_t cmd) { return build(out, id, cmd); }
inline size_t id_write(uint8_t* out, uint8_t old_id, uint8_t new_id) {
  uint8_t p[1] = {new_id};
  return build(out, old_id, ID_WRITE, p, 1);
}
inline size_t temp_limit(uint8_t* out, uint8_t id, uint8_t celsius) {
  uint8_t p[1] = {celsius};
  return build(out, id, TEMP_MAX_LIMIT_WRITE, p, 1);
}

// Разбор входящих байт. Линия одна на приём и передачу, поэтому свой же переданный кадр приходит
// обратно эхом: перед отправкой вызовите expect_echo(длина) — столько байт будет пропущено.
struct Parser {
  uint8_t buf[16];
  uint8_t n = 0;
  size_t skip = 0;
  uint32_t bad = 0;          // кадров с неверной суммой — признак помех или плохого контакта
  // готовый кадр:
  uint8_t id = 0, cmd = 0, np = 0;
  uint8_t p[10];

  void expect_echo(size_t len) { skip += len; }
  void reset() { n = 0; }

  // true — собран целый кадр (поля id, cmd, p, np).
  bool feed(uint8_t b) {
    if (skip) { skip--; return false; }
    if (n == 0 && b != 0x55) return false;
    if (n == 1 && b != 0x55) { n = 0; return false; }
    if (n == 3 && (b < 3 || b > 13)) { n = 0; bad++; return false; }
    buf[n++] = b;
    if (n < 4) return false;
    uint8_t len = buf[3];
    if (n < (uint8_t)(len + 3)) return false;
    // весь кадр: 0x55 0x55 ID LEN CMD P… CHK
    uint8_t cnt = len - 3;
    uint8_t chk = checksum(buf[2], len, buf[4], buf + 5, cnt);
    n = 0;
    if (chk != buf[5 + cnt]) { bad++; return false; }
    id = buf[2];
    cmd = buf[4];
    np = cnt;
    for (uint8_t i = 0; i < cnt; i++) p[i] = buf[5 + i];
    return true;
  }
  int16_t s16() const { return (int16_t)(p[0] | (p[1] << 8)); }
  uint16_t u16() const { return (uint16_t)(p[0] | (p[1] << 8)); }
};

}  // namespace lx

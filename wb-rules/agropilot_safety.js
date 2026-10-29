// AgroPilot — ДОПОЛНИТЕЛЬНЫЙ защитный слой только для контроллеров Wiren Board (движок WB-Rules).
// Основной защитный слой — agropilot-safety (agropilot/safety.py): работает на любом Linux.
// Эти правила дают ещё один уровень внутри прошивки контроллера. Без Wiren Board они не нужны.
// Положите файл в /etc/wb-rules/ — правила подхватятся автоматически.
//
// Работает независимо от Python-сервиса AgroPilot:
//  1. Аварийные пороги: перегрев, заморозок, «залипший» насос.
//  2. Сторожевой таймер: если AgroPilot не присылает пульс 5 минут,
//     включается простой резервный режим (термостат + полив по порогу),
//     чтобы растения пережили сбой сервера, сети или ИИ.
//
// Имена устройств совпадают с config.yaml. Поменяйте под свою схему.

var S = {
  air:    "wb-msw-v4_1/Temperature",
  soil:   "soil_1/Moisture",
  fan:    "wb-mr6c_1/K3",
  heater: "wb-mr6c_1/K4",
  pump:   "wb-mr6c_1/K5",
  winOpen:  "wb-mr6c_1/K1",
  winClose: "wb-mr6c_1/K2"
};
var LIMITS = {
  overheat: 38,        // °C — открыть всё, выключить обогрев
  frost: 5,            // °C — греть, закрыть форточку
  pumpMaxSec: 120,     // насос не может работать дольше без перерыва
  heartbeatSec: 300,   // нет пульса от AgroPilot дольше → резервный режим
  fbHeatBelow: 12, fbVentAbove: 28, fbSoilBelow: 50, fbPumpSec: 20, fbPumpEveryMin: 30,
  windowTravelSec: 22
};

defineVirtualDevice("agropilot", {
  title: "AgroPilot",
  cells: {
    heartbeat: { title: "Пульс AgroPilot", type: "value", value: 0 },
    fallback:  { title: "Резервный режим", type: "switch", value: false, readonly: true },
    alarm:     { title: "Авария", type: "text", value: "", readonly: true }
  }
});

var lastBeat = Date.now();
var pumpOnSince = null;
var lastFbPump = 0;

function windowMove(open) {
  dev[S.winClose] = false;
  dev[S.winOpen] = false;
  dev[open ? S.winOpen : S.winClose] = true;
  setTimeout(function () { dev[S.winOpen] = false; dev[S.winClose] = false; }, LIMITS.windowTravelSec * 1000);
}

defineRule("agropilot_heartbeat", {
  whenChanged: "agropilot/heartbeat",
  then: function () {
    lastBeat = Date.now();
    if (dev["agropilot/fallback"]) {
      dev["agropilot/fallback"] = false;
      log.info("AgroPilot снова на связи — резервный режим выключен");
    }
  }
});

// --- аварийные пороги (действуют всегда) ---
defineRule("agropilot_overheat", {
  when: function () { return dev[S.air] > LIMITS.overheat; },
  then: function () {
    dev[S.heater] = false;
    dev[S.fan] = true;
    windowMove(true);
    dev["agropilot/alarm"] = "Перегрев " + dev[S.air] + "°C";
    log.warning("AgroPilot: перегрев, всё открыто");
  }
});

defineRule("agropilot_frost", {
  when: function () { return dev[S.air] < LIMITS.frost; },
  then: function () {
    dev[S.heater] = true;
    windowMove(false);
    dev["agropilot/alarm"] = "Заморозок " + dev[S.air] + "°C";
    log.warning("AgroPilot: угроза заморозка, обогрев включён");
  }
});

defineRule("agropilot_pump_guard", {
  whenChanged: S.pump,
  then: function (on) { pumpOnSince = on ? Date.now() : null; }
});

// --- раз в 10 секунд: «залипший» насос и сторожевой таймер ---
setInterval(function () {
  var now = Date.now();
  if (pumpOnSince && now - pumpOnSince > LIMITS.pumpMaxSec * 1000) {
    dev[S.pump] = false;
    dev["agropilot/alarm"] = "Насос выключен: работал дольше " + LIMITS.pumpMaxSec + " с";
    log.warning("AgroPilot: насос принудительно выключен");
  }

  var fallback = now - lastBeat > LIMITS.heartbeatSec * 1000;
  if (fallback && !dev["agropilot/fallback"]) {
    dev["agropilot/fallback"] = true;
    log.warning("AgroPilot не отвечает — включаю резервный режим");
  }
  if (!fallback) return;

  // резервный режим: простой термостат и полив по порогу
  var t = dev[S.air], soil = dev[S.soil];
  dev[S.heater] = t < LIMITS.fbHeatBelow;
  dev[S.fan] = t > LIMITS.fbVentAbove + 3;
  if (t > LIMITS.fbVentAbove && !dev[S.winOpen]) windowMove(true);
  if (t < LIMITS.fbVentAbove - 3 && !dev[S.winClose]) windowMove(false);
  if (soil < LIMITS.fbSoilBelow && now - lastFbPump > LIMITS.fbPumpEveryMin * 60000) {
    lastFbPump = now;
    dev[S.pump] = true;
    setTimeout(function () { dev[S.pump] = false; }, LIMITS.fbPumpSec * 1000);
  }
}, 10000);

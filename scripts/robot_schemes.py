"""Схемы робота LENA в Visio: python3 scripts/robot_schemes.py <шаблон.vsdx> <выход.vsdx>

Шаблон — любой файл Visio (из него берутся стили и тема). Шесть листов A3:
структурная схема, питание и оси портала, электрика головы, конструкция портала, компоновка головы, Фьюче — мобильный робот.
"""
import sys

import vsdx_lite as v

DATE = "10.11.2026"
N = 6
RED, ORG, BLUE, TEAL, INK, GRAY = "#B3261E", "#C2691E", "#2C5D8A", "#1A7F7F", "#1D3A2A", "#8A8070"
F_CTRL, F_PWR, F_ACT, F_SENS, F_NOTE, F_MECH = "#E3EDDC", "#FCE3D0", "#DCEBF7", "#FBEFC4", "#F6F2E9", "#ECE5D3"


def legend(p, x, y, items):
    p.text(x, y + 6 * len(items) + 1, 60, 5, "Обозначения", size=8, bold=True)
    for i, (color, label, dash) in enumerate(items):
        yy = y + 6 * (len(items) - 1 - i) + 2.5
        p.line(x, yy, x + 12, yy, color=color, lw=0.6, dash=dash)
        p.text(x + 14, yy - 2.5, 70, 5, label, size=7.5)


def note(p, x, y, w, h, text, size=7.5):
    p.box(x, y, w, h, text, fill=F_NOTE, line=GRAY, lw=0.2, size=size, align="left", valign="top", margin=2)


# ---------------------------------------------------------------- лист 1
def sheet_structure():
    p = v.Page("1 Структурная схема")
    p.frame("Робот LENA — структурная схема", "Малый робот-портал над грядкой: кто кем управляет, питание, вода", 1, N, DATE)
    p.text(12, 278, 300, 9, "Структурная схема робота-портала", size=14, bold=True)

    # щит теплицы
    p.box(12, 160, 112, 108, "", fill="#FFFFFF", line=GRAY, dash=True, lw=0.3)
    p.text(15, 260, 100, 6, "Щит теплицы (есть)", size=9, bold=True, color=GRAY)
    p.box(20, 218, 96, 34, "Wiren Board 8\nпрограмма LENA\nправила, планировщик, пульт", fill=F_CTRL, bold=True, size=9)
    p.box(20, 180, 50, 28, "Блок питания\nNDR-240-24\n24 В, 240 Вт", fill=F_PWR, size=8)
    p.box(76, 180, 40, 28, "Насос\n(реле K3)", fill=F_ACT, size=8)
    p.box(76, 164, 40, 12, "Бак", fill=F_ACT, size=8)

    # сервер и роутер
    p.box(140, 230, 84, 30, "AI-сервер V100\nQwen, зрение YOLO\nпросыпается при избытке энергии", fill=F_CTRL, size=8)
    p.box(150, 188, 60, 22, "Wi-Fi роутер\nдомашняя сеть", fill="#FFFFFF", size=8.5)

    # робот
    p.box(236, 40, 172, 228, "", fill="#FFFFFF", line=GRAY, dash=True, lw=0.3)
    p.text(239, 260, 160, 6, "Робот-портал (над грядкой, под крышкой)", size=9, bold=True, color=GRAY)
    p.box(244, 222, 46, 22, "Аварийная кнопка\n«грибок», НЗ", fill="#F9D6D2", size=8, bold=True)
    p.box(300, 215, 100, 38, "Плата осей MKS DLC32\nESP32 + FluidNC\n3 драйвера TMC2209", fill=F_CTRL, size=8.5, bold=True)
    p.box(300, 172, 100, 30, "Шаговые NEMA 17\nX1 + X2 (рельсы), Y (балка), Z (винт T8)", fill=F_ACT, size=8)
    p.box(244, 180, 46, 22, "Концевики\nX, Y, Z", fill=F_SENS, size=8)
    p.box(244, 140, 46, 24, "Клапан полива\n24 В на голове", fill=F_ACT, size=8)
    p.box(300, 140, 46, 20, "DC-DC\n24 → 5 В, 3 А", fill=F_PWR, size=8)
    p.box(354, 140, 46, 20, "DC-DC\n24 → 7,4 В, 5 А", fill=F_PWR, size=8)
    p.box(300, 92, 100, 34, "ESP32 головы\nпрошивка esp32-robot-head\nпределы хода, таймауты", fill=F_CTRL, size=8.5, bold=True)
    p.box(300, 50, 100, 30, "Серво LD-2015 × 3: поворот, наклон, носик\nвибромотор кисточки (MOSFET)", fill=F_ACT, size=8)
    p.box(244, 92, 46, 34, "Камера головы\nESP32-CAM\nпитание 5 В", fill=F_SENS, size=8)
    p.box(244, 50, 46, 30, "Обзорная камера\nESP32-CAM\nпитание 5 В", fill=F_SENS, size=8)

    # данные: магистраль x=228
    p.wire([(116, 240), (128, 240), (128, 245), (140, 245)], color=BLUE, begin_arrow=4, end_arrow=4,
           label="сеть", lpos=(128, 250))
    p.wire([(116, 226), (180, 226), (180, 210)], color=BLUE, begin_arrow=4, end_arrow=4)
    p.wire([(210, 199), (228, 199)], color=BLUE)
    p.wire([(228, 248), (228, 65)], color=BLUE)
    p.wire([(228, 248), (300, 248)], color=BLUE, end_arrow=4, label="G-code по Wi-Fi", lpos=(262, 251))
    p.wire([(228, 130), (315, 130), (315, 126)], color=BLUE, end_arrow=4, label="MQTT lena/robot/head/*", lpos=(262, 133))
    p.wire([(228, 109), (244, 109)], color=BLUE, begin_arrow=4)
    p.wire([(228, 65), (244, 65)], color=BLUE, begin_arrow=4)
    p.text(140, 168, 84, 14, "видео с камер (MJPEG) идёт в LENA:\nпульт подруливания и снимки для зрения", size=7, color=BLUE)

    # питание 24 В
    p.wire([(35, 180), (35, 152), (232, 152), (232, 233), (244, 233)], color=RED, lw=0.7,
           label="+24 В (в кабельной цепи)", lpos=(150, 155))
    p.wire([(290, 233), (300, 233)], color=RED, lw=0.7)
    p.wire([(400, 233), (405, 233), (405, 150), (400, 150)], color=RED, lw=0.7)
    p.wire([(405, 165), (323, 165), (323, 160)], color=RED, lw=0.7)
    p.dot(405, 165)
    p.text(355, 236, 50, 5, "24 В после кнопки", size=6.5, color=RED, align="right")

    # управление
    p.wire([(350, 215), (350, 202)], color=INK, end_arrow=4)
    p.wire([(300, 191), (290, 191)], color=INK, end_arrow=4)
    p.wire([(300, 222), (295, 222), (295, 152), (290, 152)], color=INK, end_arrow=4)
    p.text(248, 166, 50, 5, "выход DLC32 (M8/M9)", size=6.5, color=INK)
    p.wire([(330, 140), (330, 126)], color=ORG, lw=0.6, label="5 В", lpos=(336, 133))
    p.wire([(390, 140), (390, 135), (406, 135), (406, 70), (400, 70)], color=ORG, lw=0.6, label="7,4 В", lpos=(412, 100))
    p.wire([(350, 92), (350, 80)], color=INK, end_arrow=4, label="PWM", lpos=(360, 86))

    # вода
    p.wire([(96, 180), (96, 172)], color=TEAL, lw=0.6, dash=True)
    p.wire([(116, 194), (130, 194), (130, 146), (240, 146), (240, 150), (244, 150)], color=TEAL, lw=0.6, dash=True,
           label="вода: трубка в кабельной цепи", lpos=(185, 141))

    legend(p, 14, 40, [(RED, "питание 24 В", False), (ORG, "питание 5 и 7,4 В", False), (BLUE, "данные (Wi-Fi, сеть)", False),
                       (INK, "сигналы управления", False), (TEAL, "вода", True)])
    note(p, 14, 84, 210, 50,
         "Как работает\n"
         "1. LENA решает, что сделать, и проверяет задание правилами (поле, культура, норма воды, бак, энергия).\n"
         "2. Оси: LENA шлёт плате DLC32 G-code «подъехать к X, Y, опуститься на Z», FluidNC ведёт моторы.\n"
         "3. Голова: по MQTT «навести камеру», «опылить 20 с», «носик 90°». ESP32 головы сама держит пределы хода\n"
         "    и таймауты: без связи 15 с кисточка встаёт.\n"
         "4. Камеры отдают видео в LENA: пульт подруливания и снимки для зрения на AI-сервере.\n"
         "5. Аварийная кнопка размыкает 24 В робота напрямую, программа в этом не участвует.")
    return p


# ---------------------------------------------------------------- лист 2
def sheet_power():
    p = v.Page("2 Питание и оси")
    p.frame("Робот LENA — питание и оси портала", "Электрическая схема: 24 В, аварийная кнопка, плата осей, моторы, концевики, клапан", 2, N, DATE)
    p.text(12, 278, 300, 9, "Питание и оси портала", size=14, bold=True)

    psu = p.box(14, 196, 52, 40, "Блок питания\nNDR-240-24\n(щит теплицы)\n+24 В   −", fill=F_PWR, size=8.5, bold=True)
    fu = p.box(84, 222, 30, 14, "Предохранитель\n5 А", fill="#FFFFFF", size=7.5)
    es = p.box(128, 218, 40, 22, "Аварийная кнопка\n«грибок», НЗ контакт", fill="#F9D6D2", size=7.5, bold=True)
    # 24V rail
    p.wire([(66, 229), (84, 229)], lw=0.8)
    p.wire([(114, 229), (128, 229)], lw=0.8)
    p.wire([(168, 229), (190, 229)], lw=0.8, label="+24 В робота", lpos=(200, 233))
    p.wire([(190, 229), (190, 260), (250, 260)], lw=0.8)
    p.wire([(66, 205), (78, 205), (78, 186), (300, 186)], color=INK, lw=0.8, label="− (общий минус)", lpos=(110, 190))
    p.dot(190, 229)

    # DLC32
    dlc = p.box(210, 196, 110, 52, "", fill=F_CTRL, size=9)
    p.text(213, 238, 104, 8, "MKS DLC32 (ESP32, FluidNC)", size=9.5, bold=True)
    p.text(213, 200, 104, 36, "VIN 12–24 В\n"
                              "драйверы TMC2209: X, Y, Z\n"
                              "входы концевиков X, Y, Z\n"
                              "выход SPINDLE/COOLANT\n"
                              "Wi-Fi: G-code от LENA", size=7.5)
    p.wire([(250, 260), (250, 248)], lw=0.8, end_arrow=4)
    p.wire([(296, 186), (296, 196)], color=INK, lw=0.8)

    # моторы
    for i, (lab, yy) in enumerate([("X1 (левый рельс)", 150), ("X2 (правый рельс)", 128), ("Y (балка)", 106), ("Z (винт T8)", 84)]):
        p.box(330, yy, 70, 16, "NEMA 17 · " + lab, fill=F_ACT, size=7.5)
    p.wire([(300, 196), (300, 170), (316, 170), (316, 158), (330, 158)], color=INK, lw=0.5, label="драйвер X", lpos=(290, 175))
    p.wire([(316, 158), (316, 136), (330, 136)], color=INK, lw=0.5)
    p.dot(316, 158, color=INK)
    p.wire([(306, 196), (306, 114), (330, 114)], color=INK, lw=0.5, label="драйвер Y", lpos=(318, 120))
    p.wire([(312, 196), (312, 92), (330, 92)], color=INK, lw=0.5, label="драйвер Z", lpos=(322, 98))
    note(p, 330, 62, 72, 16, "X1 и X2 — параллельно на один драйвер X\n(ток драйвера ×2), или отдельная плата\nс 4 драйверами.", size=6.5)

    # концевики
    for i, lab in enumerate(["X", "Y", "Z"]):
        x = 212 + i * 32
        p.box(x, 150, 26, 14, "Концевик " + lab, fill=F_SENS, size=7)
        p.wire([(x + 13, 164), (x + 13, 172), (x + 13, 196)], color=INK, lw=0.35)
    p.text(212, 140, 100, 8, "микропереключатели, НЗ: оборвался провод = «упёрся»", size=6.5, color=GRAY)

    # клапан
    p.box(212, 104, 60, 26, "Реле или MOSFET-модуль\nвход ← SPINDLE/COOLANT\n(M8 / M9 в G-code)", fill="#FFFFFF", size=7)
    p.box(212, 72, 60, 22, "Клапан полива 24 В\n+ диод 1N4007 обратно", fill=F_ACT, size=7.5)
    p.wire([(241, 196), (241, 130)], color=INK, lw=0.35, end_arrow=4)
    p.wire([(242, 104), (242, 94)], color=RED, lw=0.5)
    p.wire([(190, 260), (190, 117), (212, 117)], lw=0.6)

    # DC-DC
    p.box(84, 124, 56, 22, "DC-DC 24 → 5 В, 3 А\nESP32 головы, камеры", fill=F_PWR, size=7.5)
    p.box(84, 92, 56, 22, "DC-DC 24 → 7,4 В, 5 А\nсерво головы", fill=F_PWR, size=7.5)
    p.wire([(190, 160), (160, 160), (160, 135), (140, 135)], lw=0.6)
    p.wire([(160, 135), (160, 103), (140, 103)], lw=0.6)
    p.dot(160, 135)
    p.wire([(84, 135), (60, 135)], color=ORG, lw=0.6, label="5 В → лист 3", lpos=(70, 140))
    p.wire([(84, 103), (60, 103)], color=ORG, lw=0.6, label="7,4 В → лист 3", lpos=(70, 108))
    p.text(84, 82, 70, 8, "Модули DC-DC ставить на каретке Y, у головы:\nпо цепи идёт только 24 В — меньше ток и сечение.", size=6.5, color=GRAY)

    note(p, 14, 34, 196, 34,
         "Бюджет питания\n"
         "Блок 240 Вт общий с теплицей. Робот: 20–30 Вт в работе, до ~100 Вт пик (моторы + серво).\n"
         "Обогрев и свет щита тоже на нём — когда робот едет, LENA не включает обогрев (или отдельный блок\n"
         "24 В 150 Вт для робота). Мощность фитолампы и обогревателя ещё нужно уточнить.\n"
         "Провода: 24 В — 0,75 мм², моторы — 4 жилы 0,25–0,35 мм², серво 7,4 В — 0,5 мм². Разъёмы — снизу.")
    legend(p, 14, 150, [(RED, "+24 В", False), (INK, "минус, сигналы, моторы", False), (ORG, "5 и 7,4 В", False)])
    return p


# ---------------------------------------------------------------- лист 3
def flag(p, x, y, label, side="right", color=ORG):
    """Метка цепи (+7,4 В, +5 В, GND): короткий отвод и подпись — так провода не тянутся через весь лист."""
    w = 16
    if side == "right":
        p.line(x, y, x + 5, y, color=color, lw=0.45)
        p.box(x + 5, y - 2.5, w, 5, label, fill="#FFFFFF", line=color, lw=0.3, size=6.5, color=color, round_mm=2.5, margin=0.2)
    elif side == "left":
        p.line(x, y, x - 5, y, color=color, lw=0.45)
        p.box(x - 5 - w, y - 2.5, w, 5, label, fill="#FFFFFF", line=color, lw=0.3, size=6.5, color=color, round_mm=2.5, margin=0.2)
    elif side == "down":
        p.line(x, y, x, y - 5, color=color, lw=0.45)
        p.box(x - w / 2, y - 10, w, 5, label, fill="#FFFFFF", line=color, lw=0.3, size=6.5, color=color, round_mm=2.5, margin=0.2)
    else:
        p.line(x, y, x, y + 5, color=color, lw=0.45)
        p.box(x - w / 2, y + 5, w, 5, label, fill="#FFFFFF", line=color, lw=0.3, size=6.5, color=color, round_mm=2.5, margin=0.2)


def res(p, x, y, label, vertical=False):
    if vertical:
        p.box(x - 1.6, y - 4, 3.2, 8, "", fill="#FFFFFF", lw=0.3, round_mm=0.3)
        p.text(x + 2.5, y - 2.5, 20, 5, label, size=6, color=GRAY)
    else:
        p.box(x - 4, y - 1.6, 8, 3.2, "", fill="#FFFFFF", lw=0.3, round_mm=0.3)
        p.text(x - 10, y + 2, 20, 4, label, size=6, color=GRAY, align="center")


def sheet_head_el():
    p = v.Page("3 Голова: электрика")
    p.frame("Робот LENA — электрика головы", "ESP32 D1 mini, 3 × LD-2015 (PWM), вибромотор кисточки, камера; вариант на шинных STS3032", 3, N, DATE)
    p.text(12, 278, 300, 9, "Электрическая схема головы (сейчас: PWM-серво LD-2015)", size=14, bold=True)
    p.text(12, 268, 300, 6, "Одинаковые метки (+7,4 В, +5 В, GND) соединены между собой.", size=7.5, color=GRAY)

    # питание
    p.text(14, 252, 120, 6, "Питание (на каретке Y)", size=9, bold=True)
    p.box(14, 222, 36, 22, "+24 В и −\nиз кабельной\nцепи (лист 2)", fill=F_PWR, size=7)
    p.box(70, 232, 44, 14, "DC-DC 24 → 7,4 В, 5 А", fill=F_PWR, size=7)
    p.box(70, 212, 44, 14, "DC-DC 24 → 5 В, 3 А", fill=F_PWR, size=7)
    p.wire([(50, 236), (60, 236), (60, 239), (70, 239)], color=RED, lw=0.6)
    p.wire([(60, 236), (60, 219), (70, 219)], color=RED, lw=0.6)
    p.dot(60, 236)
    flag(p, 114, 239, "+7,4 В")
    flag(p, 114, 219, "+5 В")
    flag(p, 32, 222, "GND", side="down", color=INK)
    p.box(150, 228, 10, 14, "", fill="#FFFFFF", lw=0.3, round_mm=0.5)
    p.text(162, 230, 40, 10, "1000 мкФ 16 В\nу разъёмов серво", size=6.5, color=GRAY)
    flag(p, 155, 242, "+7,4 В", side="up")
    flag(p, 155, 228, "GND", side="down", color=INK)

    # ESP32
    p.box(150, 82, 56, 120, "", fill=F_CTRL)
    p.text(152, 188, 52, 10, "ESP32\nD1 mini", size=10, bold=True, align="center")
    for lab, yy in (("5V", 175), ("GND", 165), ("GPIO32", 112)):
        p.text(152, yy - 2.5, 26, 5, lab, size=7)
    for lab, yy in (("GPIO25", 170), ("GPIO26", 130), ("GPIO27", 90)):
        p.text(178, yy - 2.5, 26, 5, lab, size=7, align="right")
    p.text(152, 140, 52, 12, "Wi-Fi → MQTT\nLENA", size=7, color=BLUE, align="center")
    flag(p, 150, 175, "+5 В", side="left")
    flag(p, 150, 165, "GND", side="left", color=INK)

    # серво
    for k, (lab, yy) in enumerate((("Поворот камеры (pan)", 170), ("Наклон камеры (tilt)", 130), ("Носик полива (nozzle)", 90))):
        p.box(300, yy - 14, 80, 26, "LD-2015\n" + lab, fill=F_ACT, size=7.5)
        p.wire([(206, yy), (300, yy)], color=INK, lw=0.45)
        res(p, 240, yy, "330 Ом")
        p.text(282, yy + 0.5, 18, 4, "сигнал", size=5.5, color=GRAY)
        flag(p, 380, yy + 6, "+7,4 В")
        flag(p, 380, yy - 6, "GND", color=INK)
    p.text(300, 64, 100, 12, "провода серво: оранжевый — сигнал,\nкрасный — +7,4 В, коричневый — GND", size=6.5, color=GRAY)

    # вибромотор
    p.text(14, 160, 120, 6, "Кисточка: вибромотор через MOSFET", size=9, bold=True)
    p.box(70, 92, 30, 20, "MOSFET\nAO3400\nили IRLZ44N", fill="#FFFFFF", size=6.5)
    p.text(101, 103, 8, 4, "G", size=6)
    p.text(81, 113, 8, 4, "D", size=6)
    p.text(81, 87, 8, 4, "S", size=6)
    p.wire([(150, 112), (130, 112), (130, 102), (100, 102)], color=INK, lw=0.45)
    res(p, 141, 112, "100 Ом")
    p.wire([(130, 102), (130, 92)], color=INK, lw=0.35)
    res(p, 130, 86, "10 кОм", vertical=True)
    flag(p, 130, 82, "GND", side="down", color=INK)
    flag(p, 85, 92, "GND", side="down", color=INK)
    p.box(70, 124, 30, 18, "Вибромотор\n3–5 В", fill=F_ACT, size=7)
    p.wire([(85, 112), (85, 124)], color=INK, lw=0.45)
    flag(p, 85, 142, "+5 В", side="up")
    p.box(40, 126, 18, 14, "1N5819", fill="#FFFFFF", size=6)
    p.wire([(49, 140), (49, 146), (85, 146)], color=INK, lw=0.35)
    p.wire([(49, 126), (49, 118), (85, 118)], color=INK, lw=0.35)
    p.text(14, 108, 54, 12, "диод — катодом к +5 В,\nгасит выброс мотора", size=6.5, color=GRAY)

    # камера
    p.box(14, 52, 40, 24, "Камера головы\nESP32-CAM\nWi-Fi → LENA", fill=F_SENS, size=7)
    flag(p, 54, 70, "+5 В")
    flag(p, 54, 58, "GND", color=INK)

    note(p, 230, 36, 176, 22,
         "Вариант лучше — шинные Feetech STS3032 (4 шт.): плата Waveshare «Servo Driver with ESP32» вместо ESP32 и MOSFET,\n"
         "питание 6 В, все приводы цепочкой на одном проводе (номера 1–4), кисточка — 4-й привод в режиме мотора.\n"
         "Обратная связь (положение, нагрузка, температура) включает защиты «упёрлась» и «заклинило».", size=6.5)
    note(p, 90, 36, 136, 22,
         "• Минус серво, ESP32 и DC-DC — общий, толстым проводом (0,5 мм²).\n"
         "• Резистор 330 Ом в сигнале — защита ножки ESP32, можно без него.\n"
         "• Пределы хода выставить на странице головы до первого включения.", size=6.5)
    return p


# ---------------------------------------------------------------- лист 4
def sheet_frame():
    p = v.Page("4 Конструкция портала")
    p.frame("Робот LENA — конструкция портала", "Вид сверху и сбоку, масштаб 1:6. Размеры ориентировочные — уточнить по макету", 4, N, DATE)
    p.text(12, 278, 300, 9, "Конструкция портала над грядкой", size=14, bold=True)
    S = 1 / 6.0

    # ---- вид сверху
    ox, oy = 34, 82
    L = 1000 * S
    p.text(ox, oy + L + 14, 200, 6, "Вид сверху (крышка снята)", size=9, bold=True)
    p.box(ox, oy, L, L, "", fill=F_MECH, line=INK, lw=0.6, round_mm=0)
    p.box(ox + 75 * S, oy + 75 * S, 850 * S, 850 * S, "", no_fill=True, line=GRAY, dash=True, lw=0.3, round_mm=0)
    p.text(ox + 80 * S, oy + 930 * S, 100, 5, "рабочее поле 850 × 850", size=7, color=GRAY)
    for i in range(3):
        for j in range(3):
            cx, cy = ox + (200 + i * 300) * S, oy + (200 + j * 300) * S
            p.box(cx - 8, cy - 8, 16, 16, str(1 + i + 3 * j), fill="#CBEAD6", line="#3E8E60", lw=0.3,
                  round_mm=8, size=7, color="#1F5C3A")
    for xx in (ox + 15 * S, ox + 965 * S):
        p.box(xx, oy + 10 * S, 20 * S, 980 * S, "", fill="#C9CED6", line="#59626E", lw=0.3, round_mm=0)
    p.text(ox, oy + L + 4, 60, 5, "рельс X1 (профиль 2040)", size=6.5)
    p.text(ox + L - 60, oy + L + 4, 60, 5, "рельс X2 (2040)", size=6.5, align="right")
    by = oy + 470 * S
    p.box(ox + 15 * S, by, 970 * S, 40 * S, "", fill="#AEB5C0", line="#59626E", lw=0.35, round_mm=0)
    p.text(ox + 6, by + 8, 90, 5, "балка Y (2040) на роликовых каретках", size=6.5)
    cx = ox + 600 * S
    p.box(cx - 10, by - 6, 20, 18, "Z +\nголова", fill="#E3EDDC", line=INK, lw=0.4, size=6.5, bold=True, round_mm=1)
    p.box(ox + 5 * S, oy - 11, 16, 10, "X1", fill=F_ACT, size=7)
    p.box(ox + 995 * S - 16, oy - 11, 16, 10, "X2", fill=F_ACT, size=7)
    p.box(ox + L + 2, by - 1, 12, 10, "Y", fill=F_ACT, size=7)
    for xx in (ox + 25 * S, ox + 975 * S):
        p.line(xx, oy + 10 * S, xx, oy + 990 * S, color=INK, lw=0.2, dash=True)
    p.line(ox + 15 * S, by + 20 * S, ox + 985 * S, by + 20 * S, color=INK, lw=0.2, dash=True)
    p.text(ox + L + 2, oy + L - 30, 30, 10, "- - ремни\nGT2", size=6.5)
    p.poly([(ox + L + 8, oy + 10), (ox + L + 8, by - 3)], color=ORG, lw=1.4)
    p.text(ox + L + 10, oy + 14, 30, 10, "кабельная\nцепь X", size=6.5, color=ORG)
    p.dim(ox, oy, ox + L, oy, "≈ 1000 мм", off=-17)
    p.dim(ox, oy, ox, oy + L, "≈ 1000", off=-12)

    # ---- вид сбоку
    sx, sy = 236, 82
    H = 700 * S
    p.text(sx, oy + L + 14, 160, 6, "Вид сбоку (вдоль балки Y)", size=9, bold=True)
    p.box(sx, sy, L, 250 * S, "грунт и ящик ≈ 250", fill="#B98B5E", line=INK, lw=0.4, round_mm=0, size=7, color="#FFFFFF")
    p.line(sx, sy, sx, sy + H, color=INK, lw=0.6)
    p.line(sx + L, sy, sx + L, sy + H, color=INK, lw=0.6)
    for k in range(3):
        x0 = sx + (200 + k * 300) * S
        p.poly([(x0, sy + 250 * S), (x0, sy + 420 * S)], color="#3E8E60", lw=0.6)
        p.box(x0 - 8, sy + 400 * S, 16, 9, "", fill="#6CC18F", line="#3E8E60", lw=0.3, round_mm=4)
    ry = sy + 620 * S
    p.box(sx - 2, ry, L + 4, 40 * S, "балка Y на рельсах X", fill="#AEB5C0", line="#59626E", lw=0.3, round_mm=0, size=6.5)
    zx = sx + 600 * S
    zt, zb = ry, ry - 250 * S
    p.box(zx - 3, zb, 6, zt - zb, "", fill="#C9CED6", line="#59626E", lw=0.3, round_mm=0)
    p.box(zx - 10, zb - 9, 20, 9, "голова", fill="#E3EDDC", line=INK, lw=0.4, size=6.5)
    p.dim(zx + 3, zt, zx + 3, zb, "ход Z ≈ 250", off=26)
    p.poly([(sx, sy + H), (sx + L, sy + H + 22)], color=TEAL, lw=1.0)
    p.text(sx + L - 70, sy + H + 22, 70, 5, "крышка (поликарбонат), петли сзади", size=6.5, color=TEAL, align="right")
    p.poly([(sx + L - 6, sy + 250 * S + 4), (sx + L - 30, sy + H + 17)], color=GRAY, lw=1.0)
    p.text(sx + L - 70, sy + 250 * S + 6, 62, 8, "линейный актуатор\nкрышки", size=6.5, color=GRAY, align="right")
    p.dim(sx, sy, sx, sy + H, "≈ 700", off=-12)
    p.dim(sx + 14, sy + 250 * S, sx + 14, ry, "≈ 370", off=0)

    note(p, 34, 30, 190, 28,
         "• От грунта до балки ≈ 370 мм: растения до ~170 мм, голова опускается к ним на 10–30 см.\n"
         "• Фитолампа сейчас под крышкой — портал займёт это место: лампу поднять выше балки, закрепить на балке Y\n"
         "   или укоротить Z.\n"
         "• Z на винте T8 с гайкой: при отключении питания голова не падает в растения.\n"
         "• Нумерация кустов 1–9 — как на схеме грядки в карточке «Робот».", size=6.5)
    return p


# ---------------------------------------------------------------- лист 5
def sheet_head_mech():
    p = v.Page("5 Голова: компоновка")
    p.frame("Робот LENA — компоновка головы", "Схематично, размеры ориентировочные", 5, N, DATE)
    p.text(12, 278, 300, 9, "Компоновка головы робота", size=14, bold=True)

    # вид спереди
    x0, y0 = 40, 60
    p.text(x0, 250, 150, 6, "Вид спереди", size=9, bold=True)
    p.box(x0 + 52, 200, 16, 44, "ось Z\nвинт T8", fill="#AEB5C0", line="#59626E", size=6.5, round_mm=0)
    p.box(x0 + 20, 186, 80, 14, "площадка головы", fill=F_MECH, size=7, round_mm=1)
    p.box(x0 + 40, 166, 40, 20, "серво\nПОВОРОТ", fill=F_ACT, size=7)
    p.box(x0 + 30, 150, 60, 10, "П-кронштейн", fill="#C9CED6", size=6.5, round_mm=0.5)
    p.box(x0 + 70, 120, 30, 30, "серво\nНАКЛОН", fill=F_ACT, size=7)
    p.box(x0 + 26, 112, 40, 32, "камера\n+ кольцо\nподсветки", fill=F_SENS, size=7)
    p.poly([(x0 + 46, 112), (x0 + 46, 100)], color=GRAY, lw=0.3, dash=True, end_arrow=4)
    p.text(x0 + 48, 101, 40, 6, "смотрит вниз", size=6.5, color=GRAY)
    p.box(x0 + 106, 166, 22, 20, "серво\nНОСИК", fill=F_ACT, size=6.5)
    p.poly([(x0 + 117, 166), (x0 + 117, 128), (x0 + 112, 118)], color=TEAL, lw=1.2)
    p.text(x0 + 120, 124, 40, 8, "носик\n(трубка 4 мм)", size=6.5, color=TEAL)
    p.box(x0 + 106, 196, 30, 14, "клапан\n24 В", fill=F_ACT, size=6.5)
    p.poly([(x0 + 121, 196), (x0 + 121, 186)], color=TEAL, lw=1.2)
    p.box(x0 - 8, 166, 30, 20, "вибро-\nмотор", fill=F_ACT, size=6.5)
    p.poly([(x0 + 7, 166), (x0 + 7, 128)], color=INK, lw=1.2)
    p.box(x0 + 2, 116, 10, 12, "", fill="#FBEFC4", line=GRAY, lw=0.3, round_mm=4)
    p.text(x0 - 22, 118, 22, 8, "кисточка", size=6.5, align="right")
    p.box(x0 + 20, 204, 26, 16, "ESP32\nв коробке", fill=F_CTRL, size=6.5)
    p.dim(x0 - 8, 96, x0 + 136, 96, "≈ 145 мм", off=-8)
    p.dim(x0 + 140, 112, x0 + 140, 200, "≈ 90 мм", off=6)

    # вид сбоку: движение
    sx = 230
    p.text(sx, 250, 160, 6, "Как двигается", size=9, bold=True)
    rows = [("Поворот камеры", "вокруг вертикали, 10–170°", "осмотр куста со всех сторон"),
            ("Наклон камеры", "40–170°, 150° — вниз", "снимок сверху и сбоку"),
            ("Носик полива", "40–140°", "вода точно под куст, мимо листьев"),
            ("Кисточка", "вибрация до 20 с", "опыление цветка"),
            ("Ось Z (портал)", "ход ≈ 250 мм", "подойти к цветку на 10–30 см")]
    p.box(sx, 236 - 10 * len(rows) - 8, 170, 10 * len(rows) + 8, "", fill="#FFFFFF", line=GRAY, lw=0.25, round_mm=1)
    p.text(sx + 3, 236 - 8, 50, 6, "Узел", size=7.5, bold=True)
    p.text(sx + 50, 236 - 8, 60, 6, "Ход", size=7.5, bold=True)
    p.text(sx + 105, 236 - 8, 64, 6, "Зачем", size=7.5, bold=True)
    for i, (a, b, c) in enumerate(rows):
        yy = 236 - 18 - 10 * i
        p.text(sx + 3, yy, 48, 8, a, size=7)
        p.text(sx + 50, yy, 55, 8, b, size=7)
        p.text(sx + 105, yy, 64, 8, c, size=7)

    note(p, 230, 80, 170, 48,
         "Правила сборки\n"
         "• Вес головы держать до ~300 г: 3 × LD-2015 = 180 г, камера 10–30 г, клапан 30–60 г.\n"
         "   Лёгкие STS3032 (20 г) снимут ещё ~120 г.\n"
         "• Камера ближе к оси поворота — меньше качается, чётче снимки.\n"
         "• Носик ниже камеры и сбоку: капли не летят на объектив.\n"
         "• Кисточка на гибкой ножке: при касании стебля гнётся, а не ломает.\n"
         "• Провода и трубка — одной петлёй с запасом на поворот ±80°.\n"
         "• Пределы хода выставить на странице головы так, чтобы ничего не упиралось.", size=6.8)
    return p


# ---------------------------------------------------------------- лист 6
def sheet_future():
    p = v.Page("6 Фьюче мобильный")
    p.frame("L.E.N.A. Фьюче — мобильный робот", "Прототип: тележка по ряду, подъёмник, рука 4 степени. Состав ориентировочный", 6, N, DATE)
    p.text(12, 278, 360, 9, "Фьюче: мобильный робот для теплицы с рядами — структурная схема", size=14, bold=True)

    # сервер и сеть
    p.box(12, 150, 112, 118, "", fill="#FFFFFF", line=GRAY, dash=True, lw=0.3)
    p.text(15, 260, 100, 6, "Сервер и сеть (есть)", size=9, bold=True, color=GRAY)
    p.box(20, 218, 96, 36, "AI-сервер LENA\nQwen, зрение YOLO\nзадания: «обойди ряд 2»,\n«сними куст 5»", fill=F_CTRL, bold=True, size=8.5)
    p.box(20, 184, 96, 26, "Mosquitto (MQTT)\nна Wiren Board 8", fill=F_CTRL, size=8.5)
    p.box(20, 158, 96, 18, "Wi-Fi в теплице", fill="#FFFFFF", size=8.5)
    p.wire([(68, 218), (68, 210)], color=BLUE, begin_arrow=4, end_arrow=4)
    p.wire([(68, 184), (68, 176)], color=BLUE, begin_arrow=4, end_arrow=4)

    # робот
    p.box(140, 40, 268, 228, "", fill="#FFFFFF", line=GRAY, dash=True, lw=0.3)
    p.text(143, 260, 260, 6, "Мобильный робот (едет вдоль ряда по трубам или дорожке)", size=9, bold=True, color=GRAY)
    p.box(148, 226, 56, 24, "Аккумулятор 4S Li-ion\n14,8 В, 6–10 А·ч, BMS", fill=F_PWR, size=7.5)
    p.box(212, 226, 52, 24, "Предохранитель 15 А\nE-stop «грибок», НЗ", fill="#F9D6D2", size=7.5, bold=True)
    p.box(272, 229, 40, 18, "DC-DC → 5 В, 3 А", fill=F_PWR, size=7.5)
    p.box(320, 229, 40, 18, "DC-DC → 7,4 В, 6 А", fill=F_PWR, size=7.5)
    p.box(366, 226, 36, 24, "Зарядка:\nконтакты\nна станции", fill=F_PWR, size=7)

    # колонка A — шасси
    p.box(148, 176, 90, 30, "ESP32 шасси\nпрошивка esp32-rover (новая)\nскорость, метки, бамперы", fill=F_CTRL, size=8, bold=True)
    p.box(148, 150, 90, 18, "Драйвер моторов (BTS7960 / TB6612)", fill=F_ACT, size=7.5)
    p.box(148, 120, 90, 22, "Мотор-редукторы JGB37-520 × 2\nс энкодерами, колёса 100–130 мм", fill=F_ACT, size=7.5)
    p.box(148, 94, 90, 18, "ИК-датчики линии, бамперы", fill=F_SENS, size=7.5)

    # колонка B — подъёмник и зрение
    p.box(250, 150, 70, 30, "Подъёмник Z\nNEMA 17 + винт T8\n600–800 мм, концевик", fill=F_ACT, size=7.5)
    p.box(250, 120, 70, 22, "Драйвер TMC2209\nна плате шасси", fill=F_ACT, size=7.5)
    p.box(250, 94, 70, 18, "Камера меток ArUco", fill=F_SENS, size=7.5)
    p.box(250, 52, 70, 34, "Pi 5 / мини-ПК\nкамера глубины\nRealSense D435\n(этап 3)", fill="#FFFFFF", size=7.5, dash=True)

    # колонка C — рука
    p.box(330, 176, 72, 30, "Плата Waveshare\nESP32 servo driver\nпрошивка головы (шина)", fill=F_CTRL, size=8, bold=True)
    p.box(330, 130, 72, 36, "Рука на каретке Z\nSTS3215 × 5: поворот,\nплечо, локоть, кисть,\nзахват / кисточка", fill=F_ACT, size=7.5)
    p.box(330, 94, 72, 26, "Камера на руке\nOV5640 / ESP32-CAM", fill=F_SENS, size=7.5)
    p.box(330, 52, 72, 34, "Носик + клапан\n(опция: свой бак\nили полив станции)", fill="#FFFFFF", size=7.5, dash=True)

    # данные
    p.wire([(116, 167), (132, 167), (132, 214), (366, 214), (366, 206)], color=BLUE, end_arrow=4,
           label="MQTT lena/rover/*, lena/robot/arm/*", lpos=(250, 217))
    p.wire([(193, 214), (193, 206)], color=BLUE, end_arrow=4)
    p.dot(193, 214)
    p.text(262, 188, 64, 10, "видео всех камер —\nпо Wi-Fi на сервер", size=6.5, color=BLUE)

    # питание
    p.wire([(204, 238), (212, 238)], color=RED, lw=0.7)
    p.wire([(264, 238), (272, 238)], color=RED, lw=0.7)
    p.wire([(312, 238), (320, 238)], color=RED, lw=0.7)
    p.wire([(366, 238), (360, 238)], color=RED, lw=0.7)
    p.wire([(242, 226), (242, 159), (238, 159)], color=RED, lw=0.7)
    p.text(244, 204, 20, 5, "14,8 В", size=6.5, color=RED)
    p.wire([(242, 128), (250, 128)], color=RED, lw=0.7)
    p.wire([(242, 159), (242, 128)], color=RED, lw=0.7)
    p.dot(242, 159)
    p.wire([(292, 229), (292, 222), (225, 222), (225, 206)], color=ORG, lw=0.6, label="5 В", lpos=(258, 224))
    p.wire([(340, 229), (340, 206)], color=ORG, lw=0.6, label="7,4 В", lpos=(347, 222))

    # управление
    p.wire([(193, 176), (193, 168)], color=INK, end_arrow=4)
    p.wire([(193, 150), (193, 142)], color=INK, end_arrow=4)
    p.wire([(148, 103), (144, 103), (144, 191), (148, 191)], color=INK, end_arrow=4)
    p.wire([(238, 184), (247, 184), (247, 136), (250, 136)], color=INK, end_arrow=4, label="STEP/DIR", lpos=(302, 146))
    p.wire([(285, 142), (285, 150)], color=INK, end_arrow=4)
    p.wire([(366, 176), (366, 166)], color=INK, end_arrow=4, label="шина", lpos=(376, 171))
    p.wire([(320, 165), (330, 165)], color=GRAY, lw=0.5, dash=True)
    p.text(296, 182, 34, 5, "рука на каретке", size=6, color=GRAY)

    legend(p, 14, 40, [(RED, "питание 14,8 В", False), (ORG, "питание 5 и 7,4 В", False),
                       (BLUE, "данные (Wi-Fi, MQTT)", False), (INK, "сигналы управления", False)])
    note(p, 12, 100, 112, 42,
         "Этапы (каждый уже работает)\n"
         "1. Тележка едет вдоль ряда, стоит у меток,\n"
         "    снимает кусты камерой — обход и осмотр.\n"
         "2. Подъёмник: снимки по высоте куста,\n"
         "    полив на нужной высоте.\n"
         "3. Рука: опыление, затем захват\n"
         "    (сначала клубника — видно по цвету).", size=7)
    note(p, 148, 50, 90, 36,
         "Как работает\n"
         "• Решает сервер LENA, робот исполняет.\n"
         "• Без карты и лидара: ряд — рельсы,\n"
         "   место — метка ArUco на стойке.\n"
         "• Без связи 15 с — стоп, как у головы.\n"
         "• E-stop размыкает питание напрямую.", size=6.8)
    return p


if __name__ == "__main__":
    tpl, out = sys.argv[1], sys.argv[2]
    v.save(out, [sheet_structure(), sheet_power(), sheet_head_el(), sheet_frame(), sheet_head_mech(), sheet_future()], tpl,
           "Робот LENA — схемы")
    print(out)

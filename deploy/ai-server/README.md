# AI-сервер AgroPilot (Xeon + Tesla V100 16 ГБ)

Сервер даёт теплице «большой мозг»: локальную языковую модель Qwen3.5‑9B, которая
отвечает в чате, разбирает фото растений и пишет ежедневный отчёт. Интернет не нужен.

Сервер **не работает круглосуточно**: контроллер теплицы будит его по сети
(Wake‑on‑LAN), когда есть избыток солнечной энергии или накопились задачи, и
выключает после работы. Так сервер тратит около 0,2–0,3 кВт·ч в сутки вместо 2–3.

## Что где работает

```
Контроллер теплицы (24/7)               AI-сервер (просыпается по команде)
┌──────────────────────────┐   LAN    ┌─────────────────────────────────┐
│ AgroPilot                │ ───────► │ llama-server :8080  (Qwen3.5-9B) │
│  - будит сервер (WoL)    │          │ agropilot-agent :8099            │
│  - очередь фото/вопросов │ ◄─────── │  - /status, /shutdown            │
│  - выключает сервер      │          │  - ограничение мощности GPU      │
└──────────────────────────┘          └─────────────────────────────────┘
```

## 1. Система и драйвер

Ubuntu Server 22.04 или 24.04.

NVIDIA прекращает поддержку Volta (V100) после драйверов серии 580, поэтому ставим именно её
и запрещаем автоматическое обновление на более новую:

```bash
ubuntu-drivers list                     # посмотреть, какие пакеты 580 доступны в вашей версии
sudo apt install -y nvidia-driver-580-server nvidia-utils-580-server   # или nvidia-driver-580
sudo apt-mark hold nvidia-driver-580-server nvidia-utils-580-server
sudo reboot
nvidia-smi          # должна появиться Tesla V100
```

CUDA Toolkit нужен версии **12.x** (не 13 — в CUDA 13 Volta уже не поддерживается).
Установите его с сайта NVIDIA для вашей версии Ubuntu и тоже закрепите версию.

## 2. Сборка llama.cpp под V100

Готовые сборки (и свежие версии Ollama) больше не содержат кода для V100, поэтому собираем сами
с флагом архитектуры Volta — `70`:

```bash
sudo apt install -y build-essential cmake git libcurl4-openssl-dev
git clone https://github.com/ggml-org/llama.cpp /opt/llama.cpp
cd /opt/llama.cpp
cmake -B build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=70
cmake --build build --config Release -j 16      # 16 ядер Xeon — сборка за несколько минут
```

## 3. Модель

Рекомендуемая: **Qwen3.5‑9B**, квантование `UD-Q5_K_XL` (~6,7 ГБ). Помещается в V100 целиком
с большим запасом под контекст. Варианты из того же репозитория `unsloth/Qwen3.5-9B-GGUF`:
`UD-Q4_K_XL` (~6 ГБ, быстрее) или `Q6_K` (~7,5 ГБ, чуть точнее).

Первый запуск скачает модель (нужен интернет один раз), дальше она берётся из кеша:

```bash
/opt/llama.cpp/build/bin/llama-server \
  -hf unsloth/Qwen3.5-9B-GGUF:UD-Q5_K_XL \
  --host 0.0.0.0 --port 8080 -ngl 99 -c 16384 --jinja
```

Проверка:
```bash
curl http://localhost:8080/health                      # {"status":"ok"}
```

**Про фото.** Чтобы модель «видела» картинки, llama-server должен загрузить
мультимодальный проектор (файл `mmproj-*.gguf`). При запуске через `-hf` он скачивается
автоматически, если лежит в том же репозитории. Проверьте в логе запуска строку про mmproj/vision.
Если её нет — скачайте mmproj-файл для Qwen3.5‑9B отдельно и добавьте флаг `--mmproj путь/к/файлу.gguf`.
Если фото не нужны, поставьте в `config.yaml` контроллера `llm.local.vision: false`.

## 4. Автозапуск и агент

```bash
sudo mkdir -p /opt/agropilot-ai
sudo cp agent.py /opt/agropilot-ai/
sudo cp llama-server.service agropilot-agent.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now llama-server agropilot-agent
```

`agropilot-agent` — маленький сервис на стандартном Python. Он:
- при старте ограничивает мощность V100 (по умолчанию 150 Вт вместо 250–300 — скорость падает
  незначительно, а энергия для теплицы на ВИЭ важнее);
- отдаёт контроллеру статус (`GET /status`): готова ли модель, загрузка и температура GPU;
- по команде контроллера выключает сервер (`POST /shutdown`), защищено общим ключом.

Ключ задайте одинаковым на сервере и на контроллере:
- на сервере: `Environment=AGROPILOT_AGENT_TOKEN=...` в `agropilot-agent.service`;
- на контроллере теплицы: переменная окружения `AGROPILOT_AGENT_TOKEN` в `deploy/agropilot.service`.

## 5. Wake-on-LAN (пробуждение по сети)

1. В BIOS платы Huananzhi включите **Wake on LAN** / «Power On By PCI‑E» и отключите **ErP**
   (иначе в выключенном состоянии на сетевую карту не подаётся питание).
2. В Ubuntu разрешите WoL на сетевой карте (имя карты посмотрите командой `ip link`):
   ```bash
   sudo apt install -y ethtool
   sudo ethtool -s enp3s0 wol g
   ```
   Чтобы настройка сохранялась после перезагрузки, в netplan для этой карты добавьте `wakeonlan: true`.
3. Узнайте MAC-адрес карты (`ip link`) и впишите его в `config.yaml` контроллера:
   `ai_server.mac`. Там же укажите IP сервера.

Проверка с контроллера: выключите сервер, затем в интерфейсе AgroPilot нажмите «Разбудить AI».

## 6. Где поставить сервер

Не в теплице и не рядом: влажность 80–90 % и конденсат губят электронику. Сухое помещение,
связь с контроллером по Ethernet. V100 в версии SXM2 на переходнике имеет пассивный радиатор —
нужен вентилятор с направляющим кожухом.

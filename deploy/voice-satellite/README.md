# Спутник голосового помощника HELEN

Raspberry Pi с микрофоном и динамиком: слушает «Хелен», распознаёт речь дома (Vosk), говорит сам (Piper).

```bash
sudo sh install.sh
```

Настройка, железо, что можно сказать и что делать, если не работает, — [docs/voice/README.md](../../docs/voice/README.md).

| Файл | Что это |
|---|---|
| `satellite.py` | Спутник. `--say "текст"` — проверить динамик, `--hear` — что слышит микрофон, `--ask "вопрос"` — спросить текстом |
| `satellite.example.json` | Настройки: адрес HELEN, микрофон, модели, Whisper на AI-сервере |
| `helen-voice.service` | Служба systemd |
| `install.sh` | Установка на Raspberry Pi OS |

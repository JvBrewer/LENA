# Спутник голосового помощника LENA

Raspberry Pi с микрофоном и динамиком: слушает «Лена», распознаёт речь дома (Vosk), говорит сам (Piper).

```bash
sudo sh install.sh
```

Настройка, железо, что можно сказать и что делать, если не работает, — [docs/voice/README.md](../../docs/voice/README.md).

| Файл | Что это |
|---|---|
| `satellite.py` | Спутник. `--say "текст"` — проверить динамик, `--hear` — что слышит микрофон, `--ask "вопрос"` — спросить текстом |
| `satellite.example.json` | Настройки: адрес LENA, микрофон, модели, Whisper на AI-сервере |
| `lena-voice.service` | Служба systemd |
| `install.sh` | Установка на Raspberry Pi OS |

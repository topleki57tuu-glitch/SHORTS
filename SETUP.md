# AI Shorts Factory — Full Automation Setup

Полная цепочка: тема из очереди → LLM-сценарий → TTS → видео → загрузка на YouTube Shorts.

## 1. Установка зависимостей

```bash
pip install -r requirements.txt
```

## 2. Установка ffmpeg (нужен для moviepy)

Windows:
```powershell
winget install Gyan.FFmpeg
```
После установки перезапустить терминал. Проверка: `ffmpeg -version`.

## 3. (Опционально) ImageMagick для субтитров

Без него видео всё равно соберётся, но без текстового оверлея.
Скачать: https://imagemagick.org/script/download.php#windows

## 4. .env

Заполнить:
```
LLM_API_KEY=sk-...
LLM_PROVIDER=openai          # или anthropic
LLM_MODEL=gpt-4o-mini
SCHEDULER_INTERVAL_MINUTES=60
```

## 5. YouTube OAuth (для автопубликации)

1. https://console.cloud.google.com/ → создать проект.
2. APIs & Services → Library → включить **YouTube Data API v3**.
3. APIs & Services → Credentials → Create Credentials → **OAuth client ID** → Desktop app.
4. Скачать JSON, переименовать в `client_secret.json`, положить в корень проекта.
5. На первом upload-e откроется браузер — авторизовать. Токен сохранится в `youtube_token.pickle`.

> Квота API: бесплатно ~6 загрузок в день. Этого хватает для одного шорта в час с запасом.

## 6. Темы для генерации

Редактируй `prompts/topics_queue.yaml`. Шедулер автоматически берёт следующую неиспользованную.

## 7. Запуск

```bash
python main.py
```

Что произойдёт:
1. Скан БД → планировщик создаёт `generate` задачу с темой из очереди.
2. Pipeline: LLM скрипт → edge-tts mp3 → moviepy mp4 (1080x1920).
3. Создаётся `publish` задача → загрузка на YouTube как **private** Shorts.
4. По умолчанию приватный режим — сначала проверь результат, потом меняй `privacy: "public"` в `topics_queue.yaml` или конфиге задач.

## CLI вручную

```bash
python cli.py create generate --topic "Why ChatGPT hallucinates" --format educational
python cli.py tasks
python cli.py videos
```

## Безопасность

`.gitignore` уже исключает `.env`, `client_secret.json`, `youtube_token.pickle`, БД и логи.

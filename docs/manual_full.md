# AI Shorts Factory — Полное руководство

Версия: 2026-05-23  
Платформа: Windows 10/11 · Python 3.13/3.14 · SQLite · ffmpeg

---

## 1. Что это и для кого

**AI Shorts Factory** — автоматический конвейер для производства и публикации коротких видео на YouTube Shorts. Берёт темы из трендов, пишет сценарий, озвучивает голосом ElevenLabs, подбирает видеоряд из Pexels/Pixabay, монтирует с фоновой музыкой и SFX, рендерит, генерирует обложку, публикует, отвечает на комментарии, собирает аналитику и **сам учится** улучшать формулы хуков.

Цель: 4-6 публикаций в сутки без участия оператора, с автоматическим контролем качества и безопасности.

---

## 2. Архитектура (краткая)

```
┌─────────────────────────────────────────────────────────────┐
│                      main.py (entrypoint)                    │
│              запускает scheduler + heartbeat                 │
└──────────────────────────┬───────────────────────────────────┘
                           │
                  ┌────────▼────────┐
                  │  scheduler.py   │  ← оркестратор задач
                  │  (asyncio loop) │
                  └────────┬────────┘
                           │
   ┌───────────────────────┼───────────────────────┐
   │                       │                       │
┌──▼──────────┐    ┌───────▼────────┐    ┌─────────▼──────┐
│ Topic       │    │  Pipeline      │    │  Post-publish  │
│ Discovery   │───▶│  (видео)       │───▶│  (analytics,   │
│             │    │                │    │   comments)    │
└─────────────┘    └────────────────┘    └────────────────┘
```

**Хранилища:**
- `ai_shorts_factory.db` — SQLite, таблицы `videos`, `tasks`, `topics`
- `data/*.yaml` — обучающиеся веса (hook_perf, music_perf, retention_curves, и т.д.)
- `output/` — финальные mp4, audio, обложки
- `assets/` — фоновая музыка, SFX, шрифты, бренд
- `logs/` — pipeline.log, heartbeat.txt

---

## 3. Установка и первый запуск

### 3.1. Зависимости

- Python ≥ 3.13
- ffmpeg в PATH (`ffmpeg -version` должно работать)
- pip-пакеты: `pip install -r requirements.txt`

### 3.2. Учётные записи

Нужны:
- **OpenAI API key** (или совместимый — generator работает через `openai` SDK)
- **ElevenLabs API key** (TTS)
- **Pexels API key** (бесплатный, неограниченный для разумных rate)
- **Pixabay API key** (бесплатный, fallback)
- **YouTube** — OAuth client (`client_secret.json` из Google Cloud Console)
- **Telegram bot** (опционально, для алертов и кросс-постинга)

### 3.3. Файл `.env`

Минимальный набор:

```bash
OPENAI_API_KEY=sk-...
ELEVENLABS_API_KEY=...
PEXELS_API_KEY=...
PIXABAY_API_KEY=...
TELEGRAM_BOT_TOKEN=...           # опционально
TELEGRAM_OWNER_CHAT_ID=...       # ID для алертов
BACKUP_PASSPHRASE=...            # для шифрования секретов в бекапе
DRY_RUN_PUBLISH=0                # 1 = mock upload (для тестов)
```

### 3.4. OAuth YouTube (один раз)

```bash
python -c "from core.youtube_publisher import youtube_publisher; youtube_publisher._get_service()"
```

Откроется браузер → авторизация → создастся `youtube_token.pickle`.

### 3.5. Запуск

```bash
python main.py
```

Через 5-10 минут появится первое видео в `output/videos/`. Логи — в `logs/pipeline.log`.

---

## 4. Pipeline производства видео

Полный путь от темы до публикации:

### 4.1. Topic discovery
- `core/trends_source.py` — собирает трендовые темы из YouTube, Google Trends, Reddit, новостей.
- `core/topic_dedup.py` — отсекает темы, уже использованные за N дней.
- `core/topic_judge.py` — LLM-оценка перспективности темы (viral score, ниша).
- `core/niche_filter.py` — фильтр по нише канала (`data/niche.yaml`).
- Результат → таблица `topics` в БД + очередь `topic_queue`.

### 4.2. Script generation
- `core/generator.py` — основная LLM-пишущая логика.
- `core/hook_formulas.py` — 12+ формул для хуков (shock_stat, prediction, secret_cost, time_bomb, ...).
- `core/hook_perf.py` — бандит выбирает формулу на основе исторической производительности.
- `core/retention_curve.dangerzones_prompt_fragment` — инжектит каналу-специфичные danger zones в системный промпт.
- `core/persona.py` — голос/тон автора.
- `core/audience_persona.py` — кому пишем.
- `core/cliffhanger.py`, `core/mid_hook.py`, `core/open_loop.py` — структурные приёмы.

### 4.3. Quality gates (script)
- `core/script_quality.py` — проверяет наличие cliffhanger, mid-hook reset; при низком скоре → auto-retry с другим hook style (до 2 раз).
- `core/brand_safe.py` — отсекает unsafe контент (NSFW, политика, ненависть).
- `core/fact_check.py` — LLM-проверка фактов.
- `core/controversy_audit.py` — оценка риска.
- `core/quality_gate.py` — финальный gate.

### 4.4. TTS (озвучка)
- `core/tts_service.py` — обёртка над ElevenLabs.
- Поддержка SSML breaks для естественных пауз.
- **Three-layer защита от phantom digits / SSML leak** в alignment.
- Source-text whitelist filter — фильтрует токены, которых нет в исходнике.
- `core/voice_picker.py` — выбор голоса под персону.
- Sidecar `.words.json` с per-word timing для караоке-субтитров.

### 4.5. Visual sourcing
- `core/pexels_service.py` — основной сток.
- `core/pixabay_service.py` — fallback.
- `core/visual_keywords.py` — LLM генерирует ключевые слова для поиска; **post-filter** убирает фразы без tech-якорей (предотвращает unrelated клипы).
- `core/stock_dedup.py` — не повторяет один клип в разных видео.
- `core/stock_filter.py` — отбраковка по соотношению сторон и длительности.

### 4.6. Video composition
- `core/video_composer.py` — главный модуль монтажа (116 KB, самый большой).
- Сцены, переходы, цветокоррекция (`core/color_grade.py`), Ken Burns (`core/ken_burns.py`).
- Текстовые оверлеи: `text_reveal`, `word_burst`, `karaoke_ass`, `progress_bar`.
- Hook-визуалы: `core/visual_hook.py`, `core/thumbnail_hook.py`.
- `core/rapid_cut.py` — быстрая нарезка в начале для удержания.
- `core/pattern_interrupt.py` — визуальные сбои для retention.

### 4.7. Audio mix
- `core/audio_duck.py` — sidechain ducking фоновой музыки под голос (ffmpeg).
- `core/music_mood.py` — выбор музыки под тон сценария.
- `core/music_perf.py` — бандит для треков.
- Фильтр SFX от музыки по размеру файла (≥500 KB = музыка).
- Guard: если ducked output слишком короткий → fallback на flat-volume mix.
- `core/cut_sfx.py` — SFX-вставки на ключевых словах, режутся на границах сцен.

### 4.8. Subtitles & overlays
- `core/karaoke_ass.py` — ASS-субтитры с пословной подсветкой.
- `core/captions.py` — обычные субтитры.
- `core/citation_overlay.py` — источники для фактов.

### 4.9. Thumbnail
- `core/thumbnail.py` — генерация обложки.
- `core/thumbnail_variants.py` — несколько вариантов.
- `core/thumbnail_ab.py` — A/B-выбор.
- `core/thumbnail_hook.py` — хук-текст на обложке.

### 4.10. Audio validation
- `core/audio_validate.py` — после рендера проверяет mp4 через ffmpeg:
  - silent-track detection (RMS < threshold)
  - music presence (energy в music band)
  - длительность совпадает с TTS
- Логирует warnings; опционально блокирует публикацию.

### 4.11. Publish
- `core/youtube_publisher.py` — `videos.insert` через Data API.
- `core/dry_run.py` — gate: при `DRY_RUN_PUBLISH=1` копирует файл в `output/dryrun/` и возвращает `DRYRUN-<ts>` вместо реального ID.
- `core/publish_timing.py` + `publish_timing_learner.py` — выбор оптимального времени публикации.
- `core/metadata_generator.py` — title, description, tags.
- `core/title_ab.py` — A/B варианты заголовка.

### 4.12. Post-publish
- `core/comments_bot.py` — отвечает на комментарии зрителей (с brand_safe gate перед отправкой).
- `core/auto_comment.py` — закрепляет приветственный комментарий.
- `core/lead_magnet_pin.py` — пин с lead-magnet.
- `core/series_pin.py` — пин с серией видео.
- `core/youtube_stats.py` — статистика (views, likes, comments) каждые 5 мин.
- `core/youtube_analytics.py` — retention, avg_view_pct, subs_gained.
- `core/retention_curve.py` — per-second watch-ratio → danger zones.
- `core/analytics_persist.py` — записывает в БД.

---

## 5. Системы обучения (learning loop)

| Модуль | Что учит | Где хранит |
|---|---|---|
| `hook_perf.py` | Веса для формул хуков | `data/hook_perf.yaml` |
| `retention_curve.py` | Danger zones (где зрители отваливаются) | `data/retention_curves.yaml` |
| `cta_optimizer.py` | Лучшие CTA-фразы | `data/cta_perf.yaml` |
| `music_perf.py` | Лучшие треки для retention | `data/music_perf.yaml` |
| `broll_perf.py` | Лучшие категории B-roll | `data/broll_perf.yaml` |
| `transitions.py` | Лучшие переходы | `data/transitions.yaml` |
| `ken_burns.py` | Лучшие motion-стили | `data/ken_burns.yaml` |
| `title_perf.py` | Лучшие шаблоны заголовков | `data/title_perf.yaml` |
| `viral_templates.py` | Шаблоны вирусных сценариев | `data/viral_templates.yaml` |
| `ab_hook_length.py` | Оптимальная длина хука | `data/ab_hook_length.yaml` |
| `comment_bait.py` | Триггеры комментариев | `data/comment_bait.yaml` |
| `publish_timing_learner.py` | Время публикации | `data/publish_timing.yaml` |
| `topic_performance.py` | Веса категорий тем | `data/topic_performance.yaml` |

**Все weights обновляются** через `scheduler.py` периодически (раз в N часов).

### Cold-start режимы

На молодом канале (без subs) бандиты переключаются в cold-start scoring:
- `hook_perf`: 0.7·retention + 0.3·views_norm (вместо 0.4·retention + 0.6·sub_rate)
- `retention_curve`: при отсутствии видео ≥100 views — берёт топ-N лучших по views с порогом до 1

Аудит: `python scripts/retention_audit.py`

---

## 6. Resilience (устойчивость)

### Circuit breakers
- `core/circuit_breaker.py` — sliding window, после N сбоев за окно — open state на cooldown.
- Применяется в: `youtube_stats`, `youtube_publisher`, `pexels_service`, `comments_bot.fetch`, `comments_bot.post_reply`, `tts_service`.
- При open state — short-circuit: возврат cached/skip, логирование подавляется (rate-limited warnings).

### Network retry
- `core/net_resilience.py` — `with_retry()` обёртка с exponential backoff для всех внешних API.

### Heartbeat + watchdog
- `core/heartbeat.py` — пишет `logs/heartbeat.txt` каждые 30 сек.
- `scripts/watchdog.ps1` — мониторит heartbeat; если устарел > 5 мин — рестартит `python main.py`.

### Zombie cleanup
- При старте `pipeline.py` сбрасывает зависшие видео в статус COMPLETED.
- `scripts/zombie_videos.py` — ручной запуск с флагами `--reset-stale`, `--orphan-tasks`.

### Smart retry
- `core/smart_retry.py` — retry задач из таблицы `tasks` с экспоненциальной задержкой и max attempts.

---

## 7. Мониторинг

### `scripts/system_check.py`
Daily health-check, 9 probes:
- heartbeat freshness
- zombie videos
- music/sfx separation (≥500 KB)
- LICENSES.md полнота
- schema drift (models.py ↔ live DB)
- throughput за 24h (target 4-6)
- step_timer свежесть
- log errors за 24h
- disk usage

Флаги: `--alert` (TG алерт на FAIL), `--alert-on-warn`.

### `scripts/retention_audit.py`
Operator-facing отчёт о learning loop:
- Analytics coverage (% видео с retention данными)
- Hook bandit top-5 с режимом (cold_start vs steady_state)
- Danger zones

### `scripts/perf_audit.py`
Performance audit:
- Throughput, render times
- Music mixing статистика
- Step-timer slowest stages
- Disk usage

### `scripts/render_reports.py`
JSON-отчёты per-video (что произошло во время рендера).

### `scripts/show_video.py <id>`
Полная картинка по конкретному видео:
- DB row
- Render report
- On-disk артефакты
- Pexels клипы

### Web-интерфейс (Дашборд)

Интерактивная веб-панель управления (Дашборд) на FastAPI и Vanilla CSS позволяет отслеживать работу конвейера в реальном времени.

Запуск дашборда:
```bash
python dashboard.py
# или через батник в корневом каталоге:
Dashboard.bat
```
Дашборд доступен по адресу: [http://127.0.0.1:8765](http://127.0.0.1:8765).

#### Главная страница дашборда
Отображает общую статистику канала, включая статусы видео, просмотры, лайки, очередь задач и трендовых тем.

![Главная страница дашборда](screenshots/dashboard_main.png)

#### Страница детальной информации о видео
Показывает подробный отчет о рендеринге, текст сценария, примененные формулы хуков и кривую удержания зрителей (Retention Curve).

![Детальная страница видео](screenshots/video_detail.png)

### `core/ops_dashboard.py` + Telegram admin
Кнопочное меню в Telegram для оператора (`core/telegram_admin.py`).

### Telegram alerts
- `core/health_alert.py` — отправляет в `TELEGRAM_OWNER_CHAT_ID` при изменении состояния (throttled per HEALTH_REPEAT_HOURS).
- `system_check.py --alert` — one-shot алерт по результатам daily check.

---

## 8. Безопасность данных (backup)

### `core/backup.py`
- Ежедневный snapshot `data/.backup/YYYY-MM-DD/`:
  - все `data/*.yaml`
  - SQLite БД (через `.backup`-команду)
  - **encrypted secrets bundle**: `.env`, `client_secret.json`, `youtube_token.pickle` через Fernet с passphrase
  - Off-machine sync на `BACKUP_OFFSITE_PATH` (USB / OneDrive / network share)
- Retention: `BACKUP_RETENTION_DAYS` дней (default 14).

### `scripts/restore_backup.py`
Восстановление на свежую машину:
```bash
python scripts/restore_backup.py --date 2026-05-23 --passphrase mysecret
# --force-db   перезаписать существующую БД
# --source     путь к offsite-backup
```

### `scripts/db_schema_check.py`
Сравнивает `core/models.py` со схемой live БД. Exit 1 при drift.

Daily check вызывает это автоматически.

---

## 9. Эксперименты и A/B тестирование

### Dry-run mode
```bash
python scripts/dry_run.py on        # включить
python scripts/dry_run.py off       # выключить  
python scripts/dry_run.py status    # текущее состояние
```

Гейтит **только** YouTube upload — TTS, рендер, brand_safe, fact_check выполняются как обычно. Файл копируется в `output/dryrun/`, external_id = `DRYRUN-<unix_ts>`.

Перерестарт pipeline не требуется — `is_dry_run()` читает settings live.

### A/B-тесты внутри pipeline
- `core/hook_duel.py` — два варианта хука, выбор по judge
- `core/title_ab.py` — два заголовка
- `core/thumbnail_ab.py` — две обложки
- `core/ab_hook_length.py` — длина хука (короткий vs длинный)
- `core/experiments.py` — кастомные эксперименты

---

## 10. Командная строка (полный список scripts)

### Daily ops
| Скрипт | Что делает |
|---|---|
| `system_check.py [--alert] [--alert-on-warn]` | Полный health check |
| `retention_audit.py [--json]` | Аудит learning loop |
| `perf_audit.py` | Производительность |
| `render_reports.py` | Per-video JSON отчёты |
| `show_video.py <id>` | Полная картинка по видео |
| `tasks_status.py` | Статус задач в БД |
| `status_dump.py` | Дамп текущего состояния |

### Cleanup / fixes
| Скрипт | Что делает |
|---|---|
| `zombie_videos.py [--reset-stale] [--orphan-tasks]` | Чистка зависших |
| `cleanup_published.py [--grace-days N]` | Чистка артефактов опубликованных |
| `fix_stuck_publish.py` | Размораживает зависшую публикацию |
| `requeue_publish.py <id>` | Поставить в очередь публикации |
| `fix_ssml_in_sidecars.py` | Чистка SSML утечек в .words.json |
| `finalize_music.py` | Замикширование музыки в готовое видео |
| `change_privacy.py <video_id> <privacy>` | Поменять приватность |
| `set_channel_public.py` | Сделать весь канал public |

### Аудит / диагностика
| Скрипт | Что делает |
|---|---|
| `audit_audio_all.py` | Аудит аудио всех опубликованных |
| `audit_published.py` | Аудит метаданных опубликованных |
| `qa_audit.py` | QA-проверка контента |
| `check_analytics.py` | Проверка покрытия аналитики |
| `check_ssml_leak.py` | Поиск SSML утечек |
| `probe_videos_audio.py <id1> <id2>` | Детальный анализ аудио |
| `verify_licenses.py` | Проверка LICENSES.md |
| `refresh_licenses.py` | Обновить LICENSES.md по assets/ |

### Тесты / smoke
| Скрипт | Что делает |
|---|---|
| `smoke_pipeline.py` | Smoke-тест полного pipeline |
| `smoke_card.py` | Smoke code-card |
| `smoke_filter.py` | Smoke фильтров |
| `smoke_typewriter.py` | Smoke typewriter оверлея |
| `test_analytics_persist.py` | Smoke analytics persistence |
| `test_pexels_variants.py` | Smoke Pexels вариантов |
| `test_topic_dedup.py` | Smoke topic dedup |
| `profile_run.py` | Профилирование |

### Настройка / админка
| Скрипт | Что делает |
|---|---|
| `set_niche.py <niche>` | Сменить нишу канала |
| `generate_branding.py` | Сгенерировать брендинг (logo, watermark) |
| `listen_voice.py` | Превью голоса ElevenLabs |
| `dry_run.py {on,off,status}` | Dry-run toggle |
| `db_schema_check.py [--history N]` | Schema drift |
| `install_hooks.py [--check]` | Установить git pre-commit |
| `install_autostart.ps1` | Автостарт в Windows Task Scheduler |
| `autostart.bat` | Запускалка для Task Scheduler |
| `watchdog.ps1` | Watchdog рестартер |

### Backup
| Скрипт | Что делает |
|---|---|
| `restore_backup.py --date YYYY-MM-DD` | Восстановление |
| `health_snapshot.py` | Snapshot текущего состояния |

### Comments / engagement
| Скрипт | Что делает |
|---|---|
| `reply_to.py <video_id>` | Ручной ответ на комментарии |
| `translate_top.py` | Перевод топовых видео |

---

## 11. Конфигурация

### Основное (`config.py` → `settings`)

| Setting | По умолчанию | Описание |
|---|---|---|
| `OPENAI_MODEL` | `gpt-4o-mini` | Модель LLM |
| `TTS_VOICE_ID` | (ElevenLabs) | ID голоса |
| `VIDEO_DURATION_TARGET` | `45` | Целевая длительность сек |
| `VIDEO_DURATION_MAX` | `60` | Максимум сек |
| `PUBLISH_PRIVACY` | `public` | `private` / `unlisted` / `public` |
| `VIDEOS_PER_DAY_TARGET` | `5` | Целевой throughput |
| `RETENTION_AUTOFIX_ENABLED` | `True` | Инжект danger zones в промпт |
| `SCRIPT_QUALITY_AUTO_RETRY` | `True` | Auto-retry слабых сценариев |
| `AUDIO_VALIDATE_BLOCK` | `False` | Блокировать публикацию при провале аудиовалидации |
| `BACKUP_ENABLED` | `True` | Ежедневный backup |
| `BACKUP_RETENTION_DAYS` | `14` | Хранить дней |
| `BACKUP_OFFSITE_PATH` | `""` | Куда дублировать (USB/cloud) |
| `BACKUP_PASSPHRASE` | `""` | Фраза шифрования секретов |
| `DRY_RUN_PUBLISH` | `False` | Mock YouTube upload |
| `HEARTBEAT_INTERVAL_S` | `30` | Период heartbeat |
| `HEALTH_REPEAT_HOURS` | `12` | Throttle для алертов |
| `TELEGRAM_OWNER_CHAT_ID` | `""` | Куда алерты |

### Файлы `data/`

- `niche.yaml` — текущая ниша канала
- `hook_perf.yaml` — веса формул хуков
- `retention_curves.yaml` — кэш кривых retention
- `cost_log.yaml` — учёт API расходов (LLM, TTS, Pexels)
- `step_timings.yaml` — таймеры стадий pipeline
- `health_state.yaml` — состояние health-чекера
- `published_index.yaml` — индекс опубликованного
- `topic_dedup.yaml` — история использованных тем
- `news_seen.yaml` — увиденные новости
- `series.yaml` — серии видео
- `*_perf.yaml` — веса бандитов (music, broll, transitions, и т.д.)

---

## 12. Quality gates (всё, что фильтрует контент)

| Gate | Где | Что проверяет |
|---|---|---|
| `brand_safe` | `core/brand_safe.py` | NSFW / политика / насилие / ненависть |
| `fact_check` | `core/fact_check.py` | LLM проверка фактов в сценарии |
| `controversy_audit` | `core/controversy_audit.py` | Риск контроверсии |
| `script_quality` | `core/script_quality.py` | Cliffhanger, mid-hook reset |
| `quality_gate` | `core/quality_gate.py` | Финальная агрегированная проверка |
| `audio_validate` | `core/audio_validate.py` | Silent track, music presence |
| `niche_filter` | `core/niche_filter.py` | В нише канала |
| `topic_dedup` | `core/topic_dedup.py` | Не повторение тем |
| `visual_keywords` post-filter | `core/visual_keywords.py` | Tech-anchors в ключевых словах |
| `stock_filter` | `core/stock_filter.py` | Aspect ratio / длительность клипов |
| `stock_dedup` | `core/stock_dedup.py` | Не повторение клипов |

---

## 13. Troubleshooting

### Pipeline стоит / не публикует
1. `python scripts/system_check.py` — что красное?
2. Проверь heartbeat: `Get-Content logs/heartbeat.txt`
3. Зомби-видео: `python scripts/zombie_videos.py --reset-stale`
4. Стек pipeline.log: `Get-Content logs/pipeline.log -Tail 100`

### Нет фоновой музыки
1. `python scripts/probe_videos_audio.py <id>`
2. Проверь ducked файл в `output/audio/<id>_ducked.wav`
3. Если короткий — есть fallback на flat-volume mix (см. video_composer.py L1045+)

### SSML утечки или phantom digits в TTS
1. Проверь `.words.json` sidecar в `output/audio/`
2. Запусти `python scripts/check_ssml_leak.py`
3. Чистка: `python scripts/fix_ssml_in_sidecars.py`

### Telegram bot 409 Conflict
- Запущено несколько instance с одним токеном. Останови дубликаты.
- Защита: hard backoff + rate-limited warnings.

### "Pipeline stuck on video N"
- `python scripts/show_video.py N` — что именно зависло
- `python scripts/fix_stuck_publish.py` — размораживает publish-стадию
- `python scripts/requeue_publish.py N` — заново в очередь

### Schema drift detected
```bash
python scripts/db_schema_check.py --history 20
```
Покажет какая колонка не появилась в live DB. Обычно это значит — забыли добавить в `core/db._lightweight_migrations`.

### Quota exhausted (YouTube)
- Circuit breaker откроется автоматически.
- `data/cost_log.yaml` покажет потребление.
- Reset квоты в Google Cloud Console.

### Disk full
- `python scripts/cleanup_published.py --grace-days 7` — почистить старое
- `core/disk_hygiene.py` запускается автоматически по расписанию

---

## 14. Development workflow

### Тесты
```bash
python -m pytest tests/ -q                 # 1100+ тестов
python -m pytest tests/test_hook_perf.py   # один файл
python -m pytest -k "dry_run"              # по имени
```

### Pre-commit hook
```bash
python scripts/install_hooks.py            # установить
python scripts/install_hooks.py --check    # проверить (для CI)
```

Hook запускает:
1. `verify_licenses.py` — целостность LICENSES.md
2. Подмножество invariant-тестов (быстрые)

Skip: `git commit --no-verify`

### Backup перед рисковыми изменениями
```bash
python -c "from core.backup import run_daily_backup; run_daily_backup()"
```

### Добавление нового model field
1. Добавить колонку в `core/models.py`
2. Добавить запись в `core/db._lightweight_migrations`
3. `python scripts/db_schema_check.py` должен показать OK
4. Запустить main.py — миграция применится автоматически
5. В audit table `schema_migrations` появится запись

### Coding conventions
- Используй `core/logger.py` (loguru), не `print` или `logging`
- Sessions: `with db.get_session() as s:` (контекст-менеджер)
- Settings: `from config import settings`
- Внешние API всегда через `core.net_resilience.with_retry()`
- Тесты для всего нового кода (см. `tests/test_*.py`)

---

## 15. Расходы (cost tracking)

`core/cost_tracker.py` записывает каждый платный вызов:
- OpenAI (LLM): per-token  
- ElevenLabs (TTS): per-character
- Pexels: бесплатно, но rate-limited
- YouTube Data API: 10000 quota/day default

Файл: `data/cost_log.yaml`

Daily summary: `python scripts/perf_audit.py` (раздел "Cost").

---

## 16. Ниши и multi-channel

### Смена ниши
```bash
python scripts/set_niche.py "machine learning tutorials"
```

### Multi-channel (предварительно)
`core/multi_channel.py` — заготовка для запуска нескольких каналов с одной кодовой базы. Полноценная поддержка не реализована — текущий код single-channel.

---

## 17. Безопасность и privacy

- Все секреты в `.env` (не коммитятся, в `.gitignore`)
- Secrets bundle в backup шифруется Fernet'ом
- `client_secret.json` и `youtube_token.pickle` тоже в `.gitignore`
- Brand safe gate отсекает unsafe контент ДО публикации **и ДО комментариев**
- Dry-run mode для безопасного тестирования

---

## 18. Контакты и поддержка

- README: `README.md`
- Русская инструкция оператора: `docs/руководство.md`
- Daily check guide: `docs/daily-check.md`
- Scripts cheat-sheet: `scripts/README.md`

---

*Версия документа: 2026-05-23. Поддерживается вручную; при крупных архитектурных изменениях обновляй этот файл.*

# Мониторинг приложения — Быстрая справка

## 🔍 Основные способы мониторинга

### 1. Логи в реальном времени (PowerShell)
```powershell
# Все события
Get-Content D:\SHORTS\logs\ai_shorts_factory.log -Wait -Tail 50

# Только важные
Get-Content D:\SHORTS\logs\ai_shorts_factory.log -Wait | Select-String "metadata|compose|publish|ERROR"

# Только новые фичи
Get-Content D:\SHORTS\logs\ai_shorts_factory.log -Wait | Select-String "title_optimizer|Subscribe CTA|viral"
```

### 2. Dashboard (веб)
```
http://127.0.0.1:8765
```

### 3. Проверка статуса
```powershell
# Heartbeat (подтверждает что работает)
Get-Content D:\SHORTS\logs\heartbeat.txt

# Активные задачи
python -c "
import sqlite3
conn = sqlite3.connect('ai_shorts_factory.db')
cursor = conn.cursor()
cursor.execute('SELECT COUNT(*) FROM tasks WHERE status IN (\"pending\", \"in_progress\")')
print(f'Активных задач: {cursor.fetchone()[0]}')
conn.close()
"

# Последнее видео
python scripts\show_video.py -1  # последнее
```

### 4. Проверка что приложение запущено
```powershell
Get-Process python | Where-Object {$_.Path -like "*Python*"}
```

## 📊 Что смотреть в логах

**Нормальная работа:**
- `Pipeline started`
- `Scheduling generation tasks`
- `bandit_feedback: refreshed`
- `hook_perf weights refreshed`

**Генерация видео (через 2-3 часа):**
- `metadata: using title_optimizer` ← новая фича!
- `Subscribe CTA: added` ← новая фича!
- `Thumbnail: viral mode` ← новая фича!
- `compose: finished`
- `publish: success`

**Проблемы:**
- `ERROR` — серьёзная ошибка
- `circuit breaker opened` — внешний API недоступен
- `FAILED` — задача провалилась

## ⏰ График работы

- **Каждые 144 минуты** — генерация нового видео
- **Каждые 6 часов** — refresh весов bandits
- **Каждые 24 часа** — competitor mining, analytics
- **Каждые 15 минут** — health check

## 🎯 Первая проверка (через 2-3 часа)

Когда будет сгенерировано первое видео:

```powershell
# Найти ID последнего видео
python -c "
import sqlite3
conn = sqlite3.connect('ai_shorts_factory.db')
cursor = conn.cursor()
cursor.execute('SELECT id FROM videos ORDER BY id DESC LIMIT 1')
print(cursor.fetchone()[0])
"

# Проверить детали
python scripts\show_video.py <ID>
```

**Что проверить:**
- ✅ Title содержит числа/эмодзи (emotional triggers)
- ✅ Thumbnail яркий с эмодзи
- ✅ Видео заканчивается Subscribe CTA
- ✅ Первая сцена короткая (1.5s для быстрого cut)

## 📈 Недельная проверка (день 7)

```powershell
python scripts\perf_audit.py
```

**Ожидаемые улучшения:**
- CTR: 2.5% → 3.5-4%
- Avg views: 306 → 400+
- Subs/video: 1.0 → 1.5+

## 🛑 Как остановить

```powershell
Stop-Process -Name python -Force
```

## 🚀 Как перезапустить

```powershell
cd D:\SHORTS
python main.py
```

---

**Текущий статус:** Приложение работает! Ждите первое видео через 2-3 часа.

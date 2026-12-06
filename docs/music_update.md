# Обновление фоновой музыки одной кнопкой

## Самый простой способ

1. Скопируй новые фоновые треки в папку:

```text
assets/music_incoming/
```

2. Дважды кликни файл:

```text
scripts/update_music.bat
```

Готово. Скрипт сам:

- перенесёт треки в `assets/music/`
- аккуратно переименует файлы
- обновит `assets/LICENSES.md`
- проверит лицензии
- проверит, что файлы в `assets/music/` больше 500 KB и не будут считаться SFX

## Через терминал

```powershell
python scripts/update_music.py
```

Предпросмотр без изменений:

```powershell
python scripts/update_music.py --dry-run
```

## Через Telegram

В админ-чате:

```text
/music_update
```

Предпросмотр:

```text
/music_update dry
```

## Важно

- Музыка должна быть royalty-free / с правами на использование.
- Поддерживаемые форматы: `.mp3`, `.wav`, `.m4a`, `.ogg`.
- Файл меньше 500 KB считается подозрительным для фоновой музыки — скорее всего это SFX.
- Если источник не Pixabay, после обновления открой `assets/LICENSES.md` и поправь Source URL / License вручную.

## Проверить, что всё хорошо

```powershell
python scripts/system_check.py
```

В строках `music_sfx_separation` и `licenses` должно быть `OK`.

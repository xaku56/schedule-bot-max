# Паспорт проекта: schedule-bot-max

## Суть проекта
Бот учебного расписания для мессенджера МАКС, работающий в личных и групповых чатах. Предназначен для студентов и преподавателей: загружает основное расписание (PDF по 1–4 курсам) и ежедневные замены (DOCX) с публичного Яндекс.Диска, а также объявления с сайта учебного заведения. Позволяет смотреть расписание на день/дату/неделю с учётом числителя и знаменателя, получать автоотправку замен на завтра и подписываться на персональный `.ics`-календарь.

## Стек технологий
- **Язык и рантайм:** Python 3.12 / 3.13 (основная логика на стандартной библиотеке: `sqlite3`, `http.client`, `http.server`, `urllib`, `zoneinfo`, `zipfile`, `html.parser`, `unittest`).
- **Зависимости (`requirements.txt`):**
  - `pdfplumber==0.11.10` — извлечение таблиц расписания из PDF.
  - `defusedxml==0.7.1` — безопасный разбор `word/document.xml` из DOCX-файлов замен.
  - `tzdata==2026.5` — данные часовых поясов для `zoneinfo` (в т.ч. на Windows).
- **Инструменты разработки (`requirements-dev.txt`):** `ruff==0.16.10`, `bandit==1.9.4`, `pip-audit==2.10.1`.
- **CI и конфиги линтеров:** `.github/` и `pyproject.toml`/`ruff.toml` отсутствуют (используются настройки `ruff` по умолчанию).

## Команды
### Windows (PowerShell 5.1)
- Установка окружения *(не проверялось в песочнице)*:
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
  Copy-Item .env.example .env
  ```
- Запуск бота / справка / регистрация вебхука *(не проверялось в песочнице)*:
  ```powershell
  .\.venv\Scripts\python.exe main.py
  .\.venv\Scripts\python.exe main.py --help
  .\.venv\Scripts\python.exe main.py --register-webhook
  ```
- Тесты *(не проверялось в песочнице: текущий `.venv` создан `uv` и ссылается на отсутствующий временный Python)*:
  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```
- Линт и форматирование *(проверено: проходит)*:
  ```powershell
  .\.venv\Scripts\ruff.exe check app tests main.py
  .\.venv\Scripts\ruff.exe format --check app tests main.py
  ```

### Linux (Debian 13)
- Установка и запуск *(не проверялось в песочнице)*:
  ```sh
  python3 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
  .venv/bin/python main.py
  .venv/bin/python main.py --register-webhook
  ```

## Структура каталогов
```text
schedule-bot-max/
├── main.py                      # CLI-точка входа (запуск бота и --register-webhook)
├── requirements.txt             # Продакшен-зависимости
├── requirements-dev.txt         # Dev-зависимости (ruff, bandit, pip-audit)
├── .env.example                 # Шаблон переменных окружения
├── README.md                    # Инструкция по запуску, вебхуку, systemd и проверкам
├── app/
│   ├── config.py                # Загрузка .env и строгая валидация Config
│   ├── logging_config.py        # Логирование в stdout и data/logs/bot.log с редакцией токенов
│   ├── max_api.py               # HTTPS-клиент API МАКС (platform-api2.max.ru) и пагинация
│   ├── max_bot.py               # Логика команд/меню, обработчики событий и главный цикл run()
│   ├── webhook.py               # Loopback HTTP-приёмник /max/webhook и SQLite-очередь
│   ├── yandex_disk.py           # Клиент публичного API Яндекс.Диска (список и скачивание)
│   ├── pdf_parser.py            # Парсинг PDF-таблиц расписания (pdfplumber)
│   ├── schedule_service.py      # Выбор комплекта PDF на семестр, кэш и расчёт недели
│   ├── replacement_service.py   # Парсинг DOCX-замен (таблицы, УП, переносы кабинетов)
│   ├── teacher_schedule.py      # Построение расписания преподавателя и нормализация ФИО
│   ├── schedule_calculator.py   # Единая точка расчёта расписания для группы или преподавателя
│   ├── schedule_formatter.py    # HTML-форматирование сообщений расписания
│   ├── calendar_service.py      # Генерация .ics (RFC 5545) и loopback HTTP /calendar/*
│   ├── autopost.py              # Автоотправка расписания на завтра и объявлений сайта
│   ├── announcement_service.py  # Парсинг объявлений с сайта (HTMLParser)
│   └── storage.py               # SQLite-хранилище, миграции и JSON-кэш расписания
└── tests/
    ├── test_core.py             # Конфиг, PDF-парсер, расчёт расписания, преподаватели
    ├── test_documents.py        # Парсинг DOCX-замен и документов
    ├── test_repository.py       # Storage и ScheduleRepository
    ├── test_max.py              # Логика MaxBot, меню и форматирование
    ├── test_webhook.py          # Приёмник вебхука и очередь max_webhook_inbox
    ├── test_calendar.py         # Генерация .ics и HTTP-сервер календаря
    ├── test_autopost.py         # Автоотправка замен и дедупликация
    ├── test_announcements.py    # Парсинг и рассылка объявлений
    ├── test_runtime.py          # Валидация вебхука и цикл run()
    └── fixtures/                # Тестовые JSON-фикстуры расписания
```

## Архитектура / как работает
1. **Запуск:** `main.py` загружает `Config.from_env()`, настраивает логирование и вызывает `app.max_bot.run(config)`. На старте загружается/обновляется кэш расписания с Яндекс.Диска, проверяется соответствие семестра `expected_semester`, регистрируются команды в МАКС и при необходимости стартуют фоновые loopback HTTP-серверы: `CalendarService` (`127.0.0.1:CALENDAR_PORT`) и `Webhook` (`127.0.0.1:MAX_WEBHOOK_PORT`).
2. **Обработка событий:** если заданы `MAX_WEBHOOK_URL` и `MAX_WEBHOOK_SECRET`, входящие POST-запросы от reverse proxy пишутся в таблицу `max_webhook_inbox` до ответа `200 OK` и обрабатываются воркером последовательно; иначе используется long polling (`MaxAPI.updates`).
3. **Фоновые задачи в цикле `run()`:** обновление PDF-расписания раз в `SCHEDULE_REFRESH_MINUTES`; при `AUTOPOST_ENABLED=true` раз в `REPLACEMENT_CHECK_MINUTES` проверяются DOCX-замены на завтра (кроме воскресенья) и объявления на сайте `ANNOUNCEMENT_URL`.
4. **Хранилище (`DATA_DIR`):**
   - `bot.sqlite3`: таблицы `bindings`, `sent_autoposts`, `calendar_subscriptions`, `calendar_preferences`, `calendar_days`, `site_announcement`, `sent_announcements`, `max_webhook_inbox`.
   - `schedule_cache.json`: кэш распарсенных PDF-расписаний.
   - `logs/bot.log`: ротируемый лог (5 МБ, 3 копии).
5. **Внешние API:** МАКС (`https://platform-api2.max.ru`), публичный API Яндекс.Диска (`https://cloud-api.yandex.net/v1/disk/public/resources`), сайт объявлений (`ANNOUNCEMENT_URL`).

## Конфигурация
Переменные из `.env.example` (загружаются в `app/config.py`, причём переменные окружения процесса имеют приоритет над `.env`):
- `MAX_BOT_TOKEN` — токен бота МАКС (обязателен).
- `SCHEDULE_YANDEX_URL` — публичная ссылка на папку Яндекс.Диска с PDF основного расписания.
- `REPLACEMENTS_YANDEX_URL` — публичная ссылка на папку Яндекс.Диска с DOCX-заменами.
- `BOT_TIMEZONE` — часовой пояс IANA (по умолчанию `Europe/Saratov`).
- `NUMERATOR_WEEK_START` — дата понедельника недели-числителя в формате `YYYY-MM-DD` (обязательна).
- `SCHEDULE_REFRESH_MINUTES` — интервал обновления PDF-расписания в минутах (минимум 5, по умолчанию 60).
- `LOG_LEVEL` — уровень логирования (`INFO`, `DEBUG` и т.д.).
- `DATA_DIR` — каталог для SQLite, кэша и логов (по умолчанию `data`).
- `CALENDAR_PUBLIC_URL` — публичный HTTPS origin для `.ics`-подписок; пустое значение отключает HTTP-сервер календаря.
- `CALENDAR_PORT` — локальный порт сервера календаря (по умолчанию `8765`).
- `AUTOPOST_ENABLED` — глобальный переключатель автоотправки (`true`/`false`).
- `REPLACEMENT_CHECK_MINUTES` — интервал проверки замен и объявлений в минутах (минимум 1, по умолчанию 10).
- `ANNOUNCEMENT_URL` — URL сайта для парсинга объявлений (по умолчанию `https://sask64.gosuslugi.ru/`).
- `MAX_WEBHOOK_URL` — публичный HTTPS URL вебхука строго с путём `/max/webhook` и без порта; пустое значение включает long polling.
- `MAX_WEBHOOK_SECRET` — секрет заголовка `X-Max-Bot-Api-Secret` (5–256 символов `[a-zA-Z0-9_-]`, обязателен при заданном `MAX_WEBHOOK_URL`).
- `MAX_WEBHOOK_PORT` — локальный порт приёмника вебхука (по умолчанию `8766`).
- *(Опционально в коде `app/config.py`)* `ANNOUNCEMENT_IGNORED_TITLES` — список заголовков объявлений через запятую, которые игнорируются.

## Соглашения и правила для агентов
- **Зависимости:** не добавлять внешние фреймворки без явной необходимости; проект намеренно держится на stdlib + 3 пакетах из `requirements.txt`.
- **Стиль и проверки:** перед завершением изменений запускать `unittest`, `ruff check app tests main.py` и `ruff format --check app tests main.py`. Тесты должны быть изолированы от сети (используется `unittest.mock`).
- **Секреты и игнорируемые файлы:** никогда не читать, не логировать и не коммитить `.env`, `data/`, `.venv/`, `.ruff_cache/`. Поля секретов в `Config` помечены `repr=False`, исключения форматируются через `safe_traceback` без текста исключений и локальных переменных.
- **Подводные камни:**
  - `NUMERATOR_WEEK_START` обязан быть понедельником, а вычисляемый `expected_semester` должен совпадать с семестром PDF на Яндекс.Диске, иначе бот завершится с ошибкой при старте.
  - `MAX_WEBHOOK_PORT` и `CALENDAR_PORT` не должны совпадать, если включены оба сервиса.
  - При изменении формата парсинга PDF или структуры кэша нужно увеличивать `PARSER_VERSION` (`app/pdf_parser.py`) или `CACHE_SCHEMA_VERSION` (`app/schedule_service.py`).
  - Изменения схемы SQLite оформляются с обратной совместимостью в `Storage._migrate_database()`.
  - Все исходящие URL проходят проверку на схему `https` (в т.ч. после редиректов); вызов `urlopen` в `app/yandex_disk.py` намеренно помечен `# nosec B310` для `bandit`.

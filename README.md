# Бот учебного расписания для МАКС

Бот для личных и групповых чатов. Бот загружает основное расписание из PDF и замены из DOCX на публичном Яндекс.Диске. Выбранная группа или преподаватель сохраняется в SQLite.

## Меню и команды

Откройте меню через `/start` или `/menu`. Группу можно выбрать по курсу, а преподавателя — из списка с переходом между страницами. Через кнопки доступны просмотр на дату, разовый выбор другого расписания, календарь и управление автоотправкой.

Кнопки обновляют текущее сообщение. Длинное расписание можно листать кнопками «Назад» и «Далее». Если запросить личную ссылку календаря из группы, бот пришлёт ссылку в личный чат.

Для ввода вручную также доступны команды из таблицы.

| Команда | Действие |
| --- | --- |
| `/start`, `/menu` | Открыть меню |
| `/group` | Посмотреть список групп |
| `/group 11 АРХ` | Выбрать группу |
| `/teacher Иванов` | Найти преподавателя по фамилии, при совпадениях уточнить инициалы |
| `/today`, `/tomorrow` | Показать расписание с заменами |
| `/date 12.10.2026` | Показать расписание на указанную дату с заменами |
| `/week` | Сравнить базовое расписание на числитель и знаменатель |
| `/preview 12.10.2026 group 11 АРХ` | Разово посмотреть другую группу на дату |
| `/preview 12.10.2026 teacher Иванов` | Разово посмотреть преподавателя на дату |
| `/calendar`, `/calendar link` | Открыть меню календаря или получить личную ссылку |
| `/autopost`, `/autopost on`, `/autopost off` | Посмотреть или изменить состояние автоотправки |

Если файла замен на нужный день ещё нет, бот показывает базовое расписание и сообщает об этом.

## Локальный запуск

Понадобятся Python 3.12 или 3.13 и токен тестового бота. Токен выдаёт платформа «МАКС для бизнеса» после модерации. [Создание бота](https://dev.max.ru/help/chatbots)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Задайте `MAX_BOT_TOKEN` в локальном `.env`. `NUMERATOR_WEEK_START` должен быть понедельником недели-числителя в семестре загруженных PDF. В примере указана дата для первого семестра 2026/27. `.env` и папка `data` исключены из Git.

```powershell
.\.venv\Scripts\python.exe main.py
```

Оставьте `MAX_WEBHOOK_URL` и `MAX_WEBHOOK_SECRET` пустыми для тестирования через long polling. Используйте один экземпляр бота на токен. [Получение обновлений](https://dev.max.ru/docs-api/methods/GET/updates)

## Групповые чаты и автоотправка

В «МАКС для бизнеса» разрешите добавление бота в группы. Назначьте его администратором с правами `read_all_messages` и `write`. Выбор расписания и настройка автоотправки общие для участников группы. В группе пользуйтесь кнопками бота или командами с `/`. [Права бота в группах](https://dev.max.ru/docs/chatbots/bots-coding/prepare/#prava-dostupa)

Автоотправка включается отдельно в каждом чате. Бот ждёт файл замен на завтра, пропускает воскресенье и повторяет отправку только при изменении расписания выбранной группы или преподавателя. Частоту проверок задаёт `REPLACEMENT_CHECK_MINUTES`, глобальный переключатель — `AUTOPOST_ENABLED`.

## Календарь

Укажите публичный HTTPS-адрес в `CALENDAR_PUBLIC_URL` и направьте маршрут `/calendar/*` через reverse proxy на `127.0.0.1:8765`. Локальный порт задаётся через `CALENDAR_PORT`. Отключите запись полных путей этого маршрута в access-логах, поскольку путь содержит токен подписки.

Пункт «Календарь» выдаёт персональную ссылку `.ics` на выбранное расписание. При запросе из группы бот отправляет ссылку в личный диалог, который пользователь уже открыл с ботом. Добавьте адрес в календарное приложение как подписку по URL. В меню доступны полный и короткий форматы и отзыв личных ссылок.


## Подготовка Debian 13 без токена

Штатный Python 3.13 подходит проекту. Установите Git и модуль виртуальных окружений:

```sh
sudo apt update
sudo apt install git python3-venv
```

Разместите копию репозитория в `/opt/schedule-bot-max`. Для приватного репозитория подойдёт SSH deploy key с доступом на чтение. Выполните из каталога проекта под пользователем, которому принадлежит копия:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py --help
```

Для службы создайте системного пользователя schedule-bot-max с одноимённой группой. При первой установке скопируйте `.env.example` в `.env`. Дайте пользователю службы доступ на чтение конфигурации и установите на `.env` права `0600`. Укажите `DATA_DIR=/var/lib/schedule-bot-max`. Параметры `MAX_BOT_TOKEN`, `MAX_WEBHOOK_URL`, `MAX_WEBHOOK_SECRET` и `CALENDAR_PUBLIC_URL` пока оставьте пустыми.

Сохраните следующий unit в `/etc/systemd/system/schedule-bot-max.service`.

```ini
[Unit]
Description=MAX schedule bot
Wants=network-online.target
After=network-online.target

[Service]
User=schedule-bot-max
WorkingDirectory=/opt/schedule-bot-max
ExecStart=/opt/schedule-bot-max/.venv/bin/python /opt/schedule-bot-max/main.py
StateDirectory=schedule-bot-max
StateDirectoryMode=0700
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
```

Выполните `sudo systemctl daemon-reload`. Когда получите токен, заполните `MAX_BOT_TOKEN` и запустите службу командой `sudo systemctl enable --now schedule-bot-max`. Проверяйте журнал через `sudo journalctl -u schedule-bot-max -n 50`. Для первой проверки через long polling достаточно токена. Публичный адрес понадобится при настройке вебхука и календаря.


## Вебхук для постоянной работы

1. Укажите в `.env` `MAX_WEBHOOK_URL=https://bot.example.org/max/webhook` и случайный `MAX_WEBHOOK_SECRET`, например 64 шестнадцатеричных символа. Локальный порт по умолчанию — `8766`. Храните токен и секрет в окружении или локальном `.env`.
2. Настройте публичный HTTPS на порту `443` с доверенным сертификатом и полной цепочкой. Reverse proxy должен передавать путь `/max/webhook` и заголовок `X-Max-Bot-Api-Secret` без изменений. Порт `8766` остаётся доступен по loopback. Пример для Caddy на том же сервере, с опциональным календарём:

   ```caddyfile
   bot.example.org {
       handle /max/webhook {
           reverse_proxy 127.0.0.1:8766
       }

       handle /calendar/* {
           reverse_proxy 127.0.0.1:8765
       }
   }
   ```

   Оставьте access-логи этого хоста выключенными. Путь `/calendar/*` содержит токены подписок, а входящий запрос вебхука содержит секрет в заголовке. В Caddy 2.6 из Debian 13 директива исключения из access-логов называется `skip_log`, начиная с Caddy 2.8 используется `log_skip`. В примере выше access-логи для хоста не включаются, поэтому исключения не нужны.

3. Перезапустите службу командой `sudo systemctl restart schedule-bot-max`. После появления в журнале строки `MAX webhook listening` выполните из каталога проекта `sudo -u schedule-bot-max .venv/bin/python main.py --register-webhook` один раз. Бот запишет входящие события в SQLite до подтверждения доставки и будет обрабатывать их по очереди.
4. Откройте личный чат с ботом и выполните `/start`. Если захотите вернуться к long polling на том же токене, сначала [удалите подписку на вебхук](https://dev.max.ru/docs-api/methods/DELETE/subscriptions/), затем очистите URL и секрет в настройках.

Подробности портов и сертификатов приведены в [требованиях МАКС к вебхуку](https://dev.max.ru/docs-api/methods/POST/subscriptions). Для исходящих запросов добавьте сертификат Минцифры в доверенное хранилище, которое использует Python. [Требования к исходящим запросам](https://dev.max.ru/docs-api/changelog-api/).

Если вебхук был зарегистрирован до обновления меню, повторите `main.py --register-webhook` после обновления и запуска бота, чтобы МАКС доставлял события нажатия кнопок.


## Проверки

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\ruff.exe check app tests main.py
.\.venv\Scripts\ruff.exe format --check app tests main.py
```

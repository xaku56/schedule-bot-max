# Бот учебного расписания для МАКС

Тестовая версия для личных чатов. Бот загружает основное расписание из PDF и замены из DOCX на публичном Яндекс.Диске. Выбранная группа или преподаватель сохраняется в SQLite.

## Команды

| Команда | Действие |
| --- | --- |
| `/start`, `/menu` | Открыть меню |
| `/group` | Посмотреть список групп |
| `/group 11 АРХ` | Выбрать группу |
| `/teacher Иванов` | Найти преподавателя по фамилии, при совпадениях уточнить инициалы |
| `/today`, `/tomorrow` | Показать расписание с заменами |

Кнопки в меню ведут к тем же действиям. Если файла замен на нужный день ещё нет, бот показывает базовое расписание и сообщает об этом.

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

Запускайте один экземпляр со своим тестовым токеном. Эта версия получает события через long polling. Для постоянного развёртывания МАКС рекомендует вебхук на HTTPS-порту 443. Автоотправка, групповые чаты и календарь `.ics` остаются за рамками этой версии. [Получение обновлений](https://dev.max.ru/docs-api/methods/GET/updates)

## Проверки

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\ruff.exe check app tests main.py
.\.venv\Scripts\ruff.exe format --check app tests main.py
```

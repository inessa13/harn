# harn

Оркестратор разработки по спецификациям (SDD) для Codex и Telegram. В топике команда ставит задачу для одного или нескольких репозиториев и утверждает спецификацию. Codex реализует изменение, а harn проверяет результат и публикует ссылки на pull requests в том же топике. ТЗ на MVP охватывает GitHub.com и Bitbucket Cloud.

## Метарепозиторий

Метарепозиторий проекта harn — [selfmeta на Bitbucket](https://bitbucket.org/davo/selfmeta).

Для каждого развёртывания адрес метарепозитория задаётся через `HARN_META_REPO_URL`. Из его файла `projects.toml` оркестратор читает алиасы проектов, URL репозиториев и целевые ветки. Утверждённые спецификации задач он сохраняет в том же метарепозитории.

## Структура проекта

- [docs/](docs/) — документация проекта.
- [openspec/](openspec/) — спецификации и изменения по SDD по самому проекту.

При запуске Codex из `self/` общие навыки OpenSpec доступны в `self/.agents/skills/`.

## Запуск приёма заявок

Нужны Python 3.12 или новее, Git и доступ на чтение к метарепозиторию. Из корня проекта установите зависимости в виртуальное окружение.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

На сервере скопируйте `.env.example` в `.env` и заполните поля. Сервис также принимает эти настройки через переменные окружения.

| Поле | Что указать |
| --- | --- |
| `HARN_BOT_TOKEN` | Токен бота от @BotFather |
| `HARN_CHAT_ID` | Отрицательный числовой ID разрешённой форум-группы |
| `HARN_ALLOWED_USER_IDS` | JSON-массив положительных числовых ID участников |
| `HARN_META_REPO_URL` | HTTPS-адрес метарепозитория с `projects.toml` в корне основной ветки |
| `HARN_DATABASE_PATH` | Путь к файлу SQLite на постоянном диске |

Запустите один процесс командой `.venv/bin/python -m harn`. Он принимает заявки через polling. Для бота с ранее настроенным webhook сначала отключите webhook, сохранив ожидающие обновления. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

## Проверка в тестовой форум-группе

1. В @BotFather выберите `/setprivacy`, тестового бота и `Disable`. Если бот уже в группе, удалите и снова добавьте его, чтобы настройка применилась. Дайте ему возможность отправлять сообщения в топик. [Privacy Mode в Telegram](https://core.telegram.org/bots/features#privacy-mode)
2. Запустите harn с настройками тестовой группы. С разрешённой учётной записи создайте отдельный топик и отправьте туда обычное сообщение из двух строк. Подставьте алиас с заполненным `url` из каталога.

   ```text
   repos: <алиас>
   Проверка приёма заявки
   ```

3. Запишите номер из ответа «Задача №… зарегистрирована». Откройте файл из `HARN_DATABASE_PATH` в SQLite и выполните запрос. У карточки должны совпасть номер, группа и топик, а состояние должно быть `NEW`.

   ```sql
   SELECT id, chat_id, thread_id, state FROM tasks
   WHERE description = 'Проверка приёма заявки';
   ```

4. Остановите процесс, снова запустите его с той же базой и повторите сообщение в том же топике. Подтверждение должно содержать прежний номер. Повторите SQL-запрос и убедитесь, что для этого топика по-прежнему одна строка.

## Локальные тесты

Выполните команды из корня `harn`. Для теста каталога понадобится Git.

**Через uv**

```sh
uv sync --locked --python 3.12 --group dev
uv run --locked pytest -v
```

**Через pip**

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -v
```

После изменения зависимостей в `pyproject.toml` обновите lock-файл и оба экспорта для pip.

```sh
uv lock
uv export --locked --no-dev --no-emit-project -o requirements.txt
uv export --locked --only-group dev -o requirements-dev.txt
```

# harn

Оркестратор разработки по спецификациям (SDD) для Codex и Telegram. В топике команда ставит задачу для одного или нескольких репозиториев и утверждает спецификацию. Codex реализует изменение, а harn проверяет результат и публикует ссылки на pull requests в том же топике. ТЗ на MVP охватывает GitHub.com и Bitbucket Cloud.

## Метарепозиторий

Метарепозиторий проекта harn — [selfmeta на Bitbucket](https://bitbucket.org/davo/selfmeta).

Для каждого развёртывания адрес метарепозитория задаётся через `HARN_META_REPO_URL`. Из его файла `projects.toml` оркестратор читает алиасы проектов, URL репозиториев и целевые ветки. Утверждённые спецификации задач он сохраняет в том же метарепозитории.

## Структура проекта

- [docs/](docs/) — документация проекта.
- [openspec/](openspec/) — спецификации и изменения по SDD по самому проекту.

При запуске Codex из `self/` общие навыки OpenSpec доступны в `self/.agents/skills/`.

## Деплой через Docker Compose

На сервере с Docker Engine и Docker Compose выполните из корня `harn` команды первого запуска. В редакторе заполните `.env` по таблице ниже.

```sh
cp -n .env.example .env
vi .env
docker compose config --quiet
docker compose up -d --build
docker compose logs -f harn
```

| Поле | Что указать |
| --- | --- |
| `HARN_BOT_TOKEN` | Токен бота от @BotFather |
| `HARN_CHAT_ID` | Отрицательный числовой ID разрешённой форум-группы |
| `HARN_ALLOWED_USER_IDS` | Личные Telegram ID участников, которым разрешено создавать задачи. Укажите хотя бы одно положительное число в JSON-массиве. Например, для одного участника формат записи — `[123456789]`. Подставьте его настоящий ID. |
| `HARN_META_REPO_URL` | Адрес Git по HTTPS или SSH, например `git@bitbucket.org:davo/selfmeta.git` или `ssh://git@bitbucket.org/davo/selfmeta.git`. Файл `projects.toml` должен находиться в корне основной ветки |
| `HARN_SSH_KEY_PATH` | Для SSH — абсолютный путь на сервере к закрытому ключу с доступом на чтение метарепозитория |
| `HARN_SSH_KNOWN_HOSTS_PATH` | Для SSH — абсолютный путь к файлу `known_hosts` с проверенным ключом Git-сервера |

При SSH подготовьте оба файла перед запуском. Ограничьте права на закрытый ключ командой `chmod 600` и используйте ключ, пригодный для работы без ввода пароля. Compose монтирует оба файла только для чтения. При HTTPS оставьте поля путей пустыми.

В контейнере работает один процесс `python -m harn`. Compose хранит SQLite в именованном томе `harn-data` по пути `/var/lib/harn/orchestrator.db`. При пересоздании контейнера с тем же Compose-проектом база сохраняется. Политика перезапуска — `unless-stopped`.

Для запуска без Docker установите Python 3.12 и Git, заполните настройки приложения в `.env` и выполните `uv run --locked --no-dev python -m harn`. Путь SQLite задаёт `HARN_DATABASE_PATH`. При SSH локальный Git использует настройки SSH вашей учётной записи.

Сервис принимает заявки через polling. Для бота с ранее настроенным webhook сначала отключите webhook, сохранив ожидающие обновления. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)

## Проверка в тестовой форум-группе

1. В @BotFather выберите `/setprivacy`, тестового бота и `Disable`. Если бот уже в группе, удалите и снова добавьте его, чтобы настройка применилась. Дайте ему возможность отправлять сообщения в топик. [Privacy Mode в Telegram](https://core.telegram.org/bots/features#privacy-mode)
2. Запустите harn с настройками тестовой группы. С разрешённой учётной записи создайте отдельный топик и отправьте туда обычное сообщение из двух строк. Подставьте алиас с заполненным `url` из каталога.

   ```text
   repos: <алиас>
   Проверка приёма заявки
   ```

3. Запишите номер из ответа «Задача №… зарегистрирована». В Compose откройте базу командой `docker compose exec harn python -m sqlite3 /var/lib/harn/orchestrator.db`. При локальном запуске откройте файл из `HARN_DATABASE_PATH`. Выполните запрос. У карточки должны совпасть номер, группа и топик, а состояние должно быть `NEW`.

   ```sql
   SELECT id, chat_id, thread_id, state FROM tasks
   WHERE description = 'Проверка приёма заявки';
   ```

4. Перезапустите процесс с той же базой (в Compose выполните `docker compose restart harn`) и повторите сообщение в том же топике. Подтверждение должно содержать прежний номер. Повторите запрос из шага 3 и убедитесь, что для этого топика по-прежнему одна строка.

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

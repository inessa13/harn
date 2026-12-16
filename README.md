# harn

Оркестратор SDD-задач для Codex, Telegram и GitLab. Поведение сервиса описано в [ТЗ на MVP](docs/mvp.md). Разработка самого harn ведётся через OpenSpec в этом репозитории.

## Работа в Codex

Откройте каталог `harn` как проект в Codex. Из родительского `self` можно запустить `codex -C ./harn`. В чате CLI наберите `$` и выберите навык. В приложении Codex навыки доступны в разделе Skills. [Навыки Codex](https://developers.openai.com/codex/skills/)

| Задача | Что написать в чате Codex |
| --- | --- |
| Обсудить первый change | `$openspec-explore Разбери сценарии add-task-intake` |
| Внести замечание в спеку | `$openspec-update-change add-task-intake` и текст замечания |
| Начать реализацию после ревью | `$openspec-apply-change add-task-intake` |
| Завершить принятое изменение | `$openspec-archive-change add-task-intake` |
| Подготовить следующее изменение | `$openspec-propose` и описание задачи |

[Первое изменение](openspec/changes/add-task-intake/proposal.md) охватывает приём заявки из Telegram до регистрации задачи в SQLite. Рядом лежат требования со сценариями, дизайн и список работ.

## OpenSpec CLI

Для установки через npm требуется Node.js 22.20.0 или новее. На новой машине установите ту же версию CLI. [Установка OpenSpec](https://github.com/Fission-AI/OpenSpec/blob/main/install.md)

```sh
npm install --global @fission-ai/openspec@2.4.1
```

Команды для проверки из корня проекта:

```sh
openspec status --change add-task-intake
openspec validate --all --strict
```

Проектные навыки находятся в `.agents/skills/`, выбор области задан в [конфигурации](openspec/config.yaml). Команда для воспроизведения настройки в корне проекта:

```sh
openspec init --tools codex --scope project --profile core --language Russian
```

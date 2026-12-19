# SUMMARY-backend — 2026-12-19

- Ветка: `feat/multi-mailbox-backend`
- Коммит: `11f762cf9c10237fb0d309bd395f9ffef055f366` (7 файлов, +1440 / −73)
- Задача: `CONTRACT.md` §3 (Задача А, мульти-аккаунтная поддержка 3 почтовых ящиков)
- Роль: Backend (`.clinerules/agents/backend.md`), границы — `.clinerules/security.md`
- Решения контракта в работе: R-01 (`env_password_key` ↔ `password_env_key`), R-02 (аддитивные
  DTO-поля), R-04 (тесты в `tests/test_blind_spots.py`), R-05 (`has_credentials` на сервере)

## Изменённые файлы

- `agents/mail_worker.py` — мульти-аккаунтный воркер и защита секретов:
  * `env_secret()` / `ENV_PLACEHOLDERS`: пароль и логин читаются **только** из `os.environ` по
    `env_password_key` / `username_env_key`; пустое значение и `CHANGE_ME` = «не задано»
    (то же в `resolve_env_value` для legacy-конфига);
  * `MailAccount.has_credentials` = «пароль задан и (если ключ логина указан) логин задан»,
    `MailAccount.missing_credential_vars` — имена незаданных переменных (без значений);
  * `resolve_providers`: пропуск ящика без учётных данных логируется маской
    `masked_account` + именами переменных (полный адрес и значения в `stderr` не попадают);
  * `run_worker`: `asyncio.gather(..., return_exceptions=True)` — падение/таймаут одного
    ящика не отменяет остальные; ошибки разбираются по задачам, текст ошибки санитизируется;
    в логе `СТАРТ` — только `masked_account`; код выхода `1` при частичном сбое в `--once`;
  * `AsyncpgGateway.touch_account`: `last_error` обрезается до 500 символов и очищается от
    паролей DSN/токенов (`sanitize_error_text`, `DSN_CREDENTIALS_RE`, `SECRET_TEXT_PATTERNS`);
  * `--dry-run` (`resolve_dry_run_providers`): читает `mail_accounts` под RLS (короткий
    connect-timeout 3 с), показывает все ящики с маскированными адресами; при недоступной
    БД/пустом списке — откат на `workers.mail_worker.providers` (`source=config`), exit 0;
  * `run_folder_sync` без изменений формата сводки: `SYNC-FOLDERS: ящиков=N, папок
    сохранено=K, ошибок=E`, `touch_account` по каждому ящику отдельно.
- `config/orchestrator.json` — ASCII-only, `version` 0.3.0; в `workers.mail_worker.providers`
  добавлены `yandex` (`imap.yandex.ru`, `ENV_MAIL_YANDEX_*`) и `gmail` (`imap.gmail.com`,
  `ENV_MAIL_GMAIL_*`), первый провайдер `primary` не изменён; `env_required` у `mail_worker`
  и `email_watcher` дополнены шестью `ENV_MAIL_*` переменными.
- `api/main.py` — новые и обновлённые ручки:
  * `GET /api/v1/mail/accounts`: DTO `MailAccountItem` / `MailAccountList`, SQL
    `SQL_MAIL_ACCOUNT_SELECT` (`env_password_key AS password_env_key`, `folders_synced` —
    подзапрос `count(mail_folders)`), фильтры `is_active`, `account_email` (`lower(a.email) = $N`),
    `ORDER BY a.id`; `has_credentials` считается на сервере (`env_secret`,
    `has_mail_credentials`), `last_error` чистится (`redact_error_text`);
  * `MailFolder.account_email` и `EmailItem.account_email` (аддитивно, `= None`):
    `LEFT JOIN mail_accounts` в `SQL_FOLDER_SELECT` / `SQL_EMAIL_SELECT`; `update_folder`
    перечитывает папку `SQL_FOLDER_BY_ID`, поэтому `PATCH` тоже возвращает `account_email`;
  * query-параметр `account_email` (`_account_email_query`: `max_length=254`,
    `pattern=^[^@\s]+@[^@\s]+\.[^@\s]+$`) в `/mail/folders`, `/emails`, `/mail/accounts`;
    нормализация в lower-case (`normalize_account_email`), невалидный адрес → `422`;
  * `mail.by_account` в `MailSummary` (`MailAccountSummary`) — один агрегат
    `SQL_DASHBOARD_MAIL_BY_ACCOUNT` (`GROUP BY account_id` по папкам и письмам, `ORDER BY a.id`);
  * `DatabaseGateway` (Protocol) дополнен `list_mail_accounts` и `account_email` в
    `list_folders` / `list_emails` — это контракт шлюза для фейков тестов.
- `docs/api_spec.md` — §3.2 (`MailAccountSummary`, `mail.by_account`), §3.3 (`MailFolder.
  account_email`), §3.7 (`EmailItem.account_email`), новый §3.8 «Почтовые ящики», §4.2 (сводка
  с `by_account`), §4.3 (`account_email` + фильтр + 422), §4.4 (`PATCH` возвращает
  `account_email`), §4.12 (`account_email` + фильтр + 422), §4.14 (строка `/api/v1/mail/accounts`),
  новый §4.15 «`GET /api/v1/mail/accounts`», §6 (таблица тестов: строки 39–52).
- `docs/memory.md` — итог задачи А в разделе «Что сделано».
- `tests/test_blind_spots.py` — +14 тестов (номера 39–52 в `docs/api_spec.md` §6):
  `/mail/accounts` (3 ящика, только имена переменных, `has_credentials`, `503`), фильтр
  `account_email` в папках и письмах (включая `422` и `AND`-комбинацию), `mail.by_account`
  и один SQL-агрегат, параметризация SQL `$N`, `MailAccount.password` из окружения
  (`repr`/`str` без пароля, `CHANGE_ME`), пропуск ящика без пароля в `resolve_providers`,
  обход всех ящиков в `run_folder_sync`, санитайзер `last_error`, изоляция упавшего ящика
  в `run_worker`. Фейк `MultiAccountGateway(FakeGateway)` объявлен локально — `FakeGateway`
  из `tests/test_api_tdd.py` не изменялся.
- `tests/test_api_tdd.py` — **1 строка** (согласовано с Оркестратором в этой сессии):
  в `test_openapi_contains_all_endpoints` в множество `expected` добавлен путь
  `/api/v1/mail/accounts`; проверка `len(paths) == len(expected)` иначе падала (11 путей
  против 10). Других изменений в зоне QA нет.

Миграций БД нет: схема `001_init_schema.sql` уже содержит `mail_accounts.env_password_key`,
`username_env_key`, `is_active`, `last_sync_at`, `last_error`; новых колонок/прав не требуется.

## Команды проверки и результат

- `..\gitLesson\.venv\Scripts\ruff.exe check api/ agents/ tests/` → `All checks passed!`, exit 0
- `..\gitLesson\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider` →
  **87 passed** (35 TDD + 52 слепых зон), exit 0
- `..\gitLesson\.venv\Scripts\python.exe agents\mail_worker.py --dry-run` → exit 0,
  `source=config`, `ящиков=3 (с учётными данными=0)` при пустом окружении; в выводе только
  `account: "***"`, `credentials: missing|set`, имена переменных — значения секретов нет
- `git diff` на секреты (шаблоны `sk-…`, `postgresql://user:pass@`, `password=…`) → совпадений
  нет, кроме фиктивного плейсхолдера `unit-test-dsn` в тесте

## Контракт: отклонения и уточнения

1. **`has_credentials` — «оба значения»** (`CONTRACT.md` A-2, комментарий к полю). Реализовано
   буквально: пароль задан **и**, если у ящика указан `username_env_key`, логин тоже задан
   непустым значением; пустое значение и `CHANGE_ME` считаются «не задано». Если
   `username_env_key` пуст/`null` — логином служит сам адрес (A-1.2), и признак равен «пароль
   задан». То же правило применено к `MailAccount.has_credentials` в воркере, чтобы UI
   («пропущен») и воркер не расходились.
2. **`has_credentials` вычисляется и в DTO** (`MailAccountItem._from_row`, R-05): если шлюз/фейк
   не передал поле, признак считается по окружению процесса API; если передал — значение
   сохраняется. Это позволяет тестировать ручку и с реальным шлюзом, и с фейком.
3. **`--dry-run` теперь обращается к PostgreSQL** (раньше — только конфиг), чтобы выполнить
   критерий A-7 «показывает 3 активных ящика с маскированными адресами». Сеть IMAP/LLM не
   используется, timeout подключения ограничен 3 с, при любом сбое — откат на конфиг и exit 0.
4. **Нумерация спецификации**: новая ручка описана как §4.15 (после сводной таблицы §4.14),
   существующие номера §4.1–§4.14 не сдвигались, чтобы ссылки контракта остались валидными.
5. **`PATCH /mail/folders/{id}`** отвечает папкой, перечитанной тем же JOIN-запросом
   (`SQL_FOLDER_BY_ID`), — это третий запрос в транзакции `SELECT ... FOR UPDATE`; иначе
   `account_email` в ответе PATCH взять было неоткуда (A-3.3).
6. **`tests/test_api_tdd.py`** — единственная правка вне зоны Backend (1 строка, см. выше),
   выполнена по явному разрешению Оркестратора.
7. **legacy-скрипт `tests/mail_worker_test.py`** (не входит в `pytest.ini`): `301 из 302`
   проверок проходят, падает только `config: one config provider` — она требует
   `len(settings.providers) == 1` для боевого `config/orchestrator.json`, а по задаче А
   провайдеров стало три. Файл в зоне QA/Review — требуется обновить проверку на
   `>= 1` + наличие `primary`/`yandex`/`gmail`.

## Риски и следующий шаг

Ревьюеру (`git diff master...feat/multi-mailbox-backend`), что проверить:

1. Секреты: `GET /api/v1/mail/accounts` с заданными `ENV_MAIL_*` — в теле только имена
   переменных и `has_credentials`; `--dry-run` и `stderr` воркера — только `masked_account`;
   `mail_accounts.last_error` после ошибки IMAP не содержит пароля DSN/токена.
2. Права/RLS: `SQL_MAIL_ACCOUNT_SELECT` — только `SELECT` из `mail_accounts` + подзапрос
   `count(mail_folders)`; `UPDATE` по-прежнему один (`SQL_TOUCH_ACCOUNT`,
   `last_sync_at`/`last_error`); новых прав и `BYPASSRLS` не требуется; `DELETE` нет.
3. Границы API: невалидный `account_email` (`not-an-email`, `yandex.ru`, > 254 символов) →
   `422` на всех трёх ручках; недоступная БД → `503 db_unavailable` на `/mail/accounts`,
   `/mail/folders`, `/emails`, `/dashboard/summary`; `X-API-Key` работает (middleware не тронут).
4. Обратная совместимость: старые фейки (`FakeGateway` без `account_email`/`list_mail_accounts`)
   продолжают работать — параметр передаётся только когда фильтр задан, а `by_account` и
   `account_email` имеют значения по умолчанию (`[]` / `None`).
5. Открытый вопрос для QA/Review: `tests/mail_worker_test.py` (см. «Отклонения», п. 7).
6. Токены: расход по окну Cline в этой сессии агенту не виден (панель Usage — на стороне
   владельца); объём работы — 1 итерация, 7 файлов, +1440 / −73 строки, 3 прогона
   `ruff`/`pytest` и 1 `--dry-run`.


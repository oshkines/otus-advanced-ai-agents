# SUMMARY-qa-review — 2026-12-19

- Ревьюируемые ветки: `feat/multi-mailbox-backend` @ `d46933daa0a80a2a44e12c598f8870544217a9c3`,
  `feat/multi-mailbox-ui` @ `7382c8e9ce3a95dd0571a9432c80c1a9d5ae9aa7`
- Базовый коммит: `master` @ `2df2f553d5935d54c8302ad1fd0c180e58bd6421`
- Интеграционная ветка (предмет ревью): `feat/multi-mailbox-integration` @
  `e817f585cbe0ec989cab28821496800231542da0` (мержи `1a19aaf` — backend, `e817f58` — UI)
- Диф: `git diff master..HEAD` → **17 файлов, +3086 / −115**
- Контекст ревьюера: новая сессия, только чтение (`.clinerules/review.md` §1); правки
  продакшн-кода не вносились, headless-браузеры/Playwright/скриншоты/DOM-дампы не
  использовались, `.env` и `web/.env.local` не открывались, временные файлы в репозитории не
  создавались (логи прогонов — в `%TEMP%`)
- Kill Switch: `Test-Path -LiteralPath .agent-stop` → `False` (прогон разрешён)

## Тесты, добавленные по контракту

Задача А — `tests/test_blind_spots.py` (+14 тестов; всего `pytest` 87):

- `tests/test_blind_spots.py::test_mail_accounts_returns_three_mailboxes_without_secrets` —
  `GET /api/v1/mail/accounts`: 3 ящика, `password_env_key` — **имя** переменной, значения
  пароля в теле нет (CONTRACT.md §5.1)
- `tests/test_blind_spots.py::test_mail_accounts_has_credentials_false_without_env` —
  `has_credentials = false` при отсутствующей переменной окружения (§5.2)
- `tests/test_blind_spots.py::test_mail_accounts_db_unavailable_returns_503` — конверт
  `503 db_unavailable` без DSN/стектрейса (§5.3)
- `tests/test_blind_spots.py::test_mail_folders_expose_and_filter_account_email` — `account_email`
  в папке, фильтр `?account_email=`, `422` на невалидный адрес (§5.4)
- `tests/test_blind_spots.py::test_emails_expose_and_filter_account_email` — фильтр ленты и
  поле в элементе (§5.5)
- `tests/test_blind_spots.py::test_dashboard_summary_has_by_account_breakdown` — `mail.by_account`
  из 3 элементов + старые поля и согласованность сумм (§5.6)
- `tests/test_blind_spots.py::test_dashboard_by_account_is_single_sql_aggregate` — один
  SQL-агрегат `GROUP BY account_id`, `ORDER BY a.id` (CONTRACT.md A-5)
- `tests/test_blind_spots.py::test_mail_account_sql_exposes_env_key_names_not_passwords` —
  в выборке только имена переменных, колонок с паролем нет
- `tests/test_blind_spots.py::test_list_mail_accounts_sql_is_parameterized` — фильтры только
  через `$N` (чек-лист §2.6)
- `tests/test_blind_spots.py::test_mail_account_password_is_read_only_from_env` —
  `MailAccount.password` из `os.environ`, `repr`/`str` без пароля, `CHANGE_ME` = «не задано» (§5.7)
- `tests/test_blind_spots.py::test_worker_skips_mailbox_without_credentials_and_keeps_others` —
  ящик без секрета пропускается, остальные работают (A-1.3)
- `tests/test_blind_spots.py::test_folder_sync_walks_every_account_and_touches_each` —
  `--sync-folders` обходит все ящики, `touch_account` по каждому (A-1.4/A-1.5)
- `tests/test_blind_spots.py::test_touch_account_sanitizes_error_text` — `last_error` без
  паролей DSN/токенов и ≤ 500 символов (A-1.5)
- `tests/test_blind_spots.py::test_run_worker_isolates_crashed_mailbox` — падение одного ящика
  не отменяет остальные (A-1.1)

Legacy-скрипт (вне `pytest.ini`, зона QA):

- `tests/mail_worker_test.py:770-776` — проверка `config: one config provider` заменена на
  `config: three config providers` (`["primary", "yandex", "gmail"]`), число проверок
  сохранено (302). Риск из `docs/handoff/SUMMARY-backend.md` п. 7 закрыт.

Web (зона Frontend, проверено QA):

- `web/tests/mail-accounts.test.mjs` — 12 тестов `node --test`: URL-состояние фильтра
  (`buildEmailHref`), нормализация `?account=`, бейдж папки и фолбэк `#<account_id>`,
  фильтрация папок, `buildMailboxStatuses` (`accounts` → `mail.by_account` → папки → `none`),
  `is_active=false` → «пропущен», `credentialsWarning` (только имя переменной), отсутствие
  значений секретов в выводе хелперов


## Команды и результаты

Запускались из корня интеграционной ветки `feat/multi-mailbox-integration`:

- `ruff check --no-cache api/ agents/ tests/` → `All checks passed!`, **exit 0**
- `python -m pytest -q -p no:cacheprovider` → **87 passed**, **exit 0**
- `python tests/mail_worker_test.py` → `RESULT: PASSED (302 checks)`, **exit 0**
- `cd web && node --test tests/security-proxy.test.mjs tests/mail-accounts.test.mjs` →
  **20 passed, 0 failed** (8 + 12), **exit 0**
- `cd web && npm run build` → `Compiled successfully in 10.8s`, type-check пройден, маршрут
  `/email` 6.1 kB / First Load JS 162 kB, строк `Failed to compile` нет, **exit 0**
- Секрет-скан `git diff master..HEAD` (шаблоны `sk-…`, `postgresql://user:pass@`,
  `password=…`, `token=…`, `Bearer …`) → 8 совпадений, все фиктивные: плейсхолдеры
  `unit-test-*` в тестах и текст раздела handoff; `.env` в диффе отсутствует
- Границы ролей (`git diff --name-only master..HEAD`, 17 файлов): `api/`, `agents/`,
  `config/`, `docs/api_spec.md`, `docs/memory.md`, `docs/handoff/SUMMARY-{backend,frontend}.md`,
  `tests/**`, `web/**`; `CONTRACT.md`, `PLAN.md`, `STATE.md`, `pytest.ini`,
  `.clinerules/**`, `.github/**`, `web/lib/api/server-proxy.ts` не изменялись

## Находки

```text
[medium] api/main.py:206-211 — API-маска не покрывает `password=`/`pwd=`, в отличие от воркера
  severity: medium
  file:line: api/main.py:206-211 (ср. agents/mail_worker.py:284-288)
  scenario: в `mail_accounts.last_error` лежит строка старого формата
            `IMAP login failed password=<значение>` (в `master` `touch_account` писал сырой текст:
            `message = (error or "").strip()[:500]`, без санитизации). Запрос
            `GET /api/v1/mail/accounts` → `MailAccountItem._clean_last_error` вызывает
            `redact_error_text`, который маскирует только DSN-креды, `sk-…`, `Bearer`,
            `token=`, `api_key=`. Фактически: значение после `password=` возвращается в теле
            ответа и попадает в UI (`mail-account-row`). Ожидаемо (CONTRACT.md §2.1, §A-2):
            в API-ответе и UI — только маски, ни одного значения секрета, даже из legacy-строки.
  fix: привести `_SECRET_PATTERNS` к набору воркера — добавить `password|pwd=` (лучше вынести
       общий модуль маскирования, см. следующую находку) и покрыть тестом
       `redact_error_text("login failed password=…")` на стороне API
  rule: чек-лист §2.3 (секреты и утечки), CONTRACT.md §2.1, §A-2 (`last_error` без секретов)
```

```text
[low] agents/mail_worker.py:3069,3074 — `run_folder_sync` логирует полный адрес и сырой текст ошибки
  severity: low
  file:line: agents/mail_worker.py:3069 (и 3074)
  scenario: `mail_worker.py --sync-folders` по трём ящикам из `mail_accounts`, у одного ящика
            IMAP отдаёт исключение с DSN/ключом в тексте → в stderr уходит
            `[evgeniy.oshkin@gmail.com] синхронизация папок не удалась: <сырой текст>`, тогда как
            `run_worker` в том же файле логирует `masked_account` + `sanitize_error_text(...)`
            (`agents/mail_worker.py:3035-3036`). Ожидаемо: единый формат логов —
            `e***@gmail.com` и санитизированный текст. Строки не изменены диффом (есть в
            `master`), но в мульти-аккаунтном режиме срабатывают по три раза за прогон.
  fix: заменить `provider.id` на `provider.masked_account`, а `message`/`db_exc` прогонять через
       `sanitize_error_text(..., 200)`
  rule: чек-лист §2.3 (маскирование в логах), CONTRACT.md §2.1
```

```text
[low] web/app/(dashboard)/email/page.tsx:141-147 — счётчик «Папки ящика» не пересчитывается после клиентского фильтра
  severity: low
  file:line: web/app/(dashboard)/email/page.tsx:141-147
  scenario: старый API без параметра `account_email` + `/email?account=oshkines@yandex.ru`
            → `fetchMailFolders` возвращает папки всех ящиков (`total = 19`), клиентский
            `filterFoldersByAccount` оставляет 12 плашек, но в объект кладётся
            `total: foldersAll.total`. Фактически карточка `email-folders-card` показывает 19
            при 12 плашках; ожидаемо — число, совпадающее с показанным списком (как
            `total = len(items)` в `MailFolderList`). На новом API (фильтр уходит в SQL)
            расхождения нет — дефект только в пути деградации.
  fix: при активном фильтре считать `total` от отфильтрованного списка (или явно подписывать
       счётчик как «по всем ящикам»)
  rule: чек-лист §2.5 (поведение при деградации), CONTRACT.md §Б-2.2
```

```text
[low] api/main.py:206-288 vs agents/mail_worker.py:278-297 — дублирование логики секретов и масок
  severity: low
  file:line: api/main.py:206-288 (ср. agents/mail_worker.py:278-297, 812-841)
  scenario: `env_secret`, `clean_secret`/`ENV_PLACEHOLDERS`, `mask_secrets`/`sanitize_error_text`,
            `DSN_CREDENTIALS_RE`, лимит 500 символов реализованы дважды и уже разошлись (см. находку
            `medium`): правка правил в одном файле не меняет поведение другого. Ожидаемо — один
            источник истины для масок и плейсхолдеров.
  fix: вынести общие правила маскирования в небольшой модуль (например, `core/secrets.py`) и
       импортировать его из `api/main.py` и `agents/mail_worker.py`
  rule: чек-лист §2.3, таблица severity (`low` — дублирование)
```

```text
[low] docs/memory.md:12-24 — файл изменён вне матрицы владельцев
  severity: low
  file:line: docs/memory.md:12-24 (`git diff master..HEAD -- docs/memory.md`)
  scenario: Backend-агент дописал итог задачи А в `docs/memory.md`; путь не указан в таблице
            владельцев `PLAN.md` §2 и в матрице `.clinerules/security.md` §5 (перечислены только
            `CONTRACT.md`, `PLAN.md`, `STATE.md`, `docs/api_spec.md`,
            `docs/handoff/SUMMARY-<role>.md`). Пересечений с другими ролями нет — в диффе только
            этот файл, продакшн-код не затронут. Ожидаемо: явный владелец в матрице.
  fix: добавить `docs/memory.md` в `PLAN.md` §2 и `.clinerules/security.md` §5 (решение Оркестратора)
  rule: `.clinerules/security.md` §5 (матрица прав), `PLAN.md` §2
```

```text
[nit] api/main.py:679 — `label: str = ""` мягче контракта
  severity: nit
  file:line: api/main.py:679
  scenario: CONTRACT.md §A-2 объявляет `label: str` без значения по умолчанию; в DTO поле
            опционально (`= ""`), поэтому строка БД с `label = NULL` вернёт `""`, а не
            `422`/`500`. Поведение безопаснее контракта (UI получает фолбэк `ящик #<id>`), но
            запись `docs/api_spec.md` §3.8 (`label: str = ""`) и CONTRACT.md §A-2 разошлись.
  fix: синхронизировать запись `label` в CONTRACT.md §A-2 / `docs/api_spec.md` §3.8
       (решение Оркестратора — `CONTRACT.md` правит только он)
  rule: чек-лист §2.1 (контракт API), CONTRACT.md §A-2
```

Согласованное исключение (не находка): `tests/test_api_tdd.py` изменён Backend-агентом на
**1 строку** (`git diff --numstat` → `1 0`): в `test_openapi_contains_all_endpoints` в множество
`expected` добавлен путь `/api/v1/mail/accounts`. Правка вне зоны Backend, но выполнена по
явному разрешению Оркестратора (`docs/handoff/SUMMARY-backend.md`, «Отклонения», п. 6);
файл относится к зоне `tests/**` (владелец — QA/Review), претензий нет.

## Чек-лист `.clinerules/review.md` §2 — что проверено и подтверждено

1. **Контракт API.** `GET /api/v1/mail/accounts` — путь, метод, DTO
   `MailAccountItem`/`MailAccountList` (поля, типы, `password_env_key` = имя переменной,
   `username_env_key: str | None`, `has_credentials: bool`), `is_active` и `account_email`
   (`max_length=254`, `pattern=^[^@\s]+@[^@\s]+\.[^@\s]+$`), `ORDER BY id`, `total = len(items)`;
   `account_email` в `MailFolder`/`EmailItem` и фильтры по `AND`; `mail.by_account` в
   `MailSummary`; `PATCH /mail/folders/{id}` перечитывает папку тем же JOIN. Запросная модель
   `MailFolderPatch` сохранила `extra="forbid"`. `docs/api_spec.md` обновлён в том же PR:
   §3.8, §4.15 + правки §3.2, §3.3, §3.7, §4.2, §4.3, §4.4, §4.12, §4.14.
2. **Права и RLS.** Новый SQL — только `SELECT` из `mail_accounts` с подзапросом
   `count(mail_folders)` (`api/main.py:1374-1381`); `UPDATE` по-прежнему один
   (`SQL_TOUCH_ACCOUNT`: `last_sync_at`, `last_error`); `DELETE`/`TRUNCATE`/DDL и миграций в
   диффе нет, `BYPASSRLS` не выдавался; агрегат `by_account` — один `GROUP BY`, без N+1.
3. **Секреты и утечки.** Значения паролей читаются только `os.environ.get(...)`
   (`api/main.py:240-263`, `agents/mail_worker.py:812-823`), `CHANGE_ME` = «не задано»;
   `has_credentials` считается на сервере (R-05); `--dry-run` и `stderr` воркера — только
   `masked_account`; `mask_dsn`/`mask_url` не сняты; `.env` и `web/.env.local` в диффе
   отсутствуют. Единственный риск — `medium`-находка про legacy-строку `last_error`.
4. **Error paths.** `DatabaseUnavailable` → `503 db_unavailable` на `/mail/accounts`,
   `/mail/folders`, `/emails`, `/dashboard/summary`; невалидный `account_email` → `422`;
   middleware `X-API-Key` не изменён, `/healthz` и `/readyz` открыты; в ответах нет
   стектрейсов, DSN и внутренних путей; `--dry-run` при недоступной БД откатывается на
   конфиг и завершается с exit 0.
5. **Тесты.** Закрыты все 8 пунктов `CONTRACT.md` §5, есть позитивные и негативные сценарии;
   тесты не используют сеть и реальные секреты (только плейсхолдеры `unit-test-*`);
   `tests/e2e/**` не изменялись (`pytest.ini` собирает только два файла; e2e-прогон в
   браузере — вне границ задачи, `CONTRACT.md` §1).
6. **Безопасность границ.** SQL только параметризованный (`$N`, тест
   `test_list_mail_accounts_sql_is_parameterized`); `dangerouslySetInnerHTML`/`eval`/`exec`/
   `pickle` в диффе отсутствуют; CORS и security-заголовки не тронуты; UI-логика вынесена в
   чистые хелперы (`web/lib/email/mailbox.ts`), React-экранирование не обходится; при
   недоступной ручке `/mail/accounts` страница отдаёт `200` и показывает причину
   (`data-testid="email-accounts-fallback"`).
7. **Frontend ↔ контракт (задача Б).** Типы `MailAccountItem`/`MailAccountList`/
   `MailAccountSummary` зеркалят Pydantic; `by_account?` и `account_email?` опциональны (R-02);
   `data-testid`: `email-account-filter`, `email-accounts-card`, `mail-account-row`,
   `mail-account-status`, `mail-account-credentials-warning`, `email-accounts-fallback`,
   `folder-account-badge`; активный пункт — `aria-current="page"` и `data-account="all" | "<email>"`;
   «сбросить фильтр» ведёт на `/email` (`web/app/(dashboard)/email/page.tsx:386`); предупреждение
   показывает только имя переменной; `API_ACCESS_KEY` в бандл не инлайнится (запрос идёт через
   серверный прокси).

## Вердикт

**APPROVE** — находок `blocker`/`high` нет: контракт `CONTRACT.md` (задачи А и Б) выполнен,
RLS/least privilege не нарушены, утечек секретов в диффе, ответах и логах не обнаружено (кроме
описанной `medium`-находки про legacy-строку `last_error`), все прогоны зелёные: `ruff` exit 0,
`pytest` 87 passed, `tests/mail_worker_test.py` 302/302, `node --test` 20 passed,
`npm run build` — `Compiled successfully`. Находки `medium`/`low`/`nit` мерж не блокируют и
переданы авторам как follow-up (исправления — в зоне Backend/Frontend; QA продакшн-код не
правит, `.clinerules/review.md` §1).

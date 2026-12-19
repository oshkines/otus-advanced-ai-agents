# CONTRACT — мульти-аккаунтная поддержка 3 почтовых ящиков

> **Версия:** 1.0 · **Дата:** 19.12.2026 · **Ветка-интегратор:** `feat/team-setup`
> **Владелец документа:** Оркестратор (`.clinerules/agents/orchestrator.md`).
> Backend, Frontend и QA/Review **читают** документ и не меняют его; уточнения — через
> Оркестратора в раздел «Журнал решений» (§7).
>
> Связанные документы: `docs/api_spec.md` (спецификация API), `architecture.md` §5 (RLS/права),
> `db/migrations/001_init_schema.sql` (схема), `.clinerules/review.md` (протокол ревью),
> `.clinerules/security.md` (секреты, kill-switch), `PLAN.md` (порядок работ и владельцы файлов).

## 1. Цель и границы

Один почтовый воркер (`agents/mail_worker.py`) и один дашборд (`web/`) должны работать с
**тремя активными ящиками** одновременно: письма, папки и статусы приходят из PostgreSQL
(`mail_accounts` — единственный источник истины), а UI позволяет отфильтровать данные по
конкретному ящику.

| # | Ящик | Провайдер | `imap_host` | Порт / SSL | `env_password_key` | `username_env_key` |
|---|---|---|---|---|---|---|
| 1 | `oshkines@mail.ru` | Mail.ru | `imap.mail.ru` | 993 / TRUE | `ENV_MAIL_PRIMARY_PASSWORD` | `ENV_MAIL_PRIMARY_USERNAME` |
| 2 | `oshkines@yandex.ru` | Yandex | `imap.yandex.ru` | 993 / TRUE | `ENV_MAIL_YANDEX_PASSWORD` | `ENV_MAIL_YANDEX_USERNAME` |
| 3 | `evgeniy.oshkin@gmail.com` | Gmail | `imap.gmail.com` | 993 / TRUE | `ENV_MAIL_GMAIL_PASSWORD` | `ENV_MAIL_GMAIL_USERNAME` |

**Терминологическое уточнение (важно).** В постановке задачи поле названо `password_env_key`;
в фактической схеме (`db/migrations/001_init_schema.sql`, `MailAccount.env_password_key`)
колонка называется **`env_password_key`**. Контракт фиксирует **реальное имя `env_password_key`**:
миграции переименования не будет (схема — источник истины, роли `navigator_worker` колонка
доступна только на `SELECT`). В API-ответе используется имя `password_env_key` **только как
имя поля DTO** (значение — имя переменной окружения, не сам пароль); это осознанное
соответствие формулировке задачи, см. §7 «Журнал решений» (R-01).

**Вне границ задачи:** изменение схемы БД (новые колонки/таблицы), выдача новых прав
`navigator_worker`, физическое удаление данных (`DELETE`), смена провайдера LLM, e2e-прогоны
в браузере (Playwright/скриншоты запрещены — `.clinerules/security.md` §2).

## 2. Инварианты (действуют для обеих задач)

1. **Секреты.** Пароли читаются **только** из окружения по имени переменной
   (`os.environ.get(env_password_key)`); в БД, API-ответах, логах, UI и тестах — только имена
   переменных и маски (`mask_dsn`, `masked_account` = `o***@mail.ru`). Плейсхолдеры в тестах —
   только фиктивные (`unit-test-*`).
2. **RLS и least privilege.** Роль `navigator_worker`: `mail_accounts` — `SELECT` +
   `UPDATE(last_sync_at, last_error, updated_at)`; `mail_folders` — CRUD; `emails` — `SELECT/
   INSERT/UPDATE`; `BYPASSRLS` не выдаётся. Политика отдаёт только `is_active = TRUE`.
3. **Конверт ошибок.** `{"detail": {"code": "...", "message": "..."}}`; сбой БД →
   `503 db_unavailable`; невалидный ввод → `422`; лишние поля → `422` (`extra="forbid"`).
   В ответах нет стектрейсов, DSN, значений секретов и внутренних путей.
4. **API-контракт (`docs/api_spec.md`).** Любое добавление полей — аддитивное и обратно
   совместимое (новые поля имеют значения по умолчанию/`null`); существующие имена и типы не
   меняются. Спецификация обновляется **в том же PR**, что и код (владелец — Backend).
5. **Аутентификация.** Все `/api/v1/*` под `X-API-Key` (при заданном `API_ACCESS_KEY` или
   `ENV_MODE=production`); `/healthz` и `/readyz` остаются открытыми.
6. **Безопасность границ.** SQL только параметризованный (`$N`); URL — только `http(s)`;
   без `eval`/`exec`/`pickle`/`dangerouslySetInnerHTML`; CORS без `*`.
7. **Тесты.** Без сети и реальных секретов; изменённое поведение покрыто позитивными и
   негативными сценариями.

## 3. Задача А — Backend (`feat/multi-mailbox-backend`)

**Владелец:** роль Backend (`.clinerules/agents/backend.md`).
**Зона:** `api/`, `agents/`, `db/`, `config/`, `docs/api_spec.md`, `docs/handoff/SUMMARY-backend.md`.
**Тесты:** пишет QA/Review в `tests/` (см. §5) — Backend их не редактирует.

### A-1. Воркер `agents/mail_worker.py`

1. Ящики читаются из `mail_accounts` (`SQL_FETCH_ACCOUNTS`, без `WHERE is_active` — фильтрует
   RLS; страховка `if not active: continue` в `AsyncpgGateway.fetch_active_accounts`
   сохраняется). Для трёх активных ящиков запускаются **три независимые корутины**
   (`asyncio.gather`): падение/таймаут одного провайдера не блокирует остальные.
2. Пароль каждого ящика берётся **только** из окружения по `env_password_key`
   (`MailAccount.password`); логин — по `username_env_key`, иначе сам адрес
   (`MailAccount.username`).
3. Ящик без учётных данных (`has_credentials == False`) **пропускается** с диагностикой в
   `stderr` (маска `masked_account` + имя переменной), остальные ящики продолжают работу;
   воркер не падает с трейсбеком.
4. `--sync-folders` и `--once` обходят **все** активные ящики; результат — сводка
   `SYNC-FOLDERS: ящиков=N, папок сохранено=K, ошибок=E` (формат строки не меняется —
   её парсит `api/main.py`, см. `run_folder_sync`).
5. `touch_account` (`last_sync_at`, `last_error`) пишется по каждому ящику отдельно;
   `last_error` не содержит паролей и DSN.
6. `--no-db` (legacy-режим `workers.mail_worker.providers`) остаётся рабочим; в
   `config/orchestrator.json` кириллицы быть не должно (ASCII-only).

### A-2. `GET /api/v1/mail/accounts` (новый эндпоинт)

Агрегированный список активных ящиков (RLS уже отдаёт только активные).

```python
class MailAccountItem(BaseModel):
    id: int
    email: str                       # всегда lower-case, как в mail_accounts
    label: str
    imap_host: str
    imap_port: int
    is_active: bool
    last_sync_at: datetime | None = None
    last_error: str | None = None    # обрезан до 500 символов, без секретов
    folders_synced: int = 0          # count(mail_folders) по аккаунту
    password_env_key: str            # ИМЯ переменной окружения, не значение
    username_env_key: str | None = None   # ИМЯ переменной окружения или null
    has_credentials: bool            # оба значения непустые в окружении процесса API

class MailAccountList(BaseModel):
    items: list[MailAccountItem]
    total: int
```

| Query | Тип | Описание |
|---|---|---|
| `is_active` | `bool`, необязательный | По умолчанию `None` → RLS отдаёт активные |
| `account_email` | `str \| None`, `max_length=254`, `pattern="^[^@\s]+@[^@\s]+\.[^@\s]+$"` | Фильтр по адресу (нормализуется в lower-case) |

Ответ `200`: `{"items": [MailAccountItem, ...], "total": N}`, сортировка `ORDER BY id`.
Ошибки: `503 db_unavailable`, `422` (невалидный `account_email`), `401 unauthorized`.
**`has_credentials` вычисляется на сервере** (проверка `os.environ.get(...)`), значение
переменной никогда не возвращается и не логируется.

### A-3. `GET /api/v1/mail/folders` — `account_email` в папке и фильтр

1. В `MailFolder` добавляется поле **`account_email: str | None = None`** — берётся из
   `JOIN mail_accounts a ON a.id = f.account_id` (`a.email`). Поле аддитивное; при отсутствии
   данных — `null` (контракт совместим со старыми фейками тестов).
2. Новый query-параметр `account_email` (та же валидация/нормализация, что в A-2) —
   фильтр `a.email = lower($N)`; существующие `account_id`, `scan_mode`, `is_selectable`
   продолжают работать и комбинируются по `AND`.
3. `PATCH /api/v1/mail/folders/{folder_id}` возвращает `MailFolder` с тем же новым полем.
4. Счётчик `total` = число элементов в ответе (как сейчас).

### A-4. `GET /api/v1/emails` — `account_email` в письме и фильтр

1. В `EmailItem` добавляется **`account_email: str | None = None`**
   (`LEFT JOIN mail_accounts a ON a.id = e.account_id`, `a.email`).
2. Новый query-параметр `account_email` (валидация/нормализация как в A-2) —
   фильтр по адресу ящика; существующие `limit`, `category`, `folder_id`, `status` сохраняются.

### A-5. `GET /api/v1/dashboard/summary` — разбивка по ящикам

В `MailSummary` добавляется список **`by_account: list[MailAccountSummary] = []`**
(аддитивно; существующие поля `accounts`, `folders_synced`, `folders_watched`,
`folders_skipped`, `emails_total`, `emails_new`, `emails_classified`, `last_sync_at` остаются
и считаются как раньше — по всем ящикам).

```python
class MailAccountSummary(BaseModel):
    account_id: int
    account_email: str
    folders_synced: int
    folders_watched: int            # is_selectable = TRUE
    folders_skipped: int            # флаг NAV_SCAN:SKIP
    emails_total: int
    emails_new: int                 # status = 'new'
    emails_classified: int          # status = 'classified'
    last_sync_at: datetime | None = None
```

Порядок — `ORDER BY account_id`. Ящик без папок/писем присутствует с нулями. Реализация —
одним SQL-агрегатом (`GROUP BY a.id`) в `AsyncpgGateway.fetch_dashboard`, без N+1.

### A-6. `POST /api/v1/mail/sync-folders`

Контракт ответа (`FolderSyncResult`) не меняется; семантика — синхронизация **всех**
активных ящиков (следствие A-1.4). `detail` — только строка сводки воркера.

### A-7. Критерии приёмки задачи А

- [ ] `GET /api/v1/mail/accounts` возвращает 3 ящика (при трёх активных строках в БД), без
      паролей в ответе; `has_credentials` соответствует наличию переменных в окружении.
- [ ] `GET /api/v1/mail/folders` и `GET /api/v1/emails` отдают `account_email` и фильтруют
      по `account_email`; невалидный адрес → `422`.
- [ ] `GET /api/v1/dashboard/summary` содержит `mail.by_account` из 3 элементов; старые поля
      валидны и не изменились.
- [ ] Недоступная БД → `503 db_unavailable` на всех перечисленных ручках.
- [ ] `agents/mail_worker.py --dry-run` показывает 3 активных ящика с маскированными адресами.
- [ ] `docs/api_spec.md` обновлён (§3.2, §3.3, §3.7, §4.2, §4.3, §4.12, §4.14 + новый §4.x
      «GET /api/v1/mail/accounts»).
- [ ] `ruff check api/ agents/ tests/` → exit 0; `pytest -q -p no:cacheprovider` → все passed.

## 4. Задача Б — Frontend (`feat/multi-mailbox-ui`)

**Владелец:** роль Frontend (`.clinerules/agents/frontend.md`).
**Зона:** `web/**` (включая `web/lib/api/types.ts`, `web/lib/api/client.ts`, `web/tests/**`),
`docs/handoff/SUMMARY-frontend.md`.

### Б-1. Типы и клиент

1. `web/lib/api/types.ts` (зеркало Pydantic-схем 1:1):
   - `MailAccountItem`, `MailAccountList`, `MailAccountSummary`;
   - `MailSummary.by_account?: readonly MailAccountSummary[]` (**опционально** — graceful
     fallback к API без нового поля);
   - `MailFolder.account_email?: string | null`, `EmailItem.account_email?: string | null`
     (**опционально** по той же причине).
2. `web/lib/api/client.ts`:
   - `fetchMailAccounts(query?, timeoutMs?)` → `GET /api/v1/mail/accounts` через серверный
     прокси (как остальные вызовы; ключ `API_ACCESS_KEY` в браузер не инлайнится);
   - `fetchMailFolders({ accountEmail })` и `fetchEmails({ accountEmail })` — новый
     query-параметр `account_email`;
   - ошибки — в существующем `ApiResult` (без изменения формы).

### Б-2. Страница `/email`: фильтр по ящику

1. Переключатель (**URL-состояние**, как существующие фильтры `status`/`category`):
   - «Все ящики» — `/email` (без `account`);
   - конкретный ящик — `/email?account=oshkines@mail.ru` (значение нормализуется в lower-case;
     неизвестный/невалидный `account` игнорируется, страница не падает).
2. Фильтр влияет на **папки** (`fetchMailFolders`) и на **ленту писем** (`fetchEmails`);
   счётчики сводки остаются общими (по всем ящикам) — подписи это явно отражают.
3. Ссылки-переключатели имеют `data-testid="email-account-filter"` (на контейнере) и
   `data-account="all" | "<email>"`, активный пункт помечен `aria-current="page"`.
4. Сброс фильтра — ссылка «сбросить фильтр» (существующий паттерн) ведёт на `/email`.

### Б-3. Бейдж аккаунта на карточках папок

В `web/components/cards/MailFolderChips.tsx` каждая плашка папки показывает бейдж аккаунта:
`account_email`, а при его отсутствии — фолбэк `#<account_id>` (или `ящик #<id>`).
Бейдж — текст (не только цвет), `data-testid="folder-account-badge"`; при одном ящике
бейдж не скрывается (контракт единообразен), но не ломает вёрстку на 375px.

### Б-4. Блок статуса подключённых ящиков

Новая Bento-карточка на `/email` (`testId="email-accounts-card"`):

- источник — `GET /api/v1/mail/accounts`;
- по каждому ящику: `email`, `label`, маркер статуса (активен/пропущен — текст + `data-status`),
  `last_sync_at`, число папок (`folders_synced`), предупреждение при `has_credentials = false`
  («нет учётных данных: проверьте <password_env_key>» — **только имя переменной**);
- **graceful fallback**: ручка недоступна (404/503/сеть) → карточка показывает причину
  (`describeApiFailure`) и подсказку «фильтр по ящику работает по данным папок»; страница
  отдаёт `200`, остальные карточки живут. Если `by_account` отсутствует в сводке — блок
  строится из `folders.items[].account_email` (уникальные значения) либо скрывается с
  пояснением, но не падает.

### Б-5. Чистые функции и тест

Логика фильтрации/группировки выносится в чистые хелперы (например,
`web/lib/email/mailbox.ts`: `normalizeAccountParam`, `buildEmailHref`, `filterFoldersByAccount`,
`groupAccountsFromFolders`, `accountStatusTone`), чтобы её покрывал `node --test` без рендера
компонентов (образец — `web/tests/security-proxy.test.mjs`, транспиляция через
`ts.transpileModule`).

Тест `web/tests/mail-accounts.test.mjs` (встроенный `node --test`, без новых npm-пакетов):

- «Все ящики» и конкретный ящик → корректные URL (`/email`, `/email?account=...`);
- нормализация (`OSHkines@Mail.RU` → `oshkines@mail.ru`), мусор/пустая строка → «Все ящики»;
- фильтрация папок по `account_email` и фолбэк по `account_id`;
- сборка статусов ящиков при отсутствии `by_account` (из папок) и при пустом списке;
- отсутствие значений секретов: в выводе хелперов только `email`/`label`/имена env-переменных.

### Б-6. Критерии приёмки задачи Б

- [ ] `/email` рендерится в состоянии «Все ящики» и в состоянии `?account=<email>`.
- [ ] На карточках папок виден бейдж аккаунта (email или `#id`).
- [ ] Блок статуса ящиков показывает 3 ящика с данными контракта; при недоступном
      `/api/v1/mail/accounts` — понятное сообщение, страница не падает (HTTP 200).
- [ ] `node --test tests/*.test.mjs` → все passed; `npm run typecheck` → exit 0;
      `npm run build` → exit 0.
- [ ] Значения паролей/ключей в UI и в бандле отсутствуют (только имена переменных).

## 5. Задача QA/Review (тесты по контракту + ревью)

**Владелец:** роль QA/Review (`.clinerules/agents/qa-review.md`), файлы `tests/**`
и `docs/handoff/SUMMARY-qa-review.md`.

Минимальный набор тестов (в `tests/test_blind_spots.py`; при выделении нового файла
`tests/test_mail_accounts.py` его подключает Оркестратор правкой `pytest.ini`):

| # | Тест | Что фиксирует |
|---|---|---|
| 1 | `/mail/accounts` → 200, 3 элемента, `password_env_key` — **имя** переменной, значения пароля в теле нет | Задача А-2, инвариант секретов |
| 2 | `has_credentials = false` при отсутствующей переменной окружения; значение не логируется | Задача А-2 |
| 3 | `/mail/accounts` при недоступной БД → `503 db_unavailable` (конверт, без DSN/стектрейса) | Инвариант 3 |
| 4 | `/mail/folders` → у каждой папки `account_email`; фильтр `?account_email=` сужает выборку; невалидный адрес → `422` | Задача А-3 |
| 5 | `/emails?account_email=` фильтрует ленту; `account_email` в элементе | Задача А-4 |
| 6 | `/dashboard/summary` → `mail.by_account` из 3 элементов; старые поля присутствуют; сумма по ящикам согласована с общими счётчиками | Задача А-5 |
| 7 | `MailAccount.password` читает значение из `os.environ` по `env_password_key`; в `repr`/`str` нет пароля; при пустом окружении `has_credentials == False` | Задача А-1 |
| 8 | `web/tests/mail-accounts.test.mjs` — фильтр/URL/фолбэк (пишет Frontend, QA проверяет наличие и осмысленность) | Задача Б-5 |

Ревью обеих веток — по `.clinerules/review.md` (чистый контекст, только чтение, находки с
`severity`/`file:line`/`scenario`/`fix`/`rule`), итог — `docs/handoff/SUMMARY-qa-review.md`
с вердиктом `APPROVE` или `REQUEST CHANGES`.

## 6. Definition of Done (обе задачи)

1. Код в зоне ответственности роли; чужие файлы не тронуты (проверяется `git diff --stat`).
2. `docs/api_spec.md` обновлён в том же PR (задача А).
3. Тесты по §5 зелёные; общий прогон: `ruff` exit 0, `pytest` все passed,
   `web`: `node --test` + `typecheck` + `build` exit 0.
4. Секреты не утекли: `git diff` без `.env`, `sk-…`, `postgresql://user:pass@`, `password=…`.
5. Handoff-отчёт роли создан в `docs/handoff/SUMMARY-<role>.md` (список файлов, команды
   проверки, SHA коммита).
6. Вердикт QA/Review — `APPROVE` (находки `blocker`/`high` отсутствуют).

## 7. Журнал решений (ведёт только Оркестратор)

| ID | Дата | Решение | Причина |
|---|---|---|---|
| R-01 | 19.12.2026 | В SQL/коде — `env_password_key`; в DTO API — поле `password_env_key` (значение — имя переменной) | Фактическая колонка схемы `001_init_schema.sql`; формулировка задачи использует `password_env_key`. Миграция переименования не требуется |
| R-02 | 19.12.2026 | Новые DTO-поля (`account_email`, `mail.by_account`, `account_email` в `MailFolder`/`EmailItem`) — аддитивные, со значениями по умолчанию/`null` | Обратная совместимость с существующими фейками и старым API |
| R-03 | 19.12.2026 | Фильтр по ящику в UI — через URL (`?account=<email>`), без клиентского состояния | Соответствует существующим фильтрам `status`/`category` на `/email` |
| R-04 | 19.12.2026 | Тесты задачи А — в `tests/test_blind_spots.py` (уже в `pytest.ini: testpaths`); отдельный файл подключает Оркестратор | `pytest.ini` ограничивает сбор двумя файлами; правка `pytest.ini` — зона Оркестратора |
| R-05 | 19.12.2026 | `has_credentials` вычисляется на сервере; значение пароля не покидает процесс API | Инвариант секретов; UI показывает только имя переменной |

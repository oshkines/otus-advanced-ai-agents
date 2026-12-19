# API-спецификация — AI Dev Navigator Backend (FastAPI)

> Версия: 1.0 · Дата: 23.11.2026 · Статус: реализовано (`api/main.py`), тесты — `tests/test_api_tdd.py`
> Связанные артефакты: `db/migrations/001_init_schema.sql`, `db/migrations/002_tighten_worker_grants.sql`,
> `db/migrations/003_rzhd_watch_rules.sql`, `CONTRACT-RZHD.md` (контур «графики вузов -> РЖД 90 дней»),
> `architecture.md` §7 (LLM Structured Output), `agents/mail_worker.py` (каскад DeepSeek),
> `agents/academic_calendar_watcher.py`, `agents/rzhd_watcher.py`, `web/` (потребитель API).

## 1. Назначение и рамки

REST-API — единственная точка доступа фронтенда Next.js (`web/`) к PostgreSQL (`ai_dev_navigator`).
Сервис отдаёт агрегаты для Bento-карточек дашборда, CRUD по доменным сущностям и AI-фичу
классификации с сохранением результата в БД.

| Параметр | Значение |
|---|---|
| Фреймворк | FastAPI 0.165 (Pydantic v2, Starlette) |
| ASGI-сервер | uvicorn, порт **8000** (`http://127.0.0.1:8000`) |
| Префикс API | `/api/v1` |
| Swagger UI | `http://127.0.0.1:8000/docs` |
| OpenAPI JSON | `http://127.0.0.1:8000/openapi.json` (ReDoc — `/redoc`) |
| Драйвер БД | `asyncpg` (пул `1..5` соединений, роль `navigator_worker` + RLS) |
| LLM | DeepSeek (`https://api.deepseek.com`) или OpenRouter (`https://openrouter.ai/api/v1`) |
| Запуск | `.\.venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000` |

### 1.1. CORS

Фронтенд живёт на порту `3000` (локально и на стенде `82.148.236.43`), поэтому origin-список
задаётся явно (никаких `*` — иначе браузер отклонит запросы с credentials):

```text
API_CORS_ORIGINS=http://localhost:3000,http://127.0.0.1:3000,http://82.148.236.43:3000
```

Значение из `.env` **дополняет** дефолтный список (`DEFAULT_CORS_ORIGINS` в `api/main.py`),
а не заменяет его. Разрешены методы `GET, POST, PATCH, DELETE, OPTIONS`, заголовки — любые,
`max_age=600`. Preflight `OPTIONS` обрабатывается middleware; запросы к `/api/v1/*` защищены `X-API-Key` (§1.2, §2.2).

В продакшн-деплое (см. `docs/RUNBOOK.md` §2, §4) обязательно указывается публичный
origin дашборда, иначе браузер заблокирует preflight интерактивных форм:

```text
API_CORS_ORIGINS=https://dashboard.example.com
```

### 1.2. Конфигурация (`.env`)

| Переменная | Назначение | Обязательна |
|---|---|---|
| `DATABASE_URL` | DSN роли `navigator_worker` (RLS: только активные ящики) | да (иначе `database.status=unavailable`) |
| `API_CORS_ORIGINS` | Дополнительные origin'ы фронтенда через запятую | нет |
| `LLM_PROVIDER` | `deepseek` (по умолчанию) или `openrouter` | нет |
| `ENV_DEEPSEEK_API_KEY` | Ключ DeepSeek (имя переменной уже используется воркером) | да для AI-фичи |
| `OPENROUTER_API_KEY` | Ключ OpenRouter (если `LLM_PROVIDER=openrouter`) | нет |
| `LLM_BASE_URL` | Переопределение base URL провайдера | нет |
| `LLM_MODEL` / `LLM_FALLBACK_MODEL` | Дефолтные модели, если строки в `ai_instructions` нет | нет |
| `ENV_MODE` | `development` (по умолчанию) или `production`: в production отключены `/docs`, `/redoc`, `/openapi.json` | нет |
| `API_ACCESS_KEY` | Общий ключ доступа к `/api/v1/*` в заголовке `X-API-Key`; его же читает сервер Next.js (`web/lib/api/client.ts`, Route Handlers) — в браузерный бандл ключ не инлайнится; плейсхолдер `CHANGE_ME` считается незаданным. `401 unauthorized` на `/api/v1/*` возвращается, если ключ задан (заголовок `X-API-Key` отсутствует/не совпал) **или** в `ENV_MODE=production` без валидного ключа (пусто/`CHANGE_ME` — fail-closed); в development без ключа — открытый режим | нет |
| `OPERATOR_PASSWORD` | Пароль оператора дашборда (только `web`): закрывает серверные прокси-ручки Next.js (`/api/backend/**`, `/api/ai/**`) сессией `POST /api/auth/login` → `httpOnly` cookie `nav_operator_session` (HMAC-SHA256); в `.env.example` плейсхолдер `CHANGE_ME` (считается незаданным) — на VPS обязательна замена; пусто/`CHANGE_ME` — fail-closed (`401`) | да на VPS |

Секреты в логи не попадают: DSN печатается в маскированном виде (`mask_dsn`), ключи — никогда.

Эксплуатационные пробы (вне `/api/v1`, без API-ключа, в OpenAPI не публикуются):
`GET /healthz` → `200 {"status": "ok"}` (живость процесса, БД не трогает);
`GET /readyz` → `200 {"status": "ok"}` после `SELECT 1` к PostgreSQL, при недоступной БД —
`503 {"detail": {"code": "db_unavailable", ...}}`. Все ответы API получают заголовки
`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.
Если задана `API_ACCESS_KEY`, запросы к `/api/v1/*` без совпадающего заголовка `X-API-Key`
получают `401 {"detail": {"code": "unauthorized", ...}}` (`OPTIONS`-preflight пропускается).
Тот же `401` действует в `ENV_MODE=production` без валидного ключа (пусто или плейсхолдер
`CHANGE_ME`) — fail-closed; в development без ключа `/api/v1/*` открыт.

## 2. Общие соглашения

### 2.1. Формат данных

* Только JSON (`Content-Type: application/json`), даты — ISO-8601 UTC (`2026-11-23T09:00:00+00:00`),
  даты без времени — `YYYY-MM-DD`.
* Денежные суммы — числа с плавающей точкой в рублях (`NUMERIC(10,2)` → `float`).
* Лишние поля во входных моделях запрещены (`extra="forbid"` → `422`), в ответах LLM — отбрасываются.
* `null` допустим для всех необязательных полей; отсутствие поля в `PATCH` = «не менять».
* Обязательные по смыслу строки не могут состоять из одних пробелов: `VacancyCreate.source`,
  `VacancyCreate.title`, `VacancyPatch.title`, `RzhdTicketCreate.direction_from`/`direction_to`,
  `ClassifyPreviewRequest.text` → `422` (пробелы по краям срезаются; проверка `_require_non_blank`,
  покрыта `tests/test_blind_spots.py`).

### 2.2. Конверт ошибок

Доменные ошибки (404/502/503) возвращаются в единой форме:

```json
{"detail": {"code": "db_unavailable", "message": "PostgreSQL недоступна: connection refused"}}
```

| HTTP | `code` | Причина |
|---|---|---|
| 401 | `unauthorized` | Задана `API_ACCESS_KEY` (или включён `ENV_MODE=production`), а заголовок `X-API-Key` отсутствует/не совпал (ответ с `WWW-Authenticate: ApiKey`) |
| 404 | `not_found` | Строки с таким `id` нет (или её скрывает RLS) |
| 422 | — (FastAPI default) | Нарушение Pydantic-схемы: `[{"loc": [...], "msg": ..., "type": ...}]` |
| 502 | `llm_unavailable` | Основная и резервная модели не ответили (таймаут/5xx/битый JSON) |
| 503 | `db_unavailable` | Пул не создан, БД недоступна, `asyncpg` бросил исключение |
| 500 | `internal_error` | Непредвиденная ошибка (детали — в логе сервера, не в ответе) |

`422` оставлен в «родном» формате FastAPI: его генерирует валидатор до входа в обработчик,
и переупаковка сломала бы машинную обработку на фронтенде.

Серверный прокси Next.js (`web/lib/api/server-proxy.ts`) при `401` от FastAPI (несовпадение
`API_ACCESS_KEY` или плейсхолдер `CHANGE_ME` в production) отдаёт браузеру
`502 {"detail":{"code":"api_key_mismatch","message":...}}`, чтобы UI не принимал это
за истёкшую сессию оператора и не зацикливал модалку входа.

Текст `message` не раскрывает внутренних подробностей: внутренние пути файловой
системы, DSN и сырые тексты исключений LLM-провайдера остаются в логе сервера
(`stdout`), а клиент получает только код и короткое описание. Любая необработанная
ошибка обработчика оборачивается в `500 internal_error` тем же конвертом.

### 2.3. RLS и least privilege (влияет на контракт)

API работает **той же ролью**, что и воркеры (`navigator_worker`), поэтому:

* `mail_accounts` — только `SELECT` + `UPDATE (last_sync_at, last_error, updated_at)`;
* `emails`, `valuable_spam`, `vacancies`, `rzhd_tickets`, `rzhd_watch_rules` — `SELECT/INSERT/UPDATE` (без `DELETE`);
* `rzhd_watch_rules` (миграция `003_rzhd_watch_rules.sql`) — RLS-политика `rzhd_watch_rules_worker_all`
  (`FOR ALL TO navigator_worker`), правила отключаются флагом `is_active`, а не удалением;
* `mail_folders` — полный CRUD;
* политика `vacancies_worker_active` запрещает `status = 'archived'` (`WITH CHECK`), поэтому
  `DELETE /vacancies/{id}` реализован как **мягкое скрытие** (`is_ignored = TRUE`), а не физическое удаление.

### 2.4. Хранение API-атрибутов без DDL

Роль API не владелец схемы (`has_schema_privilege('public','CREATE') = false`), поэтому добавлять
колонки рантаймом нельзя. Две UI-сущности хранятся в существующих «расширяемых» полях:

| API-поле | Где хранится | Чтение в SQL |
|---|---|---|
| `vacancies.is_ignored` | `vacancies.raw -> 'api' ->> 'is_ignored'` | `COALESCE((raw->'api'->>'is_ignored') IN ('true','t','1','yes'), FALSE)` |
| `vacancies.work_format` | `vacancies.raw -> 'api' ->> 'work_format'` | `NULLIF(lower(raw->'api'->>'work_format'), '')` |
| `mail_folders.scan_mode` | токен `NAV_SCAN:<mode>` в `mail_folders.flags TEXT[]` | разбор на стороне Python |

`raw` — штатная колонка «сырых данных источника», `flags` — штатный `TEXT[]` IMAP-флагов;
токены с префиксом `NAV_` принадлежат API, остальные — серверу IMAP. Такое решение сохраняет
least privilege и не требует миграции. Если владелец БД позже добавит нативные колонки (§8.5),
контракт API не изменится, а переключение SQL локализовано в `_vacancy_columns` (выражения
`WORK_FORMAT_SQL` / `IGNORED_SQL`) и `derive_scan_mode`.
## 3. Pydantic-модели (контракт)

Модели объявлены в `api/main.py`; ниже — их нормативный вид. Все модели — Pydantic v2.

### 3.1. Системные

```python
class DatabaseHealth(BaseModel):
    status: Literal["ok", "unavailable"]
    latency_ms: int | None = None          # SELECT 1, округление до мс
    pool_size: int | None = None
    pool_free: int | None = None
    target: str | None = None              # mask_dsn(DATABASE_URL)

class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    generated_at: datetime
    database: DatabaseHealth
    ai: AiProviderHealth

class AiProviderHealth(BaseModel):
    provider: Literal["deepseek", "openrouter"]
    base_url: str
    ready: bool                            # найден ли API-ключ в окружении
    model: str                             # основная модель классификатора
    fallback_model: str
```

### 3.2. Дашборд

```python
class MailAccountSummary(BaseModel):
    account_id: int
    account_email: str
    folders_synced: int = 0
    folders_watched: int = 0               # is_selectable = TRUE
    folders_skipped: int = 0               # флаг NAV_SCAN:SKIP
    emails_total: int = 0
    emails_new: int = 0                    # status = "new"
    emails_classified: int = 0             # status = "classified"
    last_sync_at: datetime | None = None

class MailSummary(BaseModel):
    accounts: int
    folders_synced: int
    folders_watched: int                   # is_selectable = TRUE
    folders_skipped: int                   # scan_mode = "skip"
    emails_total: int
    emails_new: int                        # status = "new"
    emails_classified: int                 # status = "classified"
    last_sync_at: datetime | None
    by_account: list[MailAccountSummary] = []   # аддитивно (R-02): разбивка по ящикам, ORDER BY account_id

class TagCount(BaseModel):
    tag: str
    count: int

class ValuableSpamItem(BaseModel):
    id: int
    spam_tag: str | None
    spam_url: str | None
    summary: str
    sender: str
    subject: str
    received_at: datetime

class ValuableSpamSummary(BaseModel):
    total: int
    last_7_days: int
    top_tags: list[TagCount]               # [{"tag": "promo", "count": 3}], до 5 тегов
    latest: list[ValuableSpamItem]         # последние 3 записи, created_at DESC

class VacancySummary(BaseModel):
    total: int
    active: int                            # status IN ("new","viewed") AND NOT is_ignored
    ignored: int
    by_work_format: dict[str, int]         # remote / hybrid / office / unknown
    last_published_at: datetime | None

class RzhdSummary(BaseModel):
    total: int
    watching: int
    available: int                         # status = "available" OR seats_available > 0
    booked: int
    nearest_travel_date: date | None
    cheapest_price_rub: float | None

class AiSummary(BaseModel):
    classifier_model: str | None
    fallback_model: str | None
    max_tokens: int | None
    instructions_active: int

class DashboardSummary(BaseModel):
    generated_at: datetime
    database: DatabaseHealth
    mail: MailSummary
    valuable_spam: ValuableSpamSummary
    vacancies: VacancySummary
    rzhd: RzhdSummary
    ai: AiSummary
```
### 3.3. Почтовые папки

```python
ScanMode = Literal["full", "headers", "skip"]   # полное тело / только заголовки / не сканировать

class MailFolder(BaseModel):
    id: int
    account_id: int
    name: str
    raw_name: str | None                     # сырой IMAP-путь (modified UTF-7)
    special_use: str | None
    is_selectable: bool
    scan_mode: ScanMode
    unread_count: int
    message_count: int
    last_synced_at: datetime
    account_email: str | None = None         # аддитивно (R-02): адрес ящика из JOIN mail_accounts

class MailFolderPatch(BaseModel):                  # extra="forbid"
    is_selectable: bool | None = None
    scan_mode: ScanMode | None = None
    # хотя бы одно поле обязательно -> иначе 422

class MailFolderList(BaseModel):
    items: list[MailFolder]
    total: int

class FolderSyncResult(BaseModel):
    status: Literal["ok", "partial", "error"]      # итог POST /mail/sync-folders
    exit_code: int
    folders_saved: int | None
    failures: int
    folders_total: int
    duration_ms: int
    detail: str | None
```

### 3.4. Вакансии

```python
WorkFormat = Literal["remote", "hybrid", "office"]
VacancyStatus = Literal["new", "viewed", "applied", "rejected"]

class Vacancy(BaseModel):
    id: int
    source: str
    external_id: str
    title: str
    company: str
    stack: list[str]
    tags: list[str]
    salary_min: float | None
    salary_max: float | None
    currency: str
    url: str | None
    published_at: datetime | None
    status: VacancyStatus
    score: int | None
    work_format: WorkFormat | None
    is_ignored: bool
    created_at: datetime
    updated_at: datetime

class VacancyCreate(BaseModel):                 # extra="forbid"
    source: str = Field(min_length=1, max_length=64)
    external_id: str | None = None              # None -> sha1(source|title|url)
    title: str = Field(min_length=1, max_length=300)
    company: str = ""
    stack: list[str] = []
    tags: list[str] = []
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    currency: str = Field(default="RUB", max_length=8)
    url: str | None = None                      # только http(s)
    published_at: datetime | None = None
    status: VacancyStatus = "new"
    score: int | None = Field(default=None, ge=0, le=100)
    work_format: WorkFormat | None = None
    is_ignored: bool = False
    description: str | None = Field(default=None, max_length=20000)   # в raw.api.description
    # salary_max >= salary_min -> иначе 422

class VacancyPatch(BaseModel):                  # extra="forbid", хотя бы одно поле
    status: VacancyStatus | None = None
    is_ignored: bool | None = None
    work_format: WorkFormat | None = None
    score: int | None = Field(default=None, ge=0, le=100)
    url: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=300)
    company: str | None = None

class VacancyList(BaseModel):
    items: list[Vacancy]
    total: int
    limit: int
    offset: int
```

### 3.5. Билеты РЖД

```python
CarType = Literal["coupe", "platzkart", "sv", "sitting", "luxury"]
TicketStatus = Literal["watching", "available", "booked", "expired", "cancelled"]

class RzhdTicket(BaseModel):
    id: int
    direction_from: str
    direction_to: str
    travel_date: date
    train_number: str
    car_type: CarType
    seats_available: int
    price_rub: float | None
    booking_url: str | None
    status: TicketStatus
    passenger_name: str | None
    trip_window_start: date | None
    trip_window_end: date | None
    notified_at: datetime | None
    created_at: datetime
    updated_at: datetime

class RzhdTicketCreate(BaseModel):              # extra="forbid"
    direction_from: str = Field(min_length=1, max_length=120)
    direction_to: str = Field(min_length=1, max_length=120)
    travel_date: date
    train_number: str = Field(default="", max_length=32)
    car_type: CarType
    seats_available: int = Field(default=0, ge=0)
    price_rub: float | None = Field(default=None, ge=0)
    booking_url: str | None = None              # только http(s)
    status: TicketStatus = "watching"
    passenger_name: str | None = Field(default=None, max_length=120)
    trip_window_start: date | None = None
    trip_window_end: date | None = None         # end >= start -> иначе 422
    raw: dict[str, Any] | None = None

class RzhdTicketList(BaseModel):
    items: list[RzhdTicket]
    total: int
```
### 3.6. AI-классификация

```python
Category = Literal["WHITELIST", "CRITICAL", "VACANCY", "SPAM_VALUABLE", "SPAM"]

class AiClassification(BaseModel):
    """Строгий Structured Output модели (схема = JSON Schema в §5.2)."""
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    category: Category
    summary: str = ""                          # 1-2 предложения по-русски, <= 600 символов
    spam_tag: str | None = None                # promo / sale / coupon, <= 64 символов
    spam_url: str | None = None                # только http(s), иначе None
    work_format: WorkFormat | None = None      # заполняет только kind="vacancy"
    # priority — computed_field: WHITELIST|CRITICAL|VACANCY|SPAM_VALUABLE -> "HIGH", SPAM -> "LOW"

class ClassifyPreviewRequest(BaseModel):       # extra="forbid"
    kind: Literal["email", "vacancy"] = "email"
    text: str = Field(min_length=1, max_length=20000)     # тело письма / описание вакансии
    subject: str = Field(default="", max_length=400)
    sender: str = Field(default="", max_length=400)
    sender_name: str = Field(default="", max_length=200)
    vacancy_title: str = Field(default="", max_length=300)
    company: str = Field(default="", max_length=300)
    url: str | None = None
    stack: list[str] = []
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    account_id: int | None = None              # None -> первый активный ящик (RLS)
    external_id: str | None = None             # None -> sha1(sender|subject|received_at)
    received_at: datetime | None = None        # None -> now(UTC)
    persist: bool = True                       # False -> «сухой» прогон без записи в БД
    # kind="email"   -> text обязателен (тема/отправитель опциональны)
    # kind="vacancy" -> vacancy_title обязателен (или непустой subject)

class AiRun(BaseModel):
    provider: Literal["deepseek", "openrouter"]
    model: str                                 # основная модель из ai_instructions
    used_model: str                            # фактически ответившая модель
    fallback_model: str
    fallback_used: bool
    attempts: int                              # сколько запросов к LLM сделано
    max_tokens: int                            # бюджет из ai_instructions (кап 1024)
    temperature: float
    timeout_sec: float
    latency_ms: int
    json_mode: bool

class PersistedRecords(BaseModel):
    email_id: int | None = None
    valuable_spam_id: int | None = None
    vacancy_id: int | None = None

class ClassifyPreviewResponse(BaseModel):
    kind: Literal["email", "vacancy"]
    classification: AiClassification
    ai: AiRun
    persisted: PersistedRecords
```

### 3.7. Лента писем

```python
EmailStatus = Literal["new", "classified", "notified", "ignored", "deleted", "error"]

class EmailItem(BaseModel):
    id: int
    account_id: int
    folder_id: int | None                    # NULL — письмо вне известной папки
    folder_name: str | None                  # из LEFT JOIN mail_folders
    message_id: str | None
    external_id: str                         # дедупликация IMAP (Message-ID)
    sender: str
    sender_name: str
    subject: str
    received_at: datetime
    category: Category | None                # вердикт ИИ (те же 5 значений §3.6)
    priority: Literal["HIGH", "LOW"] | None
    ai_summary: str | None                   # emails.summary
    spam_tag: str | None
    spam_url: str | None
    status: EmailStatus
    is_seen: bool
    is_deleted: bool
    ai_model: str | None
    error_text: str | None
    processed_at: datetime | None
    created_at: datetime
    account_email: str | None = None         # аддитивно (R-02): адрес ящика из LEFT JOIN mail_accounts

class EmailList(BaseModel):
    items: list[EmailItem]
    total: int                               # сколько пришло в ответе
    limit: int
```

### 3.8. Почтовые ящики

```python
class MailAccountItem(BaseModel):
    id: int
    email: str                               # всегда lower-case, как в mail_accounts
    label: str
    imap_host: str
    imap_port: int
    is_active: bool
    last_sync_at: datetime | None = None
    last_error: str | None = None            # обрезан до 500 символов, без секретов
    folders_synced: int = 0                  # count(mail_folders) по аккаунту
    password_env_key: str                    # ИМЯ переменной окружения, не значение (R-01)
    username_env_key: str | None = None      # ИМЯ переменной окружения или null
    has_credentials: bool = False            # оба значения непустые в окружении процесса API (R-05)

class MailAccountList(BaseModel):
    items: list[MailAccountItem]
    total: int
```

Пароль в БД не хранится: `mail_accounts.env_password_key` содержит только имя переменной
окружения, а значение читает процесс воркера. API возвращает это имя в поле `password_env_key`
(соответствие формулировке задачи, см. `CONTRACT.md` §7, R-01) и **никогда** не возвращает
и не логирует значение переменной: `has_credentials` вычисляется на сервере по
`os.environ.get(...)` внутри процесса API (R-05).

### 3.9. Правила мониторинга РЖД (`rzhd_watch_rules`, `CONTRACT-RZHD.md`)

```python
RzhdWindowStatus = Literal["waiting_window", "pre_open_burst", "active_watch", "expired"]

class RzhdRule(BaseModel):
    id: int
    source_id: str                           # spbau | spbstu | manual | ...
    university_name: str = ""                # «Алфёровский университет (СПбАУ)»
    student_label: str = ""                  # «Сын (СПбАУ)», «Дочка (СПбПУ)»
    label: str = ""
    from_station: str
    to_station: str
    target_date: date                        # дата поездки
    days_before_open: int = 90
    car_types: list[CarType]
    max_price_rub: float | None = None
    academic_period: str | None = None
    is_active: bool = True
    last_checked_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    sales_open_date: date                    # target_date - days_before_open (90 дней)
    days_until_open: int                     # sales_open_date - today (может быть < 0)
    window_status: RzhdWindowStatus          # см. таблицу ниже

class RzhdRuleCreate(BaseModel):             # extra="forbid"
    source_id: str = Field(default="manual", min_length=1, max_length=64,
                           pattern=r"^[a-z0-9_-]+$")
    university_name: str = Field(default="", max_length=200)
    student_label: str = Field(default="", max_length=120)
    label: str = Field(default="", max_length=200)
    from_station: str = Field(min_length=1, max_length=120)
    to_station: str = Field(min_length=1, max_length=120)
    target_date: date
    days_before_open: int = Field(default=90, ge=1, le=365)
    car_types: list[CarType] = ["coupe", "platzkart", "sv"]   # непустой, без дублей
    max_price_rub: float | None = Field(default=None, ge=0)
    academic_period: str | None = Field(default=None, max_length=120)
    is_active: bool = True
    # from_station/to_station не из пробелов и не совпадают -> иначе 422

class RzhdRulePatch(BaseModel):              # extra="forbid", хотя бы одно поле
    is_active: bool | None = None
    days_before_open: int | None = Field(default=None, ge=1, le=365)
    car_types: list[CarType] | None = None
    max_price_rub: float | None = Field(default=None, ge=0)
    label: str | None = Field(default=None, max_length=200)
    student_label: str | None = Field(default=None, max_length=120)
    university_name: str | None = Field(default=None, max_length=200)
    academic_period: str | None = Field(default=None, max_length=120)
    target_date: date | None = None

class RzhdRuleList(BaseModel):
    items: list[RzhdRule]
    total: int
```

Окно продажи (`CONTRACT-RZHD.md` §4):

| `window_status` | Условие | Смысл |
|---|---|---|
| `expired` | `target_date < today` | поездка прошла |
| `waiting_window` | `days_until_open > 3` | продажа ещё не открыта |
| `pre_open_burst` | `1 <= days_until_open <= 3` | продажа откроется в ближайшие 3 дня |
| `active_watch` | `days_until_open <= 0` и `target_date >= today` | продажа открыта, ловим места |

`sales_open_date`, `days_until_open` и `window_status` вычисляются API из `target_date`
и `days_before_open` (та же формула в `agents/rzhd_watcher.py:compute_window`).

## 4. Эндпоинты

### 4.1. `GET /api/v1/health`

Проверка живости сервиса. Всегда `200`, даже если БД лежит (`status = "degraded"`) — чтобы
мониторинг видел сам сервис, а не только его зависимость.

```json
{
  "status": "ok",
  "version": "1.0.0",
  "generated_at": "2026-11-23T10:15:03.412+00:00",
  "database": {"status": "ok", "latency_ms": 12, "pool_size": 1, "pool_free": 1, "target": "82.148.236.43:5432/ai_dev_navigator"},
  "ai": {"provider": "deepseek", "base_url": "https://api.deepseek.com", "ready": true,
         "model": "deepseek-chat", "fallback_model": "deepseek-reasoner"}
}
```

### 4.2. `GET /api/v1/dashboard/summary`

Агрегированная сводка для Bento-карточек: один запрос вместо 7. Все счётчики считаются SQL-агрегатами
под RLS (`navigator_worker` видит только активные ящики и неархивные вакансии).

```json
{
  "generated_at": "2026-11-23T10:15:03.412+00:00",
  "database": {"status": "ok", "latency_ms": 12, "pool_size": 1, "pool_free": 1, "target": "82.148.236.43:5432/ai_dev_navigator"},
  "mail": {"accounts": 3, "folders_synced": 26, "folders_watched": 26, "folders_skipped": 0,
           "emails_total": 3, "emails_new": 1, "emails_classified": 2, "last_sync_at": "2026-12-19T08:05:00+00:00",
           "by_account": [
             {"account_id": 1, "account_email": "oshkines@mail.ru", "folders_synced": 19,
              "folders_watched": 19, "folders_skipped": 0, "emails_total": 2, "emails_new": 1,
              "emails_classified": 1, "last_sync_at": "2026-12-19T08:00:00+00:00"},
             {"account_id": 2, "account_email": "oshkines@yandex.ru", "folders_synced": 7,
              "folders_watched": 7, "folders_skipped": 0, "emails_total": 1, "emails_new": 0,
              "emails_classified": 1, "last_sync_at": "2026-12-19T08:05:00+00:00"},
             {"account_id": 3, "account_email": "evgeniy.oshkin@gmail.com", "folders_synced": 0,
              "folders_watched": 0, "folders_skipped": 0, "emails_total": 0, "emails_new": 0,
              "emails_classified": 0, "last_sync_at": null}
           ]},
  "valuable_spam": {"total": 0, "last_7_days": 0, "top_tags": [], "latest": []},
  "vacancies": {"total": 0, "active": 0, "ignored": 0,
                "by_work_format": {"remote": 0, "hybrid": 0, "office": 0, "unknown": 0},
                "last_published_at": null},
  "rzhd": {"total": 0, "watching": 0, "available": 0, "booked": 0,
           "nearest_travel_date": null, "cheapest_price_rub": null},
  "ai": {"classifier_model": "deepseek-chat", "fallback_model": "deepseek-reasoner",
         "max_tokens": 400, "instructions_active": 2}
}
```

| Код | Когда |
|---|---|
| 200 | Сводка собрана |
| 503 | `db_unavailable` — пул не создан, БД не ответила или `asyncpg` бросил исключение |

Поля `accounts`, `folders_*`, `emails_*`, `last_sync_at` считаются по **всем** активным ящикам
(как раньше). Аддитивное поле `mail.by_account` (`CONTRACT.md` A-5, R-02) добавляет разбивку по
ящикам: `ORDER BY account_id`, ящик без папок и писем присутствует с нулями; суммы по ящикам
согласованы с общими счётчиками. Разбивка считается **одним** SQL-агрегатом (`GROUP BY
account_id` по `mail_folders` и `emails`), без N+1-запросов.

### 4.3. `GET /api/v1/mail/folders`

Снимок папок IMAP (`mail_folders`) с вычисленным `scan_mode`.

| Query | Тип | Описание |
|---|---|---|
| `account_id` | int ≥ 1 | Фильтр по ящику |
| `scan_mode` | `full\|headers\|skip` | Фильтр по вычисленному режиму |
| `is_selectable` | bool | Только выбранные (`true`) или исключённые (`false`) папки |
| `account_email` | str ≤ 254, `^[^@\s]+@[^@\s]+\.[^@\s]+$` | Фильтр по адресу ящика (нормализуется в lower-case), `a.email = lower($N)`; комбинируется с остальными по `AND` |

```json
{"items": [{"id": 12, "account_id": 1, "name": "INBOX", "raw_name": "INBOX",
            "special_use": "\\Inbox",
            "is_selectable": true, "scan_mode": "full", "unread_count": 3,
            "message_count": 1042, "last_synced_at": "2026-11-23T09:58:11+00:00",
            "account_email": "oshkines@mail.ru"}],
 "total": 1}
```

`account_email` берётся из `LEFT JOIN mail_accounts a ON a.id = f.account_id` (`a.email`); поле
аддитивное (R-02), при отсутствии данных — `null`. `total` равен числу элементов в ответе.

Ошибки: `422` — невалидный `account_email`, `scan_mode` вне перечня; `503 db_unavailable`.

### 4.4. `PATCH /api/v1/mail/folders/{folder_id}`

Обновление режима сканирования и выбора папки. Чтение-изменение-запись выполняется в одной
транзакции (`SELECT ... FOR UPDATE`), IMAP-флаги папки сохраняются, токен `NAV_SCAN:*` заменяется.

```http
PATCH /api/v1/mail/folders/12
{"scan_mode": "headers", "is_selectable": true}
```

| Код | Когда |
|---|---|
| 200 | Обновлённая `MailFolder` (включая `account_email` — тот же JOIN, что и в списке) |
| 404 | `not_found` — папки нет (или она вне RLS-видимости) |
| 422 | `scan_mode` вне перечня, пустое тело, лишние поля |

### 4.5. `GET /api/v1/vacancies`

| Query | Тип | Описание |
|---|---|---|
| `status` | `new\|viewed\|applied\|rejected` | Статус |
| `work_format` | `remote\|hybrid\|office` | Формат работы |
| `is_ignored` | bool | `false` — только активные, `true` — игнорируемые |
| `q` | str ≤ 120 | Поиск по `title`/`company` (ILIKE) |
| `limit` | 1..200, по умолчанию 50 | Размер страницы |
| `offset` | ≥ 0, по умолчанию 0 | Смещение |

```json
{"items": [{"id": 7, "source": "hh.ru", "external_id": "42", "title": "C++ Developer",
            "company": "AlferSoft", "stack": ["C++20"], "tags": ["remote"],
            "salary_min": 180000.0, "salary_max": 240000.0, "currency": "RUB",
            "url": "https://hh.ru/vacancy/42", "published_at": "2026-11-20T08:00:00+00:00",
            "status": "new", "score": 88, "work_format": "remote", "is_ignored": false,
            "created_at": "2026-11-20T08:01:00+00:00", "updated_at": "2026-11-20T08:01:00+00:00"}],
 "total": 1, "limit": 50, "offset": 0}
```

Сортировка — `published_at DESC NULLS LAST, id DESC` (свежие сверху, детерминированно при равенстве).
### 4.6. `POST /api/v1/vacancies`

Идемпотентная вставка (UPSERT по `UNIQUE (source, external_id)`): повторный POST того же
предложения обновляет поля и **не плодит дубли** — так же работает `agents/vacancy_scanner.py`.

```http
POST /api/v1/vacancies
{"source": "hh.ru", "external_id": "42", "title": "C++ Developer", "company": "AlferSoft",
 "stack": ["C++20"], "salary_min": 180000, "salary_max": 240000,
 "url": "https://hh.ru/vacancy/42", "work_format": "remote", "is_ignored": false}
```

| Код | Когда |
|---|---|
| 201 | Строка создана (ответ — `Vacancy`) |
| 200 | Строка уже была — обновлена (`Vacancy` с новыми полями) |
| 422 | Нет `title`/`source`, `salary_max < salary_min`, `work_format` вне перечня, `extra` поля |
| 503 | `db_unavailable` |

### 4.7. `PATCH /api/v1/vacancies/{vacancy_id}`

Управление игнором по формату работы: `{"work_format": "office", "is_ignored": true}`.
Фильтр на фронтенде: «показывать только удалёнку» = `GET /vacancies?work_format=remote&is_ignored=false`.

| Код | Когда |
|---|---|
| 200 | Обновлённая `Vacancy` |
| 404 | `not_found` |
| 422 | Пустое тело, невалидные значения, `extra` поля |
| 503 | `db_unavailable` |

### 4.8. `DELETE /api/v1/vacancies/{vacancy_id}`

Мягкое скрытие: `is_ignored = TRUE` (RLS-политика `vacancies_worker_active` запрещает
`status = 'archived'`, а роль `navigator_worker` не имеет `DELETE`). Данные сохраняются —
скрытую вакансию можно вернуть тем же `PATCH`. Ответ — `200` с обновлённой `Vacancy`.

| Код | Когда |
|---|---|
| 200 | Скрыто, `is_ignored = true` |
| 404 | `not_found` |
| 503 | `db_unavailable` |

### 4.9. `GET /api/v1/rzhd/tickets`

| Query | Тип | Описание |
|---|---|---|
| `status` | `watching\|available\|booked\|expired\|cancelled` | Статус |
| `car_type` | `coupe\|platzkart\|sv\|sitting\|luxury` | Тип вагона |
| `direction_from` / `direction_to` | str | Направление (ILIKE, регистр не важен) |
| `travel_date_from` / `travel_date_to` | date | Окно дат отправления |
| `only_available` | bool | `seats_available > 0` |
| `limit` / `offset` | 1..200 / ≥ 0 | Пагинация |

Сортировка — `travel_date ASC, price_rub ASC NULLS LAST, id ASC` (что покупать в первую очередь).
Ответ — `{"items": [RzhdTicket], "total": N}`.

### 4.10. `POST /api/v1/rzhd/tickets`

UPSERT по `UNIQUE (direction_from, direction_to, travel_date, train_number, car_type)` —
повторный опрос вотчера не создаёт дубли.

```http
POST /api/v1/rzhd/tickets
{"direction_from": "Санкт-Петербург", "direction_to": "Москва",
 "travel_date": "2026-12-26", "train_number": "016А", "car_type": "coupe",
 "seats_available": 12, "price_rub": 4820, "booking_url": "https://ticket.rzd.ru/...",
 "status": "available", "trip_window_start": "2026-12-26", "trip_window_end": "2027-01-09"}
```

| Код | Когда |
|---|---|
| 201 | Рейс добавлен |
| 200 | Рейс уже наблюдался — обновлены места/цена/статус |
| 422 | Нет направления/даты/типа вагона, `trip_window_end < trip_window_start`, `extra` поля |
| 503 | `db_unavailable` |

### 4.11. `POST /api/v1/ai/classify-preview`

Сквозной бизнес-сценарий: текст → LLM (DeepSeek/OpenRouter) → строгий Structured Output →
сохранение в PostgreSQL → структурированный ответ фронтенду. Полный алгоритм — §5.

```http
POST /api/v1/ai/classify-preview
{"kind": "email", "sender": "promo@shop.ru", "sender_name": "Shop",
 "subject": "Промокод на 5000 ₽ до воскресенья",
 "text": "Только сегодня: промокод SALE5000 на всё. https://shop.ru/promo",
 "account_id": 1}
```

```json
{
  "kind": "email",
  "classification": {"category": "SPAM_VALUABLE", "priority": "HIGH",
                     "summary": "Промокод SALE5000 на 5000 ₽ действует до воскресенья.",
                     "spam_tag": "promo", "spam_url": "https://shop.ru/promo",
                     "work_format": null},
  "ai": {"provider": "deepseek", "model": "deepseek-chat", "used_model": "deepseek-chat",
         "fallback_model": "deepseek-reasoner", "fallback_used": false, "attempts": 1,
         "max_tokens": 400, "temperature": 0.1, "timeout_sec": 15.0,
         "latency_ms": 1840, "json_mode": true},
  "persisted": {"email_id": 13, "valuable_spam_id": 4, "vacancy_id": null}
}
```

| Код | Когда |
|---|---|
| 200 | Классификация получена и (при `persist=true`) сохранена |
| 422 | `text` пуст/длиннее 20000, `kind="vacancy"` без `vacancy_title`, `extra` поля |
| 502 | `llm_unavailable` — обе модели не ответили за `3` попытки каждая |
| 503 | `db_unavailable` — не удалось прочитать `ai_instructions` или сохранить результат |

### 4.12. `GET /api/v1/emails`

Лента обработанных писем из таблицы `emails`. Имя папки приходит из
`LEFT JOIN mail_folders` (`folder_id` может быть `NULL`), сортировка — `created_at DESC, id DESC`.

| Query | Тип | Описание |
|---|---|---|
| `limit` | 1..200, по умолчанию 20 | Размер ленты |
| `category` | `WHITELIST\|CRITICAL\|VACANCY\|SPAM_VALUABLE\|SPAM` | Категория ИИ |
| `folder_id` | int ≥ 1 | Только письма указанной папки |
| `status` | `new\|classified\|notified\|ignored\|deleted\|error` | Статус обработки |
| `account_email` | str ≤ 254, `^[^@\s]+@[^@\s]+\.[^@\s]+$` | Фильтр по адресу ящика (нормализуется в lower-case), `a.email = lower($N)` |

```json
{"items": [{"id": 55, "account_id": 1, "folder_id": 12, "folder_name": "INBOX",
            "message_id": "<vacancy-42@alfersoft.ru>", "external_id": "vacancy-42@alfersoft.ru",
            "sender": "hr@alfersoft.ru", "sender_name": "AlferSoft HR",
            "subject": "Стажировка C++ разработчик, зимний набор",
            "received_at": "2026-11-23T09:40:00+00:00", "category": "VACANCY",
            "priority": "HIGH", "ai_summary": "Стажировка C++20, дедлайн отклика 05.12.2026.",
            "spam_tag": null, "spam_url": null, "status": "classified",
            "is_seen": false, "is_deleted": false, "ai_model": "deepseek-chat",
            "error_text": null, "processed_at": "2026-11-23T09:41:00+00:00",
            "created_at": "2026-11-23T09:42:00+00:00", "account_email": "oshkines@mail.ru"}],
 "total": 1, "limit": 20}
```

`account_email` приходит из `LEFT JOIN mail_accounts a ON a.id = e.account_id` (`a.email`); поле
аддитивное (R-02), при отсутствии данных — `null`. Фильтр `account_email` работает вместе с
`limit`, `category`, `folder_id`, `status` (условия объединяются по `AND`).

Ошибки: `422` — `category`/`status`/`account_email` вне контракта, `limit` вне 1..200;
`503 db_unavailable`.

### 4.13. `POST /api/v1/mail/sync-folders`

Инициирует одноразовый IMAP `LIST` → UPSERT `mail_folders`, переиспользуя штатный режим воркера
(`agents/mail_worker.py --sync-folders`, таймаут 180 с). После завершения API перечитывает снимок
папок и возвращает `FolderSyncResult` (§3.3) — `folders_total` уже по данным PostgreSQL.

```json
{"status": "ok", "exit_code": 0, "folders_saved": 19, "failures": 0,
 "folders_total": 19, "duration_ms": 2158,
 "detail": "SYNC-FOLDERS: ящиков=1, папок сохранено=19, ошибок=0"}
```

| Код | Когда |
|---|---|
| 200 | Процесс завершён (успех или `status = "error"` с причиной в `detail`) |
| 503 | `db_unavailable` — пул не создан, снимок папок прочитать нечем |

`detail` содержит только строку-сводку воркера (`SYNC-FOLDERS: ...`) либо код
выхода процесса: внутренние пути файловой системы, `stderr` целиком и сырые
тексты исключений в ответ не попадают (они остаются в логах `api`).

### 4.14. Сводная таблица

| Метод | Путь | Успех | Ошибки |
|---|---|---|---|
| GET | `/healthz` | 200 | — (вне `/api/v1`, без API-ключа; БД не трогает) |
| GET | `/readyz` | 200 | 503 (`db_unavailable`, если `SELECT 1` не прошёл) |
| GET | `/api/v1/health` | 200 | 401 (если задан `API_ACCESS_KEY` или `ENV_MODE=production` без валидного ключа — fail-closed) |
| GET | `/api/v1/dashboard/summary` | 200 | 503 |
| GET | `/api/v1/mail/accounts` | 200 | 422, 503 |
| GET | `/api/v1/mail/folders` | 200 | 422, 503 |
| PATCH | `/api/v1/mail/folders/{id}` | 200 | 404, 422, 503 |
| GET | `/api/v1/emails` | 200 | 422, 503 |
| POST | `/api/v1/mail/sync-folders` | 200 | 503 |
| GET | `/api/v1/vacancies` | 200 | 422, 503 |
| POST | `/api/v1/vacancies` | 201/200 | 422, 503 |
| PATCH | `/api/v1/vacancies/{id}` | 200 | 404, 422, 503 |
| DELETE | `/api/v1/vacancies/{id}` | 200 | 404, 503 |
| GET | `/api/v1/rzhd/tickets` | 200 | 422, 503 |
| POST | `/api/v1/rzhd/tickets` | 201/200 | 422, 503 |
| GET | `/api/v1/rzhd/rules` | 200 | 422, 503 |
| POST | `/api/v1/rzhd/rules` | 201/200 | 422, 503 |
| PATCH | `/api/v1/rzhd/rules/{id}` | 200 | 404, 422, 503 |
| POST | `/api/v1/ai/classify-preview` | 200 | 422, 502, 503 |

Ко всем ручкам `/api/v1/*` добавляются: `401 unauthorized`, если задана `API_ACCESS_KEY`
и заголовок `X-API-Key` отсутствует/не совпал (§2.2) либо если в `ENV_MODE=production`
валидный ключ не задан (пусто/`CHANGE_ME` — fail-closed); и `500 internal_error` в едином
конверте при непредвиденной ошибке (детали — только в логе `api`).

### 4.15. `GET /api/v1/mail/accounts`

Список почтовых ящиков (`mail_accounts`) для UI: три активных ящика одновременно, без секретов.

| Query | Тип | Описание |
|---|---|---|
| `is_active` | bool | По умолчанию не задан → RLS-политика отдаёт только `is_active = TRUE` |
| `account_email` | str ≤ 254, `^[^@\s]+@[^@\s]+\.[^@\s]+$` | Фильтр по адресу (`lower(a.email) = $N`), нормализуется в lower-case |

```json
{"items": [{"id": 1, "email": "oshkines@mail.ru", "label": "Main Mail.ru mailbox",
            "imap_host": "imap.mail.ru", "imap_port": 993, "is_active": true,
            "last_sync_at": "2026-12-19T08:00:00+00:00", "last_error": null,
            "folders_synced": 19, "password_env_key": "ENV_MAIL_PRIMARY_PASSWORD",
            "username_env_key": "ENV_MAIL_PRIMARY_USERNAME", "has_credentials": true}],
 "total": 1}
```

| Код | Когда |
|---|---|
| 200 | Список ящиков (`ORDER BY id`), `total` = число элементов |
| 401 | `unauthorized` — нет/неверный `X-API-Key` (§2.2) |
| 422 | `account_email` не похож на адрес или длиннее 254 символов |
| 503 | `db_unavailable` — пул не создан, БД не ответила или `asyncpg` бросил исключение |

Гарантии секретов (`CONTRACT.md` §2.1, R-05):

* `password_env_key` / `username_env_key` — **имена** переменных окружения (R-01); значения
  переменных не возвращаются, не логируются и не попадают в UI;
* `has_credentials` вычисляется на сервере: пароль задан и (если ключ логина указан) логин задан
  непустым значением; пустое значение и плейсхолдер `CHANGE_ME` считаются «не задано»;
* `last_error` обрезается до 500 символов и очищается от паролей DSN/токенов;
* SQL: `SELECT ... FROM mail_accounts a` + `LEFT JOIN`-подсчёт `count(mail_folders)` по ящику;
  фильтры — только параметрами `$N`.

### 4.16. `GET /api/v1/rzhd/rules`

Правила мониторинга РЖД (`rzhd_watch_rules`, `CONTRACT-RZHD.md`) с расчётом окна продажи.
Источник правил: `agents/academic_calendar_watcher.py` (учебные графики вузов) и ручные даты
(`POST`/`PATCH` + `manual_rules` конфига).

| Query | Тип | Описание |
|---|---|---|
| `source_id` | str ≤ 64, `^[a-z0-9_-]+$` | Фильтр по источнику (`spbau`, `spbstu`, `manual`) |
| `is_active` | bool | Только активные (`true`) или отключённые (`false`) |

Сортировка — `target_date ASC, id ASC`. Ответ — `{"items": [RzhdRule], "total": N}`
(пример элемента — §3.9: `sales_open_date = target_date - days_before_open`,
`days_until_open = sales_open_date - today`, `window_status` — `expired` / `waiting_window` /
`pre_open_burst` / `active_watch`).

| Код | Когда |
|---|---|
| 200 | Список правил |
| 422 | `source_id` не соответствует `^[a-z0-9_-]+$` или длиннее 64 |
| 503 | `db_unavailable` |

### 4.17. `POST /api/v1/rzhd/rules`

Ручное добавление даты поездки. UPSERT по `UNIQUE (source_id, from_station, to_station, target_date)` —
повторный POST того же ключа обновляет параметры и **не создаёт дубль**.

```http
POST /api/v1/rzhd/rules
{"source_id": "manual", "from_station": "Санкт-Петербург", "to_station": "Елец",
 "target_date": "2027-01-09", "student_label": "Вручную", "car_types": ["coupe", "platzkart"],
 "max_price_rub": 6000, "days_before_open": 90}
```

| Код | Когда |
|---|---|
| 201 | Правило создано (ответ — `RzhdRule` с полями окна) |
| 200 | Правило уже было — обновлено |
| 422 | Пустые/пробельные станции, `from_station == to_station`, неизвестный `car_type`, пустой `car_types`, `days_before_open` вне 1..365, `extra` поля |
| 503 | `db_unavailable` |

### 4.18. `PATCH /api/v1/rzhd/rules/{id}`

Включение/отключение даты (`{"is_active": false}`) и изменение параметров наблюдения
(`days_before_open`, `car_types`, `max_price_rub`, `label`, `student_label`, `university_name`,
`academic_period`, `target_date`). Физического `DELETE` нет: правило отключается флагом
`is_active` (роль `navigator_worker` без права `DELETE`).

| Код | Когда |
|---|---|
| 200 | Обновлённая `RzhdRule` (окно пересчитано) |
| 404 | `not_found` — правила нет |
| 422 | Пустое тело, невалидные значения, `extra` поля |
| 503 | `db_unavailable` |

## 5. AI-фича: `POST /api/v1/ai/classify-preview`

### 5.1. Провайдер и модели

| Что | Источник | Значение по умолчанию |
|---|---|---|
| Провайдер | `LLM_PROVIDER` | `deepseek` (альтернатива — `openrouter`) |
| Base URL | `LLM_BASE_URL` | `https://api.deepseek.com` / `https://openrouter.ai/api/v1` |
| Ключ | `ENV_DEEPSEEK_API_KEY` / `OPENROUTER_API_KEY` | нет — AI-фича вернёт `502` |
| Модель | `ai_instructions` (`scope='global'`, `scope_key='classifier'`), затем `LLM_MODEL` | `deepseek-chat` |
| Резервная модель | там же (`fallback_model`), затем `LLM_FALLBACK_MODEL` | `deepseek-reasoner` |
| Бюджет ответа | `ai_instructions.max_tokens` (кап `1024`, дефолт `400`) | `400` |
| Температура | `ai_instructions.temperature` | `0.1` |
| Промпт | `ai_instructions.prompt` + жёсткий JSON-контракт | контракт из §5.2 |

Настройки живут в БД, а не в коде: владелец может снизить `max_tokens` или переключить модель
одним `UPDATE ai_instructions` — API подхватит их на следующем запросе (кеша нет).

### 5.2. Structured Output (строгая Pydantic-схема)

Модель обязана вернуть **только JSON-объект** (режим `response_format={"type":"json_object"}`);
ответ валидируется `AiClassification.model_validate`, а не «доверием к JSON»:

```json
{
  "category": "SPAM_VALUABLE",
  "summary": "Промокод SALE5000 на 5000 ₽ действует до воскресенья.",
  "spam_tag": "promo",
  "spam_url": "https://shop.ru/promo",
  "work_format": null
}
```

Правила нормализации (совпадают с `agents/mail_worker.EmailClassification`):

* `category` приводится к канону (`spam-valuable` → `SPAM_VALUABLE`), иначе `ValidationError` → retry;
* `summary` — пробелы нормализуются, обрезка до 600 символов;
* `spam_tag` — обрезка до 64 символов, пустая строка → `null`;
* `spam_url` — только `http/https` с хостом, иначе `null` (защита от `javascript:`/`data:`);
* `work_format` — только `remote|hybrid|office`, иначе `null`;
* `priority` **не** приходит от модели: он вычисляется детерминированно
  (`WHITELIST|CRITICAL|VACANCY|SPAM_VALUABLE → HIGH`, `SPAM → LOW`).

### 5.3. Контроль стоимости, таймаут, retry и fallback

| Механизм | Значение | Где настраивается |
|---|---|---|
| Жёсткий таймаут одного запроса | `15.0 с` (`asyncio.wait_for`) | `AI_TIMEOUT_SEC` |
| Повторы на основной модели | `3` | `AI_RETRY_ATTEMPTS` |
| Экспоненциальный backoff | `1.5 → 3 → 6 с` (потолок 8 с) | `AI_RETRY_BASE_DELAY_SEC` |
| Резервная модель | после исчерпания 3 попыток основной | `ai_instructions.fallback_model` |
| Бюджет ответа | `max_tokens` из `ai_instructions`, кап 1024 | `ai_instructions` |
| Длина входа | текст ≤ 20000 символов, в промпт уходит ≤ 6000 | константа `AI_MAX_INPUT_CHARS` |

Алгоритм (`classify_with_cascade` в `api/main.py`):

1. Прочитать `ai_instructions` (модель, fallback, `max_tokens`, `temperature`, промпт) — ошибка БД → `503`.
2. Для `model` в `[основная, резервная]`, для `attempt` в `1..3`:
   * запрос к LLM под `asyncio.wait_for(..., timeout=15.0)`;
   * JSON разобран и провалидирован → успех, выходим;
   * таймаут / ошибка провайдера / битый JSON / нарушение схемы → запись в `attempts`,
     `sleep(base * 2^(attempt-1))`, повтор;
3. Основная модель исчерпала попытки → переключение на резервную (`fallback_used = true`);
4. Обе модели упали → `LlmUnavailable` → `502 llm_unavailable` (в ответе нет текста ошибки
   провайдера — только `code`/`message` без ключей и промптов).

Таймаут «зависшего» провайдера не блокирует воркер uvicorn: каждый запрос ограничен
`wait_for`, а весь запрос LLM не превышает `2 модели × 3 попытки × 15 с` + backoff.

### 5.4. Сохранение результата

| `kind` | Категория | Запись в БД |
|---|---|---|
| `email` | любая | `emails` — UPSERT по `(account_id, external_id)`: `category`, `priority`, `summary`, `spam_tag`, `spam_url`, `status='classified'`, `ai_model`, `processed_at` |
| `email` | `SPAM_VALUABLE` | дополнительно `valuable_spam` — UPSERT по `email_id` (`spam_tag`, `spam_url`, `summary`, `sender`, `subject`, `received_at`); письмо помечается `status='deleted'`, `is_deleted=TRUE` (как в воркере) |
| `vacancy` | любая | `vacancies` — INSERT с `source='ai-preview'`, `status='new'`, `score` = уверенность (100 для `VACANCY`), `raw.api.work_format` из ответа модели |

`account_id` не передан → берётся первый активный ящик (`SELECT id FROM mail_accounts ORDER BY id LIMIT 1`,
RLS сам отфильтрует выключенные). Аккаунтов нет → `409`-подобной ситуации не возникает:
используется `503 db_unavailable` с `message` «нет активных почтовых ящиков», потому что
`emails.account_id` объявлен `NOT NULL` и запись невозможна.

`persist=false` — «сухой» прогон: LLM вызывается, БД только читается (`ai_instructions`),
`persisted` = `{}`. Удобно для отладки промптов из Swagger без мусора в журналах.
## 6. TDD-петля: тесты до реализации

Файл `tests/test_api_tdd.py` (pytest + `httpx.AsyncClient` + `ASGITransport`) написан **до**
`api/main.py`. БД и LLM подменяются фейками (`FakeGateway`, `FakeLlm`), которые кладутся в
`app.state` — те же зависимости, что использует lifespan (`get_gateway`, `get_llm`), поэтому
прогон детерминирован, не требует сети и не тратит токены.

| # | Тест | Что фиксирует контракт |
|---|---|---|
| 1 | `test_health_ok` | `/health` = 200, `database.status="ok"` |
| 2 | `test_health_degraded_without_db` | пул не создан → 200 + `status="degraded"` |
| 3 | `test_cors_preflight_allows_frontend` | `OPTIONS` с `Origin: http://localhost:3000` → `access-control-allow-origin` |
| 4 | `test_dashboard_summary` | форма сводки: mail/valuable_spam/vacancies/rzhd/ai |
| 5 | `test_dashboard_summary_db_unavailable` | `503` + `detail.code="db_unavailable"` |
| 6 | `test_list_mail_folders` | список папок, вычисленный `scan_mode` |
| 7 | `test_patch_mail_folder` | PATCH меняет `scan_mode`/`is_selectable` |
| 8 | `test_patch_mail_folder_not_found` | `404 not_found` |
| 9 | `test_patch_mail_folder_validation` | `scan_mode="everything"` → `422` |
| 10 | `test_list_emails_feed` | лента писем: `folder_name` из JOIN, фильтры `category`/`status`/`folder_id` |
| 11 | `test_list_emails_db_unavailable` | `503` + `detail.code="db_unavailable"` |
| 12 | `test_list_vacancies_filters` | фильтры `work_format`/`is_ignored` доходят до шлюза |
| 13 | `test_list_vacancies_invalid_work_format` | `422` |
| 14 | `test_create_vacancy` | `201`, тело с `work_format="remote"` |
| 15 | `test_create_vacancy_validation` | нет `title` → `422`; `salary_max < salary_min` → `422` |
| 16 | `test_patch_vacancy_ignore_office` | `is_ignored=true` + `work_format="office"` |
| 17 | `test_patch_vacancy_not_found` | `404` |
| 18 | `test_delete_vacancy_soft_hide` | `200`, `is_ignored=true`, физического DELETE нет |
| 19 | `test_list_rzhd_tickets` | `only_available` фильтр, сортировка из шлюза |
| 20 | `test_create_rzhd_ticket` | `201` |
| 21 | `test_create_rzhd_ticket_validation` | `car_type="wagon"` → `422`, окно дат → `422` |
| 22 | `test_ai_classify_preview_email` | Structured Output, сохранение в `emails` |
| 23 | `test_ai_classify_preview_spam_valuable` | запись в `valuable_spam`, письмо → `deleted` |
| 24 | `test_ai_classify_preview_retry_on_invalid_json` | 1-й ответ битый → 2-й валиден, `attempts=2` |
| 25 | `test_ai_classify_preview_fallback_model` | таймаут основной → резервная модель, `fallback_used=true` |
| 26 | `test_ai_classify_preview_all_models_fail` | `502 llm_unavailable` |
| 27 | `test_ai_classify_preview_db_unavailable` | `503 db_unavailable` |
| 28 | `test_ai_classify_preview_budget_from_db` | `max_tokens` из `ai_instructions` уходит в LLM |
| 29 | `test_ai_classify_preview_prompt_from_db` | промпт из `ai_instructions.prompt` уходит в system-message LLM |
| 30 | `test_ai_classify_preview_prompt_default_fallback` | строки `classifier` нет → дефолтный промпт, запрос не падает |
| 31 | `test_ai_classify_preview_persist_false` | `persisted` пуст, запись не выполняется |
| 32 | `test_ai_classify_preview_hard_timeout` | `asyncio.wait_for` режет зависший ответ, включается резервная модель |
| 33 | `test_ai_classify_preview_vacancy` | `kind="vacancy"` → запись в `vacancies` с `work_format` |
| 34 | `test_ai_classify_preview_validation` | пустой `text`, вакансия без названия, `extra` поле → `422` |
| 35 | `test_openapi_contains_all_endpoints` | `/openapi.json` содержит все пути `/api/v1/*` |

Тесты «слепых зон» (`tests/test_blind_spots.py`, 61 тест) дополняют контракт границами,
error paths и безопасностью:

| # | Тест | Что фиксирует контракт |
|---|---|---|
| 1 | `test_blank_strings_are_rejected_with_422` | пробельные строки → `422`, а не мусор в БД |
| 2 | `test_max_length_boundaries_return_422_not_500` | превышение лимитов длины → `422` |
| 3 | `test_limit_and_offset_boundaries` | `limit`/`offset` вне диапазона → `422` |
| 4 | `test_database_outage_returns_503_envelope_without_stacktrace` | сбой БД → `503 db_unavailable` без DSN/стектрейса |
| 5 | `test_missing_database_pool_degrades_gracefully` | пул не создан → `503` в конверте |
| 6 | `test_broken_asyncpg_pool_is_translated_to_503` | `ConnectionRefusedError` от `asyncpg` → `503` |
| 7 | `test_missing_llm_client_returns_502` | LLM не настроена → `502 llm_unavailable` |
| 8 | `test_unknown_ids_return_404_not_found` | несуществующие `folder_id`/`vacancy_id` → `404` |
| 9 | `test_invalid_enum_values_return_422` | значения enum вне перечня → `422` |
| 10 | `test_malformed_json_and_wrong_types_return_422` | битый JSON и неверные типы → `422` |
| 11 | `test_xss_payload_in_vacancy_fields_is_stored_as_data` | HTML в полях вакансии хранится как данные |
| 12 | `test_xss_payload_in_email_subject_reaches_llm_and_db_as_text` | HTML в теме письма — только текст |
| 13 | `test_dangerous_url_schemes_are_rejected_or_neutralized` | `javascript:`/`data:` отбрасываются |
| 14 | `test_html_in_path_is_not_reflected` | HTML в пути не эхо-ится в ответе |
| 15 | `test_concurrent_status_patches_are_consistent` | параллельные `PATCH` согласованы |
| 16 | `test_concurrent_identical_creates_are_idempotent` | параллельные `POST` без дублей |
| 17 | `test_concurrent_folder_updates_and_reads_do_not_crash` | гонка чтения/записи папок без 500 |
| 18 | `test_healthz_liveness_does_not_touch_database` | `/healthz` → `200`, БД не трогает |
| 19 | `test_readyz_runs_select_1_and_reports_ready` | `/readyz` → `200` после `SELECT 1` |
| 20 | `test_readyz_returns_503_when_database_is_unavailable` | `/readyz` при упавшей БД → `503 db_unavailable` |
| 21 | `test_readyz_with_broken_asyncpg_pool_returns_503` | сломанный пул → `503` |
| 22 | `test_security_headers_present_on_every_response` | `nosniff`, `DENY`, `no-referrer` на всех ответах |
| 23 | `test_swagger_enabled_in_development_and_disabled_in_production` | `ENV_MODE=production` → `/docs` = 404 |
| 24 | `test_openapi_mode_does_not_expose_health_probes` | `/healthz`, `/readyz` вне OpenAPI |
| 25 | `test_api_key_is_optional_without_env_variable` | без `API_ACCESS_KEY` — открытый режим |
| 26 | `test_api_key_guards_api_v1_but_not_health_probes` | с ключом: `/api/v1/*` → `401 unauthorized`, пробы и preflight открыты |
| 27 | `test_api_key_protects_legacy_health_route_under_api_v1` | `/api/v1/health` тоже под ключом |
| 28 | `test_sync_folders_ok_returns_counters_and_db_snapshot` | `POST /mail/sync-folders` → счётчики + снимок папок |
| 29 | `test_sync_folders_partial_error_and_timeout_statuses` | `partial`/`error`/таймаут в `FolderSyncResult` |
| 30 | `test_sync_folders_missing_worker_script_does_not_leak_paths` | в `detail` нет путей ФС |
| 31 | `test_folder_sync_detail_hides_worker_stderr_and_tracebacks` | санитайзер `detail` скрывает stderr/стектрейс |
| 32 | `test_sync_folders_database_unavailable_returns_503` | синхронизация без БД → `503` |
| 33 | `test_unhandled_exception_returns_500_envelope_without_details` | необработанная ошибка → `500 internal_error` без деталей |
| 34 | `test_llm_unavailable_error_does_not_leak_provider_details` | `502 llm_unavailable` без текста ошибки провайдера |
| 35 | `test_llm_unavailable_log_masks_secrets` | лог `[api] LLM недоступна` маскирует `sk-…`, `Bearer …`, `token=…`, `api_key=…` (`capsys`) |
| 36 | `test_change_me_placeholder_secret_is_treated_as_unset` | плейсхолдер `CHANGE_ME` в `API_ACCESS_KEY`/ключе LLM считается незаданным |
| 37 | `test_production_without_valid_api_key_is_fail_closed` | `ENV_MODE=production` + `CHANGE_ME`/пусто → `/api/v1/*` = `401`, пробы `/healthz`/`/readyz` = `200` |
| 38 | `test_startup_log_masks_secrets_in_exception_text` | `_startup` маскирует `sk-…`/`Bearer …` в тексте исключения (`mask_secrets`) |
| 39 | `test_mail_accounts_returns_three_mailboxes_without_secrets` | `GET /mail/accounts`: 3 ящика, `password_env_key` — имя переменной, значений паролей в теле нет |
| 40 | `test_mail_accounts_has_credentials_false_without_env` | `has_credentials=false`, если переменная не задана или равна `CHANGE_ME` |
| 41 | `test_mail_accounts_db_unavailable_returns_503` | `/mail/accounts` при недоступной БД → `503 db_unavailable` в конверте |
| 42 | `test_mail_folders_expose_and_filter_account_email` | `/mail/folders`: `account_email` в папке, фильтр по адресу, AND с `account_id`, мусор → `422`, тот же адрес в ответе `PATCH` |
| 43 | `test_emails_expose_and_filter_account_email` | `/emails?account_email=` фильтрует ленту, `account_email` в элементе, мусор → `422` |
| 44 | `test_dashboard_summary_has_by_account_breakdown` | `mail.by_account` из 3 элементов, старые поля на месте, суммы согласованы |
| 45 | `test_dashboard_by_account_is_single_sql_aggregate` | разбивка по ящикам — один SQL-агрегат (`GROUP BY account_id`), без N+1 |
| 46 | `test_mail_account_sql_exposes_env_key_names_not_passwords` | в выборке ящиков только имена переменных, колонок с паролем нет |
| 47 | `test_list_mail_accounts_sql_is_parameterized` | фильтры ящиков уходят параметрами `$N`, ввод не подставляется в SQL |
| 48 | `test_mail_account_password_is_read_only_from_env` | `MailAccount.password` из `os.environ`, пароля нет в `repr`/`str`, пусто/`CHANGE_ME` → `has_credentials=False` |
| 49 | `test_worker_skips_mailbox_without_credentials_and_keeps_others` | воркер пропускает ящик без пароля (`masked_account` + имя переменной), остальные работают |
| 50 | `test_folder_sync_walks_every_account_and_touches_each` | `--sync-folders` обходит все ящики, `SYNC-FOLDERS: ящиков=3, …`, `touch_account` по каждому |
| 51 | `test_touch_account_sanitizes_error_text` | `last_error` без пароля DSN/токена, обрезка до 500 символов |
| 52 | `test_run_worker_isolates_crashed_mailbox` | падение одного ящика не отменяет остальные (`gather(return_exceptions=True)`) |
| 53 | `test_mail_worker_since_filter_skips_old_archive` | IMAP `UNSEEN SINCE <today - max_age_days>`: письма старше 30 дней не разбираются; имя папки IMAP сохраняется |
| 54 | `test_mail_worker_never_deletes_or_moves_messages` | `SPAM_VALUABLE`: только `STORE +FLAGS (\Seen)`, без `\Deleted`/`EXPUNGE`/`MOVE`/`COPY`; `\Deleted` — лишь при `allow_move_or_delete=true` |
| 55 | `test_mail_worker_config_sets_depth_and_forbids_delete` | Боевой конфиг: `max_age_days=30`, `allow_move_or_delete=false`, `spam_cleanup_days=30`, `allow_spam_purge=true` |
| 56 | `test_rzhd_window_status_boundaries` | Окно 90 дней (`waiting_window`/`pre_open_burst`/`active_watch`/`expired`) и паритет формул API↔вотчер |
| 57 | `test_academic_calendar_watcher_multi_university_and_two_legs` | `spbau` активен, `spbstu` выключен до `enabled=true`; два плеча СПб ↔ Елец; HTML/PDF без браузера |
| 58 | `test_rzhd_rules_crud_endpoints` | `GET/POST/PATCH /api/v1/rzhd/rules`: окно продажи, UPSERT, мягкое отключение, `422/404` |
| 59 | `test_rzhd_rule_sql_is_parameterized_and_migration_least_privilege` | PATCH только whitelisted-колонки и `$N`; гранты/RLS миграции `003` без `BYPASSRLS` |
| 60 | `test_mail_worker_inbox_never_purges_old_messages` | «Входящие»: только `UNSEEN SINCE` + `\Seen`; `BEFORE`/`\Deleted`/`EXPUNGE` запрещены даже при `allow_spam_purge=true` |
| 61 | `test_mail_worker_spam_folder_purges_only_old_messages` | Папка «Спам» (имя или `\Junk`): свежие письма → `SPAM_VALUABLE`, старые (`BEFORE 30 дн`) → `+FLAGS (\Deleted)` + `EXPUNGE`; без `allow_spam_purge` очистки нет |

Факт прогона: `73 passed` (35 TDD + 38 слепых зон), exit code `0` (см. `pytest.ini`, запуск
`python -m pytest`). После задачи А (`CONTRACT.md` §3) добавлено 14 тестов слепых зон —
итого `87` (35 TDD + 52 слепых зон). После контура РЖД (`CONTRACT-RZHD.md`) добавлено
7 тестов слепых зон (SINCE-фильтр и запрет удаления писем, окно 90 дней, мульти-вузовый
парсер, CRUD `/rzhd/rules`, параметризация SQL и гранты) — итого `94` (35 TDD + 59 слепых зон).
После уточнения правил почты (автоочистка «Спама» старше 30 дней, «Входящие» не трогаем)
добавлено 2 теста слепых зон — итого `96` (35 TDD + 61 слепая зона).

Запуск:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Критерий приёмки этапа: `exit code 0`, 100% passed.

## 7. Подключение фронтенда

```ts
// web/lib/api/client.ts: базовый адрес API публичный (NEXT_PUBLIC_API_URL),
// ключ доступа — серверная переменная API_ACCESS_KEY (без префикса NEXT_PUBLIC_).
export function getApiBaseUrl(): string {
  const raw = (process.env.NEXT_PUBLIC_API_URL ?? "").trim();
  return (raw.length > 0 ? raw : "http://127.0.0.1:8000").replace(/\/+$/, "");
}

export function getApiAccessKey(): string {
  // В браузерном бандле Next.js подставляет сюда пустую строку: ключ не утекает в UI.
  // Плейсхолдер CHANGE_ME из .env.example ключом не считается и не отправляется.
  const raw = (process.env.API_ACCESS_KEY ?? "").trim();
  return raw.toUpperCase() === "CHANGE_ME" ? "" : raw;
}

export async function getDashboardSummary(signal?: AbortSignal) {
  const key = getApiAccessKey();
  const response = await fetch(`${getApiBaseUrl()}/api/v1/dashboard/summary`, {
    signal,
    cache: "no-store",
    headers: key.length === 0 ? {} : { "X-API-Key": key },
  });
  if (!response.ok) throw new Error(`summary: HTTP ${response.status}`);
  return response.json();
}
```

* Ключ `API_ACCESS_KEY` — только серверная переменная Next.js: префикса `NEXT_PUBLIC_`
  у неё нет, поэтому ключ не инлайнится в клиентский бандл. Server Components
  обращаются к FastAPI напрямую, с заголовком `X-API-Key`.
* Браузерные интерактивные формы (`/email`, `/vacancies`, `/rzhd`) ключа не знают:
  они вызывают Route Handlers Next.js — `web/app/api/ai/classify-preview/route.ts`
  (AI-классификация) и `web/app/api/backend/[...path]/route.ts` (остальные вызовы
  `/api/v1/*`) — которые проксируют запрос в FastAPI и подставляют `X-API-Key`
  на сервере.
* Серверный прокси закрыт сессией оператора (`web/lib/auth/session.ts`):
  `POST /api/auth/login` с `{ "password": "<OPERATOR_PASSWORD>" }` выставляет
  `httpOnly` cookie `nav_operator_session` (HMAC-SHA256, `sameSite=lax`); без неё
  прокси отвечает `401 {"detail":{"code":"unauthorized","message":...}}` без
  обращения к FastAPI. Пустой `OPERATOR_PASSWORD` и плейсхолдер `CHANGE_ME` —
  fail-closed (`401`). В non-production дополнительно принимается заголовок
  `X-Operator-Password` (для e2e/CI). `POST /api/auth/logout` очищает cookie. При
  `401` в браузере открывается модалка входа (`web/components/auth/OperatorLoginModal.tsx`).
* `401` от FastAPI в прокси (`API_ACCESS_KEY` не совпадает у `api` и `web` либо
  плейсхолдер `CHANGE_ME`) транслируется в `502 {"detail":{"code":"api_key_mismatch",...}}` —
  браузер не получает `401`, поэтому модалка входа оператора не зацикливается.
* `web/app/api/backend/[...path]/route.ts` пропускает только сегменты
  `[A-Za-z0-9._-]` и итоговый путь `^/api/v1/<сегмент>(/<сегмент>)*$` (защита от
  path traversal через `%2F`), иначе `400 invalid_request` / `404 not_found`.
* In-memory rate limiter по IP в `web/lib/api/server-proxy.ts`: 15 запросов/мин на
  `/api/ai/classify-preview` и `/api/backend/api/v1/mail/sync-folders` → при
  превышении `429 {"detail":{"code":"rate_limited",...}}` + заголовок `Retry-After`;
  отдельный лимит 10/мин на `POST /api/auth/login` (перебор пароля). IP берётся из
  последнего валидного элемента `X-Forwarded-For` (его дописывает reverse-proxy — Caddy
  `header_up X-Real-IP {remote_host}` / Nginx `proxy_set_header`, см. `docs/RUNBOOK.md` §4),
  а если `X-Forwarded-For` пуст или без валидных адресов — из `X-Real-IP`, иначе `"direct"`;
  левый (клиентский) элемент `X-Forwarded-For` не используется. Адрес валидируется
  встроенным `node:net.isIP`. Размер карты лимитов ограничен
  `RATE_LIMIT_MAX_BUCKETS = 2000` с O(1)-вытеснением старейшей записи.
* Unit-тесты слоя безопасности Next.js — `web/tests/security-proxy.test.mjs`
  (`node --test`, встроенный раннер, без новых npm-пакетов): сессия оператора, path
  traversal, rate limiter (15/мин → `429`, предел размера карты), `clientIp`, `401 → 502`.
* Типы генерируются из `http://127.0.0.1:8000/openapi.json` (`openapi-typescript`), ручное
  дублирование схем запрещено — единственный источник истины находится в `api/main.py`.
* Баннер `PartialBanner`/`OfflineBanner` включается по `database.status` из `/health`.
* Записи (`PATCH`/`POST`/`DELETE`) выполняются из клиентских компонентов с optimistic update
  (`web/components/interactive/OptimisticAction.tsx`), при `4xx/5xx` — откат состояния.

## 8. Ограничения и следующий шаг

1. **Аутентификация MVP:** опциональный `X-API-Key` для `/api/v1/*` и сессия оператора
   дашборда (`OPERATOR_PASSWORD` → `httpOnly` cookie `nav_operator_session`) на серверном
   прокси Next.js. Для публичного контура дополнительно рекомендуется mTLS/SSO на
   reverse-proxy и ограничение доступа к `api` по IP.
2. **Мягкое удаление вакансий** вместо физического — следствие RLS/least privilege (§2.3, §4.8).
3. **Квоты LLM** не считаются в деньгах: контролируются только `max_tokens`, таймаут и число попыток.
4. **`ai_instructions` не кешируется** — сознательный выбор: правки лимитов применяются сразу.
5. **Миграция `003_api_columns.sql`** (опционально, владелец БД) — переносит `is_ignored`,
   `work_format`, `scan_mode` в нативные колонки с индексами:

   ```sql
   ALTER TABLE vacancies ADD COLUMN IF NOT EXISTS is_ignored BOOLEAN NOT NULL DEFAULT FALSE;
   ALTER TABLE vacancies ADD COLUMN IF NOT EXISTS work_format TEXT
       CHECK (work_format IS NULL OR work_format IN ('remote', 'hybrid', 'office'));
   ALTER TABLE mail_folders ADD COLUMN IF NOT EXISTS scan_mode TEXT NOT NULL DEFAULT 'full'
       CHECK (scan_mode IN ('full', 'headers', 'skip'));
   CREATE INDEX IF NOT EXISTS idx_vacancies_ignored ON vacancies (is_ignored);
   CREATE INDEX IF NOT EXISTS idx_vacancies_work_format ON vacancies (work_format);
   ```

   До её применения API использует `raw.api` / `flags` (§2.4) — контракт не меняется.








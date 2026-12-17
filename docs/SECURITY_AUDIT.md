# Security-аудит: зависимости, секреты, заголовки, CORS, SAST

> Дата: 17.12.2026 · Статус: фактические результаты прогонов (ничего не додумано)
> Окружение: Windows 11, Python 3.12.14 (`.venv`), Node v24.21.0, npm 11.19.0
> Область: `api/`, `agents/`, `tests/`, `requirements.txt`, `web/` (Next.js 15.5.28, package-lock.json)
> Инструменты: `pip-audit 2.10.1`, `npm audit` (npm 11.19.0), `ruff 0.17.7` (`--select S,BLE`), grep-поиск секретов

## 1. Сводка

> **Статус:** таблицы §1, §5 и §7 отражают **состояние на этапе первичного аудита
> (до исправлений)**. Что уже закрыто и чем подтверждено — см. §9 «Этап 2».

| Проверка | Команда | Фактический результат |
|---|---|---|
| Python-зависимости | `.\.venv\Scripts\python.exe -m pip_audit -r requirements.txt` | `No known vulnerabilities found`, **exit 0** (32 пакета, 0 уязвимостей) |
| npm-зависимости | `npm audit --audit-level=high` (каталог `web/`) | **3 уязвимости (1 high, 2 moderate)**, exit 1 → лечится `npm audit fix` |
| SAST (bandit-правила) | `.\.venv\Scripts\python.exe -m ruff check --select S,BLE --statistics api/ agents/ tests/` | **0 находок** после правок (до правок: `S101` 186, `BLE001` 21, `S105` 5, `S310` 4, `S608` 3, `S324` 1) |
| Линтер (стиль + безопасность) | `.\.venv\Scripts\python.exe -m ruff check api/ agents/ tests/` | `All checks passed!`, **exit 0** |
| Захардкоженные секреты | grep по `sk-…`, `postgresql://user:pass@`, `password=…`, `api_key=…`, `token=…` | Реальных секретов нет: только плейсхолдеры в docstring (`<pass>`, `<deepseek-key>`) и фиктивные значения тестов (`unit-test-*`) |
| Заголовки безопасности API | инспекция `app.user_middleware` | Установлен только `CORSMiddleware`; security-заголовков нет (см. §5) |
| CORS | `DEFAULT_CORS_ORIGINS` + `API_CORS_ORIGINS` | Явный список из 3 origin'ов (`*` отсутствует), `allow_credentials=True`, `allow_headers=["*"]` |

Конфигурация линтера/SAST зафиксирована в `pyproject.toml` (`select = ["E", "F", "I", "S", "BLE"]`).

## 2. Python-зависимости (`pip-audit`)

```
$ .\.venv\Scripts\python.exe -m pip_audit -r requirements.txt
No known vulnerabilities found
PIP_AUDIT_EXIT=0
```

Проверено 32 пакета (транзитивные включительно), у всех `vulns: []`:

| Пакет | Версия | Пакет | Версия |
|---|---|---|---|
| fastapi | 0.168.1 | starlette | 1.10.0 |
| uvicorn | 0.58.0 | pydantic | 2.14.4 |
| pydantic-core | 2.50.5 | httpx | 0.29.0 |
| openai | 3.72.0 | asyncpg | 0.32.0 |
| aioimaplib | 2.0.3 | python-dotenv | 1.2.4 |
| requests | 2.34.2 | urllib3 | 2.8.1 |
| certifi | 2026.11.20 | idna | 3.22 |
| h11 | 0.16.0 | anyio | 4.16.0 |
| click | 8.5.1 | pyyaml | 6.0.5 |

Вывод: на дату аудита известных уязвимостей (OSV/PyPI Advisory) в Python-стеке нет.
Ограничение: `requirements.txt` задаёт диапазоны (`>=,<`), поэтому состав фиксируется только
на момент установки — аудит нужно повторять после каждого обновления зависимостей (CI-шаг).

## 3. npm-зависимости (`npm audit`, каталог `web/`)

```
$ npm audit --audit-level=high
3 vulnerabilities (2 moderate, 1 high)
NPM_AUDIT_EXIT=1
```

| Пакет | Установлено | Severity | Advisory | Диапазон уязвимости | Исправление |
|---|---|---|---|---|---|
| `postcss` (вложен в `next`) | 8.4.31 | **high** | GHSA-6g55-p6wh-862q (произвольное чтение файла через `sourceMappingURL`, CVSS 7.5); GHSA-r28c-9q8g-f849 (path traversal в предыдущих source map); GHSA-qx2v-qp2m-jg93 (XSS через неэкранированный `</style>`, CVSS 6.1); GHSA-fxqj-rqcc-2cmp (неполный фикс предыдущего) | `<= 8.5.22` | `npm audit fix` |
| `next` | 15.5.28 | moderate | GHSA-7qx7-33qx-rqx2 (обход фильтра SVG в image optimization); GHSA-f3mh-rxg3-f5g2 (утечка HttpOnly-cookie через внутренний заголовок Edge-маршрутов); GHSA-pc58-hwjq-p385 (cross-client response injection в self-hosted Next.js) | `<= 15.5.28` / `<= 16.3.0-preview.10` | `npm audit fix` |
| `semver` | 7.8.5 | moderate | GHSA-rfgr-cjwv-66j6 (ReDoS в разборе диапазонов, CVSS 6.2) | `>= 7.0.0, < 7.8.6` | `npm audit fix` |

Детали:

* корневой `postcss` (devDependency через `@tailwindcss/postcss`) — **8.5.32**, то есть уже
  пропатчен; уязвимым остаётся только вложенный `web/node_modules/next/node_modules/postcss` (8.4.31),
  который тянет `next`;
* всего зависимостей: 106 (`prod` 25, `dev` 44, `optional` 61, peer 0);
* все три уязвимости помечены `fixAvailable: true` — блокирующих ограничений на обновление нет.

Действие: `cd web; npm audit fix` + `npm run build` + повторный `npm audit --audit-level=high`
(в рамках этого этапа обновление не выполнялось: требуется пересборка `.next` и повторный e2e-прогон).
Эксплуатируемость на стенде ограничена: `next` в self-hosted режиме отдаёт только SSR-страницы без
пользовательских файлов, а `postcss` работает на этапе сборки/дев-сервера, не в рантайме запросов.

## 4. Захардкоженные ключи и пароли

| Что проверялось | Как | Результат |
|---|---|---|
| API-ключи LLM (`sk-…`) | grep `sk-[A-Za-z0-9]{16,}` по репозиторию (без `.venv`/`node_modules`) | Совпадений нет |
| DSN с паролем | grep `postgres(ql)?://user:pass@` | Только маскированные примеры (`postgresql://navigator_worker:***@…` в `architecture.md`) и фикстуры: `tests/mail_worker_test.py` (`unit-test-dsn`), `tests/test_api_tdd.py` (`unit-test`) |
| Присвоения паролей/токенов | grep `password\s*=\s*["']…`, `api_key\s*=\s*["']…`, `token\s*=\s*["']…` | Только плейсхолдеры в docstring: `agents/mail_worker.py` (`<pass>`, `<app-password>`, `<deepseek-key>`), `agents/max_probe.py` (`<max-bot-token>`) |
| Секреты в БД | `architecture.md` §5, `db/migrations/001_init_schema.sql` | В `mail_accounts` хранятся только **имена** переменных (`env_password_key ~ '^ENV_[A-Z0-9_]+$'`), значения — в окружении |
| Логи | `mask_dsn()` в `agents/mail_worker.py` и `api/main.py`, `mask_url()` в `agents/notification_channels.py` | Пароль DSN, токены Telegram/MAX и query-параметры маскируются; `ApiSettings.api_key` помечен `repr=False` |
| Файлы секретов | `.gitignore` | `.env` и `.env.*` исключены, `!.env.example` оставлен; `.env.example` содержит `CHANGE_ME` |

Замечание: в рабочем каталоге разработчика лежит реальный `.env` (не коммитится). Перед публикацией
репозитория стоит перепроверить `git status --ignored` и историю коммитов на случай ранних правок.

## 5. Заголовки ответа и CORS

> **Состояние на этапе первичного аудита (до исправлений, см. §9):** security-заголовки,
> отключение `/docs` в production и `X-API-Key` добавлены позже — актуальный статус в §9.

Факт (инспекция собранного приложения `create_app(ApiSettings(api_key="x"))`):

```
middleware: ['CORSMiddleware']
docs: /docs /redoc /openapi.json
cors-origins: ('http://localhost:3000', 'http://127.0.0.1:3000', 'http://82.148.236.43:3000')
```

| Аспект | Состояние | Оценка |
|---|---|---|
| CORS-origin'ы | Явный список: 3 дефолтных + `API_CORS_ORIGINS` из `.env`; wildcard `*` не используется | ✅ соответствует `docs/api_spec.md` §1.1 |
| CORS-методы | `GET, POST, PATCH, DELETE, OPTIONS`, `max_age=600` | ✅ минимально необходимый набор |
| CORS-заголовки | `allow_headers=["*"]` при `allow_credentials=True` | ⚠ избыточно: API не использует cookie/`Authorization`, поэтому `allow_credentials` логично выключить, а список заголовков сузить до `Content-Type, Accept` |
| Security-заголовки (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `CSP`, `HSTS`) | Middleware отсутствует — заголовки не выставляются | ⚠ находка средней важности (A02:2025); нужен `BaseHTTPMiddleware`/Starlette middleware или reverse-proxy |
| Swagger/ReDoc (`/docs`, `/redoc`, `/openapi.json`) | Включены безусловно | ⚠ в production закрывать (`docs_url=None`) или прятать за reverse-proxy с аутентификацией |
| `X-Powered-By` у Next.js | `poweredByHeader: false` в `web/next.config.ts` | ✅ |
| Security-заголовки фронтенда (CSP, HSTS, X-Frame-Options) | В `next.config.ts` нет `headers()` | ⚠ рекомендуется добавить (или отдавать на reverse-proxy) |
| Раскрытие деталей в ошибках | Доменные отказы: `{"detail":{"code","message"}}` без стектрейса и DSN (тесты `tests/test_blind_spots.py`); 404 маршрута — `{"detail":"Not Found"}` | ✅ |
| Эхо входных данных в 422 | FastAPI/Pydantic возвращает поле `input` с отклонённым значением, но с `Content-Type: application/json` | ℹ️ низкий риск: браузер не рендерит JSON как HTML; reverse-proxy не должен перезаписывать `Content-Type` |
| Прочее | `create_subprocess_exec` (без `shell=True`) для `--sync-folders`; `eval`/`exec`/`pickle`/`dangerouslySetInnerHTML` в коде проекта отсутствуют | ✅ |

## 6. SAST: `ruff --select S,BLE` — что нашли и как закрыто

Первый прогон `.\.venv\Scripts\python.exe -m ruff check --select E,F,I,S,BLE api/ agents/ tests/`
(до правок) дал **227 замечаний**; распределение и решения:

| Правило | Находок | Где | Решение |
|---|---|---|---|
| `S101` (assert) | 186 | `tests/**` только | `per-file-ignores` в `pyproject.toml`: `assert` — штатный механизм проверок |
| `BLE001` (blind-except) | 21 | `agents/mail_worker.py` (20), `agents/notification_channels.py` (1) | Границы отказоустойчивости воркера (одно письмо / один ящик / один запрос не должен ронять демон). К каждой точке добавлен `# noqa: BLE001 - <причина>`; типы исключений сужать нельзя без потери устойчивости |
| `F821` (undefined name) | 7 | `tests/test_api_tdd.py` — `Mapping`, `Sequence` в аннотациях | **Реальный баг**: импорт дополнен `from typing import … Mapping, Sequence` |
| `S105` (hardcoded password) | 5 | `tests/**` — фикстуры `unit-test-password/-key/-token/-dsn` | `per-file-ignores` для `tests/**`; значения заведомо фиктивные |
| `S310` (urlopen) | 4 | `agents/notification_channels.py` (`post_json`, `get_json`) | Добавлена `_require_http_url()`: допустимы только `http`/`https` (блокирует `file:`/custom-схемы из конфига), плюс `# noqa: S310 - схема проверена _require_http_url` |
| `S608` (SQL из строк) | 3 | `api/main.py` — сборка `WHERE` для списков вакансий и билетов | В SQL подставляются только константы модуля и позиционные параметры `$N`; значения уходят аргументами `asyncpg`. `# noqa: S608` с пояснением |
| `S324` (небезопасный хеш) | 1 | `api/main.py::_hash_external_id` (`sha1`) | Это идентификатор дедупликации, а не криптография: `hashlib.sha1(..., usedforsecurity=False)` |

Итог после правок:

```
$ .\.venv\Scripts\python.exe -m ruff check api/ agents/ tests/
All checks passed!
$ .\.venv\Scripts\python.exe -m ruff check --select S,BLE --statistics api/ agents/ tests/
(пусто — 0 находок, exit 0)
```

## 7. OWASP Top 10:2025 — статус по категориям

> **Состояние на этапе первичного аудита (до исправлений, см. §9):** таблица фиксирует
> находки первого прогона. Часть из них закрыта в этапе 2 (security-заголовки, `/docs`
> в production, `X-API-Key`, health-пробы, санитайзинг логов LLM, сессия оператора
> дашборда, rate limiter) — факты проверки перечислены в §9.

| Категория (2025) | Статус | Факты и что осталось сделать |
|---|---|---|
| **A01:2025 Broken Access Control** | ⚠ частично (принято для MVP) | Роль `navigator_worker` + RLS на 7 таблицах, least privilege (нет `DELETE` на журналах, column-level `UPDATE` только на 3 колонки `mail_accounts`), `DELETE /vacancies/{id}` — мягкое скрытие (`is_ignored`), RLS каскадом скрывает папки/письма выключенного ящика. Но аутентификации нет вовсе: любой, кто достучался до порта 8000, читает и пишет данные в рамках RLS → до публикации нужен API-key в заголовке или mTLS на reverse-proxy (`docs/api_spec.md` §8.1) |
| **A02:2025 Security Misconfiguration** | ⚠ есть находки | CORS — явный список без `*` (✅); `poweredByHeader: false` в Next.js (✅). Находки: нет middleware security-заголовков (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `CSP`, `HSTS`); `/docs`, `/redoc`, `/openapi.json` открыты всегда; `allow_headers=["*"]` при `allow_credentials=True`; у Next.js нет `headers()` (CSP/HSTS) |
| **A03:2025 Software Supply Chain Failures** | ⚠ есть находки | `pip-audit`: 0 уязвимостей в 32 Python-пакетах. `npm audit`: 3 уязвимости — **high** `postcss 8.4.31` (вложен в `next`, 4 advisory, вплоть до arbitrary file read CVSS 7.5), **moderate** `next 15.5.28` (3 advisory) и `semver 7.8.5` (ReDoS). Все лечатся `npm audit fix`; корневой `postcss` уже 8.5.32. `package-lock.json` в репозитории присутствует |
| **A04:2025 Cryptographic Failures** | ⚠ есть находки (низкие) | Секретов в коде нет, `.env` в `.gitignore`, DSN маскируется, пароли IMAP хранятся только как имена ENV-переменных, `sha1` помечен `usedforsecurity=False`. Находка: соединение с PostgreSQL (`82.148.236.43:5432`) идёт без TLS (`sslmode` не задан) — пароль роли передаётся по сети без шифрования; IMAP — `IMAP4_SSL:993` (✅). Рекомендация: `sslmode=require` или SSH-туннель |
| **A05:2025 Injection** | ✅ mitigated, есть остаточный риск | SQL — только параметризованные запросы (`$N`), динамика собирается из констант (`# noqa: S608` с обоснованием), `ILIKE`-поиск тоже через параметры. XSS: React экранирует данные, `dangerouslySetInnerHTML`/`innerHTML` в проекте нет, `spam_url`/`url`/`booking_url` валидируются как `http(s)`, `javascript:`/`data:` отбрасываются (тесты `tests/test_blind_spots.py`, e2e G4). Остаточно: prompt injection в LLM (текст письма попадает в промпт) — ответ валидируется `AiClassification`, `priority` вычисляется детерминированно, бюджет токенов ограничен. 422-ответы FastAPI эхом возвращают `input` — только как JSON |
| **A06:2025 Insecure Design** | ⚠ есть находки | Контроль стоимости ИИ: `max_tokens` из БД (кап 1024), таймаут 15 с, 3 retry + fallback, вход в промпт ≤ 6000 символов. Находки: нет rate limiting на `POST /ai/classify-preview` (платный вызов LLM) и на `POST /mail/sync-folders` (порождает подпроцесс IMAP до 180 с) — рекомендация: лимитер на reverse-proxy/в API и семафор на синхронизацию |
| **A07:2025 Authentication Failures** | ⚠ принятое ограничение MVP | Аутентификации нет (локальный стенд, `docs/api_spec.md` §8.1). Перед публикацией — минимум API-key в заголовке или mTLS на reverse-proxy; пароли ящиков — пароли приложений Mail.ru (не основные), в БД не хранятся |
| **A08:2025 Software and Data Integrity Failures** | ⚠ есть находки (низкие) | `web/package-lock.json` фиксирует дерево npm; Python-зависимости заданы диапазонами без lock/хэшей (`requirements.txt`) — рекомендация: `uv lock` / `--require-hashes` и `npm audit signatures` в CI. В коде нет динамической загрузки кода (`eval`/`exec`/`pickle`), подпроцесс запускается фиксированными аргументами |
| **A09:2025 Security Logging and Alerting Failures** | ⚠ есть находки | Секреты в логи не попадают (маскирование DSN/URL, `api_key` с `repr=False`). Находки: логирование только через `print` в stdout, нет структурного аудита запросов, метрик 4xx/5xx и алертинга; факты 503/502 нигде не агрегируются — рекомендация: `logging` + request-id + счётчики |
| **A10:2025 Mishandling of Exceptional Conditions** | ⚠ есть находки (низкие) | Подтверждено тестами `tests/test_blind_spots.py`: сбой БД (инъекция `FakeGateway(down=True)` и «сломанный» пул `ConnectionRefusedError`) → `503 {"detail":{"code":"db_unavailable"}}` без стектрейса и DSN; отсутствие ключа LLM → `502 llm_unavailable`; `/health` всегда 200 (`degraded`); пустые/пробельные строки и переполнение длины → `422`, а не `500`. Находка: непредвиденные исключения уходят в стандартный обработчик Starlette (500 без подробностей, но не в конверте `{"detail":{"code":"internal_error"}}` из `docs/api_spec.md` §2.2) — добавить generic-обработчик |

## 8. Ограничения аудита и рекомендации по приоритету

Ограничения: аудит статический (сканеры + чтение кода); динамическое сканирование (ZAP/Burp) и
пентест не выполнялись; `npm audit fix` в этом этапе не применялся (нужна пересборка `web/` и
повторный e2e-прогон); сканеры отражают состояние баз уязвимостей на 17.12.2026.

| Приоритет | Действие |
|---|---|
| 1 | `cd web; npm audit fix` → `npm run build` → повторный `npm audit --audit-level=high` (закрывает high `postcss` и moderate `next`/`semver`) |
| 2 | Middleware security-заголовков в `api/main.py` (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, HSTS/CSP на reverse-proxy) и отключение `/docs`/`/redoc` в production (`docs_url=None`) |
| 3 | Аутентификация: API-key в заголовке (`X-API-Key`) или mTLS на reverse-proxy; выключить `allow_credentials` и сузить `allow_headers` |
| 4 | Rate limiting на `/ai/classify-preview` и `/mail/sync-folders`, семафор на одновременную синхронизацию папок |
| 5 | Структурное логирование (`logging` + request-id) и счётчики 4xx/5xx/503/502; generic-обработчик 500 в формате `{"detail":{"code":"internal_error"}}` |
| 6 | TLS до PostgreSQL (`sslmode=require`), lock-файл и хэши для Python-зависимостей, аудит зависимостей в CI (`pip-audit` + `npm audit` + `ruff check`) |

## 9. Этап 2 — статус устранения находок (17.12.2026)

| Находка | Что сделано | Факт проверки |
|---|---|---|
| A03: `npm audit` 3 уязвимости | `cd web; npm audit fix` **без `--force`**: `next 15.5.28 → 15.5.31`, `semver 7.8.5 → 7.8.6` (`web/package-lock.json`) | `npm run typecheck` → **exit 0**; `npm audit`: осталось **2** (1 moderate `next 15.5.31`, 1 high `postcss ≤8.5.22`, вложен в `next`). Оба закрываются только `npm audit fix --force` (`next@16.5.3` — breaking major), сознательно **не** применялось |
| A02: нет security-заголовков | Middleware в `api/main.py`: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` на всех ответах (200/4xx/5xx) | `tests/test_blind_spots.py::test_security_headers_present_on_every_response` |
| A02: `/docs`, `/redoc`, `/openapi.json` открыты | При `ENV_MODE=production` `docs_url`/`redoc_url`/`openapi_url=None`; в development остаются включёнными | `test_swagger_enabled_in_development_and_disabled_in_production` |
| A01/A07: нет аутентификации | Опциональный `X-API-Key`: при заданной `API_ACCESS_KEY` все `/api/v1/*` требуют совпадения заголовка (`hmac.compare_digest`, 401 `unauthorized` в едином конверте); `/healthz`, `/readyz` и CORS-preflight открыты; без `API_ACCESS_KEY` — открытый режим в development, а в `ENV_MODE=production` действует fail-closed (`401` на `/api/v1/*`), плейсхолдер `CHANGE_ME` считается незаданным (`clean_secret`). Фронтенд отправляет ключ из серверной `API_ACCESS_KEY` (`web/lib/api/client.ts`, Route Handlers `web/app/api/**`); префикса `NEXT_PUBLIC_` у переменной нет, в браузерный бандл ключ не инлайнится | `test_api_key_is_optional_without_env_variable`, `test_api_key_guards_api_v1_but_not_health_probes`, `test_api_key_protects_legacy_health_route_under_api_v1`, `test_change_me_placeholder_secret_is_treated_as_unset`, `test_production_without_valid_api_key_is_fail_closed` |
| Production-контур: health-пробы | `GET /healthz` → `200 {"status":"ok"}` (БД не трогает); `GET /readyz` → реальный `SELECT 1` (`ping()`), при отказе БД `503 db_unavailable`. Вне `/api/v1`, в OpenAPI не публикуются | `test_healthz_liveness_does_not_touch_database`, `test_readyz_runs_select_1_and_reports_ready`, `test_readyz_returns_503_when_database_is_unavailable`, `test_readyz_with_broken_asyncpg_pool_returns_503` |
| Эксплуатация и supply chain | `Dockerfile.api` (non-root `appuser`, `HEALTHCHECK /healthz`), `web/Dockerfile` (multi-stage `node:20-alpine`, non-root `nextjs`), `docker-compose.yml` (`restart: unless-stopped`, `no-new-privileges`, `cap_drop: ALL`, порты на `127.0.0.1`, `env_file: .env`, `NEXT_PUBLIC_API_URL` по умолчанию `http://api:8000` для SSR внутри Docker-сети), `.dockerignore` (корень и `web/`), `.github/workflows/ci.yml` (ruff + pytest + pip-audit, npm ci + `node --test` + typecheck + build + npm audit), `docs/RUNBOOK.md` (Nginx перезаписывает `X-Real-IP`/`X-Forwarded-For`, Caddy — `header_up X-Real-IP {remote_host}`) | `ruff check api/ agents/ tests/` → exit 0; `pytest -q` → **73 passed**, exit 0; `cd web; node --test tests/security-proxy.test.mjs` → 8 passed |
| A09: утечка ключа провайдера в лог LLM | `mask_secrets()` в `api/main.py` (маскирует `sk-…`, `Bearer …`, `token=…`, `api_key=…` → `***` в `stdout` обработчиков `502 llm_unavailable`, `500 internal_error` и сообщениях `_startup` о сбое PostgreSQL/LLM) | `tests/test_blind_spots.py::test_llm_unavailable_log_masks_secrets`, `test_startup_log_masks_secrets_in_exception_text` (проверка через `capsys`: `sk-live-…` не попадает в лог и ответ) |
| A01/A07: открытый серверный прокси Next.js подставлял `API_ACCESS_KEY` любому анонимному клиенту | Сессия оператора: `web/lib/auth/session.ts` (HMAC-SHA256 на `node:crypto`, `httpOnly`+`sameSite=lax` cookie `nav_operator_session`), `POST /api/auth/login` (`crypto.timingSafeEqual`, `401` при неверном пароле и fail-closed при пустом/`CHANGE_ME` `OPERATOR_PASSWORD`), `POST /api/auth/logout`; `web/lib/api/server-proxy.ts` проверяет сессию до подстановки `X-API-Key` (`401` без обращения к FastAPI; `401` от FastAPI → `502 api_key_mismatch`, чтобы UI не зацикливал модалку; заголовок `X-Operator-Password` — только non-production); UI-модалка `web/components/auth/OperatorLoginModal.tsx` показывается при `401`; e2e-сценарии логинятся через `/api/auth/login` | `web/lib/auth/session.ts`, `web/lib/api/server-proxy.ts`, `web/app/api/auth/**`, `tests/e2e/test_golden.py::operator_login`; `web/tests/security-proxy.test.mjs` → 8 passed; `npm run typecheck` и `npm run build` → exit 0 |
| A06: нет rate limiting на дорогих ручках | In-memory лимитер по IP в `web/lib/api/server-proxy.ts`: 15 запросов/мин на `/api/v1/ai/classify-preview` и `/api/v1/mail/sync-folders` → `429 rate_limited` с `Retry-After`; тем же лимитером ограничен перебор пароля `POST /api/auth/login` (10/мин). IP берётся из последнего валидного `X-Forwarded-For` (его дописывает reverse-proxy: Caddy `header_up X-Real-IP {remote_host}` / Nginx `proxy_set_header`), а при пустом `X-Forwarded-For` — из `X-Real-IP`; левый (клиентский) элемент не доверяется, адрес валидируется встроенным `node:net.isIP`; размер карты ограничен `RATE_LIMIT_MAX_BUCKETS=2000` с O(1)-вытеснением старейшей записи | `web/lib/api/server-proxy.ts::checkRateLimit`, `clientIp`, `web/app/api/auth/login/route.ts`, `web/tests/security-proxy.test.mjs` |
| A01: path traversal через `%2F` в прокси | `web/app/api/backend/[...path]/route.ts`: каждый сегмент только `[A-Za-z0-9._-]` (без `/`, `\`, `..`, `%`), итоговый путь — `^/api/v1/<сегмент>(/<сегмент>)*$` (иначе `404`) | `web/app/api/backend/[...path]/route.ts::isSafeSegment`, `SEGMENT_PATTERN`, `TARGET_PATTERN`; `web/tests/security-proxy.test.mjs` |

Остаётся открытым (вне объёма этапа 2): обновление `next` до 16.x (закрывает вложенный
`postcss` и moderate-находки `next`), структурное логирование, CSP/HSTS на
reverse-proxy (описаны в `docs/RUNBOOK.md`), TLS до PostgreSQL. Закрыто в этапе 3
(по итогам независимого AI-ревью): санитайзинг логов LLM, сессия оператора дашборда,
rate limiter на `/api/ai/classify-preview` и `/api/backend/api/v1/mail/sync-folders`,
path traversal через `%2F`, generic-обработчик 500 (`internal_error`).

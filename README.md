# 🛸 AI Dev Navigator — Smart Agentic Dashboard

**🌐 Рабочий стенд (Live Demo):** [Дашборд](http://82.148.236.43:3000) | [Обзор MVP](http://82.148.236)

> **Важно:** Проект разработан в рамках курса OTUS «ИИ-агенты: продвинутое внедрение и использование». В основе архитектуры лежит строгое разделение на C++ высоконагруженное ядро (NotificationRouter) и асинхронные Python-воркеры на чистых корутинах.

## 🛠️ Использование фреймворков и методологий

- **Контекст-инжиниринг:** В проекте официально развернут и активно используется фреймворк **[GSD-Core (Git. Ship. Done.)](https://github.com/open-gsd/gsd-core)**. Все итерации проектирования бэкенда и UI проходят через регламентированный цикл фаз (Discuss ➔ Plan ➔ Execute ➔ Verify ➔ Ship), локальные правила зафиксированы в `.clinerules/gsd.md`.
- **Визуальная концепция:** Интерфейс дашборда спроектирован в строгом соответствии со спецификацией **`design.md`** (Bento-Grid макет, цветовая палитра #0A0E17 / #161B22, моноширинный шрифт JetBrains Mono для логов и системный контраст WCAG >= 7:1).

## 🖼️ Интерфейс и визуальная концепция (Production UI)

Интерфейс собран как рабочая панель инженера, а не маркетинговый лендинг: тёмная canvas-подложка, плотный bento-макет, моноширинные логи и явно показанные состояния. Вся визуальная логика выведена из `design.md`, поэтому на скриншотах ниже — реальные экраны production-сборки, а не макеты.

## ⚙️ Backend API, PostgreSQL + RLS и AI-интеграция (TDD)

Бэкенд-слой проекта реализован на **FastAPI** + **PostgreSQL 16** (`asyncpg`) с соблюдением принципов spec-driven разработки, безопасности данных и устойчивой интеграции с LLM:

- **Схема БД и безопасность (`architecture.md` + `db/migrations/`):**
  - Спроектированы и развёрнуты 7 нормализованных таблиц (`mail_accounts`, `mail_folders`, `emails`, `valuable_spam`, `rzhd_tickets`, `vacancies`, `ai_instructions`) с B-Tree и GIN-индексами.
  - Настроена выделенная роль `navigator_worker` по принципу наименьших привилегий (`002_tighten_worker_grants.sql`) и политики **Row-Level Security (RLS)** — воркер имеет доступ строго к активным почтовым ящикам (`is_active = TRUE`), а критические таблицы защищены от удаления. Все политики проверены серией из 27 негативных SQL-тестов (`ERROR 42501`).
- **REST API и TDD-покрытие (`docs/api_spec.md`, `api/main.py`, `tests/test_api_tdd.py`):**
  - Реализованы эндпоинты сводки дашборда (`/api/v1/dashboard/summary`), синхронизации и чтения папок IMAP (`/api/v1/mail/folders` — подтянуты реальные 19 папок ящика `oshkines@mail.ru`), CRUD для вакансий и билетов РЖД, а также настроен CORS.
  - Написан и пройден набор из **73 автотестов** на `pytest` + `httpx.AsyncClient` (`exit code 0`): 35 TDD-сценариев (`tests/test_api_tdd.py`) + 38 тестов слепых зон (`tests/test_blind_spots.py`); ещё 4 golden e2e-сценария — `tests/e2e/test_golden.py` (см. `golden/scenarios.md`).
- **AI-классификатор с контролем стоимости и ошибок (`POST /api/v1/ai/classify-preview`):**
  - Интеграция с LLM (DeepSeek) через строгую **Pydantic-схему (Structured Output)** с лимитом `max_tokens` из таблицы `ai_instructions`, жёстким таймаутом (15 с), экспоненциальным `retry` (до 3 попыток) и автоматическим переключением на `fallback`-модель при сбоях.
- **Живая интеграция с фронтендом (`web/lib/api/`):**
  - Главный дашборд `/` и раздел `/email` подключены к живому FastAPI с graceful fallback при недоступности сервера.

### 📸 Работающий сценарий (PostgreSQL + FastAPI + AI-классификация)

![Backend Dashboard Live](docs/screenshots/backend-dashboard.png)
*Главный дашборд: статус `API online`, реальные счётчики и синхронизированные папки из PostgreSQL.*

![List Email](docs/screenshots/Email.png)
*Страница `/email`: сама страница.*

![AI Classification Live](docs/screenshots/ai-classify-live.png)
*Страница `/email`: живой тест AI-классификации (Structured Output) с определением категории `SPAM_VALUABLE`, генерацией выжимки и сохранением в БД.*


### 🖥️ Главный рабочий экран (`/`)

![AI Dev Navigator Dashboard](docs/screenshots/dashboard-home.png)

*Bento-обзор: карточки модулей Email / Вакансии / РЖД и системные карточки ядра (Core, Health, Workers, Storage, E2E) на одном экране.*

### 🚀 Публичная обзорная MVP-страница (`/overview`)

![AI Dev Navigator Overview](docs/screenshots/overview-mvp.png)

*Витрина MVP по схеме «оффер → доказательства → модули → путь события → CTA». Живёт вне route group `(dashboard)`, поэтому рендерится без сайдбара и без чтения конфига; собирается статически.*

*Оба снимка сделаны с production-сборки (`npm run build` + `npm run start:e2e`), анимации отключены через `prefers-reduced-motion` — поэтому кадры чистые и повторяемые.*

### 🧱 Фронтенд-стек и дизайн-система

| Слой | Реализация |
|---|---|
| Дизайн-система | `design.md` — единственный источник истины + CSS-first токены Tailwind v4 `@theme` в `web/app/globals.css`: палитра `#0A0E17` (canvas) и `#161B22` (surface), семантические радиусы `rounded-bento` / `rounded-control`, токены motion. `tailwind.config.js` не создаётся, hex-литералов в компонентах нет |
| Типографика | `JetBrains Mono` для логов, кода и метаданных, `Inter` для основного текста (`next/font`, subset `cyrillic`, self-hosted — внешних CDN-запросов нет) |
| Иконки | единый набор `lucide-react` через `web/components/icons.tsx`: один `strokeWidth` и один размер; бренд-знак Trimaxion хранится отдельно, случайные эмодзи в роли иконок запрещены (`design.md` §10) |
| Микро-анимации | `motion/react`: появление bento-карточек (сдвиг 14 px, 420 ms, стаггер 40 ms), hover/tap-отклик кнопок (`ui/Pressable`), переходы табов. Глобально — `<MotionConfig reducedMotion="user">` в `web/components/providers/MotionProvider.tsx`: системная настройка «уменьшить движение» сама гасит transform-анимации |
| Псевдо-3D и фон | `GSAP` (`gsap` + `@gsap/react`), только в клиентских компонентах: автономный космический фон «Горизонт событий» (`web/components/layout/AuroraBackdrop.tsx`), туманность «Столпы Творения», редкая сверхновая, цефеиды и далёкая комета, а также пролёт корабля Trimaxion строго по нити горизонта (`web/components/layout/TrimaxionPassage.tsx`). Анимируются только `transform` / `opacity`, таймлайны «спят» между событиями, при `prefers-reduced-motion` декоративные узлы не монтируются |
| Роутинг и адаптивность | публичный роут `/overview` для презентации MVP отделён от рабочего дашборда `/`; bento-сетка 3 → 1 колонка, вёрстка проверена до `375px` без горизонтального скролла (`viewport` в `web/app/layout.tsx`) |

## 📦 Текущий статус реализации (Phase 3 & Phase 5)

1. **Канал «Email»:** Готов каркас асинхронного воркера `agents/mail_worker.py` (чистые корутины через `aioimaplib` и `httpx`), реализующий каскадную стратегию экономии токенов (WhiteList ➔ DeepSeek-V3 (`deepseek-chat`) ➔ DeepSeek-R1 (`deepseek-reasoner`)).
2. **Канал «Вакансии» & «РЖД»:** Размечены в конфигурации `config/orchestrator.json`, подготовлены UI-карточки в состоянии `not_connected`.
3. **Интерфейс:** Next.js 15, Tailwind v4, анимированный Aurora-бэкграунд (`web/components/layout/AuroraBackdrop.tsx`): ядро галактической орбиты вынесено за верхнюю границу окна, поэтому в кадре остаётся только нижняя дуга эллипса — мягкий «горизонт событий» под верхней панелью: концы дуги уходят за края окна, нижние дорожки плавно опускаются и скрываются под bento-карточками. Кастомный брендинг и иконка корабля Trimaxion (Max) из фильма «Полет навигатора».

## 🗂️ Структура репозитория

```text
ai-dev-orchestrator/
├── src/                     # C++20 ядро: NotificationRouter, status_panel.html
├── api/                     # FastAPI backend: api/main.py, пробы /healthz и /readyz, X-API-Key
├── agents/                  # Python-воркеры на корутинах: mail_worker.py, telegram_sender.py, vk_max_sender.py
├── db/migrations/           # PostgreSQL: 001_init_schema.sql, 002_tighten_worker_grants.sql (RLS)
├── config/orchestrator.json # единственный источник истины: ядро, воркеры, storage, UI-навигация
├── web/                     # Next.js 15 + Tailwind v4 bento-дашборд (см. web/README.md)
├── tests/                   # pytest (TDD + слепые зоны) и Playwright Python e2e, мок-вебхуки
├── golden/scenarios.md      # 4 golden e2e-сценария дашборда (исполняются tests/e2e/test_golden.py)
├── design.md                # спецификация UI: палитра, типографика, сетка, состояния
├── architecture.md          # схема БД, роль navigator_worker, RLS, LLM Structured Output
├── docs/api_spec.md         # контракт REST API (эндпоинты, ошибки, X-API-Key)
├── docs/SECURITY_AUDIT.md   # Security-аудит: зависимости, SAST, OWASP Top 10:2025
├── docs/RUNBOOK.md          # эксплуатационный ранбук: Docker Compose, reverse-proxy, откат
├── docs/screenshots/        # Production UI: dashboard-home.png (/), overview-mvp.png (/overview)
├── docs/e2e-golden.log      # лог golden E2E-прогона: 4 passed in 13.27s (2026-12-17)
├── docs/e2e-artifacts/      # скриншоты браузера G1–G4: g1-dashboard.png, g2-email-folders.png, g3-ai-verdict.png, g4-mobile-375px.png
├── docs/handoff/            # PRD_CHALLENGE.md: персоны, User Stories с AC, деградация
├── docs/research/           # BENCHMARKING.md: ресерч аналогов и обоснование палитры
├── docs/troubleshooting.md  # журнал ошибок и решений: сначала смотрим сюда при любой ошибке
├── Dockerfile.api           # образ API (non-root appuser, HEALTHCHECK /healthz)
├── web/Dockerfile           # образ web (multi-stage node:20-alpine, non-root nextjs)
├── docker-compose.yml       # api + web на 127.0.0.1, no-new-privileges, cap_drop: ALL
├── .github/                 # CI (ruff + pytest + pip-audit; npm ci + typecheck + build + audit), PR-шаблон
├── .clinerules/gsd.md       # локальные правила GSD-Core
├── .clinerules/review.md    # протокол независимого AI-ревью (чистый контекст, только чтение)
├── gsd-core/                # развёрнутый фреймворк GSD-Core (workflows, agents, bin/gsd-tools.cjs)
└── pre-commit.bat           # валидация конфигурации перед фиксацией кода
```

## ⚡ Быстрый старт

```powershell
# 1. Дашборд (Next.js 15, Tailwind v4)
Set-Location web
npm install
npm run dev          # http://localhost:3000

# 2. Проверки фронтенда
npm run typecheck    # tsc --noEmit
npm run build

# 3. Почтовый воркер (чистые корутины, проверка конфигурации без сети)
Set-Location ..
.\.venv\Scripts\python.exe agents\mail_worker.py --dry-run
.\.venv\Scripts\python.exe agents\mail_worker.py --once --provider primary
```

## 🔌 Backend API (FastAPI + PostgreSQL + LLM)

Спецификация контракта — **`docs/api_spec.md`** (Pydantic-модели, коды ошибок, каскад LLM).
Реализация — `api/main.py`, исполняемая спецификация — `tests/test_api_tdd.py` (TDD: тесты написаны до кода).

```powershell
# 1. Запуск API (порт 8000, Swagger UI: http://127.0.0.1:8000/docs)
.\.venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000

# 2. TDD-набор + слепые зоны: 73 теста, БД и LLM подменены фейками (без сети и токенов)
.\.venv\Scripts\python.exe -m pytest            # 73 passed
```

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/v1/health` | здоровье сервиса, БД (`latency_ms`) и LLM-провайдера |
| GET | `/api/v1/dashboard/summary` | сводка Bento: папки/письма, `valuable_spam`, вакансии, РЖД, лимиты ИИ |
| GET/PATCH | `/api/v1/mail/folders[/{id}]` | папки IMAP + режим сканирования (`full`/`headers`/`skip`) |
| GET/POST/PATCH/DELETE | `/api/v1/vacancies[/{id}]` | вакансии, игнор по формату работы (`is_ignored`), мягкое удаление |
| GET/POST | `/api/v1/rzhd/tickets` | найденные билеты РЖД (UPSERT по параметрам предложения) |
| POST | `/api/v1/ai/classify-preview` | LLM-классификация (DeepSeek/OpenRouter): Structured Output, 15 с, 3 retry, fallback |

Сервис работает ролью `navigator_worker` (least privilege + RLS): ошибки БД → `503 db_unavailable`,
недоступность обеих моделей → `502 llm_unavailable`, валидация → `422`. CORS открыт для
`http://localhost:3000`, `http://127.0.0.1:3000` и стенда `http://82.148.236.43:3000`.

## 🎨 Соответствие `design.md`

| Требование `design.md` | Реализация |
|---|---|
| Палитра `--color-canvas` #0A0E17 / `--color-surface` #161B22 | CSS-переменные в `web/app/globals.css` (Tailwind v4 `@theme`) |
| Bento-Grid: 3 колонки на desktop, 1 на mobile | `web/components/bento/BentoGrid.tsx` |
| JetBrains Mono для логов и метаданных | `--font-mono` в `web/app/globals.css` |
| Контраст WCAG >= 7:1 | Контент лежит на непрозрачных поверхностях, фон гасится масками. Замер по `dashboard_desktop.png`: `--color-ink` 10.6–12.5:1 (AAA с запасом), `--color-muted` 5.3–6.3:1 (выше AA 4.5:1) |
| Фон не спорит с текстом (design.md §1 «сдержанная атмосфера») | «Горизонт событий»: ядро орбиты вне кадра, дуга собрана в центре верхней панели и гаснет к краям окна (`web/components/layout/AuroraBackdrop.tsx`, mask-градиент `galaxy-edge-fade`) |
| `prefers-reduced-motion` | Отключение анимаций сияния в `web/app/globals.css` |

## 📚 Материалы предыдущих модулей курса

- **Модуль 1 (выбор стека):** IDE-агент VS Code + Cline, основная модель DeepSeek (cloud), локальный DeepSeek-R1 (14b) через Ollama как резерв; MCP-сервер `context7` для актуализации документации (`cline_mcp_settings.json`), архитектурные ограничения — в `CLAUDE.md`.
- **Навыки (SKILLs):** `skills/code-review/SKILL.md` (аудит C++20 / 1С), `skills/test-generation/SKILL.md` (генерация тестов).
- **Кастомные команды Cline:** `/review` (аудит изменённых файлов по правилам `CLAUDE.md`), `/testgen` (генерация тестовых сценариев).

## 🛡️ Production Ready: QA, Security-аудит, Docker и CI/CD

Финальный контур качества проекта: статический анализ с SAST-правилами, автотесты, аудит зависимостей, контейнеризация и CI/CD-гейты.

### 🧪 Контур качества

| Слой | Что сделано | Факт проверки |
|---|---|---|
| Линтер + SAST | `ruff` с правилами `E, F, I, S, BLE` (`pyproject.toml`): `S` — flake8-bandit (SAST), `BLE` — blind-except | `ruff check api/ agents/ tests/` → `All checks passed!`, exit 0 |
| Автотесты | **73 автотеста** в `pytest -q`: 35 TDD-сценариев (`tests/test_api_tdd.py`) + 38 тестов слепых зон (`tests/test_blind_spots.py`); плюс `web/tests/security-proxy.test.mjs` (8 тестов, `node --test`) | `pytest -q` → **73 passed**, exit 0; `cd web; node --test tests/security-proxy.test.mjs` → 8 passed |
| Golden E2E | 4 сценария (`golden/scenarios.md` → `tests/e2e/test_golden.py`, маркер `e2e`): дашборд `/`, `/email`, AI-классификация, XSS-пейлоад и 375px | `pytest tests/e2e/test_golden.py -m e2e -v` (нужен поднятый стенд) |
| Health-пробы | `GET /healthz` (liveness, БД не трогает) → `200 {"status":"ok"}`; `GET /readyz` (`SELECT 1`) → `200`, при отказе БД — `503 db_unavailable` | `test_healthz_*`, `test_readyz_*` (`tests/test_blind_spots.py`) |
| Защита API | Опциональный `X-API-Key` (`API_ACCESS_KEY`, сравнение `hmac.compare_digest`): все `/api/v1/*` без ключа → `401 unauthorized`; `/healthz`, `/readyz` и CORS-preflight открыты | `test_api_key_guards_api_v1_but_not_health_probes` |
| Защита прокси дашборда | Серверные Route Handlers Next.js (`/api/backend/**`, `/api/ai/**`) требуют сессию оператора: `POST /api/auth/login` по `OPERATOR_PASSWORD` → `httpOnly` cookie `nav_operator_session` (HMAC-SHA256), без неё `401` без обращения к FastAPI; лимитер 15 запросов/мин на IP для AI-классификации и синхронизации папок (`429`), path traversal через `%2F` отклоняется | `web/lib/auth/session.ts`, `web/lib/api/server-proxy.ts`, e2e `tests/e2e/test_golden.py` |
| Security-заголовки | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` на всех ответах; при `ENV_MODE=production` отключены `/docs`, `/redoc`, `/openapi.json` | `test_security_headers_present_on_every_response` |

### 🔒 Security-аудит

Сводка результатов из **[`docs/SECURITY_AUDIT.md`](docs/SECURITY_AUDIT.md)**:

| Проверка | Инструмент | Результат |
|---|---|---|
| Python-зависимости | `pip-audit -r requirements.txt` | **0 уязвимостей** (`No known vulnerabilities found`, 32 пакета) |
| SAST (bandit-правила) | `ruff check --select S,BLE api/ agents/ tests/` | **0 находок** (было 227 замечаний до правок — все закрыты или обоснованы) |
| Секреты в коде и логах | grep-поиск + ревью маскирования | реальных секретов нет; DSN/URL/токены маскируются (`mask_dsn`, `mask_url`, `repr=False`) |
| npm-зависимости | `npm audit` (каталог `web/`) | 2 находки: 1 moderate `next 15.5.31` и 1 high `postcss ≤8.5.22` внутри `next`; закрываются только `next@16` (`npm audit fix --force`), сознательно не применялось; CI-порог — `critical` |
| OWASP Top 10:2025 | ручной разбор A01–A10 | **A05 Injection — mitigated** (параметризованный SQL, экранирование React, валидация URL); A01/A07 — ограничение MVP, закрыто опциональным `X-API-Key`; A02/A03/A06/A08/A09/A10 — находки закрыты в этапе 2 либо зафиксированы с планом; A04 — низкий риск (TLS до PostgreSQL — рекомендация) |

Полный разбор по OWASP Top 10:2025, ограничения аудита и приоритизированные рекомендации — в `docs/SECURITY_AUDIT.md` (§7–§9).

### 🐳 Docker и эксплуатация

- **`Dockerfile.api`** — `python:3.12-slim`, запуск от non-root пользователя `appuser`, `HEALTHCHECK` на `/healthz`.
- **`web/Dockerfile`** — multi-stage (`node:20-alpine`, standalone-вывод Next.js), запуск от non-root пользователя `nextjs`.
- **`docker-compose.yml`** — сервисы `api` (`127.0.0.1:8000`) и `web` (`127.0.0.1:3000`), `restart: unless-stopped`, `no-new-privileges: true`, `cap_drop: ALL`; `env_file: .env` подключён только к `api`, секреты не вшиваются в образы; `web` получает в рантайме только `API_ACCESS_KEY` и `OPERATOR_PASSWORD` (в `.env.example` плейсхолдеры `CHANGE_ME` — считаются незаданными, fail-closed; на VPS обязательна замена — `docs/RUNBOOK.md` §2); `NEXT_PUBLIC_API_URL` по умолчанию `http://api:8000` — SSR внутри Docker-сети ходит в контейнер `api`.
- **Эксплуатационный ранбук — [`docs/RUNBOOK.md`](docs/RUNBOOK.md):** подготовка VPS, `.env` и секреты, сборка и запуск, reverse-proxy Caddy/Nginx с HTTPS и HSTS/CSP, смоук-проверки после релиза, rolling update, быстрый откат, диагностика.

### ⚙️ CI/CD и защита ветки (`master`)

| Гейт (имя статус-чека) | Шаги |
|---|---|
| `Backend gate (ruff, pytest, pip-audit)` | `ruff check api/ agents/ tests/` → `pytest -q -m "not e2e"` → `pip-audit -r requirements.txt` |
| `Frontend gate (npm ci, node --test, typecheck, build, npm audit)` | `npm ci` → `node --test tests/security-proxy.test.mjs` → `npm run typecheck` → `npm run build` → `npm audit --audit-level=critical` |

Триггеры — каждый `pull_request` и push в `main`/`master`, права токена минимальные (`contents: read`).
Порог `npm audit` — `critical`: известная транзитивная `postcss` внутри `next 15.5.31` документирована в `docs/SECURITY_AUDIT.md` §9 и закрывается только мажором `next 16`, поэтому moderate/high-находки остаются видны в логе, но не роняют первый прогон CI; `typecheck` и `build` остаются обязательными.

**Оба гейта обязательны для `master`.** В Branch Protection репозитория включено правило
*Require status checks to pass before merging* с чеками `Backend gate (ruff, pytest, pip-audit)` и
`Frontend gate (npm ci, node --test, typecheck, build, npm audit)`: прямой push в `master` и мерж PR
с красным пайплайном заблокированы — слияние возможно только после зелёного CI и ревью.

![Зелёный пайплайн GitHub Actions](docs/screenshots/ci-pipeline-green.png)
*GitHub Actions: `Backend gate` и `Frontend gate` — зелёные на PR.*

![Защита ветки master — обязательные статус-чеки](docs/screenshots/branch-protection.png)
*Branch Protection для `master`: «Require status checks to pass before merging» с обязательными чеками `Backend gate` и `Frontend gate`.*

Перед мержем PR проходит независимое AI-ревью по протоколу [`.clinerules/review.md`](.clinerules/review.md) (чистый контекст, только чтение `git diff`, находки в формате `severity` / `file:line` / сценарий воспроизведения) и сверяется с чек-листом [`.github/pull_request_template.md`](.github/pull_request_template.md).

### 🚀 Продакшн-деплой (Aeza VPS, Ubuntu 24.04)

Итоговый боевой стенд развёрнут на **Aeza VPS (Ubuntu 24.04)** и доступен по адресу
**[http://82.148.236.43:3000](http://82.148.236.43:3000)**:

| Компонент | Что запущено на сервере |
|---|---|
| `ai-dev-web.service` | Next.js (`next-server v15.5.31`) на `:3000` — публичный дашборд |
| `ai-dev-api.service` | `uvicorn api.main:app --host 127.0.0.1 --port 8000` — FastAPI только на loopback |
| PostgreSQL 16 | база `ai_dev_navigator`, роль `navigator_worker` (least privilege) и политики RLS |

Фактический вывод проверки с сервера (2026-12-17):

```text
$ curl -sS -D - http://127.0.0.1:8000/healthz
HTTP/1.1 200 OK
x-content-type-options: nosniff
x-frame-options: DENY
referrer-policy: no-referrer

{"status":"ok"}

$ curl -sS -D - http://127.0.0.1:8000/readyz
HTTP/1.1 200 OK

{"status":"ok"}

$ systemctl status ai-dev-api.service --no-pager
   Active: active (running)   # uvicorn api.main:app --host 127.0.0.1 --port 8000

$ systemctl status ai-dev-web.service --no-pager
   Active: active (running)   # next-server v15.5.31
```

- `GET /healthz` — liveness: `HTTP/1.1 200 OK`, тело `{"status":"ok"}`, в ответе приходят
  security-заголовки `x-content-type-options: nosniff`, `x-frame-options: DENY`,
  `referrer-policy: no-referrer`;
- `GET /readyz` — readiness: `HTTP/1.1 200 OK`, тело `{"status":"ok"}` — подтверждена
  готовность PostgreSQL 16 (проба `SELECT 1` ролью `navigator_worker`);
- оба systemd-сервиса в состоянии `active (running)`: `ai-dev-api.service`
  (`uvicorn api.main:app --host 127.0.0.1 --port 8000`) и `ai-dev-web.service`
  (`next-server v15.5.31`).

### 🧪 Подтверждение Golden E2E в браузере (Playwright)

Golden-сценарии `G1`–`G4` из `golden/scenarios.md` (`tests/e2e/test_golden.py`) прогнаны в реальном
браузере Chromium **2026-12-17** — итог **`4 passed in 13.27s`**:

```powershell
pytest tests/e2e/test_golden.py -m e2e -v --tracing=on --screenshot=on --output=docs/e2e-artifacts
```

| Сценарий | Тест | Результат |
|---|---|---|
| **G1** — дашборд `/`: бейдж `API online` и папки почты из PostgreSQL | `test_g1_dashboard_api_badge_and_mail_folders` | `PASSED [ 25%]` |
| **G2** — `/email`: папки IMAP и счётчики писем | `test_g2_email_folders_and_counters` | `PASSED [ 50%]` |
| **G3** — `/email`: AI-классификация (Structured Output) | `test_g3_ai_classification_verdict` | `PASSED [ 75%]` |
| **G4** — XSS-пейлоад отрисован как текст, нет горизонтального скролла на 375px | `test_g4_xss_payload_rendered_as_text_and_no_horizontal_scroll` | `PASSED [100%]` |

Сохранённые в репозитории доказательства прогона:

- **Лог прогона:** [`docs/e2e-golden.log`](docs/e2e-golden.log) — полный вывод pytest
  (`win32`, Python 3.12.14, pytest 8.4.2, плагин `playwright-0.10.0`, `collected 4 items`,
  `4 passed in 13.27s`).
- **Скриншоты браузера по G1–G4:** [`docs/e2e-artifacts/`](docs/e2e-artifacts/) — 4 кадра,
  которые тесты сохраняют явно (`ARTIFACTS_DIR` → `page.screenshot(..., full_page=True)`)
  в конце каждого сценария: `g1-dashboard.png` (дашборд `/`), `g2-email-folders.png`
  (`/email`, папки и счётчики), `g3-ai-verdict.png` (вердикт AI-классификации),
  `g4-mobile-375px.png` (`/email` на 375px: XSS-пейлоад отрисован текстом). Явное сохранение
  нужно потому, что `pytest-playwright` вычищает свою выходную папку (`--output=docs/e2e-artifacts`)
  у `PASSED`-тестов; при запуске с `--tracing=on` рядом с кадрами появляются `trace.zip`
  (Playwright Trace Viewer: DOM-снимки шагов, сетевые запросы, консоль).

![Golden E2E G3 — вердикт AI-классификации](docs/e2e-artifacts/g3-ai-verdict.png)

*Скриншот `docs/e2e-artifacts/g3-ai-verdict.png` — сценарий G3 на `/email`: текст письма → кнопка → структурированный вердикт (категория, приоритет, выжимка `summary`) из `POST /api/v1/ai/classify-preview`.*

Пути к артефактам выведены из-под правила `.gitignore` (`*.log`) явными исключениями
(`!docs/e2e-golden.log`, `!docs/e2e-artifacts/**`), поэтому доказательства коммитятся вместе с README.
Прогон воспроизводится той же командой на поднятом стенде (Next.js `:3000` + FastAPI `:8000`,
подготовка — в `golden/scenarios.md`).

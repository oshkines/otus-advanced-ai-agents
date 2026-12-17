# RUNBOOK — деплой AI Dev Orchestrator на VPS (Docker Compose + Caddy/Nginx)

> Окружение: Ubuntu 22.04/24.04 LTS, Docker Engine 24+ с плагином Compose v2 (команда `docker compose`),
> домен с A-записью на IP VPS (примеры: `dashboard.example.com` и `api.example.com`).
> Артефакты деплоя: `Dockerfile.api`, `web/Dockerfile`, `docker-compose.yml`, корневой `.dockerignore`.
> Контракт API: `docs/api_spec.md`; результаты аудита: `docs/SECURITY_AUDIT.md`.

## 0. Что разворачивается

| Сервис | Образ | Порт на хосте | Назначение |
|---|---|---|---|
| `api` | `Dockerfile.api` (`python:3.12-slim`, пользователь `appuser`) | `127.0.0.1:8000` | FastAPI + uvicorn: `/api/v1/*`, пробы `/healthz`, `/readyz` |
| `web` | `web/Dockerfile` (`node:20-alpine`, multi-stage, пользователь `nextjs`) | `127.0.0.1:3000` | Next.js 15 dashboard (standalone-вывод) |
| reverse-proxy | Caddy или Nginx (на хосте) | `80`, `443` | HTTPS-терминация, HSTS/CSP, проксирование на loopback |

Оба контейнера слушают только `127.0.0.1`: из интернета доступен лишь reverse-proxy с HTTPS.
Политика перезапуска — `restart: unless-stopped`, включены `no-new-privileges: true` и `cap_drop: ALL`.

## 1. Подготовка VPS (однократно)

```bash
# Docker Engine + Compose plugin (официальный скрипт Docker)
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker "$USER" && newgrp docker
docker compose version

# Файрвол: наружу только SSH и HTTP/HTTPS
sudo ufw allow 22/tcp && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw enable
```

PostgreSQL (порт 5432) **не** публикуется в интернет: в фаервуоле облака/`ufw`
разрешите 5432 только с IP VPS. Роли `navigator_worker` должны быть применены
миграции `db/migrations/001_init_schema.sql` и `002_tighten_worker_grants.sql`.

## 2. Код и секреты (`.env`)

```bash
sudo mkdir -p /opt/ai-dev-orchestrator && sudo chown "$USER" /opt/ai-dev-orchestrator
git clone <URL-репозитория> /opt/ai-dev-orchestrator
cd /opt/ai-dev-orchestrator

cp .env.example .env
chmod 600 .env
openssl rand -hex 32   # сгенерировать значение для API_ACCESS_KEY
nano .env
```

Минимально необходимые переменные в `.env`:

| Переменная | Пример | Комментарий |
|---|---|---|
| `DATABASE_URL` | `postgresql://navigator_worker:<pass>@<host>:5432/ai_dev_navigator` | роль `navigator_worker` + RLS |
| `ENV_DEEPSEEK_API_KEY` | `sk-...` | ключ LLM для AI-фичи |
| `API_ACCESS_KEY` | `openssl rand -hex 32` | включает защиту `X-API-Key` для `/api/v1/*`; `CHANGE_ME`/пусто в `ENV_MODE=production` = fail-closed (401 на `/api/v1/*`), в development — открытый режим |
| `OPERATOR_PASSWORD` | `openssl rand -base64 24` | **обязательно заменить плейсхолдер** `CHANGE_ME` из `.env.example`: пароль входа оператора дашборда, закрывает серверные прокси-ручки Next.js (`/api/backend/**`, `/api/ai/**`); `CHANGE_ME`/пусто = fail-closed (401 на всё) |
| `API_CORS_ORIGINS` | `https://dashboard.example.com` | origin дашборда для CORS-preflight браузерных запросов (значение дополняет дефолтный список из `api/main.py`) |
| `NEXT_PUBLIC_API_URL` | `https://api.example.com` | публичный адрес API «снаружи» (инлайнится в сборку `web`); если не задан, в `docker-compose.yml` по умолчанию `http://api:8000` — контейнер `api` внутри Docker-сети для SSR |
| `ENV_MODE` | `production` | `services.api.environment` в compose всё равно форсирует `production` |

`docker-compose.yml` читает `.env` двумя способами: `env_file` для `api`
(секреты не вшиваются в образ) и подстановка `${API_ACCESS_KEY}` /
`${OPERATOR_PASSWORD}` в `environment` сервиса `web` — ключ доступа к дашборду
и к API всегда один. Сервис `web` намеренно **не** получает `.env`: фронтенду
не нужны DSN и ключ LLM, а `API_ACCESS_KEY` и `OPERATOR_PASSWORD` приходят в
контейнер через `environment` (рантайм) и читаются только серверными Route
Handlers Next.js (`web/app/api/**`) и Server Components. Префикса `NEXT_PUBLIC_`
у переменных нет, поэтому они **не** инлайнятся в клиентский браузерный бандл и не
передаются build-аргументом Docker.

> ⚠ **`OPERATOR_PASSWORD` на VPS обязателен к замене.** В `.env.example` стоит
> плейсхолдер `CHANGE_ME`: он считается незаданным значением, поэтому прокси-ручки
> закрыты (fail-closed → `401`), как и при пустом значении. Перед `docker compose up -d`
> сгенерируйте случайный пароль (`openssl rand -base64 24`), впишите его в `.env`
> и пересоздайте `web` (`docker compose up -d --force-recreate web`). Пустое значение
> переменной закрывает прокси-ручки полностью (fail-closed → `401`), поэтому «пусто» —
> рабочий, но нежелательный режим: дашборд потеряет интерактивные формы.
>
> Аналогично `API_ACCESS_KEY=CHANGE_ME` считается незаданным ключом: в
> `ENV_MODE=production` (его форсирует `services.api.environment`) `/api/v1/*`
> отвечает `401` (fail-closed), а прокси `web` отдаёт `502 api_key_mismatch`.
> Задайте реальный ключ: `openssl rand -hex 32` → `API_ACCESS_KEY` в `.env`.
> Смена `OPERATOR_PASSWORD` (или `API_ACCESS_KEY`) инвалидирует все выданные
> cookie-сессии `nav_operator_session` — операторам нужно войти заново.

## 3. Сборка и запуск

```bash
cd /opt/ai-dev-orchestrator
docker compose build --pull
docker compose up -d
docker compose ps          # api и web должны быть healthy
docker compose logs -f api # Ctrl+C для выхода
```

Ожидаемо в логах `api`: `[api] PostgreSQL подключена: <host>:5432/ai_dev_navigator`,
`[api] LLM провайдер deepseek ...`. Если БД недоступна — сервис поднимется, но
`/readyz` вернёт `503`, а ручки данных — `503 db_unavailable` (см. §6).

## 4. Reverse-proxy с HTTPS

### Вариант A — Caddy (рекомендуется, сертификат Let's Encrypt автоматически)

```caddyfile
# /etc/caddy/Caddyfile
dashboard.example.com {
    encode zstd gzip
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "no-referrer"
        -Server
    }
    reverse_proxy 127.0.0.1:3000 {
        # X-Real-IP выставляет сам Caddy: клиентский заголовок перезаписывается.
        # Rate limiter Next.js берёт последний валидный X-Forwarded-For (его Caddy
        # тоже дописывает), а при пустом X-Forwarded-For — X-Real-IP.
        header_up X-Real-IP {remote_host}
    }
}

api.example.com {
    encode zstd gzip
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        -Server
    }
    request_body {
        max_size 1MB
    }
    reverse_proxy 127.0.0.1:8000 {
        header_up X-Real-IP {remote_host}
    }
}
```

```bash
sudo systemctl reload caddy
```

### Вариант B — Nginx + certbot

```nginx
# /etc/nginx/sites-available/ai-dev-orchestrator
server {
    listen 443 ssl http2;
    server_name dashboard.example.com;
    ssl_certificate     /etc/letsencrypt/live/dashboard.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/dashboard.example.com/privkey.pem;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options DENY always;
    add_header Referrer-Policy no-referrer always;
    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        # Перезаписываем IP-заголовки адресом клиента, а не дописываем к данным клиента:
        # rate limiter Next.js берёт последний валидный X-Forwarded-For, а при его
        # отсутствии — X-Real-IP (левый, клиентский элемент цепочки не используется).
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
    }
}

server {
    listen 443 ssl http2;
    server_name api.example.com;
    ssl_certificate     /etc/letsencrypt/live/api.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/api.example.com/privkey.pem;
    client_max_body_size 1m;
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/ai-dev-orchestrator /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d dashboard.example.com -d api.example.com
```

### CORS для браузерных запросов дашборда (обязательно)

Интерактивные формы дашборда (`/email`, `/vacancies`, `/rzhd`) обращаются к API
из браузера. Если origin дашборда не разрешён в CORS, браузер заблокирует
preflight-запрос `OPTIONS` и формы получат сетевую ошибку. Поэтому в `.env` на
VPS обязательно задайте публичный HTTPS-origin дашборда:

```bash
# .env (значение дополняет дефолтный список origin'ов из api/main.py)
API_CORS_ORIGINS=https://dashboard.example.com
```

После правки `.env` перезапустите API: `docker compose up -d --force-recreate api`
(переменная читается при старте). Проверка preflight:

```bash
curl -s -o /dev/null -w "preflight -> %{http_code}\n" -X OPTIONS \
  -H "Origin: https://dashboard.example.com" \
  -H "Access-Control-Request-Method: POST" \
  http://127.0.0.1:8000/api/v1/ai/classify-preview
```

Ожидаемо: `200` и заголовок `Access-Control-Allow-Origin: https://dashboard.example.com`.

## 5. Смоук-проверка после релиза

Выполнять на VPS сразу после `docker compose up -d` (и после каждого обновления):

```bash
export API_ACCESS_KEY="$(grep -E '^API_ACCESS_KEY=' .env | cut -d= -f2-)"
export OPERATOR_PASSWORD="$(grep -E '^OPERATOR_PASSWORD=' .env | cut -d= -f2-)"

# 1) Liveness: процесс жив, БД не трогает → 200 {"status":"ok"}
curl -fsS http://127.0.0.1:8000/healthz

# 2) Readiness: реальный SELECT 1 → 200 {"status":"ok"} (при упавшей БД — 503 db_unavailable)
curl -fsS http://127.0.0.1:8000/readyz

# 3) Главная страница дашборда → HTTP 200
curl -fsS -o /dev/null -w "web / -> %{http_code}\n" http://127.0.0.1:3000/

# 4) Публичные /docs отключены в production → 404 (в dev-режиме были бы 200)
curl -s -o /dev/null -w "api /docs -> %{http_code}\n" http://127.0.0.1:8000/docs

# 5) API без ключа → 401 unauthorized; с ключом → 200
curl -s -o /dev/null -w "api no-key -> %{http_code}\n" http://127.0.0.1:8000/api/v1/health
curl -fsS -H "X-API-Key: ${API_ACCESS_KEY}" http://127.0.0.1:8000/api/v1/health

# 6) Сводка дашборда через API (реальные данные PostgreSQL)
curl -fsS -H "X-API-Key: ${API_ACCESS_KEY}" http://127.0.0.1:8000/api/v1/dashboard/summary | head -c 300

# 7) Проверка HTTPS-контура через reverse-proxy
curl -fsS -o /dev/null -w "https dashboard -> %{http_code}\n" https://dashboard.example.com/
curl -fsS -o /dev/null -w "https healthz   -> %{http_code}\n" https://api.example.com/healthz

# 8) Серверный прокси дашборда закрыт сессией оператора:
#    без cookie → 401 unauthorized, вход по паролю → 200 + Set-Cookie nav_operator_session
curl -s -o /dev/null -w "web proxy no-session -> %{http_code}\n" \
  http://127.0.0.1:3000/api/backend/api/v1/health
curl -s -D - -o /dev/null -H "Content-Type: application/json" \
  -d "{\"password\":\"${OPERATOR_PASSWORD}\"}" \
  http://127.0.0.1:3000/api/auth/login | grep -iE "^(HTTP/|set-cookie:)" | head -n 2
```

Чек-лист приёмки релиза:

| Проверка | Ожидаемо |
|---|---|
| `GET /healthz` | `200 {"status":"ok"}` |
| `GET /readyz` | `200 {"status":"ok"}`; при недоступной БД — `503 {"detail":{"code":"db_unavailable",...}}` |
| Главная страница `web` | `200`, дашборд рисует Bento-карточки, баннера `API offline` / `config-error` нет |
| `GET /docs`, `/redoc`, `/openapi.json` | `404` (`ENV_MODE=production`) |
| `/api/v1/*` без `X-API-Key` | `401 {"detail":{"code":"unauthorized",...}}` (в production — всегда, если ключ не задан/`CHANGE_ME`; в development — если `API_ACCESS_KEY` задан) |
| `/api/v1/*` с корректным `X-API-Key` | `200` |
| `GET /api/backend/api/v1/health` (прокси `web`) без сессии | `401 {"detail":{"code":"unauthorized",...}}` без обращения к FastAPI |
| `POST /api/auth/login` с верным `OPERATOR_PASSWORD` | `200 {"ok":true}` и `Set-Cookie: nav_operator_session=...; HttpOnly; SameSite=Lax` |
| `POST /api/auth/login` с неверным паролем | `401 {"detail":{"code":"unauthorized",...}}` |
| Ответы API | есть `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` |

## 6. Обновление релиза (rolling update на одном хосте)

```bash
cd /opt/ai-dev-orchestrator
git fetch --prune && git log --oneline -1 origin/main
# закрепить текущие образы как точку отката (см. §7)
docker image tag ai-dev-orchestrator-api:latest ai-dev-orchestrator-api:rollback
docker image tag ai-dev-orchestrator-web:latest ai-dev-orchestrator-web:rollback

git pull --ff-only
docker compose build --pull
docker compose up -d
docker compose ps
# повторить смоук-проверку из §5
```

Простой в момент пересоздания контейнеров — секунды (uvicorn и Next.js стартуют
быстро); пробы `/healthz`/`/readyz` и `HEALTHCHECK` не пустят трафик в нездоровый
контейнер при использовании оркестратора.

## 7. Быстрый откат

### Вариант A — на предыдущий коммит

```bash
cd /opt/ai-dev-orchestrator
git log --oneline -5                 # найти SHA стабильного релиза
git checkout <PREVIOUS_SHA>
docker compose build --pull
docker compose up -d
# смоук-проверка из §5
```

После проверки вернуться на ветку: `git checkout main && git pull --ff-only`.

### Вариант B — на предыдущий образ (без пересборки, ~10 секунд)

```bash
cd /opt/ai-dev-orchestrator
docker image tag ai-dev-orchestrator-api:rollback ai-dev-orchestrator-api:latest
docker image tag ai-dev-orchestrator-web:rollback ai-dev-orchestrator-web:latest
docker compose up -d --no-build
docker compose ps
```

Откатить только бэкенд или только фронтенд: перетегировать один образ.
Миграции БД аддитивные (`db/migrations/001`, `002`), поэтому откат кода не требует
отката схемы.

## 8. Диагностика

| Симптом | Где смотреть | Действие |
|---|---|---|
| `web` unhealthy, страница 502 | `docker compose logs web` | проверить `ORCHESTRATOR_CONFIG_PATH` и наличие `/app/config/orchestrator.json` |
| `api` unhealthy | `docker compose logs api` | искать стек при старте: битый `.env`, нет пакета, занят порт |
| `/readyz` → 503 `db_unavailable` | `docker compose logs api` | проверить `DATABASE_URL`, доступность PostgreSQL и `pg_hba.conf` |
| `/api/v1/*` → 401 | — | запрос без `X-API-Key`; сверить `API_ACCESS_KEY` в `.env`: одно и то же значение получают `api` (`env_file`) и `web` (`environment`); ключ передаётся в рантайме, пересборка `web` не нужна |
| Формы дашборда → `401 unauthorized`, в браузере показан экран «Вход оператора» | `docker compose logs web` | `OPERATOR_PASSWORD` не задан (fail-closed) или не совпадает у оператора; задать в `.env`, пересоздать `web` (`docker compose up -d --force-recreate web`) и войти заново — старая cookie инвалидируется при смене пароля |
| Формы дашборда → `429 rate_limited` | — | сработал in-memory лимитер Next.js: 15 запросов/мин на IP для `/api/ai/classify-preview` и `/api/backend/api/v1/mail/sync-folders`; подождать минуту (`Retry-After`) |
| Формы дашборда → `502 api_key_mismatch` | `docker compose logs api` | `API_ACCESS_KEY` у `api` и `web` не совпадает либо в `.env` остался плейсхолдер `CHANGE_ME`/пустое значение (в production API отвечает `401`, прокси маппит его в `502 api_key_mismatch`); задать один валидный ключ и пересоздать оба сервиса |
| Формы дашборда падают с сетевой ошибкой / preflight | `docker compose logs api` | добавить origin дашборда в `API_CORS_ORIGINS=https://dashboard.example.com` (`.env`) и пересоздать `api` (см. §4) |
| Дашборд показывает «API offline» | `docker compose logs web` | `NEXT_PUBLIC_API_URL` должен быть публичным HTTPS-адресом API; пересобрать `web` |
| 404 на `/docs` в production | — | ожидаемое поведение; для отладки временно переопределить `ENV_MODE=development` локально |

Логи ограничены ротацией (`json-file`, 10 МБ × 3 файла на сервис) — см. `docker-compose.yml`.

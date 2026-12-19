# Журнал памяти проекта
## Что сделано
- Сформирован этап Discovery в рамках ДЗ-2.
- Базовый стек жестко зафиксирован под Windows 11 (MSVC, CMake), без использования WSL.
- Backend API (ДЗ по FastAPI): спецификация `docs/api_spec.md`, сервер `api/main.py` (порт 8000,
  CORS для `localhost:3000` и стенда, роль `navigator_worker` + RLS), TDD-набор
  `tests/test_api_tdd.py` (35 тестов, БД/LLM подменены фейками) + тесты слепых зон
  `tests/test_blind_spots.py` (38 тестов) — `python -m pytest` → **73 passed**, exit code 0.
- AI-фича `POST /api/v1/ai/classify-preview`: строгий Structured Output (Pydantic), бюджет
  `max_tokens` из `ai_instructions` (кап 1024), таймаут 15 с, 3 retry, fallback-модель,
  сохранение в `emails`/`valuable_spam`/`vacancies`.
- Атрибуты API без DDL (роль не владелец схемы): `vacancies.raw -> 'api'` (`is_ignored`,
  `work_format`) и токен `NAV_SCAN:<mode>` в `mail_folders.flags`; миграция `003` — опция владельца.
- Production-контур (`feat/production-ready`): сессия оператора дашборда (`OPERATOR_PASSWORD`,
  `POST /api/auth/login` → `httpOnly` cookie `nav_operator_session`, HMAC-SHA256) закрывает
  серверный прокси Next.js; in-memory rate limiter 15/мин на AI-классификацию и синхронизацию
  папок (предел карты `RATE_LIMIT_MAX_BUCKETS=2000`, IP — последний валидный
  `X-Forwarded-For`, иначе `X-Real-IP`, проверка `node:net.isIP`); санитайзинг логов LLM (`mask_secrets`: `sk-…`, `Bearer …`, `token=…`,
  `api_key=…`); плейсхолдер `CHANGE_ME` считается незаданным секретом (fail-closed).
  Тестовый набор: 73 passed (35 TDD + 38 слепых зон) + `web/tests/security-proxy.test.mjs`
  (8 тестов, `node --test`).
- Мульти-аккаунтная почта (`feat/multi-mailbox-backend`, `CONTRACT.md` §3, задача А): воркер
  `agents/mail_worker.py` обслуживает **все** активные ящики из `mail_accounts` (три корутины,
  `asyncio.gather` с `return_exceptions=True` — падение одного ящика не отменяет остальные);
  пароль/логин читаются только из окружения по `env_password_key`/`username_env_key`
  (`CHANGE_ME` = «не задано»), ящик без учётных данных пропускается с диагностикой
  (`masked_account` + имя переменной), `last_error` очищается от паролей DSN/токенов;
  `--dry-run` показывает ящики из `mail_accounts` (с маскированными адресами). API:
  `GET /api/v1/mail/accounts` (DTO `MailAccountItem`/`MailAccountList`, только имена переменных
  и `has_credentials`), `account_email` в `/mail/folders` и `/emails` + фильтр `?account_email=`
  (невалидный адрес → `422`), разбивка `mail.by_account` в `/dashboard/summary` одним
  SQL-агрегатом. `config/orchestrator.json` (ASCII-only) — три провайдера legacy-режима
  (`mail.ru`, `yandex`, `gmail`). Тесты: +14 в `tests/test_blind_spots.py` (итого 87).
## Ловушки и ограничения
- Не давать ИИ-агенту Cline трогать файлы `.env`.
- Все токены от Telegram читать строго через переменные окружения Windows.
- Ошибки и их решения ведём в `docs/troubleshooting.md`: при любом сбое сначала смотрим туда, а не ищем решение с нуля.

# STATE — точка состояния проекта

> **Обновлено:** 19.12.2026 · **Ветка:** `feat/team-setup` (база — `master` @ `c6c75b9`).
> Владелец: Оркестратор. Роли читают файл; журнал Kill Switch ведёт только Оркестратор
> (или `scripts/run_bg_goal.sh` при автоматической остановке).

## 1. Где мы сейчас

| Область | Состояние | Доказательство |
|---|---|---|
| Ветка-интегратор | `feat/team-setup` создана от `master`, каркас команды закоммичен | `git log --oneline -1`, этот файл |
| Backend API (`api/main.py`) | готов: `/api/v1/*`, `X-API-Key`, конверт ошибок, RLS-роль `navigator_worker` | `docs/api_spec.md`, `tests/test_api_tdd.py` |
| Почтовый воркер (`agents/mail_worker.py`) | готов: чтение `mail_accounts`, пароли из env по `env_password_key`, маска `masked_account` | `agents/mail_worker.py` |
| Схема БД | `001_init_schema.sql` (7 таблиц, RLS), `002_tighten_worker_grants.sql` | `db/migrations/` |
| Дашборд (`web/`) | Next.js App Router + Tailwind v4, страницы `/`, `/email`, `/vacancies`, `/rzhd`, серверный прокси с сессией оператора | `web/`, `web/tests/security-proxy.test.mjs` |
| Тесты | `pytest -q` → **73 passed** (35 TDD + 38 слепых зон); `node --test tests/security-proxy.test.mjs` → 8 passed | grounding-прогон ниже |
| CI/CD | `.github/workflows/ci.yml` (backend + frontend), `docs/RUNBOOK.md` | `.github/workflows/ci.yml` |
| Мульти-ящик | **не реализован**: в `mail_accounts` сид только `oshkines@mail.ru`; эндпоинта `/api/v1/mail/accounts` нет; `account_email` в DTO отсутствует | `CONTRACT.md` §3–§4 (задачи А и Б) |

## 2. Что запускаем дальше (по `PLAN.md`)

1. Оркестратор: `git worktree add ..\wt-backend feat/multi-mailbox-backend` и `..\wt-ui`.
2. Backend (Задача А, `CONTRACT.md` §3) и Frontend (Задача Б, `CONTRACT.md` §4) — параллельно.
3. QA/Review: тесты по контракту (`CONTRACT.md` §5) + ревью обеих веток по `.clinerules/review.md`.
4. Оркестратор: слияние Backend → Frontend → `tests/`, `docs/handoff/MERGE-REPORT.md`.

## 3. Grounding-прогон на момент фиксации состояния

```powershell
.\.venv\Scripts\ruff.exe check api/ agents/ tests/          # exit 0
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider # 73 passed
cd web; node --test tests/security-proxy.test.mjs            # 8 passed
```

Актуальные результаты последнего прогона фиксируются в `docs/handoff/MERGE-REPORT.md`
(Оркестратор) и в `SUMMARY-*.md` ролей.

## 4. Ловушки и ограничения (унаследовано из `docs/memory.md`)

- Агенту нельзя трогать `.env` и `web/.env.local` (`.clinerules/security.md` §1).
- Пароли почтовых ящиков — только из переменных окружения Windows/`.env`, в БД — имя переменной.
- `pytest.ini` собирает только `tests/test_api_tdd.py` и `tests/test_blind_spots.py`
  (остальные файлы `tests/` — автономные скрипты с `main()`).
- `config/orchestrator.json` — ASCII-only (без кириллицы).
- Ошибки и их решения — в `docs/troubleshooting.md` (сначала смотрим туда).
- Запрещены headless Chrome/Playwright, скриншоты, дампы DOM, временные файлы `tmp_*`/`nav_*`.

## 5. Kill Switch

- Файл-переключатель: `.agent-stop` в корне репозитория (не коммитится, в `.gitignore`).
- **Текущее состояние:** файла нет → работа разрешена.
- Потолок автономного цикла: 15 итераций, `timeout 15m` на итерацию, бюджет токенов
  `BG_TOKEN_BUDGET` (`.clinerules/security.md` §3–§4).

### Журнал Kill Switch

| Дата/время | Роль | Итерация | Причина (из `.agent-stop`) | Что сделано до остановки |
|---|---|---|---|---|
| — | — | — | — | — |

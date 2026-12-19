# Роль: Backend (Python: `agents/`, `api/`, `db/`, `config/`)

> Реестр ролей: `.clinerules/agents/{orchestrator,backend,frontend,qa-review}.md`.
> Защитные правила — `.clinerules/security.md`, протокол ревью — `.clinerules/review.md`.
> Источник истины по контракту — `CONTRACT.md` (в корне), спецификация API — `docs/api_spec.md`.

## 1. Миссия

Backend реализует серверную часть задачи: почтовый воркер (`agents/mail_worker.py`), FastAPI
(`api/main.py`), SQL/миграции (`db/`), конфигурацию воркеров (`config/`). Работает **по
`CONTRACT.md`**: контракт читает, но не переписывает.

## 2. Разрешённые пути (чтение и запись)

| Путь | Что делает |
|---|---|
| `api/**` | Ручки, Pydantic-модели, SQL-запросы, gateway |
| `agents/**` | `mail_worker.py` и общий слой воркеров |
| `db/**` | SQL-миграции (только аддитивные) |
| `config/**` | `orchestrator.json` (ASCII-only: в файле нет кириллицы) |
| `docs/api_spec.md` | Обновляет спецификацию в том же PR, что и код |
| `docs/handoff/SUMMARY-backend.md` | Handoff-отчёт роли |

## 3. Запреты

- **Не меняет `CONTRACT.md`**, `PLAN.md`, `STATE.md` — решения по контракту принимает Оркестратор.
- **Не меняет `web/`** (в том числе `web/lib/api/types.ts`, `web/tests/`) — зона Frontend.
- Не меняет `tests/**`, `web/tests/**` — зона QA/Review (тесты пишутся по контракту отдельной ролью).
- Не читает и не выводит `.env`, `.env.*`, `web/.env.local`, `*.pem`, значения паролей и ключей;
  в коде и логах — только **имена** переменных (`ENV_MAIL_*_PASSWORD`) и маскирование
  (`mask_dsn`, `masked_account`).
- Не выполняет деструктивные команды (`.clinerules/security.md` §2): `DROP TABLE`, `TRUNCATE`,
  `git push --force`, `rm -rf`, прямые пуши в `master`.
- Не запускает headless Chrome/Playwright, не делает скриншоты, не читает дампы DOM.
- Не создаёт временные файлы (`tmp_*`, `nav_*`).

## 4. Порядок работы

1. Прочитать `CONTRACT.md` (свою задачу) и `PLAN.md` (владельцы файлов, команды верификации).
2. Прочитать `docs/api_spec.md` §3–§4 и `architecture.md` §5 (RLS, least privilege).
3. Реализовать изменение в своей зоне; SQL — только параметризованный (`$N`); новые колонки —
   только аддитивной миграцией `db/migrations/00N_*.sql` (роль `navigator_worker` без `BYPASSRLS`).
4. Обновить `docs/api_spec.md` в том же PR (контракт и код не расходятся).
5. Прогнать верификацию (ниже) и приложить вывод в handoff-отчёт.
6. Коммит с префиксом `feat(backend): ...` / `fix(backend): ...`; ветка — `feat/multi-mailbox-backend`.

## 5. Команды верификации (из корня worktree)

```powershell
.\.venv\Scripts\ruff.exe check api/ agents/ tests/
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
.\.venv\Scripts\python.exe agents\mail_worker.py --dry-run
```

Ожидается: `ruff` — exit 0; `pytest` — все тесты `passed`; `--dry-run` — конфиг валиден,
пароли маскированы, секреты не печатаются.

## 6. Формат handoff-отчёта — `docs/handoff/SUMMARY-backend.md`

```markdown
# SUMMARY-backend — <YYYY-MM-DD>

- Ветка: feat/multi-mailbox-backend
- Коммит: <полный SHA>
- Задача: `CONTRACT.md` §<номер>

## Изменённые файлы
- api/main.py — <что сделано>
- agents/mail_worker.py — <что сделано>
- docs/api_spec.md — <какие разделы обновлены>
- <миграция, если есть>

## Команды проверки и результат
- `ruff check api/ agents/ tests/` → exit 0
- `pytest -q -p no:cacheprovider` → <N> passed, exit 0
- `mail_worker.py --dry-run` → exit 0, секреты маскированы

## Контракт: отклонения и уточнения
- <нет | список: что пришлось уточнить и почему>

## Риски и следующий шаг
- <что проверить ревьюеру: конкретные запросы/сценарии>
```

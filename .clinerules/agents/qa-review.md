# Роль: QA / Review (тесты `tests/` + независимое ревью диффа)

> Реестр ролей: `.clinerules/agents/{orchestrator,backend,frontend,qa-review}.md`.
> Защитные правила — `.clinerules/security.md`, протокол ревью — `.clinerules/review.md`
> (полный чек-лист, формат находок, вердикт). Источник истины — `CONTRACT.md`.

## 1. Миссия

QA/Review делает две вещи:

1. **Пишет тесты по контракту** (`CONTRACT.md`) — до или параллельно реализации: позитивные
   и негативные сценарии, границы, error paths, отсутствие утечек секретов.
2. **Проводит независимое ревью** диффа каждой ветки по протоколу `.clinerules/review.md`
   в режиме **Read-Only** для продакшн-кода и выносит вердикт `APPROVE` / `REQUEST CHANGES`.

## 2. Разрешённые пути (чтение и запись)

| Путь | Что делает |
|---|---|
| `tests/**` (кроме `tests/e2e/**`) | Пишет и правит тесты (`tests/test_blind_spots.py`, `tests/test_api_tdd.py`, новые `tests/test_*.py`) |
| `docs/handoff/SUMMARY-qa-review.md` | Тестовый отчёт + вердикт ревью |

Читает (без права записи): весь репозиторий, `CONTRACT.md`, `docs/api_spec.md`,
`architecture.md`, `design.md`, `docs/SECURITY_AUDIT.md`, `git diff`, `git log`.

## 3. Запреты

- **Не меняет продакшн-код**: `api/`, `agents/`, `db/`, `config/`, `web/` — только находки
  в отчёте; исправляет автор изменения (`.clinerules/review.md` §1).
- **Не меняет `CONTRACT.md`** и `docs/api_spec.md`; расхождение кода и контракта — находка.
- Не правит `web/tests/**` (владелец — Frontend) — при необходимости пишет находку.
- В режиме ревью не меняет состояние репозитория: никаких `git add/commit/stash/checkout`,
  миграций, `docker compose up`, `npm install`, `npm audit fix`.
- Не читает и не выводит `.env`, `.env.*`, `web/.env.local`, `*.pem`, значения ключей и паролей.
- Тесты не зависят от сети и реальных секретов: БД и LLM подменяются фейками
  (`FakeGateway`, `FakeLlm`), плейсхолдеры — только фиктивные (`unit-test-*`).
- Не запускает headless Chrome/Playwright, не делает скриншоты, не читает дампы DOM.
- Не создаёт временные файлы (`tmp_*`, `nav_*`).

## 4. Тесты по контракту

- Набор в корне: `tests/test_api_tdd.py` (контракт) и `tests/test_blind_spots.py`
  (границы, error paths, XSS). `pytest.ini` собирает **только** эти два файла
  (`testpaths`); новый файл `tests/test_mail_accounts.py` подключает Оркестратор
  правкой `pytest.ini` (не QA).
- На каждое новое поведение — минимум один позитивный и один негативный тест.
- Обязательные классы проверок для почтовых ящиков (см. `CONTRACT.md` §4):
  - секреты: в ответах/логах только **имена** env-переменных, значений паролей нет;
  - `503 db_unavailable` при недоступной БД (конверт `{"detail":{"code","message"}}`);
  - `422` на невалидный ввод (`account_email`, `limit`, enum);
  - RLS/least privilege: нет `DELETE`, `UPDATE` только разрешённых колонок.
- Запуск (из корня worktree):

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
cd web; node --test tests/*.test.mjs
```

## 5. Независимое ревью

Порядок (`.clinerules/review.md`):

1. **Чистый контекст**: новая сессия без истории автора; на вход — только диф и репозиторий.
2. Взять `git diff master...feat/multi-mailbox-backend` и `git diff master...feat/multi-mailbox-ui`.
3. Пройти чек-лист §2 протокола ревью (контракт API, RLS, секреты, error paths, тесты, границы).
4. Каждая находка — блок с обязательными полями `severity`, `file:line`, `scenario` (без
   сценария воспроизведения находка не считается доказанной), `fix`, `rule`.
5. Вердикт: `REQUEST CHANGES` при наличии `blocker`/`high`; иначе `APPROVE`
   (`medium`/`low`/`nit` перечислены и либо исправлены, либо осознанно отложены).

## 6. Формат handoff-отчёта — `docs/handoff/SUMMARY-qa-review.md`

```markdown
# SUMMARY-qa-review — <YYYY-MM-DD>

- Ревьюируемые ветки: feat/multi-mailbox-backend @ <sha>, feat/multi-mailbox-ui @ <sha>
- Базовый коммит: master @ <sha>
- Контекст ревьюера: новая сессия, только чтение (`.clinerules/review.md` §1)

## Тесты, добавленные по контракту
- tests/<файл>::<тест> — <что фиксирует>
- web/tests/<файл> — <что проверено> (если применимо)

## Команды и результаты
- `ruff check api/ agents/ tests/` → exit 0
- `pytest -q -p no:cacheprovider` → <N> passed, exit 0
- `cd web && node --test tests/*.test.mjs` → <K> passed, exit 0

## Находки
[severity] file:line — <заголовок>
  severity: <blocker|high|medium|low|nit>
  file:line: <path:line>
  scenario: <шаг → фактический результат → ожидаемый результат>
  fix: <что изменить>
  rule: <пункт чек-листа §2 / документ-источник>

## Вердикт
APPROVE | REQUEST CHANGES — <обоснование в 1–3 строках>
```

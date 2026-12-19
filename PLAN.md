# PLAN — параллельные задачи в `git worktree`

> **Версия:** 1.0 · **Дата:** 19.12.2026 · **Владелец:** Оркестратор.
> Контракт задач — `CONTRACT.md`; точка старта — `STATE.md`; правила — `.clinerules/security.md`.
> Документ описывает **как** выполнять задачи А и Б параллельно, без пересечения владельцев файлов.

## 1. Ветки и `git worktree`

| Ветка | Назначение | Worktree (вне корня репозитория) | Роль-исполнитель |
|---|---|---|---|
| `master` | защищённая ветка релиза | основной репозиторий | — (только PR + CI + `APPROVE`) |
| `feat/team-setup` | каркас команды: роли, правила, `CONTRACT.md`, `PLAN.md`, `STATE.md`, ночной страж | основной репозиторий | Оркестратор |
| `feat/multi-mailbox-backend` | Задача А (`CONTRACT.md` §3) | `..\wt-backend` | Backend (+ тесты QA) |
| `feat/multi-mailbox-ui` | Задача Б (`CONTRACT.md` §4) | `..\wt-ui` | Frontend (+ тест в `web/tests/`) |

Команды (PowerShell, из корня основного репозитория):

```powershell
# 0. Каркас уже в ветке feat/team-setup (этот документ).
# 1. Ветки от актуального master.
git switch master; git pull --ff-only
git branch feat/multi-mailbox-backend
git branch feat/multi-mailbox-ui
# 2. Два worktree рядом с репозиторием (имена без пробелов и кириллицы).
git worktree add ..\wt-backend feat/multi-mailbox-backend
git worktree add ..\wt-ui      feat/multi-mailbox-ui
git worktree list
# 3. В каждом worktree — свой venv или переиспользование основного (для верификации).
# 4. После мержа — удаление worktree (только при чистом git status).
git worktree remove ..\wt-backend
git worktree remove ..\wt-ui
```

Правила: один worktree = одна ветка = один пишущий агент на файл; worktree живёт вне корня,
чтобы `ruff`, `pytest`, `node --test` и `next build` не подхватывали чужие копии;
`.agent-stop` проверяется **в каждом worktree** (файл в корне той копии, где работает агент).

## 2. Владельцы файлов (без пересечений)

| Путь | Владелец (запись) | Примечание |
|---|---|---|
| `CONTRACT.md`, `PLAN.md`, `STATE.md` | Оркестратор | роли только читают |
| `.clinerules/**` | Оркестратор | роли, `security.md`, реестр |
| `.github/workflows/**`, `.github/pull_request_template.md` | Оркестратор | CI + ночной страж |
| `scripts/run_bg_goal.sh`, `pytest.ini`, `pyproject.toml`, `.gitignore`, `README.md` | Оркестратор | конфигурация репозитория |
| `docs/handoff/MERGE-REPORT.md` | Оркестратор | итог слияния |
| `api/**`, `agents/**`, `db/**`, `config/**` | Backend | Задача А |
| `docs/api_spec.md` | Backend | обновляется в том же PR, что и код |
| `docs/handoff/SUMMARY-backend.md` | Backend | handoff-отчёт |
| `web/**` (включая `web/lib/api/*`, `web/tests/**`) | Frontend | Задача Б; тест `web/tests/mail-accounts.test.mjs` |
| `docs/handoff/SUMMARY-frontend.md` | Frontend | handoff-отчёт |
| `tests/**` (кроме `tests/e2e/**`) | QA/Review | тесты по контракту; `tests/e2e/**` не трогаем |
| `docs/handoff/SUMMARY-qa-review.md` | QA/Review | тестовый отчёт + вердикт ревью |

Пересечений нет: Backend не касается `web/` и `tests/`; Frontend — `api/`, `agents/`, `db/`,
`config/`, `tests/`; QA — продакшн-кода. Спорный файл (`pytest.ini`) правит только Оркестратор.

## 3. Фазы выполнения

### Фаза 0 — каркас команды (ветка `feat/team-setup`, выполнено)

- [x] 4 роли в `.clinerules/agents/`: `orchestrator.md`, `backend.md`, `frontend.md`, `qa-review.md`.
- [x] Защита: `.clinerules/security.md` (секреты, деструктивные команды, Kill Switch, лимиты).
- [x] `CONTRACT.md` (задачи А и Б), `PLAN.md`, `STATE.md`.
- [x] `.github/workflows/nightly-guard.yml` + `scripts/run_bg_goal.sh`.
- [x] `.agent-stop` добавлен в `.gitignore`.
- [x] Grounding: `ruff` exit 0, `pytest` 73 passed, `node --test` 8 passed.

### Фаза 1 — Backend, Задача А (`..\wt-backend`, ветка `feat/multi-mailbox-backend`)

| Шаг | Кто | Действие | Артефакт |
|---|---|---|---|
| 1.1 | Backend | Прочитать `CONTRACT.md` §1–§3, `docs/api_spec.md` §3–§4, `db/migrations/001_init_schema.sql` | — |
| 1.2 | Backend | `agents/mail_worker.py`: 3 ящика, пароли из env по `env_password_key`, пропуск ящика без секрета, маски в логах | `agents/mail_worker.py` |
| 1.3 | Backend | `api/main.py`: `GET /api/v1/mail/accounts`; `account_email` в `MailFolder`/`EmailItem` + фильтры; `mail.by_account` в сводке; `JOIN mail_accounts` | `api/main.py` |
| 1.4 | Backend | Обновить `docs/api_spec.md` (§3.2, §3.3, §3.7, §4.2, §4.3, §4.12, §4.14 + новая ручка) | `docs/api_spec.md` |
| 1.5 | QA | Тесты по `CONTRACT.md` §5 в `tests/test_blind_spots.py` (фейки `FakeGateway` из `tests/test_api_tdd.py`) | `tests/test_blind_spots.py` |
| 1.6 | Backend | Верификация (см. §5), коммит `feat(backend): ...`, отчёт | `docs/handoff/SUMMARY-backend.md` |

### Фаза 2 — Frontend, Задача Б (`..\wt-ui`, ветка `feat/multi-mailbox-ui`, параллельно фазе 1)

| Шаг | Кто | Действие | Артефакт |
|---|---|---|---|
| 2.1 | Frontend | Прочитать `CONTRACT.md` §1–§2, §4 и `docs/api_spec.md` §3 (DTO) | — |
| 2.2 | Frontend | `web/lib/api/types.ts` + `client.ts`: DTO ящиков, `fetchMailAccounts`, `accountEmail` в запросах | `web/lib/api/**` |
| 2.3 | Frontend | Чистые хелперы ящиков (фильтр, URL, фолбэк) + `web/tests/mail-accounts.test.mjs` | `web/lib/email/mailbox.ts`, `web/tests/` |
| 2.4 | Frontend | `/email`: переключатель «Все ящики»/ящик, бейдж на папках, карточка статуса ящиков с fallback | `web/app/(dashboard)/email/page.tsx`, `web/components/cards/MailFolderChips.tsx` |
| 2.5 | Frontend | Верификация (§5), коммит `feat(ui): ...`, отчёт | `docs/handoff/SUMMARY-frontend.md` |

### Фаза 3 — QA/Review (после появления коммитов в обеих ветках)

| Шаг | Кто | Действие | Артефакт |
|---|---|---|---|
| 3.1 | QA | `git diff master...feat/multi-mailbox-backend`, `git diff master...feat/multi-mailbox-ui` в чистом контексте | — |
| 3.2 | QA | Чек-лист `.clinerules/review.md` §2; находки в формате `severity`/`file:line`/`scenario`/`fix`/`rule` | `docs/handoff/SUMMARY-qa-review.md` |
| 3.3 | QA | Вердикт `APPROVE` или `REQUEST CHANGES` (при `blocker`/`high` — возврат автору) | тот же файл |

### Фаза 4 — Слияние (Оркестратор)

1. Проверить `.agent-stop` (нет → продолжаем).
2. `git switch feat/team-setup` → `git merge --no-ff feat/multi-mailbox-backend`.
3. `git merge --no-ff feat/multi-mailbox-ui`; конфликты — по §2 (владелец файла), решения — в
   «Журнал решений» `CONTRACT.md` §7.
4. Повторная верификация (§5) и повторное ревью QA при разрешении конфликтов.
5. `docs/handoff/MERGE-REPORT.md`, обновление `STATE.md`, PR в `master` (CI зелёный + `APPROVE`).

## 4. Handoff-артефакты (`docs/handoff/`)

Каждая роль по завершении пишет свой файл; пересечений нет, формат — единый шаблон:

| Файл | Автор | Обязательные поля |
|---|---|---|
| `docs/handoff/SUMMARY-backend.md` | Backend | ветка, **полный SHA** коммита, список изменённых файлов, команды проверки + результат, отклонения/уточнения контракта, риски |
| `docs/handoff/SUMMARY-frontend.md` | Frontend | то же + описание деградации/доступности, `data-testid` |
| `docs/handoff/SUMMARY-qa-review.md` | QA/Review | ветки + SHA, базовый коммит, добавленные тесты, команды + результат, находки (`severity`/`file:line`/`scenario`/`fix`/`rule`), **вердикт `APPROVE` / `REQUEST CHANGES`** |
| `docs/handoff/MERGE-REPORT.md` | Оркестратор | ветки, коммиты, конфликты и кто разрешил, итоговые прогоны, вердикт QA, открытые задачи |

Шаблоны также продублированы в ролях: `.clinerules/agents/*.md` §«Формат handoff-отчёта».

## 5. Команды верификации

Общие (из корня соответствующего worktree / репозитория):

```powershell
# 1. Python: линт + SAST (правила E, F, I, S, BLE)
.\.venv\Scripts\ruff.exe check api/ agents/ tests/
# 2. Python: unit-тесты (pytest.ini: test_api_tdd.py + test_blind_spots.py, без e2e)
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
# 3. Веб: unit-тесты слоя безопасности/ящиков (встроенный node --test)
cd web; node --test tests/security-proxy.test.mjs
cd web; node --test tests/*.test.mjs
# 4. Веб: типы и сборка
cd web; npm run typecheck; npm run build
# 5. Воркер: конфиг и маскирование секретов (без сети)
.\.venv\Scripts\python.exe agents\mail_worker.py --dry-run
```

Критерии: `ruff` exit 0; `pytest` — все passed; `node --test` — все passed; `typecheck` и
`build` — exit 0; `--dry-run` — exit 0, пароли не печатаются (только `masked_account` и имена
переменных). Ночной страж (`.github/workflows/nightly-guard.yml`) прогоняет те же проверки на
`master` по расписанию `cron: '0 2 * * *'`.

## 6. Эскалация и риски

| Ситуация | Кто решает | Действие |
|---|---|---|
| Расхождение кода и `CONTRACT.md` | Оркестратор | решение в «Журнал решений» `CONTRACT.md` §7, уведомление ролям через `PLAN.md` |
| Конфликт слияния в чужой зоне | Владелец файла | правит владелец, Оркестратор только фиксирует факт |
| Находка `blocker`/`high` на ревью | Автор изменения | исправить, повторное ревью в чистом контексте |
| Найден секрет в диффе/логе | Любая роль | остановиться, не коммитить, инцидент в `STATE.md` (без значения секрета) |
| Обнаружен `.agent-stop` | Любая роль / скрипт | немедленная остановка, причина в `STATE.md` → «Журнал Kill Switch» |
| Исчерпан лимит (15 итераций / `timeout 15m` / бюджет токенов) | Скрипт / роль | остановка, итог в `STATE.md`, продолжение — только по команде владельца |

## 7. Definition of Done параллельной итерации

- [ ] Обе ветки имеют коммиты и handoff-отчёты с SHA.
- [ ] `docs/handoff/SUMMARY-qa-review.md` содержит `APPROVE`.
- [ ] Слияние в `feat/team-setup` прошло, `MERGE-REPORT.md` заполнен, `STATE.md` обновлён.
- [ ] Grounding-прогон §5 зелёный; CI на PR в `master` — зелёный.
- [ ] `.agent-stop` отсутствует (или зафиксирован факт остановки и причина).
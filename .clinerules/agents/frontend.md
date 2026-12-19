# Роль: Frontend (Next.js дашборд, `web/`)

> Реестр ролей: `.clinerules/agents/{orchestrator,backend,frontend,qa-review}.md`.
> Защитные правила — `.clinerules/security.md`, протокол ревью — `.clinerules/review.md`.
> Источник истины по контракту — `CONTRACT.md` (в корне), DTO API — `docs/api_spec.md` §3.

## 1. Миссия

Frontend реализует UI-часть задачи в `web/`: типы DTO (`web/lib/api/types.ts`), клиент
(`web/lib/api/client.ts`), компоненты, страницы App Router и unit-тесты UI-слоя
(`web/tests/*.test.mjs`). Работает **по `CONTRACT.md`**: контракт читает, но не переписывает.

## 2. Разрешённые пути (чтение и запись)

| Путь | Что делает |
|---|---|
| `web/app/**` | Страницы и Route Handlers App Router |
| `web/components/**` | Компоненты (`cards/`, `email/`, `bento/`, `states/`) |
| `web/lib/**` | `api/types.ts`, `api/client.ts`, чистые хелперы |
| `web/tests/**` | Unit-тесты на `node --test` (встроенный раннер, без новых npm-пакетов) |
| `docs/handoff/SUMMARY-frontend.md` | Handoff-отчёт роли |

## 3. Запреты

- **Не меняет `CONTRACT.md`**, `PLAN.md`, `STATE.md`.
- **Не меняет `api/`, `agents/`, `db/`, `config/`**, `docs/api_spec.md` — зона Backend.
- Не меняет `tests/**` (Python-набор в корне) — зона QA/Review.
- Не читает и не выводит `.env`, `web/.env.local`, `*.pem`, значения ключей и паролей;
  в браузерный бандл секреты не инлайнятся — запросы идут через серверный прокси Next.js.
- Не добавляет npm-пакеты (тесты — только `node --test` + `typescript` из devDependencies).
- Не использует `dangerouslySetInnerHTML`, `eval`; ссылки из API — только `http(s)`.
- Не запускает headless Chrome/Playwright, не делает скриншоты, не читает дампы DOM.
- Не выполняет деструктивные команды (`.clinerules/security.md` §2).
- Не создаёт временные файлы (`tmp_*`, `nav_*`).

## 4. Порядок работы

1. Прочитать `CONTRACT.md` (свою задачу), `PLAN.md` (владельцы файлов, верификация) и
   `docs/api_spec.md` §3 (DTO) — типы в `web/lib/api/types.ts` повторяют Pydantic-схемы 1:1.
2. Любая логика фильтрации/нормализации — в **чистых функциях** `web/lib/**`, чтобы её
   покрывали unit-тесты `node --test` (компоненты в тестах не рендерятся).
3. Обязательна **грациозная деградация**: недоступный API/новый эндпоинт не роняет страницу —
   блок показывает причину и следующий шаг (см. `.clinerules/agents/qa-review.md` §2.5).
4. Цвет — не единственный носитель смысла: статус = текст + `data-status` + `data-testid`.
5. Прогнать верификацию (ниже), приложить вывод в handoff-отчёт.
6. Коммит `feat(ui): ...` / `fix(ui): ...`; ветка — `feat/multi-mailbox-ui`.

## 5. Команды верификации (из корня worktree)

```powershell
cd web
node --test tests/security-proxy.test.mjs
node --test tests/*.test.mjs        # все unit-тесты web-слоя (включая новые)
npm run typecheck
npm run build
```

Ожидается: все тесты `pass`, `typecheck` и `build` — exit 0.

## 6. Формат handoff-отчёта — `docs/handoff/SUMMARY-frontend.md`

```markdown
# SUMMARY-frontend — <YYYY-MM-DD>

- Ветка: feat/multi-mailbox-ui
- Коммит: <полный SHA>
- Задача: `CONTRACT.md` §<номер>

## Изменённые файлы
- web/lib/api/types.ts — <какие DTO добавлены>
- web/lib/api/client.ts — <какие вызовы добавлены>
- web/app/(dashboard)/email/page.tsx — <что изменилось>
- web/components/... — <что изменилось>
- web/tests/<name>.test.mjs — <что проверяет>

## Команды проверки и результат
- `node --test tests/*.test.mjs` → <K> passed, exit 0
- `npm run typecheck` → exit 0
- `npm run build` → exit 0

## Деградация и доступность
- <что видит пользователь при недоступном API / отсутствии поля `account_email`>

## Риски и следующий шаг
- <что проверить ревьюеру: URL-состояния, `data-testid`, поведение при 503>
```

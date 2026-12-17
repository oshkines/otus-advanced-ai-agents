## Что изменилось

<!-- 1–3 предложения: суть изменения и зачем оно нужно. -->

Closes #

## Тип изменения

- [ ] feat (новая функциональность)
- [ ] fix (исправление бага)
- [ ] security (закрытие находки аудита)
- [ ] docs / ci / chore

## Чек-лист merge-готовности

### Тесты и линтеры

- [ ] `.\.venv\Scripts\python.exe -m ruff check api/ agents/ tests/` → exit 0 (`E, F, I, S, BLE`, SAST-правила `S`/`BLE`)
- [ ] `.\.venv\Scripts\python.exe -m pytest -q` → **73 passed**, exit 0 (без e2e)
- [ ] e2e не затронуты, либо `pytest tests\e2e\test_golden.py -m e2e -v` прогнан на поднятом стенде
- [ ] (при правках `web/`) `node --test tests/security-proxy.test.mjs` → exit 0, `npm run typecheck` → exit 0 и `npm run build` → exit 0

### Security-аудит

- [ ] `pip-audit -r requirements.txt` → `No known vulnerabilities found` (0 уязвимостей)
- [ ] `npm audit --audit-level=critical` в `web/` → exit 0 (moderate/high `postcss` в `next 15.5.x` —
      известная находка `docs/SECURITY_AUDIT.md` §9, порог CI `critical`; новых `critical` нет)
- [ ] В диффе нет секретов/токенов/паролей/DSN: `.env`, `sk-…`, `postgresql://user:pass@`, `password=…`, `token=…`
- [ ] Секреты не попадают в логи и ответы API (маскирование `mask_dsn`/`mask_url`, без стектрейсов)
- [ ] `.env` / `.env.local` не добавлены в коммит (проверено `git status --ignored`)

### Контракт и архитектура

- [ ] Изменения соответствуют `docs/api_spec.md` (пути, Pydantic-модели, коды и конверт ошибок)
- [ ] Права и RLS не расширены: роль `navigator_worker`, least privilege, миграции аддитивные (`architecture.md` §5)
- [ ] Новое поведение покрыто тестами (`tests/test_api_tdd.py`, `tests/test_blind_spots.py`, e2e — при UI)
- [ ] Обновлены затронутые документы (`README.md`, `docs/RUNBOOK.md`, `docs/SECURITY_AUDIT.md`, `docs/troubleshooting.md`)

### Независимое AI-ревью

- [ ] Ревью проведено отдельным агентом в чистом контексте по протоколу `.clinerules/review.md`
      (только чтение `git diff`, без правок кода)
- [ ] Вердикт: `APPROVE`; находок `blocker`/`high` нет (или все исправлены и перепроверены)

### CI/CD и деплой

- [ ] Пайплайн GitHub Actions (`.github/workflows/ci.yml`) зелёный: backend (`ruff`, `pytest`, `pip-audit`)
      и frontend (`npm ci`, `typecheck`, `build`, `npm audit`)
- [ ] Для изменений деплоя: `docker compose config` валиден, образы собираются, контейнеры работают
      non-root; шаги релиза/отката отражены в `docs/RUNBOOK.md`

## Как проверить (для ревьюера)

<!-- Команды и/или сценарий воспроизведения: что запустить и какой результат ожидается. -->

## Риски и откат

<!-- Что может сломаться, как откатить (git revert / предыдущий образ по RUNBOOK §7). -->

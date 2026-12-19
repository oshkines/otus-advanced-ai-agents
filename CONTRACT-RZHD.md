# CONTRACT-RZHD — учебные графики вузов -> мониторинг билетов РЖД (90 дней)

> Статус: реализовано в ветке `feat/spbau-rzhd-watcher`
> Артефакты: `db/migrations/003_rzhd_watch_rules.sql`, `agents/academic_calendar_watcher.py`,
> `agents/rzhd_watcher.py`, `api/main.py` (ручки `/api/v1/rzhd/rules`), `docs/api_spec.md`,
> `config/orchestrator.json`, `tests/test_blind_spots.py` (разделы 16–20).

## 1. Назначение и масштабируемость

Контур автоматизирует две задачи:

1. **Разбор учебных графиков вузов** (`agents/academic_calendar_watcher.py`): обходит
   включённые источники `workers.rzhd.academic_sources`, извлекает периоды каникул
   (HTML + PDF без браузера, DeepSeek Structured Output) и формирует правила
   `rzhd_watch_rules` на два плеча поездки.
2. **Мониторинг билетов РЖД** (`agents/rzhd_watcher.py`): читает активные правила
   `rzhd_watch_rules` и `manual_rules` конфига, считает окно продажи
   (`target_date - 90 дней`), запрашивает публичный поиск РЖД, сохраняет новые
   предложения в `rzhd_tickets` и отправляет уведомление в Telegram.

Масштабируемость заложена в данных: сейчас активен `spbau` (Алфёровский университет,
СПбАУ), а шаблон `spbstu` (СПбПУ Петра Великого) включается сменой `enabled: true`
в `config/orchestrator.json` — **без правки Python-кода**. Добавление третьего вуза —
новая запись в `academic_sources` с уникальным `source_id`.

## 2. Схема таблицы `rzhd_watch_rules` (миграция 003)

| Колонка | Тип | Ограничения / смысл |
|---|---|---|
| `id` | `BIGINT GENERATED ALWAYS AS IDENTITY` | PK |
| `source_id` | `TEXT NOT NULL DEFAULT 'manual'` | `CHECK (source_id ~ '^[a-z0-9_-]+$')`; например `spbau`, `spbstu`, `manual` |
| `university_name` | `TEXT NOT NULL DEFAULT ''` | «Алфёровский университет (СПбАУ)» |
| `student_label` | `TEXT NOT NULL DEFAULT ''` | «Сын (СПбАУ)», «Дочка (СПбПУ)» — метка пассажира |
| `label` | `TEXT NOT NULL DEFAULT ''` | Человекочитаемое описание правила для UI/уведомлений |
| `from_station` | `TEXT NOT NULL` | Станция отправления (не пустая, `btrim`) |
| `to_station` | `TEXT NOT NULL` | Станция назначения (не совпадает с `from_station`) |
| `target_date` | `DATE NOT NULL` | Дата поездки (для плеча «домой» — `день_выхода - 1`) |
| `days_before_open` | `INTEGER NOT NULL DEFAULT 90` | `CHECK (days_before_open BETWEEN 1 AND 365)` |
| `car_types` | `TEXT[] NOT NULL DEFAULT '{coupe,platzkart,sv}'` | Подмножество `coupe,platzkart,sv,sitting,luxury`, непустой |
| `max_price_rub` | `NUMERIC(10,2)` | `NULL` = без лимита; иначе `>= 0` |
| `academic_period` | `TEXT` | Название периода («Зимние каникулы») |
| `is_active` | `BOOLEAN NOT NULL DEFAULT TRUE` | `FALSE` — правило отключено вручную (PATCH) |
| `last_checked_at` | `TIMESTAMPTZ` | Когда `rzhd_watcher` последний раз проверял правило |
| `created_at` / `updated_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | `updated_at` обновляет триггер `set_updated_at()` |

Ключ идемпотентности: `UNIQUE (source_id, from_station, to_station, target_date)` —
повторный разбор графика и `POST /api/v1/rzhd/rules` делают UPSERT, дубли не плодятся.

Права (`navigator_worker`, least privilege + RLS):

* `GRANT SELECT, INSERT, UPDATE ON rzhd_watch_rules TO navigator_worker` — **без DELETE**
  (правила отключаются флагом `is_active`);
* `GRANT USAGE, SELECT ON SEQUENCE rzhd_watch_rules_id_seq TO navigator_worker`;
* `ALTER TABLE rzhd_watch_rules ENABLE ROW LEVEL SECURITY`; политика
  `rzhd_watch_rules_worker_all` (`FOR ALL TO navigator_worker USING (TRUE) WITH CHECK (TRUE)`):
  фильтр по `is_active` в политике недопустим, иначе `PATCH` не сможет включить правило обратно;
* `BYPASSRLS` роли не выдаётся; все запросы параметризованы (`$1, $2...`).

## 3. Формат конфига `academic_sources` (`config/orchestrator.json`)

Блок `workers.rzhd` (в текущей схеме `workers` — массив, поэтому это элемент
`workers[]` с `id = "rzhd_watcher"`; парсеры `rzhd_watcher.py` и
`academic_calendar_watcher.py` принимают также объект `workers.rzhd` и плоские ключи):

```json
{
  "workers": [
    { "id": "academic_calendar_watcher", "script": "agents/academic_calendar_watcher.py",
      "enabled": true, "schedule": "0 6 * * *",
      "env_required": ["DATABASE_URL", "ENV_DEEPSEEK_API_KEY"], "args": ["--once"] },
    { "id": "rzhd_watcher", "script": "agents/rzhd_watcher.py", "enabled": true,
      "schedule": "0 */2 * * *", "env_required": ["DATABASE_URL"],
      "args": ["--once", "--from", "SPB", "--to", "YEL",
               "--car-types", "coupe,platzkart", "--purpose", "university-holidays",
               "--prefer-lower-berth"],
      "poll_interval_sec": 1800,
      "api_url": "https://ticket.rzd.ru/api/v1/railway-service/prices/train-pricing",
      "suggest_url": "https://ticket.rzd.ru/api/v1/suggests",
      "http_timeout_sec": 20, "http_retries": 2,
      "station_codes": {},
      "route_defaults": { "car_types": ["platzkart", "coupe"], "prefer_lower_berth": true },
      "telegram": { "enabled": true, "script": "agents/telegram_sender.py", "timeout_sec": 30 },
      "ai": { "base_url": "https://api.deepseek.com", "api_key": "ENV_DEEPSEEK_API_KEY",
              "model": "deepseek-chat", "fallback_model": "deepseek-reasoner",
              "max_tokens": 900, "timeout_sec": 30, "retry_attempts": 2,
              "retry_base_delay_sec": 1.5 },
      "academic_sources": {
        "spbau": { "enabled": true, "university_name": "<Алфёровский университет (СПбАУ)>",
                   "student_label": "<Сын (СПбАУ)>", "urls": ["https://spbau.ru/", "https://spbau.ru/education/"],
                   "from_station": "<Санкт-Петербург>", "to_station": "<Елец>",
                   "days_before_open": 90, "car_types": ["platzkart", "coupe"],
                   "prefer_lower_berth": true, "max_price_rub": null },
        "spbstu": { "enabled": false, "university_name": "<СПбПУ Петра Великого>",
                    "student_label": "<Дочка (СПбПУ)>", "urls": ["https://spbstu.ru/"],
                    "from_station": "<Санкт-Петербург>", "to_station": "<Елец>",
                    "days_before_open": 90, "car_types": ["platzkart", "coupe"],
                    "prefer_lower_berth": true, "max_price_rub": null }
      },
      "manual_rules": [] }
  ]
}
```

> **Кириллица в конфиге.** `config/orchestrator.json` — ASCII-only
> (`pre-commit.bat`, `CONTRACT.md` §A-1, `STATE.md`): русские строки в реальном
> файле записаны JSON-экранированием (`\u0410\u043b\u0444...`), поэтому в
> `<...>` выше показаны уже декодированные значения. Экранирование понимают все
> потребители: `json.loads` (Python-воркеры и API), `JSON.parse` (`web/`) и
> самописный парсер ядра `src/notification_router.cpp` (в нём есть разбор
> `\uXXXX` и суррогатных пар).
>
> **`enabled` воркеров.** В ветке `feat/rzhd-lower-berth` оба воркера включены
> (`enabled: true`): ядро выполняет реальные сетевые обходы вузов/РЖД и расходует
> токены LLM (нужны `DATABASE_URL`, `ENV_DEEPSEEK_API_KEY`, для Telegram —
> `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`). Выключение — `enabled: false`.
> Флаги `--from/--to/--car-types/--purpose/--prefer-lower-berth` в `args` — метки
> для карточки дашборда «Параметры мониторинга» (`web/app/(dashboard)/rzhd/page.tsx`);
> состав правил они не меняют (правила берутся из `rzhd_watch_rules` и
> `manual_rules`), поэтому `rzhd_watcher.py` принимает их наравне с `--once`.
> Приоритет нижних полок включается данными: `route_defaults.prefer_lower_berth`
> (или одноимённое поле блока `workers[rzhd_watcher]`) и флаг `--prefer-lower-berth`.

| Поле источника | Тип | Смысл |
|---|---|---|
| `enabled` | bool | `true` — вуз участвует в обходе; `false` — шаблон/выключен |
| `university_name` | str | Полное имя вуза (в правило `university_name`) |
| `student_label` | str | Кто едет (метка ученика для уведомлений) |
| `urls` | str[] | http(s)-страницы учебного графика (HTML; PDF-ссылки ищутся в HTML) |
| `from_station` / `to_station` | str | Плечо поездки: дом -> вуз и обратно |
| `days_before_open` | int | По умолчанию 90 (окно продажи РЖД) |
| `car_types` | str[] | Разрешённые типы вагонов (в конфиге: `platzkart`, `coupe` — без СВ) |
| `prefer_lower_berth` | bool | Приоритет нижних полок (купе/плацкарт: нечётные места 1, 3, 5...) |
| `max_price_rub` | number \| null | Лимит цены, `null` — без лимита |

`manual_rules` — массив разовых правил (та же схема, что у
`RzhdRuleCreate`: `from_station`, `to_station`, `target_date`,
опционально `source_id` (по умолчанию `manual`), `student_label`, `label`,
`days_before_open`, `car_types`, `max_price_rub`, `is_active`).

Секреты в конфиге — только имена переменных (`ENV_DEEPSEEK_API_KEY`,
`ENV_TELEGRAM_BOT_TOKEN`, `ENV_TELEGRAM_CHAT_ID`); значения читаются из окружения.

## 4. Алгоритм расчёта 90-дневного окна

Для правила `(target_date, days_before_open)` и даты `today`:

```text
sales_open_date  = target_date - days_before_open           # по умолчанию 90 дней
days_until_open  = sales_open_date - today                  # может быть отрицательным
```

| Статус (`window_status`) | Условие | Поведение |
|---|---|---|
| `expired` | `target_date < today` | поездка прошла — не опрашивается |
| `waiting_window` | `days_until_open > 3` | продажа ещё не открылась — не опрашивается |
| `pre_open_burst` | `1 <= days_until_open <= 3` | вот-вот откроется — частый опрос (РЖД) |
| `active_watch` | `days_until_open <= 0` и `target_date >= today` | продажа открыта — ищем места/цену |

`agents/rzhd_watcher.py` опрашивает РЖД только для `pre_open_burst` + `active_watch`.
Формула продублирована в `api/main.py` (`rzhd_window_status`) и в вотчере
(`compute_window`); паритет проверяется тестом `test_rzhd_window_status_boundaries`.

Предложения РЖД (`search_offers`) фильтруются: `seats_available > 0`,
`car_type in car_types`, `price_rub <= max_price_rub` (если лимит задан).
Нижние полки (`lower_seats_available`) считаются по полю `lowerSeats`/`lower_seats`
из ответа РЖД, иначе по нечётным номерам мест (`1, 3, 5...`) купе и плацкарта
(без списка мест — оценка `(seats + 1) // 2`), для СВ/сидячих/люкса — 0.
При `prefer_lower_berth: true` предложения с нижними полками сортируются первыми
(внутри группы — по цене), а количество нижних мест попадает в текст уведомления.
Новые предложения сохраняются в `rzhd_tickets` (UPSERT) и анонсируются в Telegram
через `agents/telegram_sender.py`, если заданы и `TELEGRAM_BOT_TOKEN`, и
`TELEGRAM_CHAT_ID` (алиасы `ENV_TELEGRAM_*` тоже поддерживаются).

## 5. Формирование правил из каникул (два плеча)

Для каждого периода каникул `(start_date, end_date, title)`:

1. `from_station -> to_station`, `target_date = start_date` (начало каникул);
2. `to_station -> from_station`, `target_date = end_date - 1 день` (выезд домой
   накануне выхода на учёбу).

Прошедшие периоды (`end_date < today`) и невалидные (`end_date <= start_date`)
пропускаются. Правила пишутся UPSERT-ом по ключу
`(source_id, from_station, to_station, target_date)`; `is_active` существующего
правила при обновлении не сбрасывается (ручное отключение сохраняется).

## 6. REST-эндпоинты (контракт)

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/api/v1/rzhd/rules` | Список правил; поля `source_id`, `university_name`, `student_label`, `sales_open_date`, `days_until_open`, `window_status`; фильтры `source_id`, `is_active` |
| POST | `/api/v1/rzhd/rules` | Ручное добавление даты (UPSERT по ключу правила): `201` — создано, `200` — обновлено |
| PATCH | `/api/v1/rzhd/rules/{id}` | Включение/отключение (`is_active`) и параметры (`days_before_open`, `car_types`, `max_price_rub`, `label`, `student_label`, `university_name`, `academic_period`, `target_date`) |

Модели (Pydantic v2, `extra="forbid"` на входе) и коды ошибок (`401`, `404 not_found`,
`422`, `503 db_unavailable`) описаны в `docs/api_spec.md` §3.9 и §4.16–4.18.

## 7. Флаги CLI и проверки

* `agents/academic_calendar_watcher.py --dry-run` — источники и настройки без сети/БД/LLM;
  `--once` — один обход источников; без флагов — сервис-цикл (`poll_interval_sec`).
* `agents/rzhd_watcher.py --dry-run` — правила `manual_rules`, окна и
  `prefer_lower_berth` без сети/БД; `--once` — один цикл опроса;
  `--prefer-lower-berth` — приоритет нижних полок; без флагов — сервис-цикл.

Тесты (`tests/test_blind_spots.py`, разделы 16–20): SINCE-фильтр почты и запрет
удаления/перемещения писем; границы статусов окна + паритет API↔вотчер;
мульти-вузовый разбор каникул (`spbau` активен, `spbstu` выключен до `enabled=true`,
два плеча СПб ↔ Елец); CRUD `/api/v1/rzhd/rules`; параметризация SQL и гранты миграции 003.
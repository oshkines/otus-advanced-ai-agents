-- ============================================================================
-- 003_rzhd_watch_rules.sql
--
-- Контур «учебные графики вузов (СПбАУ + задел под СПбПУ) -> мониторинг
-- билетов РЖД за 90 дней». Миграция аддитивная: существующие таблицы и права
-- не меняются, добавляется только rzhd_watch_rules.
--
-- Кто применяет: ВЛАДЕЛЬЧЕСКАЯ роль PostgreSQL (postgres), как и 001/002:
--
--   psql "postgresql://postgres:<admin-password>@<host>:5432/ai_dev_navigator" \
--        -v ON_ERROR_STOP=1 -f db/migrations/003_rzhd_watch_rules.sql
--
-- Права least privilege (по аналогии с 002_tighten_worker_grants.sql):
--   * navigator_worker: SELECT/INSERT/UPDATE на rzhd_watch_rules (DELETE не
--     выдаётся - правила отключаются флагом is_active, а не удаляются);
--   * USAGE, SELECT на sequence rzhd_watch_rules_id_seq (иначе INSERT упадёт);
--   * BYPASSRLS роли не выдаётся; RLS включён с политикой только для
--     navigator_worker (владелец схемы и суперпользователь ей не ограничены).
--
-- Скрипт идемпотентен: повторный запуск не ломает схему и права.
-- Контракт: CONTRACT-RZHD.md (алгоритм окна 90 дней, REST, формат конфига).
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- 0. Триггерная функция updated_at (дублируется из 001: миграция самодостаточна)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

-- ----------------------------------------------------------------------------
-- 1. rzhd_watch_rules - правила наблюдения за билетами РЖД.
--
-- Одно правило = одно плечо поездки (например, Санкт-Петербург -> Елец) на
-- конкретную дату target_date. Продажа билетов РЖД открывается за
-- days_before_open дней до отправления (по умолчанию 90), поэтому
-- sales_open_date = target_date - days_before_open.
--
-- UPSERT-ключ (source_id, from_station, to_station, target_date) делает
-- повторный разбор учебного графика идемпотентным: дубли не плодятся.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS rzhd_watch_rules (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id        TEXT        NOT NULL DEFAULT 'manual'
                                 CHECK (source_id ~ '^[a-z0-9_-]+$'),
    university_name  TEXT        NOT NULL DEFAULT '',
    student_label    TEXT        NOT NULL DEFAULT '',
    label            TEXT        NOT NULL DEFAULT '',
    from_station     TEXT        NOT NULL
                                 CHECK (length(btrim(from_station)) > 0),
    to_station       TEXT        NOT NULL
                                 CHECK (length(btrim(to_station)) > 0),
    target_date      DATE        NOT NULL,
    days_before_open INTEGER     NOT NULL DEFAULT 90
                                 CHECK (days_before_open BETWEEN 1 AND 365),
    car_types        TEXT[]      NOT NULL
                                 DEFAULT ARRAY['coupe', 'platzkart', 'sv']::TEXT[],
    max_price_rub    NUMERIC(10, 2)
                                 CHECK (max_price_rub IS NULL OR max_price_rub >= 0),
    academic_period  TEXT,
    is_active        BOOLEAN     NOT NULL DEFAULT TRUE,
    last_checked_at  TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT rzhd_watch_rules_source_route_key UNIQUE
        (source_id, from_station, to_station, target_date),
    CONSTRAINT rzhd_watch_rules_route_chk CHECK
        (lower(btrim(from_station)) <> lower(btrim(to_station))),
    CONSTRAINT rzhd_watch_rules_car_types_chk CHECK
        (cardinality(car_types) >= 1
         AND car_types <@ ARRAY['coupe', 'platzkart', 'sv', 'sitting', 'luxury']::TEXT[])
);

COMMENT ON TABLE rzhd_watch_rules IS
    'Правила мониторинга билетов РЖД (учебные каникулы вузов + ручные даты).';
COMMENT ON COLUMN rzhd_watch_rules.source_id IS
    'Источник правила: spbau | spbstu | manual (строчная латиница/цифры/_-).';
COMMENT ON COLUMN rzhd_watch_rules.student_label IS
    'Кто едет (например, «Сын (СПбАУ)», «Дочка (СПбПУ)») - метка для уведомлений.';
COMMENT ON COLUMN rzhd_watch_rules.university_name IS
    'Полное имя вуза-источника учебного графика.';
COMMENT ON COLUMN rzhd_watch_rules.target_date IS
    'Дата поездки (для плеча «домой» - day_of_return - 1).';
COMMENT ON COLUMN rzhd_watch_rules.days_before_open IS
    'За сколько дней до target_date открывается продажа (РЖД: 90 дней).';
COMMENT ON COLUMN rzhd_watch_rules.car_types IS
    'Разрешённые типы вагонов: coupe | platzkart | sv | sitting | luxury.';
COMMENT ON COLUMN rzhd_watch_rules.is_active IS
    'FALSE - правило отключено вручную (PATCH /api/v1/rzhd/rules/{id}) и не опрашивается.';
COMMENT ON COLUMN rzhd_watch_rules.last_checked_at IS
    'Когда rzhd_watcher последний раз проверял правило.';

CREATE INDEX IF NOT EXISTS idx_rzhd_watch_rules_active
    ON rzhd_watch_rules (target_date, source_id)
    WHERE is_active;

CREATE INDEX IF NOT EXISTS idx_rzhd_watch_rules_source
    ON rzhd_watch_rules (source_id);

DROP TRIGGER IF EXISTS trg_rzhd_watch_rules_updated_at ON rzhd_watch_rules;
CREATE TRIGGER trg_rzhd_watch_rules_updated_at
    BEFORE UPDATE ON rzhd_watch_rules
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ----------------------------------------------------------------------------
-- 2. Права роли navigator_worker (least privilege, без DELETE и BYPASSRLS)
-- ----------------------------------------------------------------------------
GRANT SELECT, INSERT, UPDATE ON rzhd_watch_rules TO navigator_worker;
GRANT USAGE, SELECT ON SEQUENCE rzhd_watch_rules_id_seq TO navigator_worker;

-- ----------------------------------------------------------------------------
-- 3. Row-Level Security: политика только для navigator_worker.
--
-- Фильтровать по is_active внутри политики нельзя: PATCH должен уметь снова
-- включить выключенное правило (иначе строка становится невидимой). Поэтому
-- политика разрешает роли все строки, а отключённые правила отсекает SQL
-- воркера (WHERE is_active). Остальные невладельческие роли по умолчанию
-- не видят ничего.
-- ----------------------------------------------------------------------------
ALTER TABLE rzhd_watch_rules ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS rzhd_watch_rules_worker_all ON rzhd_watch_rules;
CREATE POLICY rzhd_watch_rules_worker_all
    ON rzhd_watch_rules
    FOR ALL
    TO navigator_worker
    USING (TRUE)
    WITH CHECK (TRUE);

-- ----------------------------------------------------------------------------
-- 4. Фиксация миграции
-- ----------------------------------------------------------------------------
INSERT INTO schema_migrations (version, description)
VALUES ('003_rzhd_watch_rules',
        'rzhd_watch_rules: rules for RZD 90-day watch (academic calendars + manual), grants and RLS for navigator_worker')
ON CONFLICT (version) DO NOTHING;

COMMIT;

-- ============================================================================
-- 5. Проверка (после COMMIT):
--
--   SELECT privilege_type FROM information_schema.table_privileges
--   WHERE grantee = 'navigator_worker' AND table_name = 'rzhd_watch_rules';
--     -> SELECT, INSERT, UPDATE (DELETE отсутствует)
--
--   SET ROLE navigator_worker;
--   INSERT INTO rzhd_watch_rules (source_id, from_station, to_station, target_date)
--     VALUES ('manual', 'Санкт-Петербург', 'Елец', '2027-01-09') RETURNING id;
--   UPDATE rzhd_watch_rules SET is_active = FALSE WHERE source_id = 'manual';
--   DELETE FROM rzhd_watch_rules;  -- 42501 permission denied
--   RESET ROLE;
-- ============================================================================

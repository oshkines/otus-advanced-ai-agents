/**
 * Unit-тесты окна продаж РЖД 90 дней (`web/lib/rzhd/rules.ts`, CONTRACT-RZHD.md §4).
 *
 * Запуск (из каталога `web/`, встроенный раннер Node, без новых npm-пакетов):
 *     node --test tests/rzhd-rules.test.mjs
 *
 * Компоненты в тестах не рендерятся: проверяется чистая логика — расчёт
 * `sales_open_date = target_date - days_before_open`, границы статусов окна
 * (`waiting_window` / `pre_open_burst` / `active_watch` / `expired`, зеркало
 * `api/main.py:rzhd_window_status` и `agents/rzhd_watcher.py:compute_window`),
 * форматирование бейджей/дат/цен, view-модель правила и карточка источников
 * вузов (`spbau` активен, `spbstu` — резерв). Сеть и секреты не используются.
 */

import assert from "node:assert/strict";
import { existsSync, readFileSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

import ts from "typescript";

const WEB_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");

/** Разрешает путь модуля без расширения (добавляет `.ts`/`.tsx`/`.js`). */
function resolveModuleFile(basePath) {
  const candidates = [basePath, `${basePath}.ts`, `${basePath}.tsx`, `${basePath}.js`];
  for (const candidate of candidates) {
    if (existsSync(candidate) && statSync(candidate).isFile()) {
      return candidate;
    }
  }
  throw new Error(`Не найден модуль для теста: ${basePath}`);
}

/** Транспилирует TypeScript-файл в CommonJS и исполняет с алиасом `@/` → `web/`. */
function loadTsFile(filename) {
  const source = readFileSync(filename, "utf8");
  const { outputText } = ts.transpileModule(source, {
    fileName: filename,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2021,
      esModuleInterop: true,
    },
  });
  const moduleObject = { exports: {} };
  const localRequire = (specifier) => {
    if (specifier.startsWith("@/")) {
      return loadTsFile(resolveModuleFile(resolve(WEB_ROOT, specifier.slice(2))));
    }
    if (specifier.startsWith(".")) {
      return loadTsFile(resolveModuleFile(resolve(dirname(filename), specifier)));
    }
    return createRequire(filename)(specifier);
  };
  new Function(
    "exports",
    "require",
    "module",
    "__filename",
    "__dirname",
    outputText,
  )(moduleObject.exports, localRequire, moduleObject, filename, dirname(filename));
  return moduleObject.exports;
}

const rules = loadTsFile(resolveModuleFile(resolve(WEB_ROOT, "lib/rzhd/rules.ts")));

/** Фикстура `RzhdWatchRule` по CONTRACT-RZHD.md §3.9 (окно 90 дней). */
function rule(overrides = {}) {
  return {
    id: 1,
    source_id: "spbau",
    university_name: "Алфёровский университет (СПбАУ)",
    student_label: "Сын (СПбАУ)",
    label: "Зимние каникулы · домой",
    from_station: "Санкт-Петербург",
    to_station: "Елец",
    target_date: "2027-01-09",
    days_before_open: 90,
    car_types: ["coupe", "platzkart", "sv"],
    max_price_rub: 6000,
    academic_period: "Зимние каникулы",
    is_active: true,
    last_checked_at: null,
    created_at: "2026-10-01T00:00:00+00:00",
    updated_at: "2026-10-01T00:00:00+00:00",
    sales_open_date: "2026-10-11",
    days_until_open: 4,
    window_status: "waiting_window",
    ...overrides,
  };
}

/** Убирает неразрывные пробелы из `toLocaleString("ru-RU")` для сравнения. */
function plain(value) {
  return value.replace(/\s/g, " ");
}

// ---------------------------------------------------------------------------
// 1. sales_open_date = target_date - days_before_open (90 дней).
// ---------------------------------------------------------------------------
test("salesOpenDateIso: target_date − 90 дней, кастомное окно, границы и мусор", () => {
  assert.equal(rules.RZHD_DEFAULT_DAYS_BEFORE_OPEN, 90);
  assert.equal(rules.RZHD_PRE_OPEN_BURST_DAYS, 3);

  // 09.01.2027 − 90 дней = 11.10.2026 (по умолчанию окно 90 дней).
  assert.equal(rules.salesOpenDateIso("2027-01-09"), "2026-10-11");
  assert.equal(rules.salesOpenDateIso("2027-01-09", 90), "2026-10-11");
  // Кастомное окно 45 дней.
  assert.equal(rules.salesOpenDateIso("2027-01-09", 45), "2026-11-25");
  // Високосный февраль 2028: 01.03.2028 − 90 дней = 02.12.2027.
  assert.equal(rules.salesOpenDateIso("2028-03-01", 90), "2027-12-02");
  // days_before_open < 1 прижимается к 1 (как max(1, days) в вотчере).
  assert.equal(rules.salesOpenDateIso("2027-01-09", 0), "2027-01-08");
  assert.equal(rules.salesOpenDateIso("2027-01-09", -15), "2027-01-08");
  // Некорректные даты → null, а не «Invalid Date».
  for (const junk of ["", "   ", "26.12.2026", "2026-02-30", "2026-13-01", "today"]) {
    assert.equal(rules.salesOpenDateIso(junk), null, `ожидался null для: ${JSON.stringify(junk)}`);
  }
});

// ---------------------------------------------------------------------------
// 2. days_until_open = sales_open_date - today (может быть отрицательным).
// ---------------------------------------------------------------------------
test("daysUntilOpenIso: положительное, ноль, отрицательное и невалидный вход", () => {
  assert.equal(rules.daysUntilOpenIso("2026-10-11", "2026-10-07"), 4);
  assert.equal(rules.daysUntilOpenIso("2026-10-11", "2026-10-11"), 0);
  assert.equal(rules.daysUntilOpenIso("2026-10-11", "2026-10-20"), -9);
  assert.equal(rules.daysUntilOpenIso("2027-01-09", "2027-01-09"), 0);
  assert.equal(rules.daysUntilOpenIso("2026-10-11", "мусор"), null);
  assert.equal(rules.daysUntilOpenIso("", "2026-10-11"), null);
});

// ---------------------------------------------------------------------------
// 3. Границы статусов окна — паритет с api/main.py:rzhd_window_status.
// ---------------------------------------------------------------------------
test("computeRzhdWindowStatus: границы waiting_window / pre_open_burst / active_watch / expired", () => {
  const base = { targetDate: "2027-01-09", daysBeforeOpen: 90 };

  // sales_open_date = 2026-10-11; today = 2026-10-07 → days_until_open = 4 (> 3).
  assert.equal(rules.computeRzhdWindowStatus({ ...base, today: "2026-10-07" }), "waiting_window");
  // Ровно 3 дня до открытия — уже частый опрос.
  assert.equal(rules.computeRzhdWindowStatus({ ...base, today: "2026-10-08" }), "pre_open_burst");
  // 1 день до открытия.
  assert.equal(rules.computeRzhdWindowStatus({ ...base, today: "2026-10-10" }), "pre_open_burst");
  // День открытия продаж (days_until_open = 0).
  assert.equal(rules.computeRzhdWindowStatus({ ...base, today: "2026-10-11" }), "active_watch");
  // Продажа уже открыта (days_until_open < 0).
  assert.equal(rules.computeRzhdWindowStatus({ ...base, today: "2026-10-12" }), "active_watch");
  // День поездки — ещё не expired (target_date == today).
  assert.equal(rules.computeRzhdWindowStatus({ ...base, today: "2027-01-09" }), "active_watch");
  // На следующий день после поездки — expired.
  assert.equal(rules.computeRzhdWindowStatus({ ...base, today: "2027-01-10" }), "expired");

  // Кастомное окно 30 дней: продажа открывается 2026-12-10.
  assert.equal(
    rules.computeRzhdWindowStatus({
      targetDate: "2027-01-09",
      daysBeforeOpen: 30,
      today: "2026-12-07",
    }),
    "pre_open_burst",
  );
  assert.equal(
    rules.computeRzhdWindowStatus({
      targetDate: "2027-01-09",
      daysBeforeOpen: 30,
      today: "2026-12-10",
    }),
    "active_watch",
  );

  // Невалидный вход → null (страница не падает).
  assert.equal(rules.computeRzhdWindowStatus({ targetDate: "мусор", today: "2026-10-11" }), null);
  assert.equal(rules.computeRzhdWindowStatus({ targetDate: "2027-01-09", today: "" }), null);
});

// ---------------------------------------------------------------------------
// 4. Форматирование дат, дней, цен и типов вагонов.
// ---------------------------------------------------------------------------
test("форматирование: даты DD.MM.YYYY, дни до открытия, рубли, типы вагонов", () => {
  assert.equal(rules.formatIsoDateRu("2027-01-09"), "09.01.2027");
  assert.equal(rules.formatIsoDateRu("2026-10-11"), "11.10.2026");
  assert.equal(rules.formatIsoDateRu(" 2026-12-26 "), "26.12.2026");
  for (const junk of [null, undefined, "", "2026-02-30", "09.01.2027"]) {
    assert.equal(rules.formatIsoDateRu(junk), "—", `ожидался прочерк для: ${String(junk)}`);
  }

  assert.equal(rules.formatDaysUntilOpen(4), "через 4 дн.");
  assert.equal(rules.formatDaysUntilOpen(0), "открывается сегодня");
  assert.equal(rules.formatDaysUntilOpen(-9), "продажа открыта 9 дн. назад");
  assert.equal(rules.formatDaysUntilOpen(null), "—");
  assert.equal(rules.formatDaysUntilOpen(Number.NaN), "—");

  assert.equal(plain(rules.formatRub(4820)), "4 820 ₽");
  assert.equal(rules.formatRub(0), "0 ₽");
  assert.equal(rules.formatRub(null), "—");
  assert.equal(plain(rules.formatMaxPriceRub(6000)), "до 6 000 ₽");
  assert.equal(rules.formatMaxPriceRub(null), "без лимита");

  assert.equal(rules.carTypesLabel(["coupe", "platzkart", "sv"]), "Купе, Плацкарт, СВ");
  assert.equal(rules.carTypesLabel(["sitting"]), "Сидячий");
  assert.equal(rules.carTypesLabel(["luxury"]), "Люкс");
  assert.equal(rules.carTypesLabel([]), "—");
  assert.equal(rules.carTypesLabel(null), "—");
  assert.equal(rules.carTypeLabel("неизвестный"), "неизвестный");
});

// ---------------------------------------------------------------------------
// 5. Бейджи статусов окна: текст, подсказка, тон (цвет — не единственный носитель).
// ---------------------------------------------------------------------------
test("статусы окна: подписи, подсказки и тона для всех четырёх значений", () => {
  const expected = {
    waiting_window: { label: "ожидание окна", tone: "primary" },
    pre_open_burst: { label: "скоро открытие", tone: "warn" },
    active_watch: { label: "продажа открыта", tone: "ok" },
    expired: { label: "поездка прошла", tone: "idle" },
  };

  assert.deepEqual(rules.RZHD_WINDOW_STATUSES, [
    "waiting_window",
    "pre_open_burst",
    "active_watch",
    "expired",
  ]);

  for (const [status, meta] of Object.entries(expected)) {
    assert.equal(rules.isRzhdWindowStatus(status), true);
    assert.equal(rules.rzhdWindowStatusLabel(status), meta.label);
    assert.equal(rules.rzhdWindowStatusTone(status), meta.tone);
    assert.ok(rules.rzhdWindowStatusHint(status).length > 0, `нет подсказки для ${status}`);
    const full = rules.rzhdWindowStatusMeta(status);
    assert.equal(full.status, status);
    assert.equal(full.label, meta.label);
    assert.equal(full.tone, meta.tone);
  }

  // Разные статусы различаются и текстом, и тоном (не только цветом).
  const labels = Object.values(expected).map((meta) => meta.label);
  assert.equal(new Set(labels).size, 4);
  assert.equal(rules.isRzhdWindowStatus("unknown"), false);
  assert.equal(rules.isRzhdWindowStatus(null), false);
});

// ---------------------------------------------------------------------------
// 6. View-модель правила для карточки «Правила наблюдения».
// ---------------------------------------------------------------------------
test("buildRzhdRuleView: маршрут, пассажир, целевая дата, продажа −90 дней и статус", () => {
  const view = rules.buildRzhdRuleView(rule());
  assert.equal(view.id, 1);
  assert.equal(view.sourceId, "spbau");
  assert.equal(view.route, "Санкт-Петербург → Елец");
  assert.equal(view.title, "Зимние каникулы · домой");
  assert.equal(view.studentLabel, "Сын (СПбАУ)");
  assert.equal(view.universityName, "Алфёровский университет (СПбАУ)");
  assert.equal(view.targetDateLabel, "09.01.2027");
  assert.equal(view.salesOpenDate, "2026-10-11");
  assert.equal(view.salesOpenDateLabel, "11.10.2026");
  assert.equal(view.daysUntilOpen, 4);
  assert.equal(view.daysUntilOpenLabel, "через 4 дн.");
  assert.equal(view.windowStatus, "waiting_window");
  assert.equal(view.windowStatusLabel, "ожидание окна");
  assert.equal(view.windowTone, "primary");
  assert.equal(view.carTypesLabel, "Купе, Плацкарт, СВ");
  assert.equal(plain(view.maxPriceLabel), "до 6 000 ₽");
  assert.equal(view.isActive, true);
  assert.equal(view.activeLabel, "в наблюдении");

  // Выключенное правило без label и лимита цены: заголовок — маршрут.
  const inactive = rules.buildRzhdRuleView(
    rule({
      id: 2,
      is_active: false,
      label: "",
      max_price_rub: null,
      window_status: "expired",
      target_date: "2026-01-01",
      sales_open_date: "2025-10-03",
      days_until_open: -200,
      academic_period: null,
    }),
  );
  assert.equal(inactive.title, "Санкт-Петербург → Елец");
  assert.equal(inactive.maxPriceLabel, "без лимита");
  assert.equal(inactive.activeLabel, "выключено");
  assert.equal(inactive.windowStatusLabel, "поездка прошла");
  assert.equal(inactive.windowTone, "idle");
  assert.equal(inactive.academicPeriod, null);

  // Если сервер не прислал sales_open_date — дата досчитывается (target − 90).
  const fallback = rules.buildRzhdRuleView(rule({ sales_open_date: "мусор" }));
  assert.equal(fallback.salesOpenDate, "2026-10-11");
  assert.equal(fallback.salesOpenDateLabel, "11.10.2026");
});

// ---------------------------------------------------------------------------
// 7. Сводка правил: распределение по статусам и ближайшее открытие продаж.
// ---------------------------------------------------------------------------
test("summarizeRzhdRules: счётчики по статусам, активные и ближайшая продажа", () => {
  const items = [
    rule({ id: 1, target_date: "2027-01-09", sales_open_date: "2026-10-11", days_until_open: 4 }),
    rule({
      id: 2,
      target_date: "2026-12-26",
      sales_open_date: "2026-10-08",
      days_until_open: 1,
      window_status: "pre_open_burst",
    }),
    rule({
      id: 3,
      target_date: "2026-12-20",
      sales_open_date: "2026-10-01",
      days_until_open: -6,
      window_status: "active_watch",
    }),
    rule({
      id: 4,
      target_date: "2026-06-01",
      sales_open_date: "2026-03-03",
      days_until_open: -100,
      window_status: "expired",
      is_active: false,
    }),
  ];

  const summary = rules.summarizeRzhdRules(items);
  assert.equal(summary.total, 4);
  assert.equal(summary.active, 3);
  assert.equal(summary.waitingWindow, 1);
  assert.equal(summary.preOpenBurst, 1);
  assert.equal(summary.activeWatch, 1);
  assert.equal(summary.expired, 1);
  assert.equal(summary.nearestSalesOpenDate, "2026-10-01");
  assert.equal(summary.nearestSalesOpenDateLabel, "01.10.2026");
  assert.equal(summary.nearestSalesOpenDays, -6);

  // Активное, но истёкшее правило не становится «ближайшим открытием».
  const withActiveExpired = rules.summarizeRzhdRules([
    ...items,
    rule({
      id: 5,
      is_active: true,
      window_status: "expired",
      target_date: "2025-05-01",
      sales_open_date: "2025-01-31",
      days_until_open: -300,
    }),
  ]);
  assert.equal(withActiveExpired.active, 4);
  assert.equal(withActiveExpired.expired, 2);
  assert.equal(withActiveExpired.nearestSalesOpenDate, "2026-10-01");

  // Пустой список — нули и прочерк, без исключений.
  const empty = rules.summarizeRzhdRules([]);
  assert.equal(empty.total, 0);
  assert.equal(empty.active, 0);
  assert.equal(empty.nearestSalesOpenDate, null);
  assert.equal(empty.nearestSalesOpenDateLabel, "—");
  assert.equal(empty.nearestSalesOpenDays, null);
});

// ---------------------------------------------------------------------------
// 8. Карточка «Учебные графики вузов»: СПбАУ активен, СПбПУ — резерв.
// ---------------------------------------------------------------------------
test("buildAcademicSourceViews: статусы источников, плечи маршрута и окно 90 дней", () => {
  const sources = [
    {
      source_id: "spbau",
      enabled: true,
      university_name: "Алфёровский университет (СПбАУ)",
      student_label: "Сын (СПбАУ)",
      urls: ["https://spbau.ru/", "https://spbau.ru/education/"],
      from_station: "Санкт-Петербург",
      to_station: "Елец",
      days_before_open: 90,
      car_types: ["coupe", "platzkart", "sv"],
      max_price_rub: null,
    },
    {
      source_id: "spbstu",
      enabled: false,
      university_name: "СПбПУ Петра Великого",
      student_label: "Дочка (СПбПУ)",
      urls: ["https://spbstu.ru/"],
      from_station: "Санкт-Петербург",
      to_station: "Елец",
      days_before_open: 90,
      car_types: ["coupe"],
      max_price_rub: 7000,
    },
  ];

  const views = rules.buildAcademicSourceViews(sources);
  assert.equal(views.length, 2);

  assert.equal(views[0].universityName, "Алфёровский университет (СПбАУ)");
  assert.equal(views[0].status, "active");
  assert.equal(views[0].statusLabel, "активен");
  assert.equal(views[0].statusTone, "ok");
  assert.equal(views[0].route, "Санкт-Петербург ⇄ Елец");
  assert.equal(views[0].windowDays, 90);
  assert.equal(views[0].windowLabel, "окно продаж: 90 календарных дней");
  assert.equal(views[0].carTypesLabel, "Купе, Плацкарт, СВ");
  assert.equal(views[0].maxPriceLabel, "без лимита");

  assert.equal(views[1].universityName, "СПбПУ Петра Великого");
  assert.equal(views[1].status, "reserve");
  assert.equal(views[1].statusLabel, "резерв для следующего года");
  assert.equal(views[1].statusTone, "idle");
  assert.equal(views[1].route, "Санкт-Петербург ⇄ Елец");
  assert.equal(plain(views[1].maxPriceLabel), "до 7 000 ₽");

  assert.equal(rules.academicSourceStatusLabel(true), "активен");
  assert.equal(rules.academicSourceStatusLabel(false), "резерв для следующего года");
  assert.equal(rules.rzhdWindowDaysLabel(90), "90 календарных дней");

  // Пустой/битый вход → пустой список, без исключений.
  assert.deepEqual(rules.buildAcademicSourceViews(null), []);
  assert.deepEqual(rules.buildAcademicSourceViews(undefined), []);
  assert.deepEqual(rules.buildAcademicSourceViews([]), []);
});

// ---------------------------------------------------------------------------
// 9. Статусы предложений РЖД (`rzhd_tickets`) — подписи и тона бейджей.
// ---------------------------------------------------------------------------
test("ticketStatusLabel/ticketStatusTone: русские подписи и безопасный фолбэк", () => {
  assert.equal(rules.ticketStatusLabel("watching"), "наблюдение");
  assert.equal(rules.ticketStatusLabel("available"), "в продаже");
  assert.equal(rules.ticketStatusLabel("booked"), "забронирован");
  assert.equal(rules.ticketStatusLabel("expired"), "истёк");
  assert.equal(rules.ticketStatusLabel("cancelled"), "отменён");
  assert.equal(rules.ticketStatusLabel("unknown-code"), "unknown-code");

  assert.equal(rules.ticketStatusTone("available"), "ok");
  assert.equal(rules.ticketStatusTone("watching"), "warn");
  assert.equal(rules.ticketStatusTone("booked"), "primary");
  assert.equal(rules.ticketStatusTone("expired"), "idle");
  assert.equal(rules.ticketStatusTone("cancelled"), "danger");
  assert.equal(rules.ticketStatusTone("unknown-code"), "idle");
});


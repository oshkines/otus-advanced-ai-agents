/**
 * Чистые хелперы контура РЖД для страницы `/rzhd` (`CONTRACT-RZHD.md` §4).
 *
 * Почему отдельный модуль: компоненты в unit-тестах не рендерятся, поэтому вся
 * логика 90-дневного окна продаж (дата открытия, дни до открытия, статус),
 * форматирование бейджей статусов и сборка view-моделей живёт здесь и
 * покрывается `web/tests/rzhd-rules.test.mjs` через `node --test`.
 *
 * Формула окна — зеркало backend (`api/main.py:rzhd_window_status` и
 * `agents/rzhd_watcher.py:compute_window`), паритет границ проверяется тестом:
 *   sales_open_date = target_date - max(1, days_before_open)
 *   days_until_open = sales_open_date - today
 *   expired (target_date < today) -> waiting_window (> 3) ->
 *   pre_open_burst (1..3) -> active_watch (<= 0).
 *
 * Модуль не зависит от React/Next.js и не читает окружение — его можно
 * транспилировать и исполнять в `node --test`.
 */

import type { CarType, RzhdWatchRule, RzhdWindowStatus, TicketStatus } from "@/lib/api/types";
import { formatNumber } from "@/lib/format";
import type { AcademicSourceConfig } from "@/lib/orchestrator/types";

/** Окно продаж РЖД по умолчанию: 90 календарных дней (CONTRACT-RZHD.md §4). */
export const RZHD_DEFAULT_DAYS_BEFORE_OPEN = 90;

/** За сколько дней до открытия продаж включается частый опрос (`pre_open_burst`). */
export const RZHD_PRE_OPEN_BURST_DAYS = 3;

/** Порядок статусов окна для легенд и сводок. */
export const RZHD_WINDOW_STATUSES: readonly RzhdWindowStatus[] = [
  "waiting_window",
  "pre_open_burst",
  "active_watch",
  "expired",
];

const MS_PER_DAY = 24 * 60 * 60 * 1000;

const ISO_DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;

interface IsoDateParts {
  readonly year: number;
  readonly month: number;
  readonly day: number;
}

/** Разбирает `YYYY-MM-DD` без ловушек часовых поясов `Date.parse`. */
function parseIsoDateParts(value: string | null | undefined): IsoDateParts | null {
  if (typeof value !== "string") {
    return null;
  }
  const match = ISO_DATE_PATTERN.exec(value.trim());
  if (match === null) {
    return null;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const probe = new Date(Date.UTC(year, month - 1, day));
  if (
    probe.getUTCFullYear() !== year ||
    probe.getUTCMonth() !== month - 1 ||
    probe.getUTCDate() !== day
  ) {
    return null;
  }
  return { year, month, day };
}

/** ISO-дата → миллисекунды UTC-полуночи (или `null` для мусора). */
function isoDateToUtcMs(value: string | null | undefined): number | null {
  const parts = parseIsoDateParts(value);
  if (parts === null) {
    return null;
  }
  return Date.UTC(parts.year, parts.month - 1, parts.day);
}

function utcMsToIsoDate(ms: number): string {
  const date = new Date(ms);
  const year = String(date.getUTCFullYear()).padStart(4, "0");
  const month = String(date.getUTCMonth() + 1).padStart(2, "0");
  const day = String(date.getUTCDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

/** `days_before_open` как в вотчере (`sales_open_date`): целое, не меньше 1. */
export function normalizeDaysBeforeOpen(daysBeforeOpen: number): number {
  if (!Number.isFinite(daysBeforeOpen)) {
    return RZHD_DEFAULT_DAYS_BEFORE_OPEN;
  }
  return Math.max(1, Math.trunc(daysBeforeOpen));
}

/**
 * Дата открытия продаж: `target_date - days_before_open` (по умолчанию 90).
 * Возвращает ISO `YYYY-MM-DD` или `null` для некорректной даты.
 */
export function salesOpenDateIso(
  targetDate: string,
  daysBeforeOpen: number = RZHD_DEFAULT_DAYS_BEFORE_OPEN,
): string | null {
  const targetMs = isoDateToUtcMs(targetDate);
  if (targetMs === null) {
    return null;
  }
  const days = normalizeDaysBeforeOpen(daysBeforeOpen);
  return utcMsToIsoDate(targetMs - days * MS_PER_DAY);
}

/**
 * `days_until_open = sales_open_date - today` (может быть отрицательным).
 * `null` — если хотя бы одна дата невалидна.
 */
export function daysUntilOpenIso(salesOpenIso: string, todayIso: string): number | null {
  const openMs = isoDateToUtcMs(salesOpenIso);
  const todayMs = isoDateToUtcMs(todayIso);
  if (openMs === null || todayMs === null) {
    return null;
  }
  return Math.round((openMs - todayMs) / MS_PER_DAY);
}

export interface RzhdWindowInput {
  /** Целевая дата поездки ISO `YYYY-MM-DD`. */
  readonly targetDate: string;
  /** Окно продаж в днях (по умолчанию 90). */
  readonly daysBeforeOpen?: number;
  /** «Сегодня» ISO `YYYY-MM-DD` — передаётся явно ради детерминизма тестов. */
  readonly today: string;
}

/**
 * Статус окна продажи — точная копия backend-границ (CONTRACT-RZHD.md §4):
 * `expired` → `waiting_window` (> 3 дн.) → `pre_open_burst` (1..3 дн.) →
 * `active_watch` (продажа открыта). `null` — невалидный вход.
 */
export function computeRzhdWindowStatus({
  targetDate,
  daysBeforeOpen = RZHD_DEFAULT_DAYS_BEFORE_OPEN,
  today,
}: RzhdWindowInput): RzhdWindowStatus | null {
  const targetMs = isoDateToUtcMs(targetDate);
  const todayMs = isoDateToUtcMs(today);
  if (targetMs === null || todayMs === null) {
    return null;
  }
  if (targetMs < todayMs) {
    return "expired";
  }
  const salesOpen = salesOpenDateIso(targetDate, daysBeforeOpen);
  if (salesOpen === null) {
    return null;
  }
  const daysUntil = daysUntilOpenIso(salesOpen, today);
  if (daysUntil === null) {
    return null;
  }
  if (daysUntil > RZHD_PRE_OPEN_BURST_DAYS) {
    return "waiting_window";
  }
  if (daysUntil > 0) {
    return "pre_open_burst";
  }
  return "active_watch";
}

/** Дата ISO `YYYY-MM-DD` → `DD.MM.YYYY`; мусор и `null` → «—». */
export function formatIsoDateRu(value: string | null | undefined): string {
  const parts = parseIsoDateParts(value);
  if (parts === null) {
    return "—";
  }
  const day = String(parts.day).padStart(2, "0");
  const month = String(parts.month).padStart(2, "0");
  const year = String(parts.year).padStart(4, "0");
  return `${day}.${month}.${year}`;
}

/** Подпись `days_until_open`: «через N дн.» / «открывается сегодня» / «открыта N дн. назад». */
export function formatDaysUntilOpen(daysUntilOpen: number | null | undefined): string {
  if (daysUntilOpen === null || daysUntilOpen === undefined || !Number.isFinite(daysUntilOpen)) {
    return "—";
  }
  const days = Math.trunc(daysUntilOpen);
  if (days > 0) {
    return `через ${days} дн.`;
  }
  if (days === 0) {
    return "открывается сегодня";
  }
  return `продажа открыта ${Math.abs(days)} дн. назад`;
}

/** Рубли с разделителем разрядов; `null`/мусор → «—». */
export function formatRub(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return `${formatNumber(value)} ₽`;
}

/** Лимит цены правила: «до N ₽» или «без лимита» (`null` в DTO). */
export function formatMaxPriceRub(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "без лимита";
  }
  return `до ${formatNumber(value)} ₽`;
}

/** Человекочитаемые названия типов вагонов (совпадают с `CarType` API). */
export const RZHD_CAR_TYPE_LABEL: Readonly<Record<CarType, string>> = {
  coupe: "Купе",
  platzkart: "Плацкарт",
  sv: "СВ",
  sitting: "Сидячий",
  luxury: "Люкс",
};

/** Название типа вагона по коду из DTO (неизвестный код возвращается как есть). */
export function carTypeLabel(value: string): string {
  return RZHD_CAR_TYPE_LABEL[value as CarType] ?? value;
}

/** Список типов вагонов одной строкой: «Купе, Плацкарт, СВ». */
export function carTypesLabel(carTypes: readonly string[] | null | undefined): string {
  const list = carTypes ?? [];
  if (list.length === 0) {
    return "—";
  }
  return list.map(carTypeLabel).join(", ");
}

// ---------------------------------------------------------------------------
// Статусы 90-дневного окна: текст, подсказка и тон бейджа.
// ---------------------------------------------------------------------------

/** Тон бейджа статуса (цвет — не единственный носитель смысла, рядом текст). */
export type RzhdWindowTone = "ok" | "warn" | "primary" | "idle";

export interface RzhdWindowStatusMeta {
  readonly status: RzhdWindowStatus;
  readonly label: string;
  readonly hint: string;
  readonly tone: RzhdWindowTone;
}

const WINDOW_META: Readonly<Record<RzhdWindowStatus, RzhdWindowStatusMeta>> = {
  waiting_window: {
    status: "waiting_window",
    label: "ожидание окна",
    hint: "продажа ещё не открылась: до открытия больше 3 дней",
    tone: "primary",
  },
  pre_open_burst: {
    status: "pre_open_burst",
    label: "скоро открытие",
    hint: "продажа откроется в ближайшие 1–3 дня — частый опрос",
    tone: "warn",
  },
  active_watch: {
    status: "active_watch",
    label: "продажа открыта",
    hint: "билеты в продаже — ищем места и цену",
    tone: "ok",
  },
  expired: {
    status: "expired",
    label: "поездка прошла",
    hint: "целевая дата в прошлом — правило не опрашивается",
    tone: "idle",
  },
};

/** Runtime-проверка значения из API (защита от неизвестного статуса). */
export function isRzhdWindowStatus(value: unknown): value is RzhdWindowStatus {
  return typeof value === "string" && (RZHD_WINDOW_STATUSES as readonly string[]).includes(value);
}

/** Метаданные бейджа статуса окна (label, hint, tone). */
export function rzhdWindowStatusMeta(status: RzhdWindowStatus): RzhdWindowStatusMeta {
  return WINDOW_META[status];
}

export function rzhdWindowStatusLabel(status: RzhdWindowStatus): string {
  return WINDOW_META[status].label;
}

export function rzhdWindowStatusHint(status: RzhdWindowStatus): string {
  return WINDOW_META[status].hint;
}

export function rzhdWindowStatusTone(status: RzhdWindowStatus): RzhdWindowTone {
  return WINDOW_META[status].tone;
}

// ---------------------------------------------------------------------------
// View-модель правила для карточки «Правила наблюдения».
// ---------------------------------------------------------------------------

export interface RzhdRuleView {
  readonly id: number;
  readonly sourceId: string;
  readonly universityName: string;
  readonly studentLabel: string;
  /** Заголовок строки: `label` правила либо «from → to». */
  readonly title: string;
  /** Маршрут «from → to». */
  readonly route: string;
  readonly academicPeriod: string | null;
  readonly targetDate: string;
  readonly targetDateLabel: string;
  /** `sales_open_date = target_date - days_before_open`. */
  readonly salesOpenDate: string;
  readonly salesOpenDateLabel: string;
  readonly daysUntilOpen: number;
  readonly daysUntilOpenLabel: string;
  readonly windowStatus: RzhdWindowStatus;
  readonly windowStatusLabel: string;
  readonly windowStatusHint: string;
  readonly windowTone: RzhdWindowTone;
  readonly carTypesLabel: string;
  readonly maxPriceLabel: string;
  readonly isActive: boolean;
  readonly activeLabel: string;
  readonly lastCheckedAt: string | null;
}

/**
 * Собирает view-модель правила из DTO `RzhdWatchRule`.
 * Окно берётся из ответа API (единая точка правды — бэкенд); если поле
 * отсутствует/невалидно, дата открытия досчитывается локально.
 */
export function buildRzhdRuleView(rule: RzhdWatchRule): RzhdRuleView {
  const status: RzhdWindowStatus = isRzhdWindowStatus(rule.window_status)
    ? rule.window_status
    : "waiting_window";
  const salesOpenDate =
    parseIsoDateParts(rule.sales_open_date) !== null
      ? rule.sales_open_date
      : salesOpenDateIso(rule.target_date, rule.days_before_open) ?? "";
  const daysUntilOpen = Number.isFinite(rule.days_until_open) ? Math.trunc(rule.days_until_open) : 0;
  const route = `${rule.from_station} → ${rule.to_station}`;
  const meta = WINDOW_META[status];
  const studentLabel = rule.student_label.trim();
  const universityName = rule.university_name.trim();
  const label = rule.label.trim();

  return {
    id: rule.id,
    sourceId: rule.source_id,
    universityName,
    studentLabel,
    title: label.length > 0 ? label : route,
    route,
    academicPeriod: rule.academic_period,
    targetDate: rule.target_date,
    targetDateLabel: formatIsoDateRu(rule.target_date),
    salesOpenDate,
    salesOpenDateLabel: formatIsoDateRu(salesOpenDate),
    daysUntilOpen,
    daysUntilOpenLabel: formatDaysUntilOpen(daysUntilOpen),
    windowStatus: status,
    windowStatusLabel: meta.label,
    windowStatusHint: meta.hint,
    windowTone: meta.tone,
    carTypesLabel: carTypesLabel(rule.car_types),
    maxPriceLabel: formatMaxPriceRub(rule.max_price_rub),
    isActive: rule.is_active,
    activeLabel: rule.is_active ? "в наблюдении" : "выключено",
    lastCheckedAt: rule.last_checked_at,
  };
}

// ---------------------------------------------------------------------------
// Сводка правил для карточки метрик.
// ---------------------------------------------------------------------------

export interface RzhdRulesSummary {
  readonly total: number;
  readonly active: number;
  readonly waitingWindow: number;
  readonly preOpenBurst: number;
  readonly activeWatch: number;
  readonly expired: number;
  /** Ближайшая дата открытия продаж среди активных неистёкших правил. */
  readonly nearestSalesOpenDate: string | null;
  readonly nearestSalesOpenDateLabel: string;
  readonly nearestSalesOpenDays: number | null;
}

/**
 * Считает распределение правил по статусам окна и ближайшую дату открытия
 * продаж. Пустой список даёт нули и «—» без исключений.
 */
export function summarizeRzhdRules(items: readonly RzhdWatchRule[]): RzhdRulesSummary {
  let active = 0;
  let waitingWindow = 0;
  let preOpenBurst = 0;
  let activeWatch = 0;
  let expired = 0;
  let nearestSalesOpenDate: string | null = null;
  let nearestSalesOpenDays: number | null = null;

  for (const rule of items) {
    if (rule.is_active) {
      active += 1;
    }
    switch (rule.window_status) {
      case "waiting_window":
        waitingWindow += 1;
        break;
      case "pre_open_burst":
        preOpenBurst += 1;
        break;
      case "active_watch":
        activeWatch += 1;
        break;
      case "expired":
        expired += 1;
        break;
    }
    if (!rule.is_active || rule.window_status === "expired") {
      continue;
    }
    if (parseIsoDateParts(rule.sales_open_date) === null) {
      continue;
    }
    if (nearestSalesOpenDate === null || rule.sales_open_date < nearestSalesOpenDate) {
      nearestSalesOpenDate = rule.sales_open_date;
      nearestSalesOpenDays = Number.isFinite(rule.days_until_open)
        ? Math.trunc(rule.days_until_open)
        : null;
    }
  }

  return {
    total: items.length,
    active,
    waitingWindow,
    preOpenBurst,
    activeWatch,
    expired,
    nearestSalesOpenDate,
    nearestSalesOpenDateLabel: formatIsoDateRu(nearestSalesOpenDate),
    nearestSalesOpenDays,
  };
}

// ---------------------------------------------------------------------------
// Учебные графики вузов (карточка источников из config/orchestrator.json).
// ---------------------------------------------------------------------------

export interface AcademicSourceView {
  readonly sourceId: string;
  readonly universityName: string;
  readonly studentLabel: string;
  readonly enabled: boolean;
  readonly status: "active" | "reserve";
  readonly statusLabel: string;
  readonly statusTone: "ok" | "idle";
  /** Плечо поездки: «Санкт-Петербург ⇄ Елец». */
  readonly route: string;
  readonly windowDays: number;
  readonly windowLabel: string;
  readonly carTypesLabel: string;
  readonly maxPriceLabel: string;
}

/** Подпись статуса источника: активен либо резерв на следующий год. */
export function academicSourceStatusLabel(enabled: boolean): string {
  return enabled ? "активен" : "резерв для следующего года";
}

/** Подпись окна продаж: «90 календарных дней». */
export function rzhdWindowDaysLabel(days: number): string {
  return `${normalizeDaysBeforeOpen(days)} календарных дней`;
}

/**
 * Собирает строки карточки «Учебные графики вузов» из `academic_sources`.
 * Пустой/битый вход даёт пустой список — страница не падает.
 */
export function buildAcademicSourceViews(
  sources: readonly AcademicSourceConfig[] | null | undefined,
): readonly AcademicSourceView[] {
  return (sources ?? []).map((source): AcademicSourceView => {
    const days = normalizeDaysBeforeOpen(source.days_before_open);
    const from = source.from_station.trim() || "—";
    const to = source.to_station.trim() || "—";
    const universityName = source.university_name.trim();
    return {
      sourceId: source.source_id,
      universityName: universityName.length > 0 ? universityName : source.source_id,
      studentLabel: source.student_label.trim() || "—",
      enabled: source.enabled,
      status: source.enabled ? "active" : "reserve",
      statusLabel: academicSourceStatusLabel(source.enabled),
      statusTone: source.enabled ? "ok" : "idle",
      route: `${from} ⇄ ${to}`,
      windowDays: days,
      windowLabel: `окно продаж: ${rzhdWindowDaysLabel(days)}`,
      carTypesLabel: carTypesLabel(source.car_types),
      maxPriceLabel: formatMaxPriceRub(source.max_price_rub),
    };
  });
}

// ---------------------------------------------------------------------------
// Статусы предложений РЖД (`rzhd_tickets`).
// ---------------------------------------------------------------------------

export type RzhdTicketTone = "ok" | "warn" | "primary" | "idle" | "danger";

const TICKET_STATUS_META: Readonly<Record<TicketStatus, { readonly label: string; readonly tone: RzhdTicketTone }>> = {
  watching: { label: "наблюдение", tone: "warn" },
  available: { label: "в продаже", tone: "ok" },
  booked: { label: "забронирован", tone: "primary" },
  expired: { label: "истёк", tone: "idle" },
  cancelled: { label: "отменён", tone: "danger" },
};

/** Подпись статуса предложения РЖД по коду DTO. */
export function ticketStatusLabel(status: string): string {
  const meta = TICKET_STATUS_META[status as TicketStatus];
  return meta === undefined ? status : meta.label;
}

/** Тон бейджа статуса предложения РЖД. */
export function ticketStatusTone(status: string): RzhdTicketTone {
  const meta = TICKET_STATUS_META[status as TicketStatus];
  return meta === undefined ? "idle" : meta.tone;
}

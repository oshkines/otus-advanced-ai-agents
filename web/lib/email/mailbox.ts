/**
 * Чистые хелперы мульти-ящичного UI (`/email`, CONTRACT.md задача Б).
 *
 * Почему отдельный модуль: компоненты в unit-тестах не рендерятся
 * (`.clinerules/agents/frontend.md` §4.2), поэтому вся логика фильтрации,
 * нормализации URL и сборки статусов ящиков живёт здесь и покрывается
 * `web/tests/mail-accounts.test.mjs` через `node --test`.
 *
 * Секреты: на вход приходят только DTO API. Значения паролей в DTO нет —
 * есть имя переменной окружения (`password_env_key`, CONTRACT.md §7 R-05),
 * и наружу хелперы отдают ровно `email` / `label` / имя переменной.
 */

import type {
  AiCategory,
  EmailStatus,
  MailAccountItem,
  MailAccountList,
  MailAccountSummary,
  MailFolder,
  MailFolderList,
} from "@/lib/api/types";

/** Значение `data-account` пункта «Все ящики» (CONTRACT.md §Б-2.3). */
export const ALL_ACCOUNTS_KEY = "all";

/** Шаблон бэкенда (`pattern="^[^@\s]+@[^@\s]+\.[^@\s]+$"`, CONTRACT.md §A-2). */
const ACCOUNT_EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** `max_length=254` из контракта параметра `account_email`. */
const ACCOUNT_EMAIL_MAX_LENGTH = 254;

/**
 * `account` из URL → адрес ящика в lower-case или `null` («Все ящики»).
 *
 * Контракт §Б-2.1: неизвестный/невалидный `account` игнорируется, страница не
 * падает. Валидация повторяет Pydantic-шаблон бэкенда (§A-2), чтобы мусор не
 * уходил в `GET /mail/folders?account_email=...` и не превращался в `422`.
 */
export function normalizeAccountParam(value: string | null | undefined): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const normalized = value.trim().toLowerCase();
  if (normalized.length === 0 || normalized.length > ACCOUNT_EMAIL_MAX_LENGTH) {
    return null;
  }
  return ACCOUNT_EMAIL_PATTERN.test(normalized) ? normalized : null;
}

/**
 * Кодирует значение query-параметра. `@` — допустимый символ query (RFC 3986,
 * `pchar`), поэтому оставляем его как есть: `/email?account=oshkines@mail.ru`
 * читается в адресной строке и в логах (CONTRACT.md §Б-2.1).
 */
function encodeQueryValue(value: string): string {
  return encodeURIComponent(value).replace(/%40/gi, "@");
}

/** Состояние фильтров `/email`, переносимое между ссылками-переключателями. */
export interface EmailHrefOptions {
  /** Ящик: значение `account`; `null`/мусор → «Все ящики» без параметра. */
  readonly account?: string | null;
  readonly status?: EmailStatus | null;
  readonly category?: AiCategory | null;
}

/**
 * Ссылка на `/email` с текущими фильтрами.
 *
 * `buildEmailHref()` → `/email`, `buildEmailHref({ account: "OSHkines@Mail.RU" })`
 * → `/email?account=oshkines@mail.ru` (CONTRACT.md §Б-2.1: нормализация в
 * lower-case, «Все ящики» — без параметра `account`).
 */
export function buildEmailHref(options: EmailHrefOptions = {}): string {
  const parts: string[] = [];
  const account = normalizeAccountParam(options.account ?? null);
  if (account !== null) {
    parts.push(`account=${encodeQueryValue(account)}`);
  }
  if (options.status !== undefined && options.status !== null) {
    parts.push(`status=${encodeQueryValue(options.status)}`);
  }
  if (options.category !== undefined && options.category !== null) {
    parts.push(`category=${encodeQueryValue(options.category)}`);
  }
  return parts.length === 0 ? "/email" : `/email?${parts.join("&")}`;
}

/** Подпись активного фильтра для подзаголовков карточек: адрес или «все ящики». */
export function accountFilterLabel(account: string | null | undefined): string {
  return normalizeAccountParam(account ?? null) ?? "все ящики";
}

/**
 * Бейдж ящика на плашке папки (CONTRACT.md §Б-3): `account_email`, а при его
 * отсутствии (старый API без `account_email`) — фолбэк `#<account_id>`.
 */
export function folderAccountBadge(
  folder: Pick<MailFolder, "account_id" | "account_email">,
): string {
  return normalizeAccountParam(folder.account_email ?? null) ?? `#${folder.account_id}`;
}

/**
 * Фильтр папок по ящику (CONTRACT.md §Б-5).
 *
 * - `account` не распознан → возвращаются все папки («Все ящики»);
 * - у папки есть `account_email` → сравнение нормализованных адресов;
 * - `account_email` отсутствует (старый API) → фолбэк по `account_id`,
 *   если он известен из `GET /mail/accounts`;
 * - принадлежность неизвестна совсем → папка **не скрывается** (лучше показать
 *   лишнюю строку, чем пустой список при деградации API).
 */
export function filterFoldersByAccount(
  folders: readonly MailFolder[],
  account: string | null | undefined,
  accountId: number | null = null,
): readonly MailFolder[] {
  const target = normalizeAccountParam(account ?? null);
  if (target === null) {
    return [...folders];
  }
  return folders.filter((folder) => {
    const email = normalizeAccountParam(folder.account_email ?? null);
    if (email !== null) {
      return email === target;
    }
    if (accountId !== null) {
      return folder.account_id === accountId;
    }
    return true;
  });
}

/** `account_id` ящика по адресу из `GET /mail/accounts` (для фолбэка фильтра папок). */
export function resolveAccountId(
  accounts: readonly MailAccountItem[],
  account: string | null | undefined,
): number | null {
  const target = normalizeAccountParam(account ?? null);
  if (target === null) {
    return null;
  }
  const match = accounts.find((item) => normalizeAccountParam(item.email) === target);
  return match === undefined ? null : match.id;
}

// ---------------------------------------------------------------------------
// Статусы почтовых ящиков для Bento-карточки (CONTRACT.md §Б-4).
// ---------------------------------------------------------------------------

/** Маркер статуса ящика: текст + `data-status` (цвет — не единственный носитель смысла). */
export type MailboxStatusKind = "active" | "skipped" | "unknown";

const STATUS_LABEL: Readonly<Record<MailboxStatusKind, string>> = {
  active: "активен",
  skipped: "пропущен",
  unknown: "статус неизвестен",
};

/** Тон оформления маркера (`ok` / `warn` / `idle`) — по нему компонент выбирает цвет. */
export function accountStatusTone(status: MailboxStatusKind): "ok" | "warn" | "idle" {
  switch (status) {
    case "active":
      return "ok";
    case "skipped":
      return "warn";
    case "unknown":
      return "idle";
  }
}

/** Одна строка блока статуса ящика. Секретов здесь нет по построению. */
export interface MailboxStatusRow {
  /** Ключ списка: адрес ящика или `account-<id>`, если адрес не пришёл. */
  readonly key: string;
  readonly accountId: number | null;
  readonly email: string | null;
  /** `label` из API, иначе адрес, иначе `ящик #<id>`. */
  readonly label: string;
  readonly status: MailboxStatusKind;
  readonly statusLabel: string;
  /** `null` — неизвестно (источник не отдаёт признак наличия секрета). */
  readonly hasCredentials: boolean | null;
  /** **Имя** переменной окружения с паролем, не значение (CONTRACT.md §7 R-05). */
  readonly passwordEnvKey: string | null;
  readonly foldersSynced: number;
  readonly lastSyncAt: string | null;
  readonly lastError: string | null;
}

/** Откуда взяты строки статусов — влияет на подзаголовок карточки и подсказку. */
export type MailboxSource = "accounts" | "summary" | "folders" | "none";

export interface MailboxStatuses {
  readonly source: MailboxSource;
  readonly rows: readonly MailboxStatusRow[];
}

export interface MailboxStatusInput {
  /** Ответ `GET /api/v1/mail/accounts` (приоритетный источник). */
  readonly accounts?: MailAccountList | null;
  /** `dashboard/summary.mail.by_account` — первый фолбэк. */
  readonly summary?: readonly MailAccountSummary[] | null;
  /** `GET /api/v1/mail/folders` — второй фолбэк (уникальные `account_email`). */
  readonly folders?: MailFolderList | null;
}

/** Подзаголовок карточки статусов: честно показывает, откуда взяты данные. */
export function mailboxSourceNote(source: MailboxSource): string {
  switch (source) {
    case "accounts":
      return "GET /api/v1/mail/accounts";
    case "summary":
      return "GET /api/v1/mail/accounts недоступен · сводка mail.by_account";
    case "folders":
      return "GET /api/v1/mail/accounts недоступен · группировка по папкам";
    case "none":
      return "GET /api/v1/mail/accounts недоступен · данных о ящиках нет";
  }
}

/** Строка статуса из `MailAccountItem` — единственный источник с `has_credentials`. */
function rowFromAccount(item: MailAccountItem): MailboxStatusRow {
  const email = normalizeAccountParam(item.email);
  const status: MailboxStatusKind = item.is_active ? "active" : "skipped";
  const label = item.label.trim();
  const envKey = typeof item.password_env_key === "string" ? item.password_env_key.trim() : "";
  return {
    key: email ?? `account-${item.id}`,
    accountId: item.id,
    email,
    label: label.length > 0 ? label : email ?? `ящик #${item.id}`,
    status,
    statusLabel: STATUS_LABEL[status],
    hasCredentials: typeof item.has_credentials === "boolean" ? item.has_credentials : null,
    passwordEnvKey: envKey.length > 0 ? envKey : null,
    foldersSynced:
      typeof item.folders_synced === "number" && Number.isFinite(item.folders_synced)
        ? item.folders_synced
        : 0,
    lastSyncAt: item.last_sync_at ?? null,
    lastError: item.last_error ?? null,
  };
}

/** Строка статуса из `MailAccountSummary` (сводка не знает про секреты и активность). */
function rowFromSummary(item: MailAccountSummary): MailboxStatusRow {
  const email = normalizeAccountParam(item.account_email);
  return {
    key: email ?? `account-${item.account_id}`,
    accountId: item.account_id,
    email,
    label: email ?? `ящик #${item.account_id}`,
    status: "unknown",
    statusLabel: STATUS_LABEL.unknown,
    hasCredentials: null,
    passwordEnvKey: null,
    foldersSynced:
      typeof item.folders_synced === "number" && Number.isFinite(item.folders_synced)
        ? item.folders_synced
        : 0,
    lastSyncAt: item.last_sync_at ?? null,
    lastError: null,
  };
}

/** Группировка папок в строки статусов: уникальные `account_email` либо `#<account_id>`. */
function rowsFromFolders(items: readonly MailFolder[]): readonly MailboxStatusRow[] {
  const accumulated = new Map<
    string,
    { readonly accountId: number; readonly email: string | null; folders: number }
  >();
  for (const folder of items) {
    const email = normalizeAccountParam(folder.account_email ?? null);
    const key = email ?? `account-${folder.account_id}`;
    const existing = accumulated.get(key);
    if (existing === undefined) {
      accumulated.set(key, { accountId: folder.account_id, email, folders: 1 });
    } else {
      existing.folders += 1;
    }
  }
  return [...accumulated.entries()].map(([key, value]) => ({
    key,
    accountId: value.accountId,
    email: value.email,
    label: value.email ?? `ящик #${value.accountId}`,
    status: "unknown" as const,
    statusLabel: STATUS_LABEL.unknown,
    hasCredentials: null,
    passwordEnvKey: null,
    foldersSynced: value.folders,
    lastSyncAt: null,
    lastError: null,
  }));
}

/**
 * Собирает статусы ящиков с грациозной деградацией (CONTRACT.md §Б-4):
 * `GET /mail/accounts` → `mail.by_account` → группировка по папкам → пусто.
 * Ни на одном шаге функция не бросает исключение: пустой вход даёт
 * `{ source: "none", rows: [] }`.
 */
export function buildMailboxStatuses(input: MailboxStatusInput = {}): MailboxStatuses {
  const accountItems = input.accounts?.items ?? [];
  if (accountItems.length > 0) {
    return { source: "accounts", rows: accountItems.map(rowFromAccount) };
  }
  const summaryItems = input.summary ?? [];
  if (summaryItems.length > 0) {
    return { source: "summary", rows: summaryItems.map(rowFromSummary) };
  }
  const folderRows = rowsFromFolders(input.folders?.items ?? []);
  if (folderRows.length > 0) {
    return { source: "folders", rows: folderRows };
  }
  return { source: "none", rows: [] };
}

/**
 * Уникальные адреса ящиков для переключателя фильтра: из `accounts`, затем из
 * сводки, затем из папок. Порядок — порядок появления (у `accounts` это
 * `ORDER BY id`, CONTRACT.md §A-2).
 */
export function collectAccountEmails(input: MailboxStatusInput = {}): readonly string[] {
  const emails: string[] = [];
  const push = (value: string | null | undefined): void => {
    const normalized = normalizeAccountParam(value ?? null);
    if (normalized !== null && !emails.includes(normalized)) {
      emails.push(normalized);
    }
  };
  for (const item of input.accounts?.items ?? []) {
    push(item.email);
  }
  for (const item of input.summary ?? []) {
    push(item.account_email);
  }
  for (const folder of input.folders?.items ?? []) {
    push(folder.account_email ?? null);
  }
  return emails;
}

/**
 * Добавляет в список переключателя активный из URL ящик, даже если API о нём
 * ещё не знает: иначе выбранный фильтр «исчезнет» из интерфейса.
 */
export function withActiveAccount(
  emails: readonly string[],
  active: string | null | undefined,
): readonly string[] {
  const normalized = normalizeAccountParam(active ?? null);
  if (normalized === null || emails.includes(normalized)) {
    return [...emails];
  }
  return [...emails, normalized];
}

/**
 * Предупреждение об отсутствии секрета: только **имя** переменной окружения.
 * Пароль не подставляется никогда — DTO его не содержит (CONTRACT.md §A-2),
 * а хелпер читает исключительно `passwordEnvKey`.
 */
export function credentialsWarning(row: MailboxStatusRow): string | null {
  if (row.hasCredentials !== false) {
    return null;
  }
  const envKey = row.passwordEnvKey ?? "password_env_key";
  return `нет учётных данных: проверьте ${envKey}`;
}

import Link from "next/link";
import type { ReactElement } from "react";

import { BentoCard } from "@/components/bento/BentoCard";
import { MailAccountFilter } from "@/components/email/MailAccountFilter";
import type {
  AiCategory,
  EmailStatus,
  MailAccountList,
  MailAccountSummary,
  MailFolderList,
} from "@/lib/api/types";
import { cn } from "@/lib/cn";
import {
  accountStatusTone,
  buildEmailHref,
  buildMailboxStatuses,
  credentialsWarning,
  mailboxSourceNote,
  type MailboxStatusRow,
} from "@/lib/email/mailbox";
import { formatTimestamp } from "@/lib/format";

const TONE_CLASS: Readonly<Record<"ok" | "warn" | "idle", string>> = {
  ok: "border-ok/50 bg-ok/10 text-ok",
  warn: "border-warn/50 bg-warn/10 text-warn",
  idle: "border-line bg-canvas/60 text-muted",
};

export interface MailAccountsCardProps {
  /** Ответ `GET /api/v1/mail/accounts`; `null` — ручка недоступна (404/503/сеть). */
  readonly accounts: MailAccountList | null;
  /** Готовая причина отказа `describeApiFailure(...)`; `null` — ручка ответила. */
  readonly accountsFailure: string | null;
  /** `dashboard/summary.mail.by_account` — первый фолбэк при отсутствии ручки. */
  readonly byAccount?: readonly MailAccountSummary[] | null;
  /** `GET /api/v1/mail/folders` — второй фолбэк (уникальные `account_email`). */
  readonly folders?: MailFolderList | null;
  /** Адреса для переключателя фильтра (уже с активным ящиком из URL). */
  readonly filterAccounts: readonly string[];
  /** Активный ящик из URL (`?account=<email>`), `null` — «Все ящики». */
  readonly activeAccount: string | null;
  readonly statusFilter?: EmailStatus | null;
  readonly categoryFilter?: AiCategory | null;
  readonly className?: string;
}

/**
 * Bento-карточка «Почтовые ящики» на `/email` (CONTRACT.md §Б-4).
 *
 * Внутри — переключатель фильтра (`email-account-filter`) и статусы ящиков из
 * `GET /api/v1/mail/accounts`: адрес, подпись, маркер активности (текст +
 * `data-status`), время синхронизации, число папок и предупреждение при
 * отсутствии секрета (только **имя** переменной окружения).
 *
 * Грациозная деградация: если ручка недоступна (404/503/сеть), карточка
 * показывает причину (`describeApiFailure`) и подсказку, что фильтр по ящику
 * продолжает работать по данным папок; строки статусов тогда собираются из
 * `mail.by_account` либо из `folders.items[].account_email`. Страница остаётся
 * `200`, остальные карточки живут.
 */
export function MailAccountsCard({
  accounts,
  accountsFailure,
  byAccount = null,
  folders = null,
  filterAccounts,
  activeAccount,
  statusFilter = null,
  categoryFilter = null,
  className,
}: MailAccountsCardProps): ReactElement {
  const statuses = buildMailboxStatuses({
    accounts,
    summary: byAccount,
    folders,
  });
  const accountsCount = accounts === null ? null : accounts.total;

  return (
    <BentoCard
      title="Почтовые ящики"
      subtitle={
        accountsCount === null
          ? mailboxSourceNote(statuses.source)
          : `${mailboxSourceNote(statuses.source)} · всего ${accountsCount}`
      }
      className={cn("col-span-12", className)}
      testId="email-accounts-card"
    >
      <MailAccountFilter
        accounts={filterAccounts}
        active={activeAccount}
        status={statusFilter}
        category={categoryFilter}
        className="mb-2"
      />

      {accountsFailure === null ? null : (
        <p
          data-testid="email-accounts-fallback"
          className="mb-2 rounded-control-sm border border-warn/40 bg-warn/10 p-2 text-xs text-warn"
        >
          {accountsFailure} Фильтр по ящику работает по данным папок: список ящиков
          собран из account_email в GET /api/v1/mail/folders.
        </p>
      )}

      {statuses.rows.length === 0 ? (
        <p className="text-sm text-muted">
          Список ящиков пуст: {mailboxSourceNote(statuses.source)}. Счётчики выше
          остаются общими по всем ящикам, фильтр по ящику — по данным папок.
        </p>
      ) : (
        <ul className="grid min-w-0 gap-1 sm:grid-cols-2 xl:grid-cols-3">
          {statuses.rows.map((row) => (
            <AccountRow key={row.key} row={row} />
          ))}
        </ul>
      )}

      <p className="mt-2 text-[10px] leading-4 text-muted">
        Пароли в UI не передаются: API отдаёт только имена переменных окружения
        (password_env_key) и признак has_credentials.
      </p>
    </BentoCard>
  );
}

/** Строка ящика: статус — текстом и `data-status`, цвет лишь дополняет. */
function AccountRow({ row }: { readonly row: MailboxStatusRow }): ReactElement {
  const tone = accountStatusTone(row.status);
  const warning = credentialsWarning(row);
  const title = row.email ?? row.label;
  return (
    <li
      data-testid="mail-account-row"
      data-account={row.email ?? title}
      data-status={row.status}
      className="min-w-0 rounded-control-sm border border-line/60 bg-canvas/60 px-2 py-1.5"
    >
      <div className="flex min-w-0 items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate font-mono text-[11px] text-ink" title={title}>
            {row.email ?? row.label}
          </p>
          {row.email === null || row.label === row.email ? null : (
            <p className="truncate text-[10px] text-muted" title={row.label}>
              {row.label}
            </p>
          )}
        </div>
        <span
          data-testid="mail-account-status"
          className={cn(
            "shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold",
            TONE_CLASS[tone],
          )}
        >
          {row.statusLabel}
        </span>
      </div>

      <p className="mt-1 truncate font-mono text-[10px] text-muted">
        папок: {row.foldersSynced} · синхронизация:{" "}
        {row.lastSyncAt === null ? "—" : formatTimestamp(row.lastSyncAt)}
      </p>

      {warning === null ? null : (
        <p data-testid="mail-account-credentials-warning" className="mt-1 text-[11px] text-danger">
          {warning}
        </p>
      )}

      {row.lastError === null ? null : (
        <p className="mt-1 line-clamp-2 text-[10px] text-warn" title={row.lastError}>
          ошибка синхронизации: {row.lastError}
        </p>
      )}

      {row.email === null ? null : (
        <Link
          href={buildEmailHref({ account: row.email })}
          className="mt-1 inline-block max-w-full truncate font-mono text-[10px] text-primary underline-offset-2 hover:underline"
        >
          фильтр: {row.email}
        </Link>
      )}
    </li>
  );
}

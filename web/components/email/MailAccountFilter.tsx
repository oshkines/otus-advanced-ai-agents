import Link from "next/link";
import type { ReactElement } from "react";

import type { AiCategory, EmailStatus } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import { ALL_ACCOUNTS_KEY, buildEmailHref } from "@/lib/email/mailbox";

export interface MailAccountFilterProps {
  /** Адреса ящиков для пунктов переключателя (без «Все ящики»). */
  readonly accounts: readonly string[];
  /** Активный ящик из URL (`?account=<email>`); `null` — «Все ящики». */
  readonly active: string | null;
  /** Текущий фильтр ленты — переносится в ссылки, чтобы не терялся при смене ящика. */
  readonly status?: EmailStatus | null;
  readonly category?: AiCategory | null;
  readonly className?: string;
}

const ITEM_BASE = "rounded-full border px-2 py-0.5 font-mono text-[11px] transition-colors";
const ITEM_IDLE = "border-line bg-canvas/60 text-muted hover:border-primary/50 hover:text-ink";
const ITEM_ACTIVE = "border-primary/60 bg-primary/15 font-semibold text-primary";

/**
 * Переключатель почтового ящика на `/email` (CONTRACT.md §Б-2).
 *
 * Состояние — только URL (CONTRACT.md §7 R-03): «Все ящики» ведёт на `/email`
 * без параметра `account`, конкретный ящик — на `/email?account=<email>`.
 * Ссылки, а не кнопки: работают при SSR, индексируются и открываются в новой
 * вкладке; активный пункт помечен `aria-current="page"`, а не только цветом.
 */
export function MailAccountFilter({
  accounts,
  active,
  status = null,
  category = null,
  className,
}: MailAccountFilterProps): ReactElement {
  const allCurrent = active === null;
  return (
    <nav
      data-testid="email-account-filter"
      aria-label="Фильтр по почтовому ящику"
      className={cn("flex min-w-0 flex-wrap items-center gap-1", className)}
    >
      <Link
        href={buildEmailHref({ status, category })}
        data-account={ALL_ACCOUNTS_KEY}
        aria-current={allCurrent ? "page" : undefined}
        className={cn(ITEM_BASE, allCurrent ? ITEM_ACTIVE : ITEM_IDLE)}
      >
        Все ящики
      </Link>
      {accounts.map((email) => {
        const current = active === email;
        return (
          <Link
            key={email}
            href={buildEmailHref({ account: email, status, category })}
            data-account={email}
            aria-current={current ? "page" : undefined}
            title={`только ящик ${email}`}
            className={cn(ITEM_BASE, "max-w-full truncate", current ? ITEM_ACTIVE : ITEM_IDLE)}
          >
            {email}
          </Link>
        );
      })}
    </nav>
  );
}

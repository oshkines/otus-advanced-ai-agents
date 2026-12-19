import type { ReactElement } from "react";

import { BentoCard } from "@/components/bento/BentoCard";
import { RuleActiveToggle } from "@/components/rzhd/RuleActiveToggle";
import { cn } from "@/lib/cn";
import { formatTimestamp } from "@/lib/format";
import type { RzhdRuleView, RzhdWindowTone } from "@/lib/rzhd/rules";

const TONE_BADGE: Readonly<Record<RzhdWindowTone, string>> = {
  ok: "border-ok/50 bg-ok/10 text-ok",
  warn: "border-warn/50 bg-warn/10 text-warn",
  primary: "border-primary/50 bg-primary/10 text-primary",
  idle: "border-line bg-canvas/60 text-muted",
};

export interface WatchRulesCardProps {
  /** Правила из `GET /api/v1/rzhd/rules`; `null` — ручка недоступна (offline/503). */
  readonly rules: readonly RzhdRuleView[] | null;
  readonly total: number | null;
  /** Готовая причина отказа `describeApiFailure(...)`; `null` — ручка ответила. */
  readonly failure: string | null;
  readonly className?: string;
}

/**
 * Карточка «Правила наблюдения» (`GET /api/v1/rzhd/rules`).
 *
 * Для каждого правила выводит маршрут `from_station -> to_station`,
 * `student_label`, целевую дату, дату открытия продаж (`target_date - 90 дней`),
 * бейдж статуса окна (`waiting_window` / `pre_open_burst` / `active_watch` /
 * `expired`) и переключатель активности (`PATCH /api/v1/rzhd/rules/{id}`).
 *
 * Грациозная деградация: при недоступном API карточка показывает причину и
 * подсказку, страница остаётся `200`.
 */
export function WatchRulesCard({
  rules,
  total,
  failure,
  className,
}: WatchRulesCardProps): ReactElement {
  const items = rules ?? [];
  const subtitle =
    failure === null
      ? `GET /api/v1/rzhd/rules · ${total ?? items.length} · окно 90 дней`
      : "GET /api/v1/rzhd/rules недоступен";

  return (
    <BentoCard
      title="Правила наблюдения"
      subtitle={subtitle}
      className={cn("col-span-12", className)}
      testId="rzhd-rules-card"
    >
      {failure === null ? null : (
        <p
          data-testid="rzhd-rules-fallback"
          className="mb-2 break-words rounded-control-sm border border-warn/40 bg-warn/10 p-2 text-xs text-warn"
        >
          {failure} Правила из rzhd_watch_rules появятся, когда FastAPI и PostgreSQL будут
          доступны.
        </p>
      )}

      {failure !== null ? null : items.length === 0 ? (
        <p className="break-words text-sm text-muted">
          Правил пока нет: добавьте целевую дату формой справа или включите
          academic_calendar_watcher в config/orchestrator.json.
        </p>
      ) : (
        <ul className="divide-y divide-line/70">
          {items.map((rule) => (
            <li
              key={rule.id}
              data-testid="rzhd-rule-row"
              data-rule-id={rule.id}
              data-window-status={rule.windowStatus}
              data-active={rule.isActive ? "true" : "false"}
              className={cn(
                "flex min-w-0 flex-col gap-2 py-3 lg:flex-row lg:items-start lg:justify-between",
                rule.isActive ? null : "opacity-70",
              )}
            >
              <div className="min-w-0 flex-1">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <p className="min-w-0 break-words text-sm font-medium text-ink">{rule.route}</p>
                  <span
                    data-testid="rzhd-rule-window-status"
                    data-status={rule.windowStatus}
                    title={rule.windowStatusHint}
                    className={cn(
                      "inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-semibold",
                      TONE_BADGE[rule.windowTone],
                    )}
                  >
                    <span
                      aria-hidden="true"
                      className="size-1.5 shrink-0 rounded-full bg-current"
                    />
                    {rule.windowStatusLabel}
                  </span>
                  <span
                    data-testid="rzhd-rule-active-state"
                    className={cn(
                      "shrink-0 font-mono text-[10px]",
                      rule.isActive ? "text-ok" : "text-muted",
                    )}
                  >
                    {rule.activeLabel}
                  </span>
                </div>

                <p className="mt-1 break-words text-[11px] text-muted">
                  пассажир: <span className="text-ink">{rule.studentLabel}</span>
                  {rule.universityName.length === 0 ? null : (
                    <>
                      {" "}
                      · вуз: <span className="text-ink">{rule.universityName}</span>
                    </>
                  )}
                  {rule.academicPeriod === null ||
                  rule.academicPeriod.trim().length === 0 ? null : (
                    <>
                      {" "}
                      · период: <span className="text-ink">{rule.academicPeriod}</span>
                    </>
                  )}
                </p>

                <div className="mt-1 flex min-w-0 flex-wrap gap-x-3 gap-y-0.5 font-mono text-[11px] text-muted">
                  <span>
                    целевая дата: <span className="text-ink">{rule.targetDateLabel}</span>
                  </span>
                  <span>
                    продажа с: <span className="text-ink">{rule.salesOpenDateLabel}</span>
                  </span>
                  <span>({rule.daysUntilOpenLabel})</span>
                </div>

                <p className="mt-0.5 break-words font-mono text-[10px] text-muted">
                  вагоны: {rule.carTypesLabel} · лимит: {rule.maxPriceLabel}
                  {rule.lastCheckedAt === null
                    ? null
                    : ` · проверено: ${formatTimestamp(rule.lastCheckedAt)}`}
                </p>
              </div>

              <RuleActiveToggle ruleId={rule.id} isActive={rule.isActive} />
            </li>
          ))}
        </ul>
      )}

      <p className="mt-2 break-words text-[10px] leading-4 text-muted">
        Окно продаж: sales_open_date = target_date − 90 дней; статусы waiting_window (больше
        3 дн.), pre_open_burst (1–3 дн.), active_watch (продажа открыта), expired (поездка
        прошла).
      </p>
    </BentoCard>
  );
}


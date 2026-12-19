import type { ReactElement } from "react";

import { BentoCard } from "@/components/bento/BentoCard";
import { cn } from "@/lib/cn";
import { rzhdWindowDaysLabel, type AcademicSourceView } from "@/lib/rzhd/rules";

const STATUS_TONE: Readonly<Record<AcademicSourceView["statusTone"], string>> = {
  ok: "border-ok/50 bg-ok/10 text-ok",
  idle: "border-line bg-canvas/60 text-muted",
};

const DOT_TONE: Readonly<Record<AcademicSourceView["statusTone"], string>> = {
  ok: "bg-ok",
  idle: "bg-idle",
};

/** Плечи маршрута из источников; при пустом конфиге — базовое плечо проекта. */
function routesSummary(sources: readonly AcademicSourceView[]): string {
  const routes = [...new Set(sources.map((source) => source.route))];
  return routes.length === 0 ? "Санкт-Петербург ⇄ Елец" : routes.join(" · ");
}

export interface AcademicSourcesCardProps {
  readonly sources: readonly AcademicSourceView[];
  readonly className?: string;
}

/**
 * Карточка «Учебные графики вузов» (`CONTRACT-RZHD.md` §3).
 *
 * Показывает статусы источников из `config/orchestrator.json`
 * (`workers[rzhd_watcher].academic_sources`): СПбАУ — активен, СПбПУ Петра
 * Великого — резерв для следующего года (`enabled: false`), а также правила
 * плеч маршрута и окно продаж 90 календарных дней.
 */
export function AcademicSourcesCard({
  sources,
  className,
}: AcademicSourcesCardProps): ReactElement {
  const windowDays = sources[0]?.windowDays ?? 90;

  return (
    <BentoCard
      title="Учебные графики вузов"
      subtitle="config/orchestrator.json · workers.rzhd_watcher.academic_sources"
      className={cn("col-span-12 md:col-span-7", className)}
      testId="rzhd-sources-card"
    >
      {sources.length === 0 ? (
        <p className="break-words text-sm text-muted">
          Источники учебных графиков не заданы: добавьте вузы в
          workers[rzhd_watcher].academic_sources в config/orchestrator.json.
        </p>
      ) : (
        <ul className="grid min-w-0 gap-2 sm:grid-cols-2">
          {sources.map((source) => (
            <li
              key={source.sourceId}
              data-testid="rzhd-source-row"
              data-source-id={source.sourceId}
              data-status={source.status}
              className="min-w-0 rounded-control-sm border border-line/60 bg-canvas/60 p-2"
            >
              <div className="flex min-w-0 items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="break-words text-sm font-medium text-ink">
                    {source.universityName}
                  </p>
                  <p className="mt-0.5 break-words text-[11px] text-muted">{source.studentLabel}</p>
                </div>
                <span
                  data-testid="rzhd-source-status"
                  className={cn(
                    "inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-semibold",
                    STATUS_TONE[source.statusTone],
                  )}
                >
                  <span
                    aria-hidden="true"
                    className={cn("size-1.5 shrink-0 rounded-full", DOT_TONE[source.statusTone])}
                  />
                  <span className="max-w-40 break-words">{source.statusLabel}</span>
                </span>
              </div>
              <p className="mt-1 break-words font-mono text-[10px] text-muted">
                {source.sourceId} · {source.route}
              </p>
              <p className="mt-1 break-words text-[11px] text-ink">{source.windowLabel}</p>
              <p className="mt-0.5 break-words font-mono text-[10px] text-muted">
                вагоны: {source.carTypesLabel} · лимит: {source.maxPriceLabel}
              </p>
            </li>
          ))}
        </ul>
      )}

      <p className="mt-2 break-words text-[10px] leading-4 text-muted">
        Правила плеч маршрута: {routesSummary(sources)} · окно{" "}
        {rzhdWindowDaysLabel(windowDays)} (продажа открывается за 90 дней до целевой даты).
      </p>
    </BentoCard>
  );
}

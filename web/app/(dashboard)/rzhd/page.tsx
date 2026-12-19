import type { ReactElement } from "react";

import { BentoCard } from "@/components/bento/BentoCard";
import { BentoGrid } from "@/components/bento/BentoGrid";
import { Metric } from "@/components/bento/Metric";
import { SectionHeader } from "@/components/layout/SectionHeader";
import { AcademicSourcesCard } from "@/components/rzhd/AcademicSourcesCard";
import { NewRuleForm } from "@/components/rzhd/NewRuleForm";
import { NewTicketForm } from "@/components/rzhd/NewTicketForm";
import { TicketOffersCard } from "@/components/rzhd/TicketOffersCard";
import { WatchRulesCard } from "@/components/rzhd/WatchRulesCard";
import { ApiStatusBadge } from "@/components/states/ApiStatusBadge";
import {
  describeApiFailure,
  fetchRzhdRules,
  fetchRzhdTickets,
  getApiBaseUrl,
} from "@/lib/api/client";
import { formatNumber } from "@/lib/format";
import { MOCK_TRAIN_OFFERS } from "@/lib/mock/rzhd";
import { findSection } from "@/lib/orchestrator/derive";
import { loadDashboardSnapshot } from "@/lib/orchestrator/snapshot";
import {
  buildAcademicSourceViews,
  buildRzhdRuleView,
  summarizeRzhdRules,
} from "@/lib/rzhd/rules";

export const dynamic = "force-dynamic";

function argValue(args: readonly string[], flag: string): string | null {
  const index = args.indexOf(flag);
  if (index === -1) {
    return null;
  }
  const value: string | undefined = args[index + 1];
  return value ?? null;
}

/**
 * Канал «РЖД»: учебные графики вузов (СПбАУ, задел под СПбПУ), правила
 * 90-дневного окна продаж (`/api/v1/rzhd/rules`) и найденные предложения
 * (`/api/v1/rzhd/tickets`), CONTRACT-RZHD.md §6.
 *
 * Живые данные — `GET/POST/PATCH /api/v1/rzhd/rules` и
 * `GET/POST /api/v1/rzhd/tickets`. При недоступном API каждая карточка
 * показывает graceful fallback (MOCK-рейсы, причина отказа), статус
 * `API offline / fallback`, страница остаётся `200`.
 */
export default async function RzhdPage(): Promise<ReactElement> {
  const [snapshot, rulesResult, ticketsResult] = await Promise.all([
    loadDashboardSnapshot(),
    fetchRzhdRules(),
    fetchRzhdTickets({ limit: 50 }),
  ]);

  const section = findSection(snapshot.nav, "rzhd");

  const worker = section?.workers[0] ?? null;
  const args = worker?.args ?? [];
  const from = argValue(args, "--from");
  const to = argValue(args, "--to");
  const carTypes = argValue(args, "--car-types");
  const purpose = argValue(args, "--purpose");

  /* Учебные графики вузов — из config/orchestrator.json (`academic_sources`). */
  const sources = buildAcademicSourceViews(worker?.academic_sources ?? []);

  /* Правила 90-дневного окна: DTO → view-модели + сводка по статусам. */
  const rulesRaw = rulesResult.ok ? rulesResult.data.items : [];
  const rules = rulesResult.ok ? rulesRaw.map(buildRzhdRuleView) : null;
  const summary = summarizeRzhdRules(rulesRaw);
  const rulesFailure = rulesResult.ok ? null : describeApiFailure(rulesResult.error);

  /* Найденные предложения: при отказе API — MOCK-рейсы в карточке. */
  const tickets = ticketsResult.ok ? ticketsResult.data.items : null;
  const ticketsTotal = ticketsResult.ok ? ticketsResult.data.total : MOCK_TRAIN_OFFERS.length;
  const ticketsFailure = ticketsResult.ok ? null : describeApiFailure(ticketsResult.error);

  const liveTickets = ticketsResult.ok ? ticketsResult.data.items : [];
  const totalSeats = ticketsResult.ok
    ? liveTickets.reduce((sum, ticket) => sum + ticket.seats_available, 0)
    : MOCK_TRAIN_OFFERS.reduce((sum, offer) => sum + offer.seats, 0);
  const prices = ticketsResult.ok
    ? liveTickets
        .map((ticket) => ticket.price_rub)
        .filter((price): price is number => price !== null)
    : MOCK_TRAIN_OFFERS.map((offer) => offer.priceRub);
  const minPrice = prices.length === 0 ? null : Math.min(...prices);

  const online = rulesResult.ok && ticketsResult.ok;
  const apiDetail = online
    ? `${getApiBaseUrl()} · ${rulesResult.latencyMs} мс · правил: ${rulesResult.data.total} · предложений: ${ticketsResult.data.total}`
    : rulesResult.ok
      ? `GET /api/v1/rzhd/tickets: ${ticketsFailure ?? "нет ответа"}`
      : rulesFailure ?? "FastAPI недоступен";

  return (
    <>
      <SectionHeader
        section={section}
        generatedAtIso={snapshot.generatedAtIso}
        title="РЖД"
        description="Учебные графики вузов, правила 90-дневного окна продаж и найденные билеты на плечо Санкт-Петербург ⇄ Елец"
        banner={<ApiStatusBadge online={online} detail={apiDetail} />}
      />

      <BentoGrid>
        <AcademicSourcesCard sources={sources} />

        <BentoCard
          title="Правила РЖД"
          subtitle={
            rulesResult.ok ? "GET /api/v1/rzhd/rules · окно 90 дней" : "fallback: правила недоступны"
          }
          className="col-span-12 md:col-span-5"
          testId="rzhd-rules-summary-card"
        >
          <Metric
            label="Всего правил"
            value={rulesResult.ok ? formatNumber(summary.total) : "—"}
            mono
          />
          <Metric
            label="Активных"
            value={rulesResult.ok ? formatNumber(summary.active) : "—"}
            tone="ok"
            mono
          />
          <Metric
            label="Ожидают окно"
            value={rulesResult.ok ? formatNumber(summary.waitingWindow) : "—"}
            mono
          />
          <Metric
            label="Скоро открытие"
            value={rulesResult.ok ? formatNumber(summary.preOpenBurst) : "—"}
            tone="warn"
            mono
          />
          <Metric
            label="Продажа открыта"
            value={rulesResult.ok ? formatNumber(summary.activeWatch) : "—"}
            tone="ok"
            mono
          />
          <Metric
            label="Ближайшее открытие продаж"
            value={rulesResult.ok ? summary.nearestSalesOpenDateLabel : "—"}
            mono
          />
        </BentoCard>

        <WatchRulesCard
          rules={rules}
          total={rulesResult.ok ? rulesResult.data.total : null}
          failure={rulesFailure}
          className="col-span-12 lg:col-span-8"
        />

        <BentoCard
          title="Новое правило"
          subtitle="POST /api/v1/rzhd/rules"
          className="col-span-12 lg:col-span-4"
          testId="rzhd-new-rule-card"
        >
          <NewRuleForm />
        </BentoCard>

        <BentoCard
          title="Параметры мониторинга"
          subtitle={worker?.id ?? "rzhd_watcher"}
          className="col-span-12 md:col-span-6 lg:col-span-4"
          testId="rzhd-params-card"
        >
          <Metric label="Направление" value={`${from ?? "—"} → ${to ?? "—"}`} mono />
          <Metric label="Типы вагонов" value={carTypes ?? "—"} mono />
          <Metric label="Повод" value={purpose ?? "—"} mono />
          <Metric label="Cron" value={worker?.schedule ?? "—"} mono />
        </BentoCard>

        <BentoCard
          title="Рейсов в мониторинге"
          className="col-span-6 md:col-span-4 lg:col-span-4"
          testId="rzhd-offers-card"
        >
          <p className="text-3xl font-semibold">{formatNumber(ticketsTotal)}</p>
          <p className="mt-1 text-xs text-muted">
            {ticketsResult.ok ? "GET /api/v1/rzhd/tickets" : "MOCK fallback"}
          </p>
        </BentoCard>

        <BentoCard
          title="Свободных мест"
          className="col-span-6 md:col-span-4 lg:col-span-4"
          testId="rzhd-seats-card"
        >
          <p className="text-3xl font-semibold text-ok">{formatNumber(totalSeats)}</p>
          <p className="mt-1 text-xs text-muted">суммарно по всем типам вагонов</p>
        </BentoCard>

        <BentoCard
          title="Минимальная цена"
          className="col-span-12 md:col-span-4 lg:col-span-4"
          testId="rzhd-price-card"
        >
          <p className="text-3xl font-semibold">
            {minPrice === null ? "—" : `${formatNumber(minPrice)} ₽`}
          </p>
          <p className="mt-1 text-xs text-muted">самый дешёвый вариант из БД</p>
        </BentoCard>

        <TicketOffersCard
          tickets={tickets}
          total={ticketsResult.ok ? ticketsResult.data.total : null}
          failure={ticketsFailure}
          className="col-span-12 lg:col-span-8"
        />

        <BentoCard
          title="Новый рейс"
          subtitle="POST /api/v1/rzhd/tickets"
          className="col-span-12 lg:col-span-4"
          testId="rzhd-create-card"
        >
          <NewTicketForm />
        </BentoCard>
      </BentoGrid>
    </>
  );
}

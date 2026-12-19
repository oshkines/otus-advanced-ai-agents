import type { ReactElement } from "react";

import { BentoCard } from "@/components/bento/BentoCard";
import type { RzhdTicket } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import { MOCK_TRAIN_OFFERS, type MockTrainOffer } from "@/lib/mock/rzhd";
import {
  carTypeLabel,
  formatIsoDateRu,
  formatRub,
  ticketStatusLabel,
  ticketStatusTone,
  type RzhdTicketTone,
} from "@/lib/rzhd/rules";

const TICKET_TONE_CLASS: Readonly<Record<RzhdTicketTone, string>> = {
  ok: "border-ok/50 bg-ok/10 text-ok",
  warn: "border-warn/50 bg-warn/10 text-warn",
  primary: "border-primary/50 bg-primary/10 text-primary",
  idle: "border-line bg-canvas/60 text-muted",
  danger: "border-danger/50 bg-danger/10 text-danger",
};

const TREND_LABEL: Readonly<Record<MockTrainOffer["trend"], string>> = {
  up: "цена растёт",
  down: "цена падает",
  flat: "цена стабильна",
};

const TREND_TONE: Readonly<Record<MockTrainOffer["trend"], string>> = {
  up: "text-danger",
  down: "text-ok",
  flat: "text-muted",
};

export interface TicketOffersCardProps {
  /** Предложения из `GET /api/v1/rzhd/tickets`; `null` — ручка недоступна (offline/503). */
  readonly tickets: readonly RzhdTicket[] | null;
  readonly total: number | null;
  /** Готовая причина отказа `describeApiFailure(...)`; `null` — ручка ответила. */
  readonly failure: string | null;
  readonly className?: string;
}

/** Строка предложения из PostgreSQL: поезд, дата, вагон, места и цена. */
function TicketRow({ ticket }: { readonly ticket: RzhdTicket }): ReactElement {
  const tone = ticketStatusTone(ticket.status);
  const train = ticket.train_number.trim().length > 0 ? ticket.train_number : "поезд ?";
  return (
    <li
      data-testid="rzhd-ticket-row"
      data-ticket-id={ticket.id}
      data-status={ticket.status}
      className="flex min-w-0 flex-col gap-2 py-3 lg:flex-row lg:items-start lg:justify-between"
    >
      <div className="min-w-0 flex-1">
        <p className="break-words text-sm font-medium text-ink">
          {train} · {ticket.direction_from} → {ticket.direction_to}
        </p>
        <div className="mt-1 flex min-w-0 flex-wrap gap-x-3 gap-y-0.5 font-mono text-[11px] text-muted">
          <span>
            отправление: <span className="text-ink">{formatIsoDateRu(ticket.travel_date)}</span>
          </span>
          <span>
            прибытие: <span className="text-ink">—</span>
          </span>
          <span>{carTypeLabel(ticket.car_type)}</span>
        </div>
        {ticket.booking_url === null ? null : (
          <a
            href={ticket.booking_url}
            target="_blank"
            rel="noreferrer"
            className="mt-1 inline-block max-w-full truncate font-mono text-[11px] text-primary underline-offset-2 hover:underline"
          >
            {ticket.booking_url}
          </a>
        )}
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-3">
        <span className="text-xs text-muted">
          мест: <span className="font-mono text-ink">{ticket.seats_available}</span>
        </span>
        <span className="font-mono text-sm text-ink">{formatRub(ticket.price_rub)}</span>
        <span
          data-testid="rzhd-ticket-status"
          className={cn(
            "rounded-full border px-2 py-0.5 text-[10px] font-semibold",
            TICKET_TONE_CLASS[tone],
          )}
        >
          {ticketStatusLabel(ticket.status)}
        </span>
      </div>
    </li>
  );
}

/** Строка MOCK-рейса при недоступном FastAPI (graceful offline-состояние). */
function MockTicketRow({ offer }: { readonly offer: MockTrainOffer }): ReactElement {
  return (
    <li className="flex min-w-0 flex-col gap-2 py-3 lg:flex-row lg:items-center lg:justify-between">
      <div className="min-w-0">
        <p className="break-words text-sm font-medium text-ink">{offer.route}</p>
        <p className="mt-0.5 break-words font-mono text-[11px] text-muted">
          {offer.date} · {offer.train} · {carTypeLabel(offer.carType)}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-4">
        <span className="text-xs text-muted">
          мест: <span className="font-mono text-ink">{offer.seats}</span>
        </span>
        <span className="font-mono text-sm text-ink">{formatRub(offer.priceRub)}</span>
        <span className={cn("text-[11px] font-semibold", TREND_TONE[offer.trend])}>
          {TREND_LABEL[offer.trend]}
        </span>
      </div>
    </li>
  );
}

/**
 * Блок «Найденные предложения» (`GET /api/v1/rzhd/tickets`).
 *
 * Живой режим: поезда, дата отправления, тип вагона, места, цена и статус из
 * PostgreSQL. Пустая таблица и недоступный API — отдельные graceful-состояния
 * (офлайн показывает MOCK-рейсы и причину отказа), страница остаётся `200`.
 *
 * DTO `RzhdTicket` не содержит времени отправления/прибытия — в строке честно
 * выводится дата поездки и прочерк, точное время доступно по ссылке на покупку.
 */
export function TicketOffersCard({
  tickets,
  total,
  failure,
  className,
}: TicketOffersCardProps): ReactElement {
  const items = tickets ?? [];
  const subtitle =
    tickets === null
      ? "MOCK fallback · GET /api/v1/rzhd/tickets"
      : `${items.length} из ${total ?? items.length} · GET /api/v1/rzhd/tickets · PostgreSQL`;

  return (
    <BentoCard
      title="Найденные предложения"
      subtitle={subtitle}
      className={cn("col-span-12", className)}
      testId="rzhd-tickets-card"
    >
      {tickets !== null ? (
        items.length === 0 ? (
          <p data-testid="rzhd-tickets-empty" className="break-words text-sm text-muted">
            В таблице rzhd_tickets пока нет записей: предложения появятся после запуска
            rzhd_watcher или добавьте рейс формой.
          </p>
        ) : (
          <ul className="divide-y divide-line/70">
            {items.map((ticket) => (
              <TicketRow key={ticket.id} ticket={ticket} />
            ))}
          </ul>
        )
      ) : (
        <>
          <p
            data-testid="rzhd-tickets-fallback"
            className="mb-2 break-words rounded-control-sm border border-warn/40 bg-warn/10 p-2 text-xs text-warn"
          >
            {failure ?? "FastAPI недоступен"} Показаны MOCK-рейсы: список предложений
            появится, когда FastAPI и PostgreSQL будут доступны.
          </p>
          <ul className="divide-y divide-line/70">
            {MOCK_TRAIN_OFFERS.map((offer) => (
              <MockTicketRow key={offer.id} offer={offer} />
            ))}
          </ul>
        </>
      )}

      <p className="mt-2 break-words text-[10px] leading-4 text-muted">
        Время отправления/прибытия не входит в DTO GET /api/v1/rzhd/tickets: показана дата
        поездки (travel_date), точное время — по ссылке на покупку.
      </p>
    </BentoCard>
  );
}

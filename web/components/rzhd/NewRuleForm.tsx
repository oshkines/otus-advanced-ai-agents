"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent, type ReactElement } from "react";

import { Pressable } from "@/components/ui/Pressable";
import { createRzhdRule, describeApiFailure } from "@/lib/api/client";
import type { CarType, RzhdCreateRuleRequest } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import { formatIsoDateRu, rzhdWindowStatusLabel } from "@/lib/rzhd/rules";

const INPUT_CLASS =
  "mt-1 w-full rounded-control border border-border bg-surface px-2.5 py-1.5 text-sm text-ink " +
  "placeholder:text-idle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 " +
  "disabled:cursor-progress disabled:opacity-60";

/** Варианты селекта «Тип вагона»: `all` → `platzkart, coupe` (дефолт формы, без СВ). */
const CAR_TYPE_OPTIONS: ReadonlyArray<{
  readonly value: "all" | CarType;
  readonly label: string;
}> = [
  { value: "all", label: "Плацкарт, Купе" },
  { value: "coupe", label: "Купе" },
  { value: "platzkart", label: "Плацкарт" },
  { value: "sv", label: "СВ" },
  { value: "sitting", label: "Сидячий" },
  { value: "luxury", label: "Люкс" },
];

/** Дефолт формы: нижние полки есть только в плацкарте и купе (СВ не выбираем). */
const DEFAULT_CAR_TYPES: readonly CarType[] = ["platzkart", "coupe"];

type FormStatus = "idle" | "pending" | "success" | "error";

/** Число из поля ввода: пусто/мусор → `null` (поле не отправляется). */
function parseNumber(raw: string): number | null {
  const normalized = raw.trim().replace(",", ".");
  if (normalized.length === 0) {
    return null;
  }
  const value = Number.parseFloat(normalized);
  return Number.isFinite(value) ? value : null;
}

/**
 * `POST /api/v1/rzhd/rules` — ручное добавление целевой даты поездки.
 *
 * Бэкенд делает UPSERT по `(source_id, from_station, to_station, target_date)`:
 * повторная отправка той же даты обновляет параметры, а не плодит дубли.
 * Окно продажи (`sales_open_date = target_date - 90 дней`) считает сервер.
 */
export function NewRuleForm(): ReactElement {
  const router = useRouter();
  const [from, setFrom] = useState("Санкт-Петербург");
  const [to, setTo] = useState("Елец");
  const [targetDate, setTargetDate] = useState("");
  const [carType, setCarType] = useState<"all" | CarType>("all");
  const [maxPrice, setMaxPrice] = useState("");
  const [status, setStatus] = useState<FormStatus>("idle");
  const [message, setMessage] = useState<string | null>(null);

  const isPending = status === "pending";

  async function handleSubmit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    const trimmedFrom = from.trim();
    const trimmedTo = to.trim();
    if (trimmedFrom.length === 0 || trimmedTo.length === 0) {
      setStatus("error");
      setMessage("Укажите маршрут: станции отправления и назначения.");
      return;
    }
    if (trimmedFrom.toLowerCase() === trimmedTo.toLowerCase()) {
      setStatus("error");
      setMessage("Станции отправления и назначения должны различаться.");
      return;
    }
    if (targetDate.trim().length === 0) {
      setStatus("error");
      setMessage("Укажите целевую дату поездки.");
      return;
    }

    setStatus("pending");
    setMessage(null);

    const priceValue = parseNumber(maxPrice);
    const carTypes: readonly CarType[] = carType === "all" ? DEFAULT_CAR_TYPES : [carType];
    const payload: RzhdCreateRuleRequest = {
      source_id: "manual",
      student_label: "Вручную",
      from_station: trimmedFrom,
      to_station: trimmedTo,
      target_date: targetDate,
      car_types: carTypes,
      ...(priceValue !== null && priceValue >= 0 ? { max_price_rub: priceValue } : {}),
    };

    const response = await createRzhdRule(payload);
    if (!response.ok) {
      setStatus("error");
      setMessage(describeApiFailure(response.error));
      return;
    }

    const rule = response.data;
    setStatus("success");
    setMessage(
      `Правило #${rule.id}: ${rule.from_station} → ${rule.to_station}, ${formatIsoDateRu(
        rule.target_date,
      )}; продажа с ${formatIsoDateRu(rule.sales_open_date)} (${rzhdWindowStatusLabel(
        rule.window_status,
      )}).`,
    );
    setTargetDate("");
    setMaxPrice("");
    router.refresh();
  }

  return (
    <form
      data-testid="new-rule-form"
      data-state={status}
      noValidate
      onSubmit={handleSubmit}
      className="mt-2 min-w-0 rounded-bento border border-border bg-canvas/60 p-3"
    >
      <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-muted">
        POST /api/v1/rzhd/rules
      </p>

      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        <div className="min-w-0">
          <label htmlFor="new-rule-from" className="block text-[11px] leading-4 text-muted">
            Откуда
          </label>
          <input
            id="new-rule-from"
            data-testid="new-rule-from"
            type="text"
            value={from}
            disabled={isPending}
            onChange={(event) => setFrom(event.target.value)}
            className={INPUT_CLASS}
          />
        </div>
        <div className="min-w-0">
          <label htmlFor="new-rule-to" className="block text-[11px] leading-4 text-muted">
            Куда
          </label>
          <input
            id="new-rule-to"
            data-testid="new-rule-to"
            type="text"
            value={to}
            disabled={isPending}
            onChange={(event) => setTo(event.target.value)}
            className={INPUT_CLASS}
          />
        </div>
        <div className="min-w-0">
          <label htmlFor="new-rule-date" className="block text-[11px] leading-4 text-muted">
            Целевая дата поездки
          </label>
          <input
            id="new-rule-date"
            data-testid="new-rule-date"
            type="date"
            value={targetDate}
            disabled={isPending}
            onChange={(event) => setTargetDate(event.target.value)}
            className={cn(INPUT_CLASS, "font-mono")}
          />
        </div>
        <div className="min-w-0">
          <label htmlFor="new-rule-car-type" className="block text-[11px] leading-4 text-muted">
            Тип вагона
          </label>
          <select
            id="new-rule-car-type"
            data-testid="new-rule-car-type"
            value={carType}
            disabled={isPending}
            onChange={(event) => setCarType(event.target.value as "all" | CarType)}
            className={INPUT_CLASS}
          >
            {CAR_TYPE_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
        <div className="min-w-0 sm:col-span-2">
          <label htmlFor="new-rule-max-price" className="block text-[11px] leading-4 text-muted">
            Макс. цена, ₽ (необязательно)
          </label>
          <input
            id="new-rule-max-price"
            data-testid="new-rule-max-price"
            type="number"
            min={0}
            step="0.01"
            value={maxPrice}
            disabled={isPending}
            placeholder="6000"
            onChange={(event) => setMaxPrice(event.target.value)}
            className={cn(INPUT_CLASS, "font-mono")}
          />
        </div>
      </div>

      <div className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
        <Pressable
          type="submit"
          data-testid="new-rule-submit"
          disabled={isPending}
          aria-busy={isPending}
          className={cn(
            "inline-flex items-center gap-1.5 rounded-control border border-primary/50 bg-primary/10 px-3 py-1.5 text-xs font-semibold text-primary transition-colors",
            "hover:border-primary hover:bg-primary/20",
            "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60",
            "disabled:cursor-progress disabled:opacity-60",
          )}
        >
          {isPending ? "Сохраняю…" : "Добавить правило"}
        </Pressable>
        <span className="text-[10px] leading-4 text-muted">
          UPSERT по маршруту и дате · окно продаж 90 дней
        </span>
      </div>

      <p
        data-testid="new-rule-status"
        role={status === "error" ? "alert" : "status"}
        aria-live="polite"
        className={cn(
          "mt-2 min-h-4 break-words text-[10px] leading-4",
          status === "error"
            ? "text-danger"
            : status === "success"
              ? "text-success-soft"
              : "text-muted",
        )}
      >
        {message ?? ""}
      </p>
    </form>
  );
}

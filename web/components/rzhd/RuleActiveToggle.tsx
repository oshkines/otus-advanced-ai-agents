"use client";

import { useRouter } from "next/navigation";
import { useState, type ReactElement } from "react";

import { Pressable } from "@/components/ui/Pressable";
import { describeApiFailure, toggleRzhdRule } from "@/lib/api/client";
import { cn } from "@/lib/cn";

export interface RuleActiveToggleProps {
  readonly ruleId: number;
  readonly isActive: boolean;
}

/**
 * Переключатель активности правила (`PATCH /api/v1/rzhd/rules/{id}` c `is_active`).
 *
 * Физического `DELETE` нет: правило отключается флагом, а повторный клик
 * возвращает его в наблюдение. После успеха `router.refresh()` перечитывает
 * правила и пересчитывает окно продажи на сервере.
 */
export function RuleActiveToggle({ ruleId, isActive }: RuleActiveToggleProps): ReactElement {
  const router = useRouter();
  const [active, setActive] = useState(isActive);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function toggle(): Promise<void> {
    setPending(true);
    setError(null);
    const response = await toggleRzhdRule(ruleId, !active);
    setPending(false);

    if (!response.ok) {
      setError(describeApiFailure(response.error));
      return;
    }
    setActive(response.data.is_active);
    router.refresh();
  }

  return (
    <div
      data-testid={`rzhd-rule-toggle-${ruleId}`}
      data-state={active ? "active" : "disabled"}
      className="flex min-w-0 flex-col items-start gap-1 lg:items-end"
    >
      <Pressable
        onClick={toggle}
        disabled={pending}
        aria-busy={pending}
        data-testid={`rzhd-rule-toggle-button-${ruleId}`}
        className={cn(
          "rounded-control border px-2.5 py-1 text-[11px] font-semibold transition-colors",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60",
          "disabled:cursor-progress disabled:opacity-60",
          active
            ? "border-warn/50 bg-warn/10 text-warn hover:border-warn hover:bg-warn/20"
            : "border-ok/50 bg-ok/10 text-ok hover:border-ok hover:bg-ok/20",
        )}
      >
        {pending ? "Сохраняю…" : active ? "Отключить правило" : "Включить правило"}
      </Pressable>
      {error === null ? null : (
        <span
          role="alert"
          className="max-w-56 break-words text-[10px] leading-4 text-danger lg:text-right"
        >
          {error}
        </span>
      )}
    </div>
  );
}

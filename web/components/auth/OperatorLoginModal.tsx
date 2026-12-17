"use client";

import { useEffect, useRef, useState, type FormEvent, type ReactElement } from "react";

import { Pressable } from "@/components/ui/Pressable";
import { OPERATOR_UNAUTHORIZED_EVENT } from "@/lib/api/client";
import { cn } from "@/lib/cn";

const LOGIN_PATH = "/api/auth/login";

/**
 * Экран входа оператора дашборда.
 *
 * Появляется автоматически, когда Route Handler прокси (`/api/backend/**`,
 * `/api/ai/**`) ответил `401`: `web/lib/api/client.ts` рассылает событие
 * `OPERATOR_UNAUTHORIZED_EVENT`. Пароль (`OPERATOR_PASSWORD`) вводит человек —
 * в браузерном бандле секретов нет. Успешный `POST /api/auth/login` выставляет
 * `httpOnly` cookie сессии, после чего страница перезагружается и работа
 * продолжается с того же места.
 */
export function OperatorLoginModal(): ReactElement | null {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    const handleUnauthorized = (): void => {
      setError(null);
      setOpen(true);
    };
    window.addEventListener(OPERATOR_UNAUTHORIZED_EVENT, handleUnauthorized);
    return () => window.removeEventListener(OPERATOR_UNAUTHORIZED_EVENT, handleUnauthorized);
  }, []);

  useEffect(() => {
    if (open) {
      inputRef.current?.focus();
    }
  }, [open]);

  if (!open) {
    return null;
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (password.length === 0) {
      setError("Введите пароль оператора.");
      return;
    }
    setPending(true);
    setError(null);
    try {
      const response = await fetch(LOGIN_PATH, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
        cache: "no-store",
      });
      if (response.ok) {
        window.location.reload();
        return;
      }
      if (response.status === 429) {
        setError("Слишком много попыток входа — повторите через минуту.");
      } else if (response.status === 401) {
        setError("Неверный пароль оператора или вход не настроен (OPERATOR_PASSWORD).");
      } else {
        setError(`Не удалось войти: HTTP ${response.status}.`);
      }
    } catch {
      setError("Сервер дашборда недоступен — проверьте, что web/ запущен.");
    } finally {
      setPending(false);
    }
  }

  return (
    <div
      data-testid="operator-login-backdrop"
      className="fixed inset-0 z-50 flex items-center justify-center bg-canvas/80 p-4 backdrop-blur-sm"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="operator-login-title"
        data-testid="operator-login"
        className="w-full max-w-sm rounded-bento border border-border bg-surface p-4 shadow-xl"
      >
        <h2 id="operator-login-title" className="text-sm font-semibold text-ink">
          Вход оператора
        </h2>
        <p className="mt-1 text-[11px] leading-4 text-muted">
          Действия дашборда идут через серверный прокси и требуют пароля оператора
          (переменная <span className="font-mono">OPERATOR_PASSWORD</span> на сервере).
        </p>

        <form noValidate onSubmit={handleSubmit} className="mt-3">
          <label
            htmlFor="operator-login-password"
            className="block text-[11px] leading-4 text-muted"
          >
            Пароль
          </label>
          <input
            ref={inputRef}
            id="operator-login-password"
            data-testid="operator-login-password"
            type="password"
            autoComplete="current-password"
            value={password}
            disabled={pending}
            onChange={(event) => setPassword(event.target.value)}
            className="mt-1 w-full rounded-control border border-border bg-canvas px-2.5 py-1.5 font-mono text-sm text-ink placeholder:text-idle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 disabled:cursor-progress disabled:opacity-60"
          />

          <p
            data-testid="operator-login-status"
            role={error === null ? "status" : "alert"}
            aria-live="polite"
            className={cn(
              "mt-2 min-h-4 text-[10px] leading-4",
              error === null ? "text-muted" : "text-danger",
            )}
          >
            {error ?? (pending ? "Проверяю пароль…" : "")}
          </p>

          <div className="mt-2 flex flex-wrap items-center gap-2">
            <Pressable
              type="submit"
              data-testid="operator-login-submit"
              disabled={pending}
              aria-busy={pending}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-control border border-primary/50 bg-primary/10 px-3 py-1.5 text-xs font-semibold text-primary transition-colors",
                "hover:border-primary hover:bg-primary/20",
                "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60",
                "disabled:cursor-progress disabled:opacity-60",
              )}
            >
              {pending ? "Вхожу…" : "Войти"}
            </Pressable>
            <Pressable
              type="button"
              data-testid="operator-login-cancel"
              disabled={pending}
              onClick={() => {
                setOpen(false);
                setPassword("");
                setError(null);
              }}
              className="inline-flex items-center rounded-control border border-border px-3 py-1.5 text-xs font-semibold text-muted transition-colors hover:border-primary hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 disabled:cursor-progress disabled:opacity-60"
            >
              Отмена
            </Pressable>
          </div>
        </form>
      </div>
    </div>
  );
}

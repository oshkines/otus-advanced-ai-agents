/**
 * Серверный прокси к FastAPI для браузерных вызовов (`web/app/api/**`).
 *
 * Зачем: `API_ACCESS_KEY` — секрет и не должен попадать в клиентский бандл.
 * Браузер обращается к Route Handler на том же origin, а Route Handler уже на
 * сервере Next.js подставляет `X-API-Key` из `process.env.API_ACCESS_KEY`.
 *
 * Доступ к прокси закрыт сессией оператора (`web/lib/auth/session.ts`):
 * без валидной `httpOnly` cookie `nav_operator_session` (или заголовка
 * `X-Operator-Password` в non-production) возвращается `401 unauthorized`
 * без обращения к FastAPI — иначе любой анонимный клиент получил бы доступ
 * к `/api/v1/*` с серверным ключом.
 *
 * Дополнительно: in-memory rate limiter по IP для дорогих ручек
 * (`/api/v1/ai/classify-preview` — платный вызов LLM,
 * `/api/v1/mail/sync-folders` — подпроцесс IMAP до 180 с).
 */

import { NextResponse, type NextRequest } from "next/server";

import {
  OPERATOR_PASSWORD_HEADER,
  OPERATOR_SESSION_COOKIE,
  isHeaderPasswordAllowed,
  isOperatorAuthorized,
} from "@/lib/auth/session";

import { API_KEY_HEADER, getApiAccessKey, getApiBaseUrl } from "./client";

/** Методы FastAPI, которые разрешено проксировать (CORS-preflight не нужен). */
const PROXY_METHODS: ReadonlySet<string> = new Set(["GET", "POST", "PATCH", "DELETE"]);

/** Лимит по умолчанию: не более 15 запросов в минуту с одного IP на ручку. */
export const RATE_LIMIT_MAX_REQUESTS = 15;
export const RATE_LIMIT_WINDOW_MS = 60_000;

/** Дорогие ручки, на которые распространяется rate limiter. */
const RATE_LIMITED_PATHS: ReadonlySet<string> = new Set([
  "/api/v1/ai/classify-preview",
  "/api/v1/mail/sync-folders",
]);

/** Предел размера карты лимитов, после которого истёкшие окна вычищаются. */
const RATE_LIMIT_BUCKETS_SOFT_LIMIT = 5_000;

interface RateLimitBucket {
  windowStart: number;
  count: number;
}

/** In-memory окна лимитов: ключ `ip:path` (процесс Next.js один, переживание рестарта не нужно). */
const rateLimitBuckets: Map<string, RateLimitBucket> = new Map();

export interface RateLimitResult {
  readonly allowed: boolean;
  readonly retryAfterSec: number;
}

function pruneRateLimitBuckets(nowMs: number, windowMs: number): void {
  for (const [key, bucket] of rateLimitBuckets) {
    if (nowMs - bucket.windowStart >= windowMs) {
      rateLimitBuckets.delete(key);
    }
  }
}

/**
 * Проверяет и учитывает запрос в окне `windowMs` (sliding window по началу окна).
 * Экспортируется, чтобы тем же лимитером пользовался `POST /api/auth/login`.
 */
export function checkRateLimit(
  key: string,
  limit: number = RATE_LIMIT_MAX_REQUESTS,
  windowMs: number = RATE_LIMIT_WINDOW_MS,
  nowMs: number = Date.now(),
): RateLimitResult {
  if (rateLimitBuckets.size >= RATE_LIMIT_BUCKETS_SOFT_LIMIT) {
    pruneRateLimitBuckets(nowMs, windowMs);
  }
  const bucket = rateLimitBuckets.get(key);
  if (bucket === undefined || nowMs - bucket.windowStart >= windowMs) {
    rateLimitBuckets.set(key, { windowStart: nowMs, count: 1 });
    return { allowed: true, retryAfterSec: 0 };
  }
  if (bucket.count >= limit) {
    const remainingMs = bucket.windowStart + windowMs - nowMs;
    return { allowed: false, retryAfterSec: Math.max(1, Math.ceil(remainingMs / 1000)) };
  }
  bucket.count += 1;
  return { allowed: true, retryAfterSec: 0 };
}

/** IP клиента для лимитера: первый адрес `X-Forwarded-For`, затем `X-Real-IP`. */
export function clientIp(request: NextRequest): string {
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded !== null) {
    const first = (forwarded.split(",")[0] ?? "").trim();
    if (first.length > 0) {
      return first;
    }
  }
  const realIp = (request.headers.get("x-real-ip") ?? "").trim();
  return realIp.length > 0 ? realIp : "unknown";
}

function pathnameOf(path: string): string {
  const queryIndex = path.indexOf("?");
  return queryIndex === -1 ? path : path.slice(0, queryIndex);
}

function operatorAuthorized(request: NextRequest): boolean {
  return isOperatorAuthorized({
    sessionToken: request.cookies.get(OPERATOR_SESSION_COOKIE)?.value,
    headerPassword: request.headers.get(OPERATOR_PASSWORD_HEADER),
    allowHeaderPassword: isHeaderPasswordAllowed(),
  });
}

/** Проксирует запрос браузера в FastAPI по пути `/api/v1/...`. */
export async function proxyToApi(request: NextRequest, path: string): Promise<Response> {
  if (!operatorAuthorized(request)) {
    return NextResponse.json(
      {
        detail: {
          code: "unauthorized",
          message: "требуется вход оператора (cookie сессии отсутствует или истекла)",
        },
      },
      { status: 401 },
    );
  }

  const pathname = pathnameOf(path);
  if (RATE_LIMITED_PATHS.has(pathname)) {
    const limit = checkRateLimit(`${clientIp(request)}:${pathname}`);
    if (!limit.allowed) {
      return NextResponse.json(
        {
          detail: {
            code: "rate_limited",
            message: `слишком много запросов, повторите через ${limit.retryAfterSec} с`,
          },
        },
        { status: 429, headers: { "Retry-After": String(limit.retryAfterSec) } },
      );
    }
  }

  if (!PROXY_METHODS.has(request.method)) {
    return NextResponse.json(
      {
        detail: {
          code: "method_not_allowed",
          message: `метод ${request.method} не проксируется`,
        },
      },
      { status: 405 },
    );
  }

  const headers = new Headers({ Accept: "application/json" });
  const contentType = request.headers.get("content-type");
  if (contentType !== null) {
    headers.set("Content-Type", contentType);
  }
  const accessKey = getApiAccessKey();
  if (accessKey.length > 0) {
    headers.set(API_KEY_HEADER, accessKey);
  }

  const body = request.method === "GET" ? undefined : await request.text();

  let upstream: Response;
  try {
    upstream = await fetch(`${getApiBaseUrl()}${path}`, {
      method: request.method,
      headers,
      body: body !== undefined && body.length > 0 ? body : undefined,
      cache: "no-store",
    });
  } catch {
    return NextResponse.json(
      { detail: { code: "api_unreachable", message: "FastAPI недоступен" } },
      { status: 503 },
    );
  }

  const payload = await upstream.text();
  return new NextResponse(payload, {
    status: upstream.status,
    headers: {
      "Content-Type": upstream.headers.get("content-type") ?? "application/json",
      "Cache-Control": "no-store",
    },
  });
}

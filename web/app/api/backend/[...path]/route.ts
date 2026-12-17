import { NextResponse, type NextRequest } from "next/server";

import { proxyToApi } from "@/lib/api/server-proxy";

/**
 * `GET|POST|PATCH|DELETE /api/backend/api/v1/...` — прокси браузерных вызовов
 * к FastAPI (кнопки синхронизации, формы вакансий и билетов).
 *
 * Ключ `API_ACCESS_KEY` подставляется на сервере Next.js, поэтому в браузерном
 * бандле его нет. Прокси обслуживает только пути `/api/v1/*` и требует сессию
 * оператора (`web/lib/auth/session.ts` — проверка в `proxyToApi`).
 *
 * Защита от path traversal через `%2F`: Next.js декодирует сегменты, поэтому
 * `.../api%2Fv1%2F...` может прийти одной строкой. Каждый сегмент проверяется
 * по белому списку `[A-Za-z0-9._-]` (без `/`, `\`, `..`, `%`), а итоговый путь —
 * регулярным выражением `^/api/v1/<сегмент>(/<сегмент>)*$`.
 */
export const dynamic = "force-dynamic";
export const runtime = "nodejs";

interface BackendRouteContext {
  readonly params: Promise<{ readonly path: string[] }>;
}

/** Один сегмент пути: только буквы, цифры, точка, подчёркивание, дефис. */
const SEGMENT_PATTERN: RegExp = /^[A-Za-z0-9._-]+$/;

/** Итоговый путь прокси: `/api/v1/<сегмент>(/<сегмент>)*`. */
const TARGET_PATTERN: RegExp = /^\/api\/v1\/[A-Za-z0-9._-]+(\/[A-Za-z0-9._-]+)*$/;

function isSafeSegment(segment: string): boolean {
  if (segment.length === 0 || segment === "." || segment === "..") {
    return false;
  }
  if (segment.includes("..") || segment.includes("%") || segment.includes("/") || segment.includes("\\")) {
    return false;
  }
  return SEGMENT_PATTERN.test(segment);
}

async function handle(request: NextRequest, context: BackendRouteContext): Promise<Response> {
  const { path } = await context.params;
  if (!path.every((segment) => typeof segment === "string" && isSafeSegment(segment))) {
    return NextResponse.json(
      { detail: { code: "invalid_request", message: "некорректный путь запроса" } },
      { status: 400 },
    );
  }
  const target = `/${path.join("/")}`;
  if (!TARGET_PATTERN.test(target)) {
    return NextResponse.json(
      { detail: { code: "not_found", message: "прокси обслуживает только /api/v1/*" } },
      { status: 404 },
    );
  }
  return proxyToApi(request, `${target}${request.nextUrl.search}`);
}

export const GET = handle;
export const POST = handle;
export const PATCH = handle;
export const DELETE = handle;

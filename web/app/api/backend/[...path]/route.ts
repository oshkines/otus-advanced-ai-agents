import { NextResponse, type NextRequest } from "next/server";

import { proxyToApi } from "@/lib/api/server-proxy";

/**
 * `GET|POST|PATCH|DELETE /api/backend/api/v1/...` — прокси браузерных вызовов
 * к FastAPI (кнопки синхронизации, формы вакансий и билетов).
 *
 * Ключ `API_ACCESS_KEY` подставляется на сервере Next.js, поэтому в браузерном
 * бандле его нет. Прокси обслуживает только пути `/api/v1/*`.
 */
export const dynamic = "force-dynamic";
export const runtime = "nodejs";

interface BackendRouteContext {
  readonly params: Promise<{ readonly path: string[] }>;
}

async function handle(request: NextRequest, context: BackendRouteContext): Promise<Response> {
  const { path } = await context.params;
  const target = `/${path.join("/")}`;
  if (!target.startsWith("/api/v1/")) {
    return NextResponse.json(
      { detail: { code: "not_found", message: "прокси обслуживает только /api/v1/*" } },
      { status: 404 },
    );
  }
  if (path.some((segment) => segment === "." || segment === ".." || segment.length === 0)) {
    return NextResponse.json(
      { detail: { code: "invalid_request", message: "некорректный путь запроса" } },
      { status: 400 },
    );
  }
  return proxyToApi(request, `${target}${request.nextUrl.search}`);
}

export const GET = handle;
export const POST = handle;
export const PATCH = handle;
export const DELETE = handle;

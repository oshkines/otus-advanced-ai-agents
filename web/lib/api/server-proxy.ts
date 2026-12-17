/**
 * Серверный прокси к FastAPI для браузерных вызовов (`web/app/api/**`).
 *
 * Зачем: `API_ACCESS_KEY` — секрет и не должен попадать в клиентский бандл.
 * Браузер обращается к Route Handler на том же origin, а Route Handler уже на
 * сервере Next.js подставляет `X-API-Key` из `process.env.API_ACCESS_KEY`.
 */

import { NextResponse, type NextRequest } from "next/server";

import { API_KEY_HEADER, getApiAccessKey, getApiBaseUrl } from "./client";

/** Методы FastAPI, которые разрешено проксировать (CORS-preflight не нужен). */
const PROXY_METHODS: ReadonlySet<string> = new Set(["GET", "POST", "PATCH", "DELETE"]);

/** Проксирует запрос браузера в FastAPI по пути `/api/v1/...`. */
export async function proxyToApi(request: NextRequest, path: string): Promise<Response> {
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

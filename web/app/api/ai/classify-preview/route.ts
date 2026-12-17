import type { NextRequest } from "next/server";

import { proxyToApi } from "@/lib/api/server-proxy";

/**
 * `POST /api/ai/classify-preview` — браузерный фасад AI-классификации.
 *
 * Форма `/email` вызывает этот Route Handler вместо FastAPI напрямую: ключ
 * `API_ACCESS_KEY` подставляется на сервере Next.js и в клиентский бандл
 * не попадает.
 */
export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export function POST(request: NextRequest): Promise<Response> {
  return proxyToApi(request, "/api/v1/ai/classify-preview");
}

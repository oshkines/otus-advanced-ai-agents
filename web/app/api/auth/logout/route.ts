import { NextResponse, type NextRequest } from "next/server";

import { OPERATOR_SESSION_COOKIE } from "@/lib/auth/session";

/**
 * `POST /api/auth/logout` — выход оператора: очищает `httpOnly` cookie сессии.
 * Идемпотентен: без cookie тоже отвечает `200 {"ok": true}`.
 */
export const dynamic = "force-dynamic";
export const runtime = "nodejs";

export function POST(request: NextRequest): Response {
  const isHttps =
    request.nextUrl.protocol === "https:" ||
    (request.headers.get("x-forwarded-proto") ?? "").toLowerCase() === "https";
  const response = NextResponse.json({ ok: true });
  response.cookies.set({
    name: OPERATOR_SESSION_COOKIE,
    value: "",
    httpOnly: true,
    sameSite: "lax",
    secure: isHttps,
    path: "/",
    maxAge: 0,
  });
  return response;
}

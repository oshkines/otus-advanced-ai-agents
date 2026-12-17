import { NextResponse, type NextRequest } from "next/server";

import {
  OPERATOR_SESSION_COOKIE,
  OPERATOR_SESSION_TTL_SEC,
  createOperatorSessionToken,
  verifyOperatorPassword,
} from "@/lib/auth/session";
import { checkRateLimit, clientIp } from "@/lib/api/server-proxy";

/**
 * `POST /api/auth/login` — вход оператора дашборда по паролю (`OPERATOR_PASSWORD`).
 *
 * Зачем: Route Handlers `/api/backend/**` и `/api/ai/**` подставляют серверный
 * `API_ACCESS_KEY`, поэтому анонимный доступ к ним закрыт. Успешный вход
 * выставляет `httpOnly` cookie `nav_operator_session` с HMAC-подписью; при
 * неверном пароле — `401 unauthorized` в едином конверте ошибок.
 */
export const dynamic = "force-dynamic";
export const runtime = "nodejs";

/** Ограничение перебора пароля: не более 10 попыток входа в минуту с одного IP. */
const LOGIN_RATE_LIMIT = 10;
const LOGIN_RATE_WINDOW_MS = 60_000;

function unauthorized(message: string): NextResponse {
  return NextResponse.json(
    { detail: { code: "unauthorized", message } },
    { status: 401 },
  );
}

export async function POST(request: NextRequest): Promise<Response> {
  const limit = checkRateLimit(`login:${clientIp(request)}`, LOGIN_RATE_LIMIT, LOGIN_RATE_WINDOW_MS);
  if (!limit.allowed) {
    return NextResponse.json(
      {
        detail: {
          code: "rate_limited",
          message: `слишком много попыток входа, повторите через ${limit.retryAfterSec} с`,
        },
      },
      { status: 429, headers: { "Retry-After": String(limit.retryAfterSec) } },
    );
  }

  let password: unknown = null;
  try {
    const payload = (await request.json()) as unknown;
    if (typeof payload === "object" && payload !== null && "password" in payload) {
      password = (payload as { readonly password?: unknown }).password;
    }
  } catch {
    return NextResponse.json(
      { detail: { code: "invalid_request", message: "тело запроса должно быть JSON {password}" } },
      { status: 400 },
    );
  }

  if (!verifyOperatorPassword(password)) {
    return unauthorized("неверный пароль оператора");
  }

  const token = createOperatorSessionToken();
  if (token.length === 0) {
    // Fail-closed: OPERATOR_PASSWORD не задан — сессию выпустить нечем.
    return unauthorized("вход оператора не настроен (OPERATOR_PASSWORD)");
  }

  const isHttps =
    request.nextUrl.protocol === "https:" ||
    (request.headers.get("x-forwarded-proto") ?? "").toLowerCase() === "https";

  const response = NextResponse.json({ ok: true, expires_in: OPERATOR_SESSION_TTL_SEC });
  response.cookies.set({
    name: OPERATOR_SESSION_COOKIE,
    value: token,
    httpOnly: true,
    sameSite: "lax",
    secure: isHttps,
    path: "/",
    maxAge: OPERATOR_SESSION_TTL_SEC,
  });
  return response;
}

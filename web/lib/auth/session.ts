/**
 * Сессия оператора дашборда (только сервер Next.js, модуль не попадает в браузер).
 *
 * Зачем: Route Handlers (`web/app/api/**`) подставляют к FastAPI секретный
 * `API_ACCESS_KEY`. Если пускать туда любого анонимного клиента, прокси
 * превращается в открытую дверь к `/api/v1/*`. Поэтому прокси и AI-фасад
 * требуют подписанную сессию оператора:
 *
 * - пароль оператора задаётся переменной `OPERATOR_PASSWORD` (`.env` /
 *   `docker-compose.yml`); пустое значение = fail-closed (любой запрос → 401);
 * - после `POST /api/auth/login` сервер выдаёт `httpOnly` cookie
 *   `nav_operator_session` с HMAC-SHA256-подписью (встроенный Node `crypto`);
 * - ключ подписи выводится из `OPERATOR_PASSWORD` (+ `API_ACCESS_KEY`, если он
 *   задан), поэтому сменить пароль/ключ = инвалидировать все сессии.
 *
 * Только Node runtime: модуль импортирует `node:crypto`.
 */

import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";

/** Имя cookie сессии оператора (`httpOnly`, `sameSite=lax`). */
export const OPERATOR_SESSION_COOKIE = "nav_operator_session";

/** Время жизни сессии: 12 часов. */
export const OPERATOR_SESSION_TTL_SEC = 12 * 60 * 60;

/** Заголовок с паролем оператора: принимается только в non-production (e2e/CI). */
export const OPERATOR_PASSWORD_HEADER = "X-Operator-Password";

const TOKEN_VERSION = "v1";
const SIGNING_CONTEXT = "nav-operator-session-v1";
const PASSWORD_CONTEXT = "nav-operator-password-v1";

/** Плейсхолдеры из `.env.example`: не являются паролем/ключом (fail-closed). */
const PLACEHOLDER_SECRETS: ReadonlySet<string> = new Set(["CHANGE_ME"]);

let placeholderWarningLogged = false;

function isPlaceholderSecret(value: string): boolean {
  return PLACEHOLDER_SECRETS.has(value.toUpperCase());
}

function warnPlaceholderSecret(name: string): void {
  if (placeholderWarningLogged) {
    return;
  }
  placeholderWarningLogged = true;
  console.warn(
    `[auth] ${name} содержит плейсхолдер CHANGE_ME — значение считается незаданным ` +
      "(fail-closed: вход оператора и прокси закрыты). Задайте реальный секрет в окружении.",
  );
}

/** Читает секрет из окружения: пусто/пробелы и `CHANGE_ME` → пустая строка. */
function readSecretEnv(name: string): string {
  const raw = (process.env[name] ?? "").trim();
  if (raw.length > 0 && isPlaceholderSecret(raw)) {
    warnPlaceholderSecret(name);
    return "";
  }
  return raw;
}

/** Пароль оператора из окружения; пустая строка = доступ полностью запрещён. */
export function getOperatorPassword(): string {
  return readSecretEnv("OPERATOR_PASSWORD");
}

/** Ключ HMAC для подписи токенов сессии; `null` — `OPERATOR_PASSWORD` не задан. */
function getSigningKey(): Buffer | null {
  const password = getOperatorPassword();
  if (password.length === 0) {
    return null;
  }
  const accessKey = readSecretEnv("API_ACCESS_KEY");
  const material = accessKey.length > 0 ? `${password}\u0000${accessKey}` : password;
  return createHmac("sha256", SIGNING_CONTEXT).update(material, "utf8").digest();
}

function sign(payload: string, key: Buffer): string {
  return createHmac("sha256", key).update(payload, "utf8").digest("hex");
}

/** Сравнение строк за постоянное время (длина входов выравнивается хешированием). */
function safeEqual(left: string, right: string): boolean {
  const a = Buffer.from(left, "utf8");
  const b = Buffer.from(right, "utf8");
  if (a.length !== b.length) {
    return false;
  }
  return timingSafeEqual(a, b);
}

function hashPassword(value: string): string {
  return createHmac("sha256", PASSWORD_CONTEXT).update(value, "utf8").digest("hex");
}

/**
 * Проверка пароля оператора через `crypto.timingSafeEqual`.
 * Пустой `OPERATOR_PASSWORD` (fail-closed) и пустой ввод всегда дают `false`.
 */
export function verifyOperatorPassword(candidate: unknown): boolean {
  if (typeof candidate !== "string" || candidate.length === 0) {
    return false;
  }
  const expected = getOperatorPassword();
  if (expected.length === 0) {
    return false;
  }
  return safeEqual(hashPassword(candidate), hashPassword(expected));
}

/**
 * Выпускает подписанный токен сессии: `v1.<expiresAtSec>.<nonce>.<hmac>`.
 * Возвращает пустую строку, если `OPERATOR_PASSWORD` не задан (fail-closed).
 */
export function createOperatorSessionToken(nowMs: number = Date.now()): string {
  const key = getSigningKey();
  if (key === null) {
    return "";
  }
  const expiresAt = Math.floor(nowMs / 1000) + OPERATOR_SESSION_TTL_SEC;
  const payload = `${TOKEN_VERSION}.${expiresAt}.${randomBytes(8).toString("hex")}`;
  return `${payload}.${sign(payload, key)}`;
}

/** Проверка подписи и срока действия токена сессии из cookie. */
export function verifyOperatorSessionToken(
  token: string | null | undefined,
  nowMs: number = Date.now(),
): boolean {
  if (typeof token !== "string" || token.length === 0) {
    return false;
  }
  const key = getSigningKey();
  if (key === null) {
    return false;
  }
  const parts = token.split(".");
  if (parts.length !== 4) {
    return false;
  }
  const [version, expiresRaw, nonce, signature] = parts;
  if (version !== TOKEN_VERSION || nonce.length === 0) {
    return false;
  }
  const expiresAt = Number.parseInt(expiresRaw, 10);
  if (!Number.isFinite(expiresAt) || expiresAt * 1000 <= nowMs) {
    return false;
  }
  const payload = `${version}.${expiresRaw}.${nonce}`;
  return safeEqual(signature, sign(payload, key));
}

export interface OperatorAuthInput {
  /** Значение cookie `nav_operator_session` (или `undefined`, если cookie нет). */
  readonly sessionToken: string | null | undefined;
  /** Значение заголовка `X-Operator-Password` (только non-production). */
  readonly headerPassword?: string | null;
  /** Разрешён ли заголовок с паролем (в production — никогда). */
  readonly allowHeaderPassword: boolean;
}

/**
 * Единая проверка «оператор авторизован»: валидная cookie-сессия либо (в
 * non-production) заголовок `X-Operator-Password` с верным паролем.
 */
export function isOperatorAuthorized(input: OperatorAuthInput): boolean {
  if (verifyOperatorSessionToken(input.sessionToken)) {
    return true;
  }
  if (!input.allowHeaderPassword) {
    return false;
  }
  const headerPassword = input.headerPassword ?? null;
  return verifyOperatorPassword(headerPassword);
}

/** Заголовок с паролем оператора принимается только вне production (e2e-стенд). */
export function isHeaderPasswordAllowed(): boolean {
  return process.env.NODE_ENV !== "production";
}

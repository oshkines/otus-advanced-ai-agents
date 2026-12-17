/**
 * Unit-тесты слоя безопасности Next.js (`web/lib/**`, `web/app/api/**`).
 *
 * Запуск (из каталога `web/`, встроенный раннер Node, без новых npm-пакетов):
 *     node --test tests/security-proxy.test.mjs
 *
 * Модули `web/lib/**` и `web/app/api/**` написаны на TypeScript, поэтому тест
 * транспилирует их в CommonJS через уже установленный devDependency
 * `typescript` (`ts.transpileModule`) и загружает в изолированный `require`
 * с заглушками `next/server`. Сеть и реальные секреты не используются.
 *
 * Проверяется:
 * 1. сессия оператора (`web/lib/auth/session.ts`): пустой пароль и плейсхолдер
 *    `CHANGE_ME` — fail-closed, неверный пароль — `false`, верный — валидная
 *    подписанная сессия (подпись/срок действия);
 * 2. валидация сегментов пути прокси (`web/app/api/backend/[...path]/route.ts`):
 *    `%2e%2e%2f`, `..`, `%2f` отклоняются, `/api/v1/health` принимается;
 * 3. `checkRateLimit` (`web/lib/api/server-proxy.ts`): 15 запросов проходят,
 *    16-й → `429` + `Retry-After`, переполнение `RATE_LIMIT_MAX_BUCKETS`
 *    вытесняет старейшую запись (память ограничена);
 * 4. `clientIp`: приоритет последнего валидного `X-Forwarded-For` (его дописывает
 *    reverse-proxy), затем `X-Real-IP`, иначе `"direct"`; левый `X-Forwarded-For`
 *    не используется (защита от подделки), валидация — `node:net.isIP`;
 * 5. `proxyToApi`: `401` от FastAPI маппится в `502 api_key_mismatch`.
 */

import assert from "node:assert/strict";
import { existsSync, readFileSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { after, test } from "node:test";

import ts from "typescript";

const WEB_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");

/** Разрешает путь модуля без расширения (добавляет `.ts`/`.tsx`/`.js`). */
function resolveModuleFile(basePath) {
  const candidates = [basePath, `${basePath}.ts`, `${basePath}.tsx`, `${basePath}.js`];
  for (const candidate of candidates) {
    if (existsSync(candidate) && statSync(candidate).isFile()) {
      return candidate;
    }
  }
  throw new Error(`Не найден модуль для теста: ${basePath}`);
}

/**
 * Транспилирует TypeScript-файл в CommonJS и исполняет его с подменённым
 * `require` (алиас `@/` → `web/`, заглушки для `next/server` и др.).
 */
function loadTsFile(filename, mocks = {}) {
  const source = readFileSync(filename, "utf8");
  const { outputText } = ts.transpileModule(source, {
    fileName: filename,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2021,
      esModuleInterop: true,
    },
  });
  const moduleObject = { exports: {} };
  const localRequire = (specifier) => {
    if (Object.prototype.hasOwnProperty.call(mocks, specifier)) {
      return mocks[specifier];
    }
    if (specifier.startsWith("@/")) {
      return loadTsFile(resolveModuleFile(resolve(WEB_ROOT, specifier.slice(2))), mocks);
    }
    if (specifier.startsWith(".")) {
      return loadTsFile(resolveModuleFile(resolve(dirname(filename), specifier)), mocks);
    }
    return createRequire(filename)(specifier);
  };
  new Function(
    "exports",
    "require",
    "module",
    "__filename",
    "__dirname",
    outputText,
  )(moduleObject.exports, localRequire, moduleObject, filename, dirname(filename));
  return moduleObject.exports;
}

/** Минимальная заглушка `NextResponse.json` из `next/server` (обычный Web Response). */
const nextServerMock = {
  NextResponse: {
    json(body, init = {}) {
      return new Response(JSON.stringify(body), {
        status: init.status ?? 200,
        headers: {
          "Content-Type": "application/json",
          ...(init.headers ?? {}),
        },
      });
    },
  },
};

const session = loadTsFile(resolveModuleFile(resolve(WEB_ROOT, "lib/auth/session.ts")));
const proxy = loadTsFile(resolveModuleFile(resolve(WEB_ROOT, "lib/api/server-proxy.ts")), {
  "next/server": nextServerMock,
});

const proxyStub = {
  proxyToApi: (request, path) => ({ proxyCalledWith: path }),
};
const backendRoute = loadTsFile(
  resolveModuleFile(resolve(WEB_ROOT, "app/api/backend/[...path]/route.ts")),
  {
    "next/server": nextServerMock,
    "@/lib/api/server-proxy": proxyStub,
  },
);

const ENV_KEYS = ["OPERATOR_PASSWORD", "API_ACCESS_KEY"];
const savedEnv = new Map(ENV_KEYS.map((key) => [key, process.env[key]]));

after(() => {
  for (const [key, value] of savedEnv) {
    if (value === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = value;
    }
  }
});

function setEnv(values) {
  for (const key of ENV_KEYS) {
    const value = values[key];
    if (value === undefined) {
      delete process.env[key];
    } else {
      process.env[key] = value;
    }
  }
}

/** Минимальный `NextRequest` для тестов (только используемые поля/методы). */
function fakeRequest({ method = "GET", headers = {}, cookies = {} } = {}) {
  const headerMap = new Map(
    Object.entries(headers).map(([name, value]) => [name.toLowerCase(), value]),
  );
  return {
    method,
    headers: {
      get: (name) => headerMap.get(String(name).toLowerCase()) ?? null,
    },
    cookies: {
      get: (name) =>
        Object.prototype.hasOwnProperty.call(cookies, name) ? { value: cookies[name] } : undefined,
    },
    nextUrl: { search: "" },
    text: async () => "",
  };
}

async function callBackendRoute(segments) {
  const request = { nextUrl: { search: "" } };
  return backendRoute.GET(request, { params: Promise.resolve({ path: segments }) });
}

// ---------------------------------------------------------------------------
// 1. Сессия оператора.
// ---------------------------------------------------------------------------
test("session: пустой OPERATOR_PASSWORD — fail-closed", () => {
  setEnv({ OPERATOR_PASSWORD: "", API_ACCESS_KEY: "" });

  assert.equal(session.getOperatorPassword(), "");
  assert.equal(session.verifyOperatorPassword(""), false);
  assert.equal(session.verifyOperatorPassword("any-password"), false);
  assert.equal(session.verifyOperatorPassword(undefined), false);
  assert.equal(session.createOperatorSessionToken(), "");
  assert.equal(session.verifyOperatorSessionToken("v1.9999999999.nonce.signature"), false);
});

test("session: плейсхолдер CHANGE_ME считается незаданным (fail-closed)", () => {
  setEnv({ OPERATOR_PASSWORD: "CHANGE_ME", API_ACCESS_KEY: "CHANGE_ME" });
  const originalWarn = console.warn;
  const warnings = [];
  console.warn = (...args) => {
    warnings.push(args.join(" "));
  };
  try {
    assert.equal(session.getOperatorPassword(), "");
    assert.equal(session.verifyOperatorPassword("CHANGE_ME"), false);
    assert.equal(session.createOperatorSessionToken(), "");
  } finally {
    console.warn = originalWarn;
  }
  assert.ok(
    warnings.some((text) => text.includes("CHANGE_ME")),
    "плейсхолдер должен сопровождаться предупреждением в лог",
  );
});

test("session: неверный пароль — false, верный — валидная подписанная сессия", () => {
  setEnv({
    OPERATOR_PASSWORD: "unit-test-operator-password",
    API_ACCESS_KEY: "unit-test-access-key",
  });

  assert.equal(session.verifyOperatorPassword("wrong-password"), false);
  assert.equal(session.verifyOperatorPassword("unit-test-operator-password"), true);

  const token = session.createOperatorSessionToken();
  assert.ok(token.startsWith("v1."), `неожиданный формат токена: ${token}`);
  assert.equal(token.split(".").length, 4);
  assert.equal(session.verifyOperatorSessionToken(token), true);
  assert.equal(session.verifyOperatorSessionToken(null), false);
  assert.equal(session.verifyOperatorSessionToken(""), false);
  assert.equal(session.verifyOperatorSessionToken("v1.1.nonce"), false);

  // Подделанная подпись отклоняется.
  const parts = token.split(".");
  parts[3] = `${parts[3].startsWith("a") ? "b" : "a"}${parts[3].slice(1)}`;
  assert.equal(session.verifyOperatorSessionToken(parts.join(".")), false);

  // Истёкший срок действия отклоняется.
  const expiredAt = Date.now() - (session.OPERATOR_SESSION_TTL_SEC + 5) * 1000;
  const expiredToken = session.createOperatorSessionToken(expiredAt);
  assert.equal(session.verifyOperatorSessionToken(expiredToken), false);

  // Смена API_ACCESS_KEY инвалидирует ранее выданную сессию.
  setEnv({ OPERATOR_PASSWORD: "unit-test-operator-password", API_ACCESS_KEY: "other-access-key" });
  assert.equal(session.verifyOperatorSessionToken(token), false);
});

// ---------------------------------------------------------------------------
// 2. Валидация сегментов пути прокси (защита от path traversal).
// ---------------------------------------------------------------------------
test("путь прокси: traversal-сегменты отклоняются, /api/v1/health принимается", async () => {
  const rejected = [
    ["api", "v1", "%2e%2e%2fetc%2fpasswd"],
    ["api", "v1", ".."],
    ["api", "v1", "%2f"],
    ["api", "v1", "health%2f.."],
    [".."],
  ];
  for (const segments of rejected) {
    const response = await callBackendRoute(segments);
    assert.equal(response.status, 400, `ожидался 400 для сегментов: ${segments.join("/")}`);
    const payload = await response.json();
    assert.equal(payload.detail.code, "invalid_request");
  }

  const outsidePrefix = await callBackendRoute(["api", "v2", "health"]);
  assert.equal(outsidePrefix.status, 404);
  assert.equal((await outsidePrefix.json()).detail.code, "not_found");

  const accepted = await callBackendRoute(["api", "v1", "health"]);
  assert.deepEqual(accepted, { proxyCalledWith: "/api/v1/health" });
});

// ---------------------------------------------------------------------------
// 3. Rate limiter: лимит 15/мин, 429 + Retry-After, предел размера Map.
// ---------------------------------------------------------------------------
test("checkRateLimit: 15 запросов проходят, 16-й — 429 rate_limited + Retry-After", async () => {
  const password = "unit-test-operator-password";
  setEnv({ OPERATOR_PASSWORD: password, API_ACCESS_KEY: "unit-test-access-key" });

  const ip = "203.0.113.77";
  const path = "/api/v1/ai/classify-preview";
  const bucketKey = `${ip}:${path}`;
  const nowMs = Date.now();

  for (let index = 0; index < proxy.RATE_LIMIT_MAX_REQUESTS; index += 1) {
    const result = proxy.checkRateLimit(bucketKey, undefined, undefined, nowMs);
    assert.equal(result.allowed, true, `запрос ${index + 1} должен проходить`);
  }
  const denied = proxy.checkRateLimit(bucketKey, undefined, undefined, nowMs);
  assert.equal(denied.allowed, false);
  assert.ok(denied.retryAfterSec >= 1);

  // Тот же 16-й запрос через прокси-ручку: окно уже исчерпано, fetch не вызывается.
  const token = session.createOperatorSessionToken();
  const request = fakeRequest({
    method: "POST",
    headers: { "x-real-ip": ip },
    cookies: { [session.OPERATOR_SESSION_COOKIE]: token },
  });
  const response = await proxy.proxyToApi(request, path);

  assert.equal(response.status, 429);
  assert.match(response.headers.get("retry-after") ?? "", /^\d+$/);
  assert.equal((await response.json()).detail.code, "rate_limited");
});

test("checkRateLimit: переполнение RATE_LIMIT_MAX_BUCKETS вытесняет старейшую запись", () => {
  const base = `bucket-limit-${process.pid}-${Date.now()}`;
  const nowMs = Date.now();
  const oldestKey = `${base}-oldest`;

  assert.equal(proxy.checkRateLimit(oldestKey, 1, 60_000, nowMs).allowed, true);
  assert.equal(proxy.checkRateLimit(oldestKey, 1, 60_000, nowMs).allowed, false);

  const overflow = proxy.RATE_LIMIT_MAX_BUCKETS + 200;
  for (let index = 0; index < overflow; index += 1) {
    const result = proxy.checkRateLimit(`${base}-${index}`, 100, 60_000, nowMs);
    assert.equal(result.allowed, true);
  }

  // Старейшая запись вытеснена (размер Map ограничен), поэтому её окно сброшено.
  assert.equal(
    proxy.checkRateLimit(oldestKey, 1, 60_000, nowMs).allowed,
    true,
    "старейшая запись должна быть вытеснена при переполнении RATE_LIMIT_MAX_BUCKETS",
  );
});

// ---------------------------------------------------------------------------
// 4. clientIp: приоритет X-Forwarded-For (последний адрес) → X-Real-IP → "direct".
// ---------------------------------------------------------------------------
test("clientIp: последний валидный X-Forwarded-For, затем X-Real-IP, иначе direct", () => {
  // И Caddy (`header_up`), и Nginx дописывают реальный IP в конец X-Forwarded-For,
  // поэтому он приоритетнее X-Real-IP (клиент может подставить свой X-Real-IP).
  assert.equal(
    proxy.clientIp(
      fakeRequest({ headers: { "x-real-ip": "203.0.113.5", "x-forwarded-for": "198.51.100.10" } }),
    ),
    "198.51.100.10",
  );

  // Клиент подделал левый элемент — reverse-proxy дописал реальный IP справа.
  assert.equal(
    proxy.clientIp(fakeRequest({ headers: { "x-forwarded-for": "6.6.6.6, 198.51.100.20" } })),
    "198.51.100.20",
  );
  assert.equal(
    proxy.clientIp(fakeRequest({ headers: { "x-forwarded-for": "1.2.3.4, not-an-ip" } })),
    "1.2.3.4",
  );

  // X-Forwarded-For пуст или без валидных адресов — используется X-Real-IP.
  assert.equal(
    proxy.clientIp(
      fakeRequest({ headers: { "x-real-ip": "198.51.100.30", "x-forwarded-for": "not-an-ip" } }),
    ),
    "198.51.100.30",
  );
  assert.equal(
    proxy.clientIp(fakeRequest({ headers: { "x-real-ip": "198.51.100.30" } })),
    "198.51.100.30",
  );

  // Валидация адреса — встроенный `node:net.isIP` (IPv6 и мусор с портом).
  assert.equal(
    proxy.clientIp(fakeRequest({ headers: { "x-forwarded-for": "2a00:1450:4010:c0e::1" } })),
    "2a00:1450:4010:c0e::1",
  );
  assert.equal(
    proxy.clientIp(fakeRequest({ headers: { "x-forwarded-for": "1.2.3.4:5678" } })),
    "direct",
  );
  assert.equal(
    proxy.clientIp(fakeRequest({ headers: { "x-forwarded-for": "1.2.3.4, 999.999.999.999" } })),
    "1.2.3.4",
  );

  assert.equal(proxy.clientIp(fakeRequest()), "direct");
  assert.equal(
    proxy.clientIp(fakeRequest({ headers: { "x-real-ip": "not-an-ip" } })),
    "direct",
  );
});

// ---------------------------------------------------------------------------
// 5. 401 от FastAPI → 502 api_key_mismatch (чтобы UI не зацикливал модалку).
// ---------------------------------------------------------------------------
test("proxyToApi: 401 от FastAPI маппится в 502 api_key_mismatch", async () => {
  const password = "unit-test-operator-password";
  setEnv({ OPERATOR_PASSWORD: password, API_ACCESS_KEY: "unit-test-access-key" });

  const token = session.createOperatorSessionToken();
  const request = fakeRequest({
    method: "GET",
    headers: { "x-real-ip": "203.0.113.88" },
    cookies: { [session.OPERATOR_SESSION_COOKIE]: token },
  });

  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(
      JSON.stringify({ detail: { code: "unauthorized", message: "требуется X-API-Key" } }),
      { status: 401, headers: { "content-type": "application/json" } },
    );
  try {
    const response = await proxy.proxyToApi(request, "/api/v1/vacancies");
    assert.equal(response.status, 502);
    const payload = await response.json();
    assert.equal(payload.detail.code, "api_key_mismatch");
  } finally {
    globalThis.fetch = originalFetch;
  }
});
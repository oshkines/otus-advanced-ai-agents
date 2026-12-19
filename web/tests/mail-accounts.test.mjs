/**
 * Unit-тесты мульти-ящичного UI (`web/lib/email/mailbox.ts`, CONTRACT.md §Б-5).
 *
 * Запуск (из каталога `web/`, встроенный раннер Node, без новых npm-пакетов):
 *     node --test tests/mail-accounts.test.mjs
 *
 * Компоненты в тестах не рендерятся: проверяется чистая логика — URL-состояние
 * фильтра (`buildEmailHref`), нормализация `?account=`, фильтрация папок по
 * `account_email` с фолбэком по `account_id`, сборка статусов ящиков с
 * грациозной деградацией (`accounts` → `mail.by_account` → папки → пусто) и
 * отсутствие значений секретов в выводе хелперов. Сеть и реальные секреты не
 * используются: в фикстурах только адреса и **имена** env-переменных.
 */

import assert from "node:assert/strict";
import { existsSync, readFileSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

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

/** Транспилирует TypeScript-файл в CommonJS и исполняет с алиасом `@/` → `web/`. */
function loadTsFile(filename) {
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
    if (specifier.startsWith("@/")) {
      return loadTsFile(resolveModuleFile(resolve(WEB_ROOT, specifier.slice(2))));
    }
    if (specifier.startsWith(".")) {
      return loadTsFile(resolveModuleFile(resolve(dirname(filename), specifier)));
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

const mailbox = loadTsFile(resolveModuleFile(resolve(WEB_ROOT, "lib/email/mailbox.ts")));

/** Фикстура ящика: значения — только адреса и имена переменных окружения. */
function account(overrides) {
  return {
    id: 1,
    email: "oshkines@mail.ru",
    label: "Mail.ru · основной",
    imap_host: "imap.mail.ru",
    imap_port: 993,
    is_active: true,
    last_sync_at: "2026-12-19T09:00:00+00:00",
    last_error: null,
    folders_synced: 19,
    password_env_key: "ENV_MAIL_PRIMARY_PASSWORD",
    username_env_key: "ENV_MAIL_PRIMARY_USERNAME",
    has_credentials: true,
    ...overrides,
  };
}

/** Три активных ящика из CONTRACT.md §1. */
const ACCOUNTS = {
  items: [
    account({}),
    account({
      id: 2,
      email: "oshkines@yandex.ru",
      label: "Yandex · рабочий",
      imap_host: "imap.yandex.ru",
      folders_synced: 12,
      password_env_key: "ENV_MAIL_YANDEX_PASSWORD",
      username_env_key: "ENV_MAIL_YANDEX_USERNAME",
    }),
    account({
      id: 3,
      email: "evgeniy.oshkin@gmail.com",
      label: "Gmail · личный",
      imap_host: "imap.gmail.com",
      folders_synced: 8,
      password_env_key: "ENV_MAIL_GMAIL_PASSWORD",
      username_env_key: "ENV_MAIL_GMAIL_USERNAME",
      has_credentials: false,
      last_sync_at: null,
    }),
  ],
  total: 3,
};

/** Фикстура папки IMAP (часть полей `MailFolder` + опциональный `account_email`). */
function folder(overrides) {
  return {
    id: 1,
    account_id: 1,
    name: "INBOX",
    raw_name: "INBOX",
    special_use: null,
    is_selectable: true,
    scan_mode: "full",
    unread_count: 0,
    message_count: 3,
    last_synced_at: "2026-12-19T08:00:00+00:00",
    ...overrides,
  };
}

/** Папки трёх ящиков + папки старого API (без `account_email`). */
const FOLDERS = [
  folder({ id: 1, account_id: 1, name: "INBOX", account_email: "oshkines@mail.ru" }),
  folder({ id: 2, account_id: 2, name: "INBOX", account_email: "oshkines@yandex.ru" }),
  folder({ id: 3, account_id: 3, name: "INBOX", account_email: "evgeniy.oshkin@gmail.com" }),
  folder({ id: 4, account_id: 2, name: "Отправленные", account_email: "OSHkines@Yandex.RU" }),
  folder({ id: 5, account_id: 2, name: "Черновики" }),
  folder({ id: 6, account_id: 9, name: "Чужой ящик" }),
];

const ids = (folders) => folders.map((item) => item.id);

// ---------------------------------------------------------------------------
// 1. URL-состояние фильтра: «Все ящики» и конкретный ящик (CONTRACT.md §Б-2.1).
// ---------------------------------------------------------------------------
test("buildEmailHref: «Все ящики» → /email, ящик → /email?account=<email>", () => {
  assert.equal(mailbox.buildEmailHref(), "/email");
  assert.equal(mailbox.buildEmailHref({}), "/email");
  assert.equal(mailbox.buildEmailHref({ account: null }), "/email");
  assert.equal(
    mailbox.buildEmailHref({ account: "oshkines@mail.ru" }),
    "/email?account=oshkines@mail.ru",
  );
  assert.equal(
    mailbox.buildEmailHref({ account: "OSHkines@Mail.RU" }),
    "/email?account=oshkines@mail.ru",
    "значение из URL нормализуется в lower-case",
  );
  assert.equal(
    mailbox.buildEmailHref({ account: "evgeniy.oshkin@gmail.com" }),
    "/email?account=evgeniy.oshkin@gmail.com",
  );

  // Мусор и пустая строка → «Все ящики» (страница не падает, CONTRACT.md §Б-2.1).
  for (const junk of ["", "   ", "not-an-email", "user@host", "@mail.ru", "a b@mail.ru"]) {
    assert.equal(
      mailbox.buildEmailHref({ account: junk }),
      "/email",
      `мусор должен давать «Все ящики»: ${JSON.stringify(junk)}`,
    );
  }

  // Фильтр ящика комбинируется с существующими фильтрами ленты.
  assert.equal(mailbox.buildEmailHref({ status: "new" }), "/email?status=new");
  assert.equal(
    mailbox.buildEmailHref({
      account: "oshkines@yandex.ru",
      status: "new",
      category: "VACANCY",
    }),
    "/email?account=oshkines@yandex.ru&status=new&category=VACANCY",
  );
});

test("normalizeAccountParam: lower-case, пробелы, мусор → null", () => {
  assert.equal(mailbox.normalizeAccountParam("OSHkines@Mail.RU"), "oshkines@mail.ru");
  assert.equal(mailbox.normalizeAccountParam("  oshkines@yandex.ru  "), "oshkines@yandex.ru");
  assert.equal(
    mailbox.normalizeAccountParam("Evgeniy.Oshkin@Gmail.com"),
    "evgeniy.oshkin@gmail.com",
  );

  const junkValues = [
    null,
    undefined,
    "",
    "   ",
    "not-an-email",
    "user@host",
    "@mail.ru",
    "mail.ru",
    "a b@mail.ru",
    "<script>alert(1)</script>",
    `${"x".repeat(250)}@mail.ru`,
  ];
  for (const junk of junkValues) {
    assert.equal(
      mailbox.normalizeAccountParam(junk),
      null,
      `мусор должен игнорироваться: ${String(junk)}`,
    );
  }

  // Подпись фильтра для подзаголовков карточек.
  assert.equal(mailbox.accountFilterLabel(null), "все ящики");
  assert.equal(mailbox.accountFilterLabel("OSHkines@Mail.RU"), "oshkines@mail.ru");
  assert.equal(mailbox.accountFilterLabel("мусор"), "все ящики");
});

// ---------------------------------------------------------------------------
// 2. Бейдж ящика на плашке папки (CONTRACT.md §Б-3).
// ---------------------------------------------------------------------------
test("folderAccountBadge: account_email, при отсутствии — фолбэк #<account_id>", () => {
  assert.equal(
    mailbox.folderAccountBadge(folder({ account_id: 1, account_email: "OSHkines@Mail.RU" })),
    "oshkines@mail.ru",
  );
  assert.equal(mailbox.folderAccountBadge(folder({ account_id: 2 })), "#2");
  assert.equal(
    mailbox.folderAccountBadge(folder({ account_id: 3, account_email: null })),
    "#3",
  );
  assert.equal(mailbox.folderAccountBadge(folder({ account_id: 7, account_email: "  " })), "#7");
});

// ---------------------------------------------------------------------------
// 3. Фильтрация папок: account_email + фолбэк по account_id (CONTRACT.md §Б-5).
// ---------------------------------------------------------------------------
test("filterFoldersByAccount: сравнение по account_email, фолбэк по account_id", () => {
  // «Все ящики» — возвращаются все папки.
  assert.deepEqual(ids(mailbox.filterFoldersByAccount(FOLDERS, null)), [1, 2, 3, 4, 5, 6]);
  assert.deepEqual(ids(mailbox.filterFoldersByAccount(FOLDERS, "мусор")), [1, 2, 3, 4, 5, 6]);

  // Ящик известен (адрес + account_id из GET /mail/accounts):
  // папки без account_email отбираются по account_id.
  assert.deepEqual(
    ids(mailbox.filterFoldersByAccount(FOLDERS, "OSHkines@YANDEX.ru", 2)),
    [2, 4, 5],
    "папка 5 без account_email должна отобраться по account_id=2",
  );
  // Ящик 1: папки 5 и 6 имеют другой account_id — они отсеиваются.
  assert.deepEqual(ids(mailbox.filterFoldersByAccount(FOLDERS, "oshkines@mail.ru", 1)), [1]);

  // account_id неизвестен (старый API): принадлежность папок без account_email
  // не определена — они не скрываются (лучше лишняя строка, чем пустой список).
  assert.deepEqual(ids(mailbox.filterFoldersByAccount(FOLDERS, "oshkines@yandex.ru")), [
    2, 4, 5, 6,
  ]);

  // Адреса нет в папках вовсе → остаются только папки без принадлежности.
  assert.deepEqual(
    ids(mailbox.filterFoldersByAccount(FOLDERS, "nobody@example.com")),
    [5, 6],
  );

  // resolveAccountId: адрес из URL → id ящика.
  assert.equal(mailbox.resolveAccountId(ACCOUNTS.items, "OSHkines@Yandex.RU"), 2);
  assert.equal(mailbox.resolveAccountId(ACCOUNTS.items, "nobody@example.com"), null);
  assert.equal(mailbox.resolveAccountId(ACCOUNTS.items, null), null);
});

// ---------------------------------------------------------------------------
// 4. Статусы ящиков: основной источник и graceful fallback (CONTRACT.md §Б-4).
// ---------------------------------------------------------------------------
test("buildMailboxStatuses: три ящика из GET /mail/accounts с маркерами статуса", () => {
  const statuses = mailbox.buildMailboxStatuses({
    accounts: ACCOUNTS,
    summary: null,
    folders: { items: FOLDERS, total: FOLDERS.length },
  });

  assert.equal(statuses.source, "accounts", "приоритет — ручка /api/v1/mail/accounts");
  assert.deepEqual(
    statuses.rows.map((row) => row.email),
    ["oshkines@mail.ru", "oshkines@yandex.ru", "evgeniy.oshkin@gmail.com"],
  );

  const [mail, yandex, gmail] = statuses.rows;
  assert.equal(mail.status, "active");
  assert.equal(mail.statusLabel, "активен");
  assert.equal(mail.foldersSynced, 19);
  assert.equal(mail.hasCredentials, true);
  assert.equal(mail.lastSyncAt, "2026-12-19T09:00:00+00:00");
  assert.equal(mailbox.credentialsWarning(mail), null);

  assert.equal(yandex.status, "active");
  assert.equal(yandex.foldersSynced, 12);
  assert.equal(yandex.label, "Yandex · рабочий");

  assert.equal(gmail.status, "active");
  assert.equal(gmail.hasCredentials, false);
  assert.equal(gmail.passwordEnvKey, "ENV_MAIL_GMAIL_PASSWORD");
  assert.equal(
    mailbox.credentialsWarning(gmail),
    "нет учётных данных: проверьте ENV_MAIL_GMAIL_PASSWORD",
  );
  assert.equal(gmail.lastSyncAt, null);

  // Тон маркера: цвет — не единственный носитель смысла, но он должен быть задан.
  assert.equal(mailbox.accountStatusTone("active"), "ok");
  assert.equal(mailbox.accountStatusTone("skipped"), "warn");
  assert.equal(mailbox.accountStatusTone("unknown"), "idle");
});

test("buildMailboxStatuses: is_active=false помечается как «пропущен»", () => {
  const inactive = {
    items: [account({ id: 4, email: "spare@mail.ru", is_active: false, folders_synced: 0 })],
    total: 1,
  };
  const [row] = mailbox.buildMailboxStatuses({ accounts: inactive }).rows;
  assert.equal(row.status, "skipped");
  assert.equal(row.statusLabel, "пропущен");
  assert.equal(mailbox.accountStatusTone(row.status), "warn");
});

test("buildMailboxStatuses: без by_account строки собираются из папок", () => {
  // Сценарий: /mail/accounts недоступен (404), сводка старого API без by_account.
  const fromFolders = mailbox.buildMailboxStatuses({
    accounts: null,
    summary: null,
    folders: { items: FOLDERS, total: FOLDERS.length },
  });

  assert.equal(fromFolders.source, "folders");
  assert.deepEqual(
    fromFolders.rows.map((row) => row.email),
    ["oshkines@mail.ru", "oshkines@yandex.ru", "evgeniy.oshkin@gmail.com", null, null],
  );
  assert.deepEqual(
    fromFolders.rows.map((row) => row.foldersSynced),
    [1, 2, 1, 1, 1],
    "счётчик папок считается по уникальным ящикам",
  );
  // Папки без account_email дают фолбэк-строку «ящик #<id>».
  assert.equal(fromFolders.rows[3].label, "ящик #2");
  assert.equal(fromFolders.rows[4].label, "ящик #9");
  // Источник не знает ни активности, ни секретов — честно «неизвестно».
  for (const row of fromFolders.rows) {
    assert.equal(row.status, "unknown");
    assert.equal(row.hasCredentials, null);
    assert.equal(mailbox.credentialsWarning(row), null);
  }
  assert.match(mailbox.mailboxSourceNote("folders"), /группировка по папкам/);
});

test("buildMailboxStatuses: mail.by_account — фолбэк между ручкой и папками", () => {
  const summary = [
    {
      account_id: 2,
      account_email: "OSHkines@Yandex.RU",
      folders_synced: 12,
      folders_watched: 10,
      folders_skipped: 2,
      emails_total: 40,
      emails_new: 3,
      emails_classified: 35,
      last_sync_at: "2026-12-19T07:30:00+00:00",
    },
  ];
  const statuses = mailbox.buildMailboxStatuses({
    accounts: null,
    summary,
    folders: { items: FOLDERS, total: FOLDERS.length },
  });

  assert.equal(statuses.source, "summary");
  assert.equal(statuses.rows.length, 1);
  assert.equal(statuses.rows[0].email, "oshkines@yandex.ru");
  assert.equal(statuses.rows[0].foldersSynced, 12);
  assert.equal(statuses.rows[0].status, "unknown");
});

test("buildMailboxStatuses: пустой вход → source=none и пустой список (без исключений)", () => {
  const empty = mailbox.buildMailboxStatuses({
    accounts: null,
    summary: [],
    folders: { items: [], total: 0 },
  });
  assert.equal(empty.source, "none");
  assert.equal(empty.rows.length, 0);
  assert.match(mailbox.mailboxSourceNote("none"), /данных о ящиках нет/);

  const noArgs = mailbox.buildMailboxStatuses();
  assert.equal(noArgs.source, "none");
  assert.deepEqual(noArgs.rows, []);
  assert.match(mailbox.mailboxSourceNote("accounts"), /GET \/api\/v1\/mail\/accounts/);
});

// ---------------------------------------------------------------------------
// 5. Пункты переключателя фильтра: адреса из accounts → by_account → папок.
// ---------------------------------------------------------------------------
test("collectAccountEmails: уникальные адреса из accounts, by_account и папок", () => {
  assert.deepEqual(mailbox.collectAccountEmails({ accounts: ACCOUNTS }), [
    "oshkines@mail.ru",
    "oshkines@yandex.ru",
    "evgeniy.oshkin@gmail.com",
  ]);
  assert.deepEqual(mailbox.collectAccountEmails({ folders: { items: FOLDERS, total: 6 } }), [
    "oshkines@mail.ru",
    "oshkines@yandex.ru",
    "evgeniy.oshkin@gmail.com",
  ]);
  assert.deepEqual(
    mailbox.collectAccountEmails({
      accounts: null,
      summary: [{ account_id: 2, account_email: "OSHkines@Yandex.RU", folders_synced: 12 }],
      folders: { items: FOLDERS, total: 6 },
    }),
    ["oshkines@yandex.ru", "oshkines@mail.ru", "evgeniy.oshkin@gmail.com"],
    "by_account идёт перед папками, дубли адресов убираются",
  );
  assert.deepEqual(mailbox.collectAccountEmails(), []);
});

test("withActiveAccount: активный из URL остаётся в переключателе", () => {
  assert.deepEqual(
    mailbox.withActiveAccount(["oshkines@mail.ru"], "OSHkines@Mail.RU"),
    ["oshkines@mail.ru"],
  );
  assert.deepEqual(mailbox.withActiveAccount(["oshkines@mail.ru"], "other@mail.ru"), [
    "oshkines@mail.ru",
    "other@mail.ru",
  ]);
  assert.deepEqual(mailbox.withActiveAccount(["oshkines@mail.ru"], "мусор"), [
    "oshkines@mail.ru",
  ]);
  assert.deepEqual(mailbox.withActiveAccount([], null), []);
});

// ---------------------------------------------------------------------------
// 6. Секреты: хелперы переносят только email/label и ИМЕНА env-переменных.
// ---------------------------------------------------------------------------
test("хелперы не переносят значения секретов — только имена переменных", () => {
  const fakeSecret = "unit-test-secret-value";
  const polluted = {
    items: [
      {
        ...account({
          id: 3,
          email: "evgeniy.oshkin@gmail.com",
          has_credentials: false,
          password_env_key: "ENV_MAIL_GMAIL_PASSWORD",
        }),
        // Даже если бы API вернул значение пароля, хелперы его не видят:
        password: fakeSecret,
        env_password_key: fakeSecret,
      },
    ],
    total: 1,
  };

  const statuses = mailbox.buildMailboxStatuses({ accounts: polluted });
  const serialized = JSON.stringify(statuses.rows);
  assert.ok(!serialized.includes(fakeSecret), "значение секрета не должно попасть в строки");
  assert.ok(
    serialized.includes("ENV_MAIL_GMAIL_PASSWORD"),
    "имя переменной окружения показывается — это часть контракта",
  );

  const warning = mailbox.credentialsWarning(statuses.rows[0]);
  assert.equal(warning, "нет учётных данных: проверьте ENV_MAIL_GMAIL_PASSWORD");
  assert.ok(!warning.includes(fakeSecret));

  // Навигация и бейджи папок тоже не содержат значений секретов.
  assert.ok(!mailbox.buildEmailHref({ account: "evgeniy.oshkin@gmail.com" }).includes(fakeSecret));
  assert.equal(
    mailbox.folderAccountBadge(folder({ account_id: 3, account_email: "evgeniy.oshkin@gmail.com" })),
    "evgeniy.oshkin@gmail.com",
  );

  // Строковые поля статуса ограничены контрактом DTO.
  assert.deepEqual(Object.keys(statuses.rows[0]).sort(), [
    "accountId",
    "email",
    "foldersSynced",
    "hasCredentials",
    "key",
    "label",
    "lastError",
    "lastSyncAt",
    "passwordEnvKey",
    "status",
    "statusLabel",
  ]);
});




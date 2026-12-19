"""Вотчер билетов РЖД по учебным графикам вузов (окно продажи 90 дней).

Назначение: читать правила ``rzhd_watch_rules`` (генерирует
``agents/academic_calendar_watcher.py``) и ``manual_rules`` из
``config/orchestrator.json``, считать окно продажи РЖД и ловить билеты на
плечи «Санкт-Петербург ⇄ Елец» для студентов (СПбАУ, задел под СПбПУ).

Алгоритм окна (контракт: ``CONTRACT-RZHD.md``):

* ``sales_open_date = target_date - days_before_open`` (по умолчанию 90 дней);
* ``days_until_open = sales_open_date - today``;
* ``expired``        - ``target_date < today`` (поездка уже прошла);
* ``waiting_window`` - ``days_until_open > 3`` (продажа ещё далеко);
* ``pre_open_burst`` - ``1 <= days_until_open <= 3`` (вот-вот откроется: частый опрос);
* ``active_watch``   - ``days_until_open <= 0`` (продажа открыта, ловим места).

Опрос РЖД: правила в окне ``pre_open_burst``/``active_watch`` запрашивают
публичный поиск билетов (``api_url`` + ``suggest_url``) с таймаутами и retry;
ответ нормализуется в :class:`TrainOffer`, фильтруется по ``car_types`` и
``max_price_rub``, новые предложения сохраняются в ``rzhd_tickets`` (UPSERT по
параметрам рейса) и анонсируются в Telegram через ``agents/telegram_sender.py``
(если заданы ``TELEGRAM_BOT_TOKEN`` + ``TELEGRAM_CHAT_ID``). При
``prefer_lower_berth: true`` (``route_defaults`` в блоке ``rzhd_watcher`` или
CLI-флаг ``--prefer-lower-berth``) считаются нижние полки (нечётные места
купе/плацкарта 1, 3, 5... или поле ``lower_seats`` из ответа РЖД): предложения
с нижними полками сортируются первыми, а их число попадает в текст уведомления.

Безопасность (``.clinerules/security.md``):

* в конфиге только имена переменных (``ENV_DEEPSEEK_API_KEY`` и т.п.), значения
  берутся из ``os.environ``; DSN в логах маскируется (:func:`mask_dsn`);
* SQL только параметризованный (``$1, $2...``), роль ``navigator_worker`` с RLS,
  ``DELETE`` не используется: правила отключаются флагом ``is_active``;
* секреты Telegram не печатаются (``telegram_sender.py`` сам маскирует URL).

Запуск (Windows 11, PowerShell, из корня проекта):

    .\\.venv\\Scripts\\python.exe agents\\rzhd_watcher.py --dry-run
    .\\.venv\\Scripts\\python.exe agents\\rzhd_watcher.py --once
    .\\.venv\\Scripts\\python.exe agents\\rzhd_watcher.py            # сервис-цикл

Метки мониторинга ``--from``/``--to``/``--car-types``/``--purpose`` (они же
``workers[rzhd_watcher].args`` в конфиге) нужны карточке дашборда «Параметры
мониторинга» и попадают в ``--dry-run``; состав правил они не меняют -
правила берутся из ``rzhd_watch_rules`` и ``manual_rules``.

Коды выхода: 0 - штатный запуск/``--once``/``--dry-run``;
             1 - ошибка рантайма; 2 - ошибка конфигурации.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import sys
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence
from urllib.parse import quote, urlsplit

# Скрипт запускается и как agents\\rzhd_watcher.py, и как модуль agents.rzhd_watcher:
# добавляем свой каталог в sys.path, чтобы импорт общего слоя работал в обоих случаях.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from notification_channels import (  # noqa: E402 - импорт после правки sys.path
    DEFAULT_CONFIG,
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    MSK_FALLBACK,
    PROJECT_ROOT,
    USER_AGENT,
    ConfigError,
    configure_stdio,
    emit,
)

WORKER_ID: str = "agents/rzhd_watcher.py"
EXIT_RUNTIME_ERROR: int = 1

# Окно продажи РЖД и статусы (см. CONTRACT-RZHD.md §4).
DEFAULT_DAYS_BEFORE_OPEN: int = 90
PRE_OPEN_BURST_DAYS: int = 3
WINDOW_WAITING: str = "waiting_window"
WINDOW_PRE_OPEN: str = "pre_open_burst"
WINDOW_ACTIVE: str = "active_watch"
WINDOW_EXPIRED: str = "expired"
WINDOW_STATUSES: tuple[str, ...] = (
    WINDOW_WAITING,
    WINDOW_PRE_OPEN,
    WINDOW_ACTIVE,
    WINDOW_EXPIRED,
)
# Опрашиваем РЖД только в этих окнах: в waiting_window продажа ещё не открыта,
# в expired поездка прошла.
WATCHABLE_STATUSES: frozenset[str] = frozenset({WINDOW_PRE_OPEN, WINDOW_ACTIVE})

VALID_CAR_TYPES: tuple[str, ...] = ("coupe", "platzkart", "sv", "sitting", "luxury")
DEFAULT_CAR_TYPES: tuple[str, ...] = ("coupe", "platzkart", "sv")
# Нижние полки считаются только для купе/плацкарта: нечётные места 1, 3, 5...
# (или поле ``lower_seats`` из ответа РЖД); для остальных типов вагонов - 0.
LOWER_BERTH_CAR_TYPES: frozenset[str] = frozenset({"coupe", "platzkart"})

DEFAULT_API_URL: str = "https://ticket.rzd.ru/api/v1/railway-service/prices/train-pricing"
DEFAULT_SUGGEST_URL: str = "https://ticket.rzd.ru/api/v1/suggests"
DEFAULT_POLL_INTERVAL_SEC: float = 1800.0
DEFAULT_HTTP_TIMEOUT_SEC: float = 20.0
DEFAULT_HTTP_RETRIES: int = 2
MAX_HTTP_RETRY_DELAY_SEC: float = 8.0
DEFAULT_DB_COMMAND_TIMEOUT_SEC: float = 15.0
DEFAULT_DB_CONNECT_TIMEOUT_SEC: float = 10.0
DEFAULT_DSN_ENV: str = "DATABASE_URL"

TELEGRAM_SCRIPT: str = "agents/telegram_sender.py"
TELEGRAM_TIMEOUT_SEC: float = 30.0
MAX_NOTIFY_OFFERS: int = 5

SOURCE_ID_RE = re.compile(r"^[a-z0-9_-]+$")
ENV_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")

_STDIO_READY: bool = False


class RzhdWorkerError(RuntimeError):
    """Базовая ошибка вотчера РЖД: сеть, БД, конфиг станции."""


class RzdApiError(RzhdWorkerError):
    """Публичный API РЖД не ответил или вернул ошибку после всех попыток."""


def ensure_utf8_stdio() -> None:
    """Один раз переводит ``stdout``/``stderr`` в UTF-8 (кириллица в логах)."""
    global _STDIO_READY
    if _STDIO_READY:
        return
    configure_stdio()
    _STDIO_READY = True


def log(message: str) -> None:
    """Пишет диагностику в ``stderr`` (UTF-8, время МСК); ``stdout`` - JSON-события."""
    ensure_utf8_stdio()
    stamp = datetime.now(tz=MSK_FALLBACK).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", file=sys.stderr, flush=True)


def emit_event(worker: str, action: str, **fields: Any) -> None:
    """Пишет в ``stdout`` одну JSON-строку события (контракт «ядро ↔ воркер»)."""
    ensure_utf8_stdio()
    emit({"worker": worker, "worker_id": WORKER_ID, "action": action, **fields})


# ---------------------------------------------------------------------------
# Модели данных
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class WindowSnapshot:
    """Расчёт окна продажи для одного правила (``CONTRACT-RZHD.md`` §4)."""

    sales_open_date: date
    days_until_open: int
    status: str


@dataclass(frozen=True, slots=True)
class WatchRule:
    """Правило наблюдения: одно плечо поездки на конкретную дату."""

    from_station: str
    to_station: str
    target_date: date
    source_id: str = "manual"
    university_name: str = ""
    student_label: str = ""
    label: str = ""
    days_before_open: int = DEFAULT_DAYS_BEFORE_OPEN
    car_types: tuple[str, ...] = DEFAULT_CAR_TYPES
    max_price_rub: float | None = None
    academic_period: str | None = None
    is_active: bool = True
    rule_id: int | None = None

    @property
    def key(self) -> str:
        """Ключ дедупликации правил из БД и ``manual_rules`` конфига."""
        return (
            f"{self.source_id}:{self.from_station}:{self.to_station}:"
            f"{self.target_date.isoformat()}"
        )


@dataclass(frozen=True, slots=True)
class TrainOffer:
    """Нормализованное предложение РЖД: поезд, тип вагона, места, цена."""

    train_number: str
    travel_date: date
    car_type: str
    seats_available: int
    price_rub: float | None = None
    booking_url: str | None = None
    lower_seats_available: int = 0


@dataclass(frozen=True, slots=True)
class TelegramSettings:
    """Настройки уведомлений: вызов ``agents/telegram_sender.py``."""

    enabled: bool = True
    script: str = TELEGRAM_SCRIPT
    timeout_sec: float = TELEGRAM_TIMEOUT_SEC


@dataclass(frozen=True, slots=True)
class RzhdSettings:
    """Разобранный блок ``workers.rzhd`` (``rzhd_watcher``) из конфига."""

    config_path: Path
    enabled: bool = True
    poll_interval_sec: float = DEFAULT_POLL_INTERVAL_SEC
    api_url: str = DEFAULT_API_URL
    suggest_url: str = DEFAULT_SUGGEST_URL
    http_timeout_sec: float = DEFAULT_HTTP_TIMEOUT_SEC
    http_retries: int = DEFAULT_HTTP_RETRIES
    station_codes: Mapping[str, str] = field(default_factory=dict)
    telegram: TelegramSettings = field(default_factory=TelegramSettings)
    manual_rules: tuple[WatchRule, ...] = ()
    dsn_env: str = DEFAULT_DSN_ENV
    db_command_timeout_sec: float = DEFAULT_DB_COMMAND_TIMEOUT_SEC
    db_connect_timeout_sec: float = DEFAULT_DB_CONNECT_TIMEOUT_SEC
    prefer_lower_berth: bool = False


# ---------------------------------------------------------------------------
# Приведение типов JSON и безопасные хелперы
# ---------------------------------------------------------------------------
def as_text(value: Any, default: str = "") -> str:
    """Приводит значение JSON к строке (``None`` -> ``default``)."""
    if value is None:
        return default
    return str(value).strip()


def as_int(value: Any, default: int, *, minimum: int = 1) -> int:
    """Приводит значение JSON к целому с нижней границей."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, number)


def as_float(value: Any, default: float, *, minimum: float = 0.1) -> float:
    """Приводит значение JSON к числу с плавающей точкой и нижней границей."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, number)


def as_optional_float(value: Any) -> float | None:
    """Необязательное неотрицательное число (``None``/мусор -> ``None``)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def as_bool(value: Any, default: bool) -> bool:
    """Приводит значение JSON к ``bool`` (строки ``"false"``/``"0"`` дают ``False``)."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in {"", "0", "false", "no", "off"}


def _decimal_or_none(value: float | None) -> Decimal | None:
    """``float`` -> ``Decimal`` для колонок NUMERIC (иначе asyncpg ругается)."""
    if value is None:
        return None
    try:
        return Decimal(str(round(float(value), 2)))
    except (InvalidOperation, TypeError, ValueError):
        return None


def mask_dsn(dsn: str) -> str:
    """Скрывает пароль в DSN: ``postgresql://user:***@host:5432/db``."""
    text = (dsn or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return "***"
    if not parts.scheme:
        return "***"
    netloc = parts.hostname or ""
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    if parts.username:
        netloc = f"{parts.username}:***@{netloc}"
    return f"{parts.scheme}://{netloc}{parts.path}"


def load_env_file(path: Path | None = None, *, override: bool = False) -> int:
    """Загружает ``.env`` в ``os.environ`` (по умолчанию не перетирает окружение).

    Значения не логируются: в диагностику попадают только имена переменных.
    ``.env`` не читается и не печатается этим модулем - только через
    ``python-dotenv``/встроенный парсер в ``os.environ``.
    """
    candidate = Path(path) if path is not None else PROJECT_ROOT / ".env"
    if not candidate.is_file():
        return 0
    try:
        from dotenv import load_dotenv  # noqa: PLC0415 - опциональная зависимость
    except ImportError:
        return _load_env_file_fallback(candidate, override=override)
    try:
        loaded = load_dotenv(candidate, override=override)
    except OSError as exc:  # нечитаемый файл не должен ронять воркер
        log(f"ENV: не удалось прочитать {candidate.name}: {exc}")
        return 0
    return 1 if loaded else 0


def _load_env_file_fallback(path: Path, *, override: bool) -> int:
    """Минимальный парсер ``.env`` на случай отсутствия ``python-dotenv``."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        log(f"ENV: не удалось прочитать {path.name}: {exc}")
        return 0
    loaded = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = ENV_LINE_RE.match(line)
        if match is None:
            continue
        name, value = match.group(1), match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if override or not os.environ.get(name):
            os.environ[name] = value
            loaded += 1
    return loaded


# ---------------------------------------------------------------------------
# Конфигурация: workers.rzhd (или элемент workers[] с id = rzhd_watcher)
# ---------------------------------------------------------------------------
def require_http_url(url: Any, *, field_name: str) -> str:
    """Пропускает только ``http(s)``-URL с хостом (никаких ``file:``/``ftp:``)."""
    text = as_text(url)
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        raise ConfigError(f"{field_name}: only http(s) URLs are allowed, got {text!r}")
    return text


def load_config_document(path: Path) -> Mapping[str, Any]:
    """Читает ``config/orchestrator.json`` как UTF-8 (BOM допускается)."""
    try:
        raw = Path(path).read_bytes().decode("utf-8-sig")
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"config {path} is not valid UTF-8: {exc}") from exc
    try:
        document: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config {path}: invalid JSON at line {exc.lineno}: {exc.msg}") from exc
    if not isinstance(document, Mapping):
        raise ConfigError(f"config {path}: root must be a JSON object")
    return document


def extract_rzhd_block(document: Mapping[str, Any]) -> Mapping[str, Any]:
    """Достаёт блок ``workers.rzhd`` из конфига (три поддерживаемые формы).

    * объект ``workers`` -> ``workers.rzhd`` / ``workers.rzhd_watcher``;
    * массив ``workers`` -> элемент с ``id = rzhd_watcher`` (фактическая схема);
    * плоские ключи ``rzhd`` / ``rzhd_watcher`` в корне (тестовые конфиги).
    """
    workers = document.get("workers")
    block: Any = None
    if isinstance(workers, Mapping):
        for key in ("rzhd", "rzhd_watcher"):
            candidate = workers.get(key)
            if isinstance(candidate, Mapping):
                block = candidate
                break
    elif isinstance(workers, (list, tuple)):
        for item in workers:
            if isinstance(item, Mapping) and as_text(item.get("id")) in {"rzhd_watcher", "rzhd"}:
                block = item
                break
    if block is None:
        for key in ("rzhd", "rzhd_watcher"):
            candidate = document.get(key)
            if isinstance(candidate, Mapping):
                block = candidate
                break
    if not isinstance(block, Mapping):
        raise ConfigError("config: block 'workers.rzhd' (rzhd_watcher) is missing")
    return block


def parse_dsn_env(document: Mapping[str, Any]) -> str:
    """Имя переменной окружения с DSN (``storage.postgres.dsn_env``)."""
    storage = document.get("storage")
    if isinstance(storage, Mapping):
        postgres = storage.get("postgres")
        if isinstance(postgres, Mapping):
            value = as_text(postgres.get("dsn_env"))
            if value:
                return value
    return DEFAULT_DSN_ENV


def parse_station_codes(raw: Any) -> dict[str, str]:
    """Таблица станция -> код РЖД (необязательные override'ы из конфига)."""
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, str] = {}
    for name, code in raw.items():
        station = as_text(name)
        value = as_text(code)
        if station and value.isdigit():
            result[station] = value
    return result


def parse_car_types(raw: Any, *, field_name: str = "car_types") -> tuple[str, ...]:
    """Валидирует список типов вагонов (``coupe``/``platzkart``/``sv``/...)."""
    if raw is None:
        return DEFAULT_CAR_TYPES
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [as_text(part) for part in raw if as_text(part)]
    else:
        raise ConfigError(f"{field_name} must be an array of car types")
    normalized: list[str] = []
    for item in items:
        value = item.lower()
        if value not in VALID_CAR_TYPES:
            raise ConfigError(f"{field_name}: unknown car type {item!r}")
        if value not in normalized:
            normalized.append(value)
    return tuple(normalized) or DEFAULT_CAR_TYPES


def parse_car_types_from_db(raw: Any) -> tuple[str, ...]:
    """Читает ``TEXT[]`` из БД: неизвестные значения отбрасываются (не 500)."""
    if isinstance(raw, (list, tuple)):
        values = [as_text(item).lower() for item in raw]
    elif isinstance(raw, str):
        values = [part.strip().lower() for part in raw.strip("{}").split(",")]
    else:
        values = []
    normalized = tuple(dict.fromkeys(v for v in values if v in VALID_CAR_TYPES))
    return normalized or DEFAULT_CAR_TYPES


def parse_manual_rules(raw: Any) -> tuple[WatchRule, ...]:
    """Разбирает ``manual_rules``: разовые даты, добавленные вручную в конфиге."""
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ConfigError("workers.rzhd.manual_rules must be an array")
    rules: list[WatchRule] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ConfigError(f"manual_rules[{index}]: must be an object")
        from_station = as_text(item.get("from_station"))
        to_station = as_text(item.get("to_station"))
        if not from_station or not to_station:
            raise ConfigError(f"manual_rules[{index}]: from_station and to_station are required")
        target_raw = as_text(item.get("target_date"))
        try:
            target_date = date.fromisoformat(target_raw)
        except ValueError as exc:
            raise ConfigError(
                f"manual_rules[{index}]: target_date must be YYYY-MM-DD, got {target_raw!r}"
            ) from exc
        source_id = as_text(item.get("source_id")) or "manual"
        if not SOURCE_ID_RE.match(source_id):
            raise ConfigError(f"manual_rules[{index}]: source_id must match ^[a-z0-9_-]+$")
        rules.append(
            WatchRule(
                from_station=from_station,
                to_station=to_station,
                target_date=target_date,
                source_id=source_id,
                university_name=as_text(item.get("university_name")),
                student_label=as_text(item.get("student_label")),
                label=as_text(item.get("label")) or f"{from_station} -> {to_station}",
                days_before_open=as_int(
                    item.get("days_before_open"), DEFAULT_DAYS_BEFORE_OPEN, minimum=1
                ),
                car_types=parse_car_types(
                    item.get("car_types"), field_name=f"manual_rules[{index}].car_types"
                ),
                max_price_rub=as_optional_float(item.get("max_price_rub")),
                academic_period=as_text(item.get("academic_period")) or None,
                is_active=as_bool(item.get("is_active"), True),
            )
        )
    return tuple(rules)


def load_rzhd_settings(path: Path = DEFAULT_CONFIG) -> RzhdSettings:
    """Читает и валидирует блок ``workers.rzhd`` из ``config/orchestrator.json``."""
    document = load_config_document(path)
    block = extract_rzhd_block(document)
    telegram_block = block.get("telegram")
    telegram_raw: Mapping[str, Any] = telegram_block if isinstance(telegram_block, Mapping) else {}
    route_defaults_block = block.get("route_defaults")
    route_defaults: Mapping[str, Any] = (
        route_defaults_block if isinstance(route_defaults_block, Mapping) else {}
    )
    api_url = require_http_url(as_text(block.get("api_url"), DEFAULT_API_URL), field_name="api_url")
    suggest_url = require_http_url(
        as_text(block.get("suggest_url"), DEFAULT_SUGGEST_URL), field_name="suggest_url"
    )
    return RzhdSettings(
        config_path=Path(path),
        enabled=as_bool(block.get("enabled"), True),
        poll_interval_sec=as_float(
            block.get("poll_interval_sec"), DEFAULT_POLL_INTERVAL_SEC, minimum=30.0
        ),
        api_url=api_url,
        suggest_url=suggest_url,
        http_timeout_sec=as_float(
            block.get("http_timeout_sec"), DEFAULT_HTTP_TIMEOUT_SEC, minimum=1.0
        ),
        http_retries=as_int(block.get("http_retries"), DEFAULT_HTTP_RETRIES, minimum=0),
        station_codes=parse_station_codes(block.get("station_codes")),
        telegram=TelegramSettings(
            enabled=as_bool(telegram_raw.get("enabled"), True),
            script=as_text(telegram_raw.get("script"), TELEGRAM_SCRIPT) or TELEGRAM_SCRIPT,
            timeout_sec=as_float(
                telegram_raw.get("timeout_sec"), TELEGRAM_TIMEOUT_SEC, minimum=1.0
            ),
        ),
        manual_rules=parse_manual_rules(block.get("manual_rules")),
        dsn_env=parse_dsn_env(document),
        prefer_lower_berth=as_bool(
            route_defaults.get("prefer_lower_berth", block.get("prefer_lower_berth")),
            False,
        ),
    )


# ---------------------------------------------------------------------------
# Окно продажи 90 дней (CONTRACT-RZHD.md §4)
# ---------------------------------------------------------------------------
def sales_open_date(target_date: date, days_before_open: int = DEFAULT_DAYS_BEFORE_OPEN) -> date:
    """Дата открытия продажи: ``target_date - days_before_open``."""
    return target_date - timedelta(days=max(1, int(days_before_open)))


def compute_window(
    target_date: date,
    days_before_open: int = DEFAULT_DAYS_BEFORE_OPEN,
    *,
    today: date | None = None,
) -> WindowSnapshot:
    """Считает окно продажи и статус правила относительно ``today``.

    Границы (``CONTRACT-RZHD.md`` §4): ``expired`` (поездка прошла) ->
    ``waiting_window`` (>3 дн. до открытия) -> ``pre_open_burst`` (1..3 дня) ->
    ``active_watch`` (продажа открыта: ``days_until_open <= 0``).
    """
    current = today or datetime.now(tz=MSK_FALLBACK).date()
    opened = sales_open_date(target_date, days_before_open)
    days_until_open = (opened - current).days
    if target_date < current:
        status = WINDOW_EXPIRED
    elif days_until_open > PRE_OPEN_BURST_DAYS:
        status = WINDOW_WAITING
    elif days_until_open > 0:
        status = WINDOW_PRE_OPEN
    else:
        status = WINDOW_ACTIVE
    return WindowSnapshot(
        sales_open_date=opened, days_until_open=days_until_open, status=status
    )


def is_watchable(window: WindowSnapshot) -> bool:
    """``True``, если по правилу пора опрашивать РЖД (``pre_open_burst``/``active_watch``)."""
    return window.status in WATCHABLE_STATUSES


# ---------------------------------------------------------------------------
# Разбор ответов публичного API РЖД (best-effort: неизвестные поля пропускаем)
# ---------------------------------------------------------------------------
CAR_TYPE_ALIASES: tuple[tuple[str, str], ...] = (
    ("плацкартный", "platzkart"),
    ("сидячий вагон", "sitting"),
    ("плацкарт", "platzkart"),
    ("сидячий", "sitting"),
    ("luxury", "luxury"),
    ("coupe", "coupe"),
    ("platzkart", "platzkart"),
    ("sitting", "sitting"),
    ("люкс", "luxury"),
    ("купе", "coupe"),
    ("св", "sv"),
    ("sv", "sv"),
)


def normalize_car_type(raw: Any) -> str | None:
    """Приводит название типа вагона РЖД (``Купе``/``СВ``/``Плацкарт``) к enum."""
    text = as_text(raw).lower().replace("ё", "е")
    if not text:
        return None
    for alias, canonical in CAR_TYPE_ALIASES:
        if alias in text:
            return canonical
    return None


def _first_text(mapping: Mapping[str, Any], keys: Sequence[str]) -> str:
    """Первое непустое строковое значение по списку ключей."""
    for key in keys:
        value = mapping.get(key)
        if value is None:
            continue
        text = as_text(value)
        if text:
            return text
    return ""


def _first_number(mapping: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    """Первое число по списку ключей (строки с пробелами/запятой допустимы)."""
    for key in keys:
        value = mapping.get(key)
        if value is None or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return float(value)
        text = as_text(value).replace(" ", "").replace(",", ".")
        try:
            return float(text)
        except ValueError:
            continue
    return None


def _first_int(mapping: Mapping[str, Any], keys: Sequence[str]) -> int | None:
    """Первое целое по списку ключей (``None`` если нет ни одного)."""
    number = _first_number(mapping, keys)
    return int(number) if number is not None else None


def _parse_date(value: str, fallback: date) -> date:
    """Дата из ISO (``YYYY-MM-DD...``) или ``DD.MM.YYYY``; иначе ``fallback``."""
    text = (value or "").strip()
    for candidate in (text, text[:10]):
        if not candidate:
            continue
        try:
            return date.fromisoformat(candidate)
        except ValueError:
            continue
    parts = text.split(".")
    if len(parts) == 3 and all(part.isdigit() for part in parts):
        try:
            return date(int(parts[2]), int(parts[1]), int(parts[0]))
        except ValueError:
            return fallback
    return fallback


def extract_suggest_code(payload: Any, station: str) -> str | None:
    """Код станции (``expressCode``) из ответа ``suggests`` РЖД."""
    items = payload if isinstance(payload, list) else None
    if items is None and isinstance(payload, Mapping):
        for key in ("suggestions", "Suggestions", "items", "data"):
            value = payload.get(key)
            if isinstance(value, list):
                items = value
                break
    if not items:
        return None
    needle = station.strip().lower()
    fallback: str | None = None
    for item in items:
        if not isinstance(item, Mapping):
            continue
        code = _first_text(item, ("expressCode", "ExpressCode", "code", "Code", "crmCode"))
        if not code or not code.isdigit():
            continue
        name = _first_text(item, ("name", "Name", "fullName", "stationName")).lower()
        if needle and needle in name:
            return code
        if fallback is None:
            fallback = code
    return fallback


LOWER_SEAT_KEYS: tuple[str, ...] = (
    "lowerSeats",
    "LowerSeats",
    "lower_seats",
    "lowerSeatsCount",
    "LowerSeatsCount",
    "lowerBerths",
    "lower_berth_seats",
)
SEAT_LIST_KEYS: tuple[str, ...] = (
    "seats",
    "Seats",
    "places",
    "Places",
    "seatNumbers",
    "SeatNumbers",
    "freeSeats",
    "FreeSeats",
    "numbers",
    "Numbers",
)


def extract_seat_numbers(car: Mapping[str, Any]) -> list[int]:
    """Номера мест из поля-массива ответа РЖД (``seats: [1, 3, 5]``)."""
    for key in SEAT_LIST_KEYS:
        value = car.get(key)
        if not isinstance(value, (list, tuple)):
            continue
        numbers: list[int] = []
        for item in value:
            text = as_text(item)
            if text.isdigit():
                numbers.append(int(text))
        if numbers:
            return numbers
    return []


def count_lower_seats(
    car: Mapping[str, Any],
    car_type: str,
    seats: int,
    *,
    seat_numbers: Sequence[int] = (),
) -> int:
    """Нижние места вагона (купе/плацкарт): поля ``lower_seats*`` РЖД или нечётные места.

    Порядок: явное поле ``lower_seats*`` из ответа РЖД -> список номеров мест
    (нечётные ``1, 3, 5...``) -> оценка по числу свободных мест для купе и
    плацкарта ``(seats + 1) // 2``. Для остальных типов вагонов - 0.
    """
    total = max(0, int(seats))
    if total <= 0:
        return 0
    explicit = _first_int(car, LOWER_SEAT_KEYS)
    if explicit is not None:
        return max(0, min(total, explicit))
    if seat_numbers:
        lower = sum(1 for number in seat_numbers if number % 2 == 1)
        return min(total, lower)
    if car_type in LOWER_BERTH_CAR_TYPES:
        return min(total, (total + 1) // 2)
    return 0


def parse_prices_payload(payload: Any, *, travel_date: date) -> list[TrainOffer]:
    """Нормализует ответ поиска билетов РЖД в список :class:`TrainOffer`.

    Поддерживаются ключи ``Trains``/``trains``/``tp`` и ``Cars``/``cars``;
    неизвестные структуры и поля пропускаются без исключений (API РЖД не
    документирован и меняется, вотчер не должен падать из-за нового поля).
    """
    if not isinstance(payload, Mapping):
        return []
    trains = payload.get("Trains") or payload.get("trains") or payload.get("tp") or []
    if not isinstance(trains, list):
        return []
    offers: list[TrainOffer] = []
    for train in trains:
        if not isinstance(train, Mapping):
            continue
        number = _first_text(
            train, ("number", "Number", "numberToShow", "trainNumber", "train")
        )
        train_date = _parse_date(
            _first_text(train, ("date0", "Date0", "departureDate", "date")), travel_date
        )
        booking_url = _first_text(train, ("bookingUrl", "booking_url", "url")) or None
        cars = train.get("Cars") or train.get("cars") or []
        if not isinstance(cars, list):
            continue
        for car in cars:
            if not isinstance(car, Mapping):
                continue
            car_type = normalize_car_type(
                _first_text(
                    car,
                    ("type", "Type", "carType", "CarType", "typeName", "carTypeName", "name"),
                )
            )
            if car_type is None:
                continue
            seat_numbers = extract_seat_numbers(car)
            seats = _first_int(
                car, ("freeSeats", "FreeSeats", "seats", "Seats", "freeSeatsCount")
            )
            if seats is None and seat_numbers:
                seats = len(seat_numbers)
            if seats is None:
                continue
            price = _first_number(
                car, ("tariff", "Tariff", "minPrice", "MinPrice", "price", "Price", "priceRub")
            )
            offers.append(
                TrainOffer(
                    train_number=number or "",
                    travel_date=train_date,
                    car_type=car_type,
                    seats_available=max(0, seats),
                    price_rub=price,
                    booking_url=booking_url,
                    lower_seats_available=count_lower_seats(
                        car, car_type, seats, seat_numbers=seat_numbers
                    ),
                )
            )
    return offers


def offer_matches(offer: TrainOffer, rule: WatchRule) -> bool:
    """Фильтр предложения: есть места, тип вагона разрешён, цена в лимите."""
    if offer.seats_available <= 0:
        return False
    if rule.car_types and offer.car_type not in rule.car_types:
        return False
    if (
        rule.max_price_rub is not None
        and offer.price_rub is not None
        and offer.price_rub > rule.max_price_rub
    ):
        return False
    return True


def select_offers(
    offers: Sequence[TrainOffer],
    rule: WatchRule,
    *,
    prefer_lower_berth: bool = False,
) -> list[TrainOffer]:
    """Отфильтрованные предложения по правилу.

    Без ``prefer_lower_berth`` - сначала самые дешёвые; с ним - сначала
    предложения с нижними полками, внутри группы - по цене.
    """
    matched = [offer for offer in offers if offer_matches(offer, rule)]
    if prefer_lower_berth:
        matched.sort(
            key=lambda offer: (
                offer.lower_seats_available <= 0,
                offer.price_rub is None,
                offer.price_rub or 0.0,
            )
        )
    else:
        matched.sort(key=lambda offer: (offer.price_rub is None, offer.price_rub or 0.0))
    return matched


def format_offer_message(
    rule: WatchRule, window: WindowSnapshot, offers: Sequence[TrainOffer]
) -> str:
    """Текст уведомления в Telegram по найденным предложениям правила."""
    who = rule.student_label or rule.university_name or rule.source_id
    lines = [
        f"РЖД: {who}",
        f"{rule.from_station} -> {rule.to_station}, {rule.target_date.isoformat()} "
        f"(продажа с {window.sales_open_date.isoformat()}, окно: {window.status})",
    ]
    for offer in list(offers)[:MAX_NOTIFY_OFFERS]:
        price = f"{offer.price_rub:g} RUB" if offer.price_rub is not None else "цена н/д"
        lines.append(
            f"- поезд {offer.train_number or '?'}, {offer.car_type}: "
            f"мест {offer.seats_available} (нижних мест {offer.lower_seats_available}), {price}"
        )
        if offer.booking_url:
            lines.append(f"  {offer.booking_url}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTTP-клиент публичного поиска РЖД: таймауты, retry, без секретов в логах
# ---------------------------------------------------------------------------
SleeperFn = Callable[[float], Awaitable[Any]]


class RzdClient:
    """Клиент публичного API РЖД (suggests + prices/train-pricing).

    Таймаут и число повторов берутся из ``workers.rzhd`` (``http_timeout_sec``,
    ``http_retries``). Повторяются только сетевые ошибки, ``429`` и ``5xx``;
    ``4xx`` (кроме 429) - ошибка контракта, сразу :class:`RzdApiError`.
    Секретов в запросах нет, в лог уходят только метки операций.
    """

    def __init__(
        self,
        settings: RzhdSettings,
        *,
        client: Any = None,
        sleeper: SleeperFn | None = None,
    ) -> None:
        self._settings = settings
        self._client = client
        self._owns_client = client is None
        self._sleep = sleeper or asyncio.sleep
        self._station_cache: dict[str, str | None] = {}

    async def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import httpx  # noqa: PLC0415 - опциональная зависимость
        except ImportError as exc:
            raise RzhdWorkerError(
                "httpx is not installed: run 'uv pip install -r requirements.txt'"
            ) from exc
        self._client = httpx.AsyncClient(
            timeout=self._settings.http_timeout_sec,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        return self._client

    async def close(self) -> None:
        """Закрывает собственный ``httpx.AsyncClient`` (ошибки не роняют воркер)."""
        if self._client is None or not self._owns_client:
            return
        close = getattr(self._client, "aclose", None)
        if callable(close):
            with contextlib.suppress(Exception):
                await close()
        self._client = None

    async def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        label: str,
    ) -> Any:
        """GET/POST JSON с повторами; ``:raises RzdApiError`` после всех попыток."""
        client = await self._ensure_client()
        attempts = max(1, self._settings.http_retries + 1)
        last_error = ""
        for attempt in range(1, attempts + 1):
            try:
                response = await asyncio.wait_for(
                    client.request(method, url, params=params, json=json_body),
                    timeout=self._settings.http_timeout_sec,
                )
            except Exception as exc:  # noqa: BLE001 - сеть/таймаут httpx: повторяем
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                status_code = int(getattr(response, "status_code", 0) or 0)
                if 200 <= status_code < 300:
                    try:
                        return response.json()
                    except ValueError as exc:
                        last_error = f"invalid JSON: {exc}"
                elif status_code == 429 or status_code >= 500:
                    last_error = f"HTTP {status_code}"
                else:
                    raise RzdApiError(f"{label}: HTTP {status_code}")
            if attempt < attempts:
                delay = min(1.5 * (2 ** (attempt - 1)), MAX_HTTP_RETRY_DELAY_SEC)
                log(
                    f"РЖД: {label} попытка {attempt}/{attempts} не удалась "
                    f"({last_error}); повтор через {delay:g}с"
                )
                await self._sleep(delay)
        raise RzdApiError(f"{label}: {last_error or 'нет ответа'}")

    async def resolve_station_code(self, station: str) -> str | None:
        """Код станции РЖД: override из конфига или ``suggests`` (с кэшем)."""
        name = as_text(station)
        if not name:
            return None
        override = self._settings.station_codes.get(name)
        if override:
            return override
        if name in self._station_cache:
            return self._station_cache[name]
        url = f"{self._settings.suggest_url}?Query={quote(name)}&TransportType=train"
        try:
            payload = await self._request_json("GET", url, label=f"suggest {name}")
        except RzdApiError as exc:
            log(f"РЖД: не удалось определить код станции {name!r}: {exc}")
            self._station_cache[name] = None
            return None
        code = extract_suggest_code(payload, name)
        self._station_cache[name] = code
        if not code:
            log(f"РЖД: код станции {name!r} не найден в подсказках")
        return code

    async def search_offers(self, rule: WatchRule, travel_date: date) -> list[TrainOffer]:
        """Поиск поездов и мест по направлению правила на дату поездки."""
        code_from = await self.resolve_station_code(rule.from_station)
        code_to = await self.resolve_station_code(rule.to_station)
        if not code_from or not code_to:
            log(
                f"РЖД: пропуск {rule.from_station} -> {rule.to_station}: "
                "код станции не определён"
            )
            return []
        body: dict[str, Any] = {
            "dir": 0,
            "tfl": 3,
            "code0": code_from,
            "code1": code_to,
            "dt0": travel_date.isoformat(),
            "origin": "",
            "checkSeats": True,
            "md5": "",
            "carGroup": "",
            "carNumber": "",
            "trainNumber": "",
            "withoutSeats": False,
            "nr": 0,
        }
        payload = await self._request_json(
            "POST",
            self._settings.api_url,
            params={"service_provider": "B2B_RZD"},
            json_body=body,
            label=f"prices {rule.from_station}->{rule.to_station} {travel_date.isoformat()}",
        )
        return parse_prices_payload(payload, travel_date=travel_date)


# ---------------------------------------------------------------------------
# Telegram: отправка через agents/telegram_sender.py (если заданы ENV)
# ---------------------------------------------------------------------------
NotifyFn = Callable[[str], Awaitable[bool]]


def telegram_credentials() -> tuple[str, str]:
    """Токен и chat_id из окружения (``TELEGRAM_*`` или ``ENV_TELEGRAM_*``)."""
    token = (
        os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("ENV_TELEGRAM_BOT_TOKEN") or ""
    )
    chat_id = (
        os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("ENV_TELEGRAM_CHAT_ID") or ""
    )
    return token.strip(), chat_id.strip()


async def send_telegram_notification(
    text: str,
    settings: RzhdSettings,
    *,
    project_root: Path = PROJECT_ROOT,
) -> bool:
    """Отправляет текст через ``agents/telegram_sender.py`` отдельным процессом.

    Уведомление отправляется только если в окружении есть и токен, и чат
    (``TELEGRAM_BOT_TOKEN`` + ``TELEGRAM_CHAT_ID``). Значения передаются
    дочернему процессу через ``ENV_TELEGRAM_*`` и никогда не логируются.
    """
    token, chat_id = telegram_credentials()
    if not token or not chat_id:
        log("Telegram: TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID не заданы - уведомление пропущено")
        return False
    if not settings.telegram.enabled:
        log("Telegram: канал выключен в конфиге (workers.rzhd.telegram.enabled=false)")
        return False
    script = Path(settings.telegram.script)
    if not script.is_absolute():
        script = project_root / script
    if not script.is_file():
        log(f"Telegram: скрипт {script.name} не найден - уведомление пропущено")
        return False
    env = dict(os.environ)
    env.setdefault("ENV_TELEGRAM_BOT_TOKEN", token)
    env.setdefault("ENV_TELEGRAM_CHAT_ID", chat_id)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(script),
        text,
        "--config",
        str(settings.config_path),
        cwd=str(project_root),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        await asyncio.wait_for(process.communicate(), timeout=settings.telegram.timeout_sec)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        with contextlib.suppress(Exception):
            await process.wait()
        log("Telegram: таймаут отправки - уведомление не доставлено")
        return False
    delivered = int(process.returncode or 0) == 0
    if not delivered:
        log(f"Telegram: telegram_sender.py завершился с кодом {process.returncode}")
    return delivered


# ---------------------------------------------------------------------------
# PostgreSQL (роль navigator_worker + RLS): параметризованные SQL
# ---------------------------------------------------------------------------
SQL_FETCH_RULES: str = """
SELECT id, source_id, university_name, student_label, label,
       from_station, to_station, target_date, days_before_open,
       car_types, max_price_rub, academic_period, is_active
FROM rzhd_watch_rules
WHERE is_active
ORDER BY target_date, id
"""

SQL_UPSERT_RULE: str = """
INSERT INTO rzhd_watch_rules (
    source_id, university_name, student_label, label, from_station, to_station,
    target_date, days_before_open, car_types, max_price_rub, academic_period
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::text[], $10, $11)
ON CONFLICT (source_id, from_station, to_station, target_date) DO UPDATE
SET university_name = EXCLUDED.university_name,
    student_label   = EXCLUDED.student_label,
    label           = EXCLUDED.label,
    days_before_open = EXCLUDED.days_before_open,
    car_types       = EXCLUDED.car_types,
    max_price_rub   = EXCLUDED.max_price_rub,
    academic_period = EXCLUDED.academic_period
RETURNING id
"""

SQL_TOUCH_RULE: str = """
UPDATE rzhd_watch_rules
SET last_checked_at = now()
WHERE id = $1
"""

SQL_TICKET_INSERT: str = """
INSERT INTO rzhd_tickets (
    direction_from, direction_to, travel_date, train_number, car_type,
    seats_available, price_rub, booking_url, status, passenger_name,
    trip_window_start, trip_window_end, raw
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13::jsonb)
ON CONFLICT (direction_from, direction_to, travel_date, train_number, car_type)
DO NOTHING
RETURNING id
"""

SQL_TICKET_UPDATE_BY_KEY: str = """
UPDATE rzhd_tickets
SET seats_available = $6, price_rub = $7, booking_url = $8, status = $9,
    passenger_name = $10, trip_window_start = $11, trip_window_end = $12,
    raw = COALESCE($13::jsonb, rzhd_tickets.raw)
WHERE direction_from = $1 AND direction_to = $2 AND travel_date = $3
  AND train_number = $4 AND car_type = $5
RETURNING id
"""

SQL_TICKET_NOTIFIED: str = """
UPDATE rzhd_tickets
SET notified_at = now()
WHERE id = $1
"""


def _coerce_date(value: Any) -> date:
    """Дата из ``date``/``datetime``/ISO-строки (иначе :class:`RzhdWorkerError`)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = as_text(value)
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise RzhdWorkerError(f"некорректная дата правила: {value!r}") from exc


def rule_from_row(row: Mapping[str, Any]) -> WatchRule:
    """Строка ``rzhd_watch_rules`` (asyncpg Record/dict) -> :class:`WatchRule`."""
    max_price = row.get("max_price_rub")
    rule_id = row.get("id")
    return WatchRule(
        from_station=as_text(row.get("from_station")),
        to_station=as_text(row.get("to_station")),
        target_date=_coerce_date(row.get("target_date")),
        source_id=as_text(row.get("source_id"), "manual") or "manual",
        university_name=as_text(row.get("university_name")),
        student_label=as_text(row.get("student_label")),
        label=as_text(row.get("label")),
        days_before_open=as_int(
            row.get("days_before_open"), DEFAULT_DAYS_BEFORE_OPEN, minimum=1
        ),
        car_types=parse_car_types_from_db(row.get("car_types")),
        max_price_rub=float(max_price) if max_price is not None else None,
        academic_period=as_text(row.get("academic_period")) or None,
        is_active=as_bool(row.get("is_active"), True),
        rule_id=int(rule_id) if rule_id is not None else None,
    )


class RzhdGateway:
    """Шлюз PostgreSQL ``rzhd_watch_rules``/``rzhd_tickets`` (navigator_worker).

    Все запросы параметризованы (``$1, $2...``), ``DELETE`` не используется:
    правила отключаются флагом ``is_active``. RLS-политика
    ``rzhd_watch_rules_worker_all`` разрешает роли работу со строками правил.
    """

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def fetch_active_rules(self) -> list[WatchRule]:
        """Активные правила (``WHERE is_active``); RLS отдаёт строки роли."""
        rows = await self._pool.fetch(SQL_FETCH_RULES)
        return [rule_from_row(row) for row in rows]

    async def upsert_rule(self, rule: WatchRule) -> int:
        """UPSERT правила по ``(source_id, from_station, to_station, target_date)``."""
        row = await self._pool.fetchrow(
            SQL_UPSERT_RULE,
            rule.source_id,
            rule.university_name,
            rule.student_label,
            rule.label,
            rule.from_station,
            rule.to_station,
            rule.target_date,
            int(rule.days_before_open),
            list(rule.car_types),
            _decimal_or_none(rule.max_price_rub),
            rule.academic_period,
        )
        if row is None:
            raise RzhdWorkerError("rzhd_watch_rules: UPSERT не вернул id")
        return int(row["id"])

    async def touch_rule(self, rule_id: int) -> None:
        """Отметка ``last_checked_at`` по проверенному правилу."""
        await self._pool.execute(SQL_TOUCH_RULE, rule_id)

    async def upsert_ticket(
        self, rule: WatchRule, offer: TrainOffer, window: WindowSnapshot
    ) -> tuple[int, bool]:
        """UPSERT предложения в ``rzhd_tickets``; ``(id, created)``."""
        raw = json.dumps(
            {
                "source_id": rule.source_id,
                "student_label": rule.student_label,
                "window_status": window.status,
                "sales_open_date": window.sales_open_date.isoformat(),
                "seats_available": offer.seats_available,
                "lower_seats_available": offer.lower_seats_available,
                "price_rub": offer.price_rub,
            },
            ensure_ascii=False,
        )
        args: tuple[Any, ...] = (
            rule.from_station,
            rule.to_station,
            offer.travel_date,
            offer.train_number,
            offer.car_type,
            max(0, offer.seats_available),
            _decimal_or_none(offer.price_rub),
            offer.booking_url,
            "available" if offer.seats_available > 0 else "watching",
            rule.student_label or None,
            offer.travel_date,
            offer.travel_date,
            raw,
        )
        async with self._pool.acquire() as conn:
            inserted = await conn.fetchrow(SQL_TICKET_INSERT, *args)
            if inserted is not None:
                return int(inserted["id"]), True
            updated = await conn.fetchrow(SQL_TICKET_UPDATE_BY_KEY, *args)
        if updated is None:
            raise RzhdWorkerError("rzhd_tickets: UPSERT не вернул id")
        return int(updated["id"]), False

    async def mark_ticket_notified(self, ticket_id: int) -> None:
        """Отметка ``notified_at`` после успешной отправки уведомления."""
        await self._pool.execute(SQL_TICKET_NOTIFIED, ticket_id)


# ---------------------------------------------------------------------------
# Вотчер: правила -> окно -> поиск РЖД -> rzhd_tickets -> Telegram
# ---------------------------------------------------------------------------
class RzhdWatcher:
    """Один прогон мониторинга (``--once``) или сервис-цикл."""

    def __init__(
        self,
        settings: RzhdSettings,
        *,
        gateway: Any = None,
        rzd_client: Any = None,
        notifier: NotifyFn | None = None,
    ) -> None:
        self._settings = settings
        self._gateway = gateway
        self._rzd = rzd_client
        self._notifier = notifier or (
            lambda text: send_telegram_notification(text, settings)
        )

    def collect_rules(self, db_rules: Sequence[WatchRule]) -> list[WatchRule]:
        """Активные правила из БД + ``manual_rules`` конфига (без дублей по ключу)."""
        collected: dict[str, WatchRule] = {}
        for rule in (*db_rules, *self._settings.manual_rules):
            if not rule.is_active:
                continue
            collected.setdefault(rule.key, rule)
        return list(collected.values())

    async def run_once(self, *, today: date | None = None) -> dict[str, Any]:
        """Полный проход по правилам; возвращает счётчики для события ``stdout``."""
        current = today or datetime.now(tz=MSK_FALLBACK).date()
        db_rules: list[WatchRule] = []
        if self._gateway is not None:
            try:
                db_rules = await self._gateway.fetch_active_rules()
            except Exception as exc:  # noqa: BLE001 - сбой БД не должен ронять прогон
                log(
                    "БД: не удалось прочитать rzhd_watch_rules: "
                    f"{type(exc).__name__}: {exc}"
                )
        rules = self.collect_rules(db_rules)
        summary: dict[str, Any] = {
            "rules": len(rules),
            "watchable": 0,
            "offers": 0,
            "stored": 0,
            "notified": 0,
            "today": current.isoformat(),
        }
        for rule in rules:
            window = compute_window(rule.target_date, rule.days_before_open, today=current)
            log(
                f"[{rule.source_id}] {rule.from_station} -> {rule.to_station} "
                f"{rule.target_date.isoformat()}: окно={window.status} "
                f"(продажа с {window.sales_open_date.isoformat()}, "
                f"дней до открытия={window.days_until_open})"
            )
            if not is_watchable(window):
                continue
            summary["watchable"] += 1
            offers = await self._search(rule)
            matched = select_offers(
                offers, rule, prefer_lower_berth=self._settings.prefer_lower_berth
            )
            fresh: list[TrainOffer] = []
            notified_ids: list[int] = []
            for offer in matched:
                summary["offers"] += 1
                if self._gateway is None:
                    fresh.append(offer)
                    continue
                try:
                    ticket_id, created = await self._gateway.upsert_ticket(
                        rule, offer, window
                    )
                except Exception as exc:  # noqa: BLE001 - сбой одной строки не роняет прогон
                    log(
                        f"[{rule.source_id}] БД: не удалось сохранить рейс "
                        f"{offer.train_number}: {type(exc).__name__}: {exc}"
                    )
                    continue
                summary["stored"] += 1
                if created and offer.seats_available > 0:
                    fresh.append(offer)
                    notified_ids.append(ticket_id)
            if fresh:
                text = format_offer_message(rule, window, fresh)
                delivered = await self._notify(text)
                if delivered:
                    summary["notified"] += 1
                    await self._mark_notified(notified_ids)
            if rule.rule_id is not None and self._gateway is not None:
                try:
                    await self._gateway.touch_rule(rule.rule_id)
                except Exception as exc:  # noqa: BLE001 - метка времени не критична
                    log(f"[{rule.source_id}] БД: last_checked_at не обновлён: {exc}")
        return summary

    async def _search(self, rule: WatchRule) -> list[TrainOffer]:
        """Поиск по правилу; ошибка РЖД логируется и не роняет остальные правила."""
        if self._rzd is None:
            log(f"[{rule.source_id}] клиент РЖД не настроен: поиск пропущен")
            return []
        try:
            return await self._rzd.search_offers(rule, rule.target_date)
        except RzdApiError as exc:
            log(
                f"[{rule.source_id}] РЖД: ошибка поиска "
                f"{rule.from_station} -> {rule.to_station}: {exc}"
            )
        except Exception as exc:  # noqa: BLE001 - сбой одного направления не роняет прогон
            log(f"[{rule.source_id}] РЖД: неожиданная ошибка: {type(exc).__name__}: {exc}")
        return []

    async def _notify(self, text: str) -> bool:
        """Отправка уведомления (ошибка канала не роняет прогон)."""
        try:
            return bool(await self._notifier(text))
        except Exception as exc:  # noqa: BLE001 - сбой Telegram не должен ронять вотчер
            log(f"Telegram: ошибка отправки: {type(exc).__name__}: {exc}")
            return False

    async def _mark_notified(self, ticket_ids: Sequence[int]) -> None:
        """Отметка ``notified_at`` по доставленным предложениям."""
        if self._gateway is None:
            return
        for ticket_id in ticket_ids:
            try:
                await self._gateway.mark_ticket_notified(ticket_id)
            except Exception as exc:  # noqa: BLE001 - метка времени не критична
                log(f"БД: notified_at не обновлён для #{ticket_id}: {exc}")


def describe_rules(
    rules: Sequence[WatchRule], *, today: date | None = None
) -> list[dict[str, Any]]:
    """Описание правил с окнами для ``--dry-run`` (без сети и без БД)."""
    items: list[dict[str, Any]] = []
    for rule in rules:
        window = compute_window(rule.target_date, rule.days_before_open, today=today)
        items.append(
            {
                "source_id": rule.source_id,
                "university_name": rule.university_name,
                "student_label": rule.student_label,
                "label": rule.label,
                "from_station": rule.from_station,
                "to_station": rule.to_station,
                "target_date": rule.target_date.isoformat(),
                "days_before_open": rule.days_before_open,
                "sales_open_date": window.sales_open_date.isoformat(),
                "days_until_open": window.days_until_open,
                "window_status": window.status,
                "car_types": list(rule.car_types),
                "max_price_rub": rule.max_price_rub,
                "is_active": rule.is_active,
            }
        )
    return items


# ---------------------------------------------------------------------------
# PostgreSQL-пул и CLI
# ---------------------------------------------------------------------------
async def create_database_pool(settings: RzhdSettings) -> Any:
    """Создаёт пул ``asyncpg`` по DSN из окружения (``settings.dsn_env``)."""
    dsn = os.environ.get(settings.dsn_env, "").strip()
    if not dsn:
        raise ConfigError(f"{settings.dsn_env} is not set: PostgreSQL is unavailable")
    try:
        import asyncpg  # noqa: PLC0415 - опциональная тяжёлая зависимость
    except ImportError as exc:
        raise ConfigError(
            "asyncpg is not installed: run 'uv pip install -r requirements.txt'"
        ) from exc
    try:
        return await asyncpg.create_pool(
            dsn=dsn,
            min_size=1,
            max_size=3,
            command_timeout=settings.db_command_timeout_sec,
            timeout=settings.db_connect_timeout_sec,
        )
    except Exception as exc:  # noqa: BLE001 - DNS, TLS, отказ авторизации, таймаут
        raise RzhdWorkerError(
            f"cannot connect to PostgreSQL ({mask_dsn(dsn)}): {exc}"
        ) from exc


async def close_database_pool(pool: Any) -> None:
    """Закрывает пул ``asyncpg`` (ошибки только логируются)."""
    if pool is None:
        return
    close = getattr(pool, "close", None)
    if callable(close):
        with contextlib.suppress(Exception):
            await close()


def build_parser() -> argparse.ArgumentParser:
    """Аргументы CLI: конфиг, один прогон и сухой прогон без сети."""
    parser = argparse.ArgumentParser(
        prog="rzhd_watcher.py",
        description="RZD ticket watcher: 90-day sales window for university holidays.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"path to config (default: {DEFAULT_CONFIG})",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="run a single poll cycle and exit (cron/--once mode)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print resolved settings and manual rules without network/DB calls",
    )
    # Метки мониторинга для карточки дашборда «Параметры мониторинга»
    # (web/app/(dashboard)/rzhd/page.tsx читает их из workers[rzhd_watcher].args).
    # На состав правил не влияют: правила берутся из rzhd_watch_rules/manual_rules.
    parser.add_argument(
        "--from",
        dest="from_station",
        default="",
        help="monitoring label: departure station code (dashboard card)",
    )
    parser.add_argument(
        "--to",
        dest="to_station",
        default="",
        help="monitoring label: destination station code (dashboard card)",
    )
    parser.add_argument(
        "--car-types",
        dest="car_types",
        default="",
        help="monitoring label: car types (coupe,platzkart,sv)",
    )
    parser.add_argument(
        "--purpose",
        dest="purpose",
        default="",
        help="monitoring label: reason of the trip (dashboard card)",
    )
    parser.add_argument(
        "--prefer-lower-berth",
        dest="prefer_lower_berth",
        action="store_true",
        help="prioritize offers with lower berths (odd seats 1, 3, 5... in coupe/platzkart)",
    )
    return parser


def monitoring_labels(args: argparse.Namespace) -> dict[str, Any]:
    """Метки мониторинга из CLI (для ``--dry-run`` и карточки дашборда).

    Пустые значения не попадают в результат; ``--car-types`` валидируется тем же
    :func:`parse_car_types`, что и конфиг (неизвестный тип - ``ConfigError``).
    """
    labels: dict[str, Any] = {}
    from_station = as_text(getattr(args, "from_station", ""))
    to_station = as_text(getattr(args, "to_station", ""))
    car_types = as_text(getattr(args, "car_types", ""))
    purpose = as_text(getattr(args, "purpose", ""))
    if from_station:
        labels["from"] = from_station
    if to_station:
        labels["to"] = to_station
    if car_types:
        labels["car_types"] = list(parse_car_types(car_types, field_name="--car-types"))
    if purpose:
        labels["purpose"] = purpose
    if bool(getattr(args, "prefer_lower_berth", False)):
        labels["prefer_lower_berth"] = True
    return labels


async def run(args: argparse.Namespace) -> int:
    """Выполняет запуск вотчера и возвращает код выхода."""
    load_env_file()
    settings = load_rzhd_settings(args.config)
    if not settings.enabled:
        log("rzhd_watcher выключен в конфиге (enabled=false) - выходим")
        emit_event("rzhd_watcher", "skipped", reason="worker_disabled")
        return EXIT_OK
    if bool(getattr(args, "prefer_lower_berth", False)) and not settings.prefer_lower_berth:
        settings = replace(settings, prefer_lower_berth=True)
    today = datetime.now(tz=MSK_FALLBACK).date()
    if args.dry_run:
        emit_event(
            "rzhd_watcher",
            "dry_run",
            config=str(settings.config_path),
            api_url=settings.api_url,
            telegram_enabled=settings.telegram.enabled,
            telegram_credentials="set" if all(telegram_credentials()) else "missing",
            db_dsn_env=settings.dsn_env,
            db_dsn="set" if os.environ.get(settings.dsn_env, "").strip() else "missing",
            prefer_lower_berth=settings.prefer_lower_berth,
            monitoring=monitoring_labels(args),
            rules=describe_rules(settings.manual_rules, today=today),
        )
        log(
            f"DRY-RUN: config={settings.config_path.name}, "
            f"manual_rules={len(settings.manual_rules)}, "
            f"api={settings.api_url.split('?', 1)[0]}"
        )
        return EXIT_OK

    pool: Any = None
    client: RzdClient | None = None
    try:
        pool = await create_database_pool(settings)
        gateway = RzhdGateway(pool)
        client = RzdClient(settings)
        watcher = RzhdWatcher(settings, gateway=gateway, rzd_client=client)
        if args.once:
            summary = await watcher.run_once(today=today)
            emit_event("rzhd_watcher", "once", **summary)
            log(
                f"RZHD: правил={summary['rules']}, в окне={summary['watchable']}, "
                f"предложений={summary['offers']}, сохранено={summary['stored']}, "
                f"уведомлений={summary['notified']}"
            )
            return EXIT_OK
        log(f"СТАРТ: интервал опроса={settings.poll_interval_sec:g}с")
        while True:
            summary = await watcher.run_once(today=datetime.now(tz=MSK_FALLBACK).date())
            emit_event("rzhd_watcher", "poll", **summary)
            await asyncio.sleep(settings.poll_interval_sec)
    finally:
        if client is not None:
            await client.close()
        await close_database_pool(pool)


def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа CLI."""
    configure_stdio()
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run(args))
    except ConfigError as exc:
        emit_event("rzhd_watcher", "failed", reason="config_error", error=str(exc))
        log(f"ОШИБКА КОНФИГУРАЦИИ: {exc}")
        return EXIT_CONFIG_ERROR
    except RzhdWorkerError as exc:
        emit_event("rzhd_watcher", "failed", reason="runtime_error", error=str(exc))
        log(f"ОШИБКА: {exc}")
        return EXIT_RUNTIME_ERROR


if __name__ == "__main__":
    sys.exit(main())

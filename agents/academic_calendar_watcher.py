"""Парсер учебных графиков вузов -> правила мониторинга билетов РЖД.

Назначение: обойти все включённые (``enabled: true``) источники
``workers.rzhd.academic_sources``, загрузить HTML-страницы учебного графика
(и найденные на них PDF-графики - текст извлекается без запуска браузера),
через DeepSeek Structured Output (Pydantic) выделить периоды каникул и
сгенерировать правила ``rzhd_watch_rules`` на два плеча:

1. ``from_station -> to_station`` (начало каникул, ``start_date``);
2. ``to_station -> from_station`` (``end_date - 1 день`` - выезд домой накануне
   выхода на учёбу).

Масштабируемость: список вузов задаётся данными (``academic_sources``), а не
кодом. Сейчас активен ``spbau`` (Алфёровский университет, СПбАУ), а шаблон
``spbstu`` (СПбПУ Петра Великого) включается сменой ``enabled: true`` без правки
Python-кода. Контракт: ``CONTRACT-RZHD.md``.

Запуск (Windows 11, PowerShell, из корня проекта):

    .\\.venv\\Scripts\\python.exe agents\\academic_calendar_watcher.py --dry-run
    .\\.venv\\Scripts\\python.exe agents\\academic_calendar_watcher.py --once
    .\\.venv\\Scripts\\python.exe agents\\academic_calendar_watcher.py

Коды выхода: 0 - штатный запуск/``--once``/``--dry-run``; 1 - ошибка рантайма;
             2 - ошибка конфигурации.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import html
import json
import os
import re
import sys
import zlib
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence
from urllib.parse import urljoin, urlsplit

# Скрипт запускается и как agents\\academic_calendar_watcher.py, и как модуль:
# добавляем свой каталог в sys.path, чтобы импорт общего слоя работал в обоих случаях.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from notification_channels import (  # noqa: E402 - импорт после правки sys.path
    DEFAULT_CONFIG,
    EXIT_CONFIG_ERROR,
    EXIT_OK,
    MSK_FALLBACK,
    USER_AGENT,
    ConfigError,
    configure_stdio,
    emit,
)
from pydantic import (  # noqa: E402 - импорт после правки sys.path
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from rzhd_watcher import (  # noqa: E402 - импорт после правки sys.path
    DEFAULT_CAR_TYPES,
    DEFAULT_DAYS_BEFORE_OPEN,
    SOURCE_ID_RE,
    RzhdGateway,
    RzhdWorkerError,
    WatchRule,
    as_bool,
    as_int,
    as_optional_float,
    as_text,
    close_database_pool,
    create_database_pool,
    extract_rzhd_block,
    load_config_document,
    load_env_file,
    log,
    parse_car_types,
    parse_dsn_env,
    require_http_url,
)

WORKER_ID: str = "agents/academic_calendar_watcher.py"
EXIT_RUNTIME_ERROR: int = 1

DEFAULT_POLL_INTERVAL_SEC: float = 86400.0
DEFAULT_FETCH_TIMEOUT_SEC: float = 20.0
DEFAULT_MAX_PDFS_PER_SOURCE: int = 5
MAX_SOURCE_TEXT_CHARS: int = 12000
MAX_SCHEDULE_TITLE_CHARS: int = 120
MAX_AI_RESPONSE_CHARS: int = 8000
MAX_LLM_RETRY_DELAY_SEC: float = 8.0
ENV_PLACEHOLDERS: frozenset[str] = frozenset({"CHANGE_ME"})
ENV_NAME_RE = re.compile(r"^ENV_[A-Z0-9_]+$")
JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)
WHITESPACE_RE = re.compile(r"\s+")

HTML_SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.DOTALL | re.IGNORECASE)
HTML_TAG_RE = re.compile(r"<[^>]+>")
HTML_PDF_HREF_RE = re.compile(
    r"""href\s*=\s*["']([^"']+\.pdf(?:\?[^"']*)?)["']""", re.IGNORECASE
)

# PDF: потоки stream..endstream, строковые литералы (...) и hex-строки <...>.
PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
PDF_STRING_TOKEN_RE = re.compile(r"\((?:\\.|[^()\\])*\)|<[0-9A-Fa-f\s]+>", re.DOTALL)


class CalendarParseError(RzhdWorkerError):
    """Не удалось получить/разобрать периоды каникул (LLM, JSON, схема)."""


class CalendarFetchError(RzhdWorkerError):
    """Страница/PDF учебного графика не загрузились (сеть, HTTP-код)."""


def normalize_whitespace(text: str) -> str:
    """Схлопывает пробелы и переводы строк в один пробел."""
    return WHITESPACE_RE.sub(" ", text or "").strip()


def emit_event(worker: str, action: str, **fields: Any) -> None:
    """Пишет в ``stdout`` одну JSON-строку события (контракт «ядро ↔ воркер»)."""
    configure_stdio()
    emit({"worker": worker, "worker_id": WORKER_ID, "action": action, **fields})


# ---------------------------------------------------------------------------
# Извлечение текста из HTML и PDF без запуска браузера
# ---------------------------------------------------------------------------
def html_to_text(markup: str) -> str:
    """Убирает скрипты/стили и теги, оставляя читаемый текст страницы."""
    without_scripts = HTML_SCRIPT_RE.sub(" ", markup or "")
    without_tags = HTML_TAG_RE.sub(" ", without_scripts)
    return normalize_whitespace(html.unescape(without_tags))


def find_pdf_links(markup: str, base_url: str) -> list[str]:
    """Абсолютные http(s)-ссылки на PDF-графики со страницы."""
    links: list[str] = []
    for match in HTML_PDF_HREF_RE.finditer(markup or ""):
        absolute = urljoin(base_url, html.unescape(match.group(1)))
        parts = urlsplit(absolute)
        if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
            continue
        if absolute not in links:
            links.append(absolute)
    return links


def _decompress_stream(data: bytes) -> bytes | None:
    """Распаковывает FlateDecode-поток PDF; ``None`` - поток не текстовый."""
    stripped = data.strip(b"\r\n")
    for candidate in (data, stripped, stripped[1:], stripped[2:]):
        if not candidate:
            continue
        try:
            return zlib.decompress(candidate)
        except zlib.error:
            continue
    if b"BT" in stripped or b"Tj" in stripped or b"TJ" in stripped:
        return stripped
    return None


def _pdf_unescape(text: str) -> bytes:
    """Разворачивает PDF-экранирование строкового литерала ``( ... )``."""
    out = bytearray()
    index = 0
    length = len(text)
    simple = {"n": 10, "r": 13, "t": 9, "b": 8, "f": 12}
    while index < length:
        char = text[index]
        if char != "\\":
            out.extend(char.encode("latin-1", "replace"))
            index += 1
            continue
        index += 1
        if index >= length:
            break
        nxt = text[index]
        if nxt in simple:
            out.append(simple[nxt])
            index += 1
        elif nxt in "()\\":
            out.append(ord(nxt))
            index += 1
        elif nxt in "\r\n":  # перенос строки внутри литерала - продолжение
            index += 1
            if nxt == "\r" and index < length and text[index] == "\n":
                index += 1
        elif nxt.isdigit():
            digits = nxt
            index += 1
            while len(digits) < 3 and index < length and text[index].isdigit():
                digits += text[index]
                index += 1
            out.append(int(digits, 8) & 0xFF)
        else:
            out.extend(nxt.encode("latin-1", "replace"))
            index += 1
    return bytes(out)


def _decode_pdf_bytes(data: bytes) -> str:
    """Декодирует байты PDF-строки: UTF-16BE (BOM/нули), UTF-8, CP1251."""
    if not data:
        return ""
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", "ignore")
    if len(data) >= 2 and data[0] == 0 and data[1] != 0:
        return data.decode("utf-16-be", "ignore")
    for encoding in ("utf-8", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", "ignore")


def _extract_text_ops(content: str) -> str:
    """Достаёт текст из операторов ``Tj``/``TJ`` (строковые литералы и hex)."""
    if "Tj" not in content and "TJ" not in content:
        return ""
    parts: list[str] = []
    for match in PDF_STRING_TOKEN_RE.finditer(content):
        token = match.group(0)
        if token.startswith("("):
            raw = _pdf_unescape(token[1:-1])
        else:
            hex_digits = re.sub(r"\s+", "", token[1:-1])
            if len(hex_digits) % 2:
                hex_digits += "0"
            try:
                raw = bytes.fromhex(hex_digits)
            except ValueError:
                continue
        text = _decode_pdf_bytes(raw).strip()
        if text:
            parts.append(text)
    return " ".join(parts)


def extract_pdf_text(raw: bytes) -> str:
    """Best-effort извлечение текста из PDF (без браузера и внешних пакетов).

    Поддерживаются несжатые и ``FlateDecode``-потоки с ``Tj``/``TJ``; сложные
    шрифты (CID/ToUnicode) не декодируются - тогда возвращается пустая строка,
    и в LLM уходит текст HTML-страницы.
    """
    chunks: list[str] = []
    for match in PDF_STREAM_RE.finditer(raw or b""):
        decoded = _decompress_stream(match.group(1))
        if not decoded:
            continue
        content = decoded.decode("latin-1", "ignore")
        text = _extract_text_ops(content)
        if text:
            chunks.append(text)
    return normalize_whitespace(" ".join(chunks))


# ---------------------------------------------------------------------------
# Structured Output: периоды каникул (Pydantic-схема ответа DeepSeek)
# ---------------------------------------------------------------------------
class VacationPeriod(BaseModel):
    """Один период каникул из учебного графика вуза.

    ``start_date`` - первый день каникул (дата последнего учебного дня),
    ``end_date`` - дата выхода на учёбу. Плечо «домой» едет накануне
    (``end_date - 1 день``).
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    title: str = Field(default="", max_length=MAX_SCHEDULE_TITLE_CHARS)
    start_date: date
    end_date: date

    @field_validator("title", mode="before")
    @classmethod
    def _clean_title(cls, value: Any) -> str:
        """Нормализует пробелы и обрезает название периода."""
        return normalize_whitespace("" if value is None else str(value))[
            :MAX_SCHEDULE_TITLE_CHARS
        ]

    @model_validator(mode="after")
    def _check_order(self) -> "VacationPeriod":
        """Выход на учёбу обязан быть позже начала каникул."""
        if self.end_date <= self.start_date:
            raise ValueError("end_date должна быть позже start_date")
        return self


class VacationSchedule(BaseModel):
    """Ответ модели: список периодов каникул учебного года."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    periods: list[VacationPeriod] = Field(default_factory=list)


def parse_schedule_payload(raw: str) -> VacationSchedule:
    """Разбирает JSON-ответ LLM в :class:`VacationSchedule`.

    Невалидные отдельные периоды пропускаются с предупреждением (остальные
    сохраняются), битый JSON или отсутствие массива ``periods`` - ошибка
    :class:`CalendarParseError` (повод для retry).
    """
    text = (raw or "").strip()
    fenced = FENCE_RE.sub("", text).strip()
    match = JSON_OBJECT_RE.search(fenced)
    payload_text = match.group(0) if match else fenced
    try:
        payload: Any = json.loads(payload_text)
    except (TypeError, ValueError) as exc:
        raise CalendarParseError(f"LLM вернула не JSON: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise CalendarParseError("LLM вернула не JSON-объект")
    items = payload.get("periods")
    if not isinstance(items, list):
        raise CalendarParseError("в ответе LLM нет массива periods")
    periods: list[VacationPeriod] = []
    for item in items:
        try:
            periods.append(VacationPeriod.model_validate(item))
        except ValidationError:
            log("каникулы: невалидный период пропущен")
    return VacationSchedule(periods=periods)


# ---------------------------------------------------------------------------
# Масштабируемые источники вузов (academic_sources)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class AcademicSource:
    """Один вуз-источник учебного графика (``academic_sources.<id>``)."""

    source_id: str
    university_name: str
    student_label: str
    urls: tuple[str, ...]
    from_station: str
    to_station: str
    days_before_open: int = DEFAULT_DAYS_BEFORE_OPEN
    car_types: tuple[str, ...] = DEFAULT_CAR_TYPES
    max_price_rub: float | None = None
    enabled: bool = False


def _as_urls(raw: Any) -> tuple[str, ...]:
    """Список URL источника: массив или одна строка."""
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return ()
    return tuple(as_text(item) for item in items if as_text(item))


def parse_academic_sources(raw: Any) -> dict[str, AcademicSource]:
    """Разбирает ``academic_sources``: объект ``{id: {...}}`` или массив.

    Любой новый вуз добавляется данными в ``config/orchestrator.json``:
    ``source_id`` = ключ объекта (или поле ``id``/``source_id`` в массиве).
    """
    if raw is None:
        return {}
    items: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            if isinstance(value, Mapping):
                items.append((as_text(key), value))
    elif isinstance(raw, (list, tuple)):
        for value in raw:
            if isinstance(value, Mapping):
                items.append((as_text(value.get("id") or value.get("source_id")), value))
    else:
        raise ConfigError("workers.rzhd.academic_sources must be an object or an array")
    sources: dict[str, AcademicSource] = {}
    for source_id, block in items:
        if not source_id or not SOURCE_ID_RE.match(source_id):
            raise ConfigError(
                f"academic_sources: source_id must match ^[a-z0-9_-]+$, got {source_id!r}"
            )
        from_station = as_text(block.get("from_station"))
        to_station = as_text(block.get("to_station"))
        if not from_station or not to_station:
            raise ConfigError(
                f"academic_sources[{source_id}]: from_station and to_station are required"
            )
        urls = tuple(
            require_http_url(url, field_name=f"academic_sources[{source_id}].urls")
            for url in _as_urls(block.get("urls"))
        )
        sources[source_id] = AcademicSource(
            source_id=source_id,
            university_name=as_text(block.get("university_name")) or source_id,
            student_label=as_text(block.get("student_label")),
            urls=urls,
            from_station=from_station,
            to_station=to_station,
            days_before_open=as_int(
                block.get("days_before_open"), DEFAULT_DAYS_BEFORE_OPEN, minimum=1
            ),
            car_types=parse_car_types(
                block.get("car_types"),
                field_name=f"academic_sources[{source_id}].car_types",
            ),
            max_price_rub=as_optional_float(block.get("max_price_rub")),
            enabled=as_bool(block.get("enabled"), False),
        )
    return sources


def select_enabled_sources(sources: Mapping[str, AcademicSource]) -> list[AcademicSource]:
    """Только включённые источники (``enabled: true``), порядок стабильный."""
    return [source for source in sources.values() if source.enabled]


def build_rule_drafts(
    source: AcademicSource,
    periods: Sequence[VacationPeriod],
    *,
    today: date | None = None,
) -> list[WatchRule]:
    """Генерирует два плеча правил РЖД на каждый период каникул.

    * ``from_station -> to_station`` на ``period.start_date`` (начало каникул);
    * ``to_station -> from_station`` на ``period.end_date - 1 день`` (домой
      накануне выхода на учёбу).

    Прошедшие периоды (``end_date < today``) пропускаются.
    """
    current = today or datetime.now(tz=MSK_FALLBACK).date()
    rules: list[WatchRule] = []
    for period in periods:
        if period.end_date < current:
            continue
        period_title = period.title or (
            f"{period.start_date.isoformat()}..{period.end_date.isoformat()}"
        )
        outbound = WatchRule(
            from_station=source.from_station,
            to_station=source.to_station,
            target_date=period.start_date,
            source_id=source.source_id,
            university_name=source.university_name,
            student_label=source.student_label,
            label=f"{period_title}: {source.from_station} -> {source.to_station}",
            days_before_open=source.days_before_open,
            car_types=source.car_types,
            max_price_rub=source.max_price_rub,
            academic_period=period_title,
        )
        inbound = replace(
            outbound,
            from_station=source.to_station,
            to_station=source.from_station,
            target_date=period.end_date - timedelta(days=1),
            label=f"{period_title}: {source.to_station} -> {source.from_station}",
        )
        rules.extend([outbound, inbound])
    rules.sort(key=lambda rule: (rule.target_date, rule.from_station))
    return rules


# ---------------------------------------------------------------------------
# DeepSeek Structured Output: текст графика -> периоды каникул
# ---------------------------------------------------------------------------
CALENDAR_SYSTEM_PROMPT: str = (
    "Ты - парсер учебных графиков российских вузов. По тексту страницы/PDF "
    "выдели ВСЕ периоды каникул (осенние, зимние, весенние, летние) и верни "
    "СТРОГО один JSON-объект без markdown и пояснений: "
    '{"periods": [{"title": "Зимние каникулы", '
    '"start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD"}]}. '
    "start_date - первый день каникул (последний учебный день перед ними), "
    "end_date - дата выхода на учёбу. Даты только в формате YYYY-MM-DD. "
    "Если периодов нет - верни {\"periods\": []}."
)
CALENDAR_RETRY_INSTRUCTION: str = (
    "Предыдущий ответ нарушил контракт. Верни ТОЛЬКО JSON-объект "
    '{"periods": [{"title": "...", "start_date": "YYYY-MM-DD", '
    '"end_date": "YYYY-MM-DD"}]} без markdown.'
)


@dataclass(frozen=True, slots=True)
class LlmSettings:
    """Параметры DeepSeek для academic_calendar_watcher (ключ - из окружения)."""

    base_url: str = "https://api.deepseek.com"
    api_key: str = field(default="", repr=False)
    model: str = "deepseek-chat"
    fallback_model: str = "deepseek-reasoner"
    max_tokens: int = 900
    timeout_sec: float = 30.0
    retry_attempts: int = 2
    retry_base_delay_sec: float = 1.5

    @property
    def ready(self) -> bool:
        """``True``, если API-ключ найден в окружении."""
        return bool(self.api_key)


def env_secret(name: str | None) -> str:
    """Значение секрета из окружения по имени переменной (``CHANGE_ME`` -> пусто)."""
    key = (name or "").strip()
    if not key:
        return ""
    value = os.environ.get(key, "").strip()
    return "" if value.upper() in ENV_PLACEHOLDERS else value


def resolve_env_value(value: Any, *, field_name: str) -> str:
    """Разворачивает ``ENV_*``-имя в значение из ``os.environ`` (не логируется)."""
    text = as_text(value)
    if not text:
        return ""
    if ENV_NAME_RE.match(text):
        return env_secret(text)
    if text.upper() in ENV_PLACEHOLDERS:
        raise ConfigError(f"{field_name}: placeholder {text} must be replaced")
    return text


def parse_llm_settings(raw: Any) -> LlmSettings:
    """Разбирает подблок ``ai`` блока ``workers.rzhd`` (ключ только из ENV)."""
    block = raw if isinstance(raw, Mapping) else {}
    key_ref = as_text(block.get("api_key"))
    return LlmSettings(
        base_url=as_text(block.get("base_url"), "https://api.deepseek.com")
        or "https://api.deepseek.com",
        api_key=resolve_env_value(key_ref, field_name="ai.api_key") if key_ref else "",
        model=as_text(block.get("model"), "deepseek-chat") or "deepseek-chat",
        fallback_model=as_text(block.get("fallback_model"), "deepseek-reasoner")
        or "deepseek-reasoner",
        max_tokens=as_int(block.get("max_tokens"), 900, minimum=128),
        timeout_sec=max(1.0, float(block.get("timeout_sec") or 30.0)),
        retry_attempts=as_int(block.get("retry_attempts"), 2, minimum=1),
        retry_base_delay_sec=max(0.0, float(block.get("retry_base_delay_sec") or 1.5)),
    )


def completion_text(response: Any) -> str:
    """Достаёт текст ответа модели (``choices[0].message.content``)."""
    choices = getattr(response, "choices", None)
    if choices is None and isinstance(response, Mapping):
        choices = response.get("choices")
    if not choices:
        raise CalendarParseError("model response has no choices")
    first = choices[0]
    message = getattr(first, "message", None)
    if message is None and isinstance(first, Mapping):
        message = first.get("message")
    if message is None:
        raise CalendarParseError("model response has no message")
    content = getattr(message, "content", None)
    if content is None and isinstance(message, Mapping):
        content = message.get("content")
    text = str(content or "").strip()
    if not text:
        raise CalendarParseError("model returned empty content")
    return text[:MAX_AI_RESPONSE_CHARS]


async def _chat_once(
    client: Any,
    llm: LlmSettings,
    model: str,
    messages: Sequence[Mapping[str, str]],
) -> str:
    """Один запрос к DeepSeek с жёстким таймаутом (JSON-режим)."""
    try:
        completion = await asyncio.wait_for(
            client.chat.completions.create(
                model=model,
                messages=list(messages),
                max_tokens=llm.max_tokens,
                temperature=0.0,
                response_format={"type": "json_object"},
            ),
            timeout=llm.timeout_sec,
        )
    except asyncio.TimeoutError as exc:
        raise CalendarParseError(f"{model}: timeout {llm.timeout_sec:g}s") from exc
    except Exception as exc:  # noqa: BLE001 - сеть/провайдер: caller делает retry
        raise CalendarParseError(f"{model}: {type(exc).__name__}: {exc}") from exc
    return completion_text(completion)


async def extract_vacations_via_ai(
    client: Any,
    llm: LlmSettings,
    source: AcademicSource,
    text: str,
) -> VacationSchedule:
    """LLM Structured Output: retry + fallback-модель, строгая Pydantic-схема."""
    if client is None:
        raise CalendarParseError(
            "ИИ клиент не создан (проверьте ai.api_key / ENV_DEEPSEEK_API_KEY)"
        )
    base_messages: list[dict[str, str]] = [
        {"role": "system", "content": CALENDAR_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Вуз: {source.university_name}\n"
                f"Источник: {source.source_id}\n"
                f"Текст учебного графика:\n{text[:MAX_SOURCE_TEXT_CHARS]}"
            ),
        },
    ]
    candidates = [llm.model]
    if llm.fallback_model and llm.fallback_model != llm.model:
        candidates.append(llm.fallback_model)
    attempts = max(1, llm.retry_attempts)
    errors: list[str] = []
    for index, model in enumerate(candidates):
        messages = list(base_messages)
        for attempt in range(1, attempts + 1):
            try:
                raw = await _chat_once(client, llm, model, messages)
            except CalendarParseError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                try:
                    return parse_schedule_payload(raw)
                except CalendarParseError as exc:
                    last_error = str(exc)
                    if attempt < attempts:
                        messages = [
                            *messages,
                            {"role": "assistant", "content": raw},
                            {"role": "user", "content": CALENDAR_RETRY_INSTRUCTION},
                        ]
            errors.append(f"{model}#{attempt}: {last_error}")
            if attempt < attempts:
                delay = min(
                    llm.retry_base_delay_sec * (2 ** (attempt - 1)),
                    MAX_LLM_RETRY_DELAY_SEC,
                )
                log(
                    f"ИИ: {model} попытка {attempt}/{attempts} не удалась "
                    f"({last_error}); повтор через {delay:g}с"
                )
                await asyncio.sleep(delay)
        if index + 1 < len(candidates):
            log(f"ИИ: модель {model} недоступна, переключаюсь на {candidates[index + 1]}")
    raise CalendarParseError(
        f"all models failed after {attempts} attempt(s): {'; '.join(errors[-4:])}"
    )


def create_llm_client(llm: LlmSettings) -> Any:
    """Создаёт ``AsyncOpenAI`` для DeepSeek (``None``, если ключ не задан)."""
    if not llm.ready:
        return None
    try:
        from openai import AsyncOpenAI  # noqa: PLC0415 - опциональная зависимость
    except ImportError as exc:
        raise ConfigError(
            "openai is not installed: run 'uv pip install -r requirements.txt'"
        ) from exc
    return AsyncOpenAI(
        api_key=llm.api_key,
        base_url=llm.base_url,
        timeout=llm.timeout_sec,
        max_retries=1,
    )


# ---------------------------------------------------------------------------
# Загрузка страниц/PDF учебного графика без браузера (httpx)
# ---------------------------------------------------------------------------
class CalendarPageFetcher:
    """Скачивает HTML-страницы графика и найденные PDF-файлы (таймаут на запрос)."""

    def __init__(
        self,
        *,
        timeout_sec: float = DEFAULT_FETCH_TIMEOUT_SEC,
        max_pdfs: int = DEFAULT_MAX_PDFS_PER_SOURCE,
        client: Any = None,
    ) -> None:
        self._timeout = max(1.0, timeout_sec)
        self._max_pdfs = max(0, max_pdfs)
        self._client = client
        self._owns_client = client is None

    async def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import httpx  # noqa: PLC0415 - опциональная зависимость
        except ImportError as exc:
            raise CalendarFetchError(
                "httpx is not installed: run 'uv pip install -r requirements.txt'"
            ) from exc
        self._client = httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf,*/*"},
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

    async def _get(self, url: str) -> bytes:
        """GET с проверкой схемы и HTTP-статуса; ``:raises CalendarFetchError``."""
        parts = urlsplit(url)
        if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
            raise CalendarFetchError(f"unsupported url scheme: {url!r}")
        client = await self._ensure_client()
        try:
            response = await asyncio.wait_for(client.get(url), timeout=self._timeout)
        except Exception as exc:  # noqa: BLE001 - сеть/таймаут httpx
            raise CalendarFetchError(f"{type(exc).__name__}: {exc}") from exc
        status_code = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= status_code < 300:
            raise CalendarFetchError(f"HTTP {status_code}")
        content = getattr(response, "content", b"")
        return bytes(content or b"")

    async def fetch_source_text(self, source: AcademicSource) -> str:
        """HTML + текст PDF-графиков источника (хвост обрезается по лимиту)."""
        texts: list[str] = []
        for url in source.urls:
            try:
                raw = await self._get(url)
            except CalendarFetchError as exc:
                log(f"[{source.source_id}] страница {url}: {exc}")
                continue
            markup = raw.decode("utf-8", "replace")
            page_text = html_to_text(markup)
            if page_text:
                texts.append(page_text)
            for pdf_url in find_pdf_links(markup, url)[: self._max_pdfs]:
                try:
                    pdf_raw = await self._get(pdf_url)
                except CalendarFetchError as exc:
                    log(f"[{source.source_id}] PDF {pdf_url}: {exc}")
                    continue
                pdf_text = extract_pdf_text(pdf_raw)
                if pdf_text:
                    texts.append(pdf_text)
                else:
                    log(f"[{source.source_id}] PDF {pdf_url}: текст не извлечён")
        return "\n".join(texts)[: MAX_SOURCE_TEXT_CHARS * 2]


# ---------------------------------------------------------------------------
# Настройки воркера и сам обход источников
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class CalendarWatcherSettings:
    """Блок ``workers.rzhd``: источники вузов, LLM, DSN и интервал обхода."""

    config_path: Path
    enabled: bool = True
    poll_interval_sec: float = DEFAULT_POLL_INTERVAL_SEC
    sources: Mapping[str, AcademicSource] = field(default_factory=dict)
    llm: LlmSettings = field(default_factory=LlmSettings)
    fetch_timeout_sec: float = DEFAULT_FETCH_TIMEOUT_SEC
    max_pdfs_per_source: int = DEFAULT_MAX_PDFS_PER_SOURCE
    dsn_env: str = "DATABASE_URL"
    db_command_timeout_sec: float = 15.0
    db_connect_timeout_sec: float = 10.0


def load_calendar_settings(path: Path = DEFAULT_CONFIG) -> CalendarWatcherSettings:
    """Читает блок ``workers.rzhd`` и разбирает ``academic_sources``/``ai``."""
    document = load_config_document(path)
    block = extract_rzhd_block(document)
    return CalendarWatcherSettings(
        config_path=Path(path),
        enabled=as_bool(block.get("enabled"), True),
        poll_interval_sec=max(300.0, float(block.get("poll_interval_sec") or DEFAULT_POLL_INTERVAL_SEC)),
        sources=parse_academic_sources(block.get("academic_sources")),
        llm=parse_llm_settings(block.get("ai")),
        fetch_timeout_sec=max(1.0, float(block.get("http_timeout_sec") or DEFAULT_FETCH_TIMEOUT_SEC)),
        max_pdfs_per_source=as_int(
            block.get("max_pdfs_per_source"), DEFAULT_MAX_PDFS_PER_SOURCE, minimum=0
        ),
        dsn_env=parse_dsn_env(document),
    )


FetchFn = Callable[[AcademicSource], Awaitable[str]]
ExtractFn = Callable[[AcademicSource, str], Awaitable[VacationSchedule]]


class AcademicCalendarWatcher:
    """Обходит включённые источники вузов и UPSERT'ит правила РЖД.

    Зависимости (загрузчик страниц, LLM-экстрактор, шлюз БД) внедряются, поэтому
    мульти-вузовый сценарий тестируется офлайн без сети и без токенов.
    """

    def __init__(
        self,
        settings: CalendarWatcherSettings,
        *,
        sources: Sequence[AcademicSource] | None = None,
        fetcher: Any = None,
        extractor: ExtractFn | None = None,
        gateway: Any = None,
        llm_client: Any = None,
    ) -> None:
        self._settings = settings
        self._sources = (
            list(sources) if sources is not None else select_enabled_sources(settings.sources)
        )
        self._fetcher = fetcher or CalendarPageFetcher(
            timeout_sec=settings.fetch_timeout_sec,
            max_pdfs=settings.max_pdfs_per_source,
        )
        self._extractor = extractor
        self._gateway = gateway
        self._llm_client = llm_client

    async def close(self) -> None:
        """Закрывает HTTP-клиент загрузчика (если он его создавал)."""
        close = getattr(self._fetcher, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                await close()

    async def process_once(self, *, today: date | None = None) -> dict[str, Any]:
        """Один обход источников: текст -> каникулы -> правила -> БД."""
        current = today or datetime.now(tz=MSK_FALLBACK).date()
        summary: dict[str, Any] = {
            "sources": len(self._sources),
            "periods": 0,
            "rules": 0,
            "stored": 0,
            "today": current.isoformat(),
        }
        for source in self._sources:
            text = await self._fetch(source)
            if not text.strip():
                log(f"[{source.source_id}] текст учебного графика пуст - пропуск")
                continue
            try:
                schedule = await self._extract(source, text)
            except CalendarParseError as exc:
                log(f"[{source.source_id}] каникулы не извлечены: {exc}")
                continue
            summary["periods"] += len(schedule.periods)
            rules = build_rule_drafts(source, schedule.periods, today=current)
            if not rules:
                log(f"[{source.source_id}] периодов каникул не найдено")
                continue
            for rule in rules:
                summary["rules"] += 1
                if self._gateway is None:
                    continue
                try:
                    await self._gateway.upsert_rule(rule)
                except Exception as exc:  # noqa: BLE001 - сбой строки не роняет прогон
                    log(
                        f"[{source.source_id}] БД: правило {rule.target_date.isoformat()}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    continue
                summary["stored"] += 1
            log(
                f"[{source.source_id}] {source.university_name}: "
                f"каникул={len(schedule.periods)}, правил={len(rules)}"
            )
        return summary

    async def _fetch(self, source: AcademicSource) -> str:
        """Текст источника; ошибка загрузки логируется и не роняет остальные вузы."""
        try:
            return await self._fetcher.fetch_source_text(source)
        except Exception as exc:  # noqa: BLE001 - сеть/парсер не должны ронять прогон
            log(f"[{source.source_id}] загрузка графика: {type(exc).__name__}: {exc}")
            return ""

    async def _extract(self, source: AcademicSource, text: str) -> VacationSchedule:
        """Периоды каникул: внедрённый экстрактор или DeepSeek Structured Output."""
        if self._extractor is not None:
            return await self._extractor(source, text)
        return await extract_vacations_via_ai(
            self._llm_client, self._settings.llm, source, text
        )


def describe_sources(sources: Mapping[str, AcademicSource]) -> list[dict[str, Any]]:
    """Описание источников для ``--dry-run`` (без сети, БД и токенов LLM)."""
    items: list[dict[str, Any]] = []
    for source in sources.values():
        items.append(
            {
                "source_id": source.source_id,
                "university_name": source.university_name,
                "student_label": source.student_label,
                "enabled": source.enabled,
                "urls": list(source.urls),
                "from_station": source.from_station,
                "to_station": source.to_station,
                "days_before_open": source.days_before_open,
                "car_types": list(source.car_types),
                "max_price_rub": source.max_price_rub,
            }
        )
    return items


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
async def close_llm_client(client: Any) -> None:
    """Закрывает ``AsyncOpenAI`` (или совместимый фейк) без исключений наружу."""
    if client is None:
        return
    close = getattr(client, "close", None)
    if not callable(close):
        return
    with contextlib.suppress(Exception):
        result = close()
        if asyncio.iscoroutine(result):
            await result


def build_parser() -> argparse.ArgumentParser:
    """Аргументы CLI: конфиг, один обход и сухой прогон без сети."""
    parser = argparse.ArgumentParser(
        prog="academic_calendar_watcher.py",
        description="University academic calendar parser -> RZD watch rules.",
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
        help="run a single pass over enabled sources and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print resolved sources/settings without network, DB or LLM calls",
    )
    return parser


async def run(args: argparse.Namespace) -> int:
    """Выполняет обход источников и возвращает код выхода."""
    load_env_file()
    settings = load_calendar_settings(args.config)
    if not settings.enabled:
        log("academic_calendar_watcher выключен в конфиге (enabled=false) - выходим")
        emit_event("academic_calendar_watcher", "skipped", reason="worker_disabled")
        return EXIT_OK
    enabled = select_enabled_sources(settings.sources)
    today = datetime.now(tz=MSK_FALLBACK).date()
    if args.dry_run:
        emit_event(
            "academic_calendar_watcher",
            "dry_run",
            config=str(settings.config_path),
            llm="set" if settings.llm.ready else "missing",
            db_dsn_env=settings.dsn_env,
            db_dsn="set" if os.environ.get(settings.dsn_env, "").strip() else "missing",
            enabled_sources=[source.source_id for source in enabled],
            sources=describe_sources(settings.sources),
        )
        log(
            f"DRY-RUN: источников={len(settings.sources)} (включено={len(enabled)}), "
            f"ИИ={'готов' if settings.llm.ready else 'выключен'}, "
            f"включённые={', '.join(source.source_id for source in enabled) or 'нет'}"
        )
        return EXIT_OK

    pool: Any = None
    llm_client: Any = None
    watcher: AcademicCalendarWatcher | None = None
    try:
        pool = await create_database_pool(settings)
        gateway = RzhdGateway(pool)
        llm_client = create_llm_client(settings.llm)
        if llm_client is None:
            log("ИИ: ai.api_key не задан (ENV_DEEPSEEK_API_KEY) - разбор каникул невозможен")
        watcher = AcademicCalendarWatcher(
            settings, gateway=gateway, llm_client=llm_client
        )
        if args.once:
            summary = await watcher.process_once(today=today)
            emit_event("academic_calendar_watcher", "once", **summary)
            log(
                f"КАНИКУЛЫ: источников={summary['sources']}, "
                f"периодов={summary['periods']}, правил={summary['rules']}, "
                f"сохранено={summary['stored']}"
            )
            return EXIT_OK
        log(
            f"СТАРТ: источников={len(enabled)}, "
            f"интервал={settings.poll_interval_sec:g}с"
        )
        while True:
            summary = await watcher.process_once(today=datetime.now(tz=MSK_FALLBACK).date())
            emit_event("academic_calendar_watcher", "poll", **summary)
            await asyncio.sleep(settings.poll_interval_sec)
    finally:
        if watcher is not None:
            await watcher.close()
        await close_llm_client(llm_client)
        await close_database_pool(pool)


def main(argv: Sequence[str] | None = None) -> int:
    """Точка входа CLI."""
    configure_stdio()
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run(args))
    except ConfigError as exc:
        emit_event("academic_calendar_watcher", "failed", reason="config_error", error=str(exc))
        log(f"ОШИБКА КОНФИГУРАЦИИ: {exc}")
        return EXIT_CONFIG_ERROR
    except RzhdWorkerError as exc:
        emit_event("academic_calendar_watcher", "failed", reason="runtime_error", error=str(exc))
        log(f"ОШИБКА: {exc}")
        return EXIT_RUNTIME_ERROR


if __name__ == "__main__":
    sys.exit(main())
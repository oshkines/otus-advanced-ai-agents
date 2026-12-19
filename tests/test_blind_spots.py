"""Тесты «слепых зон» Backend API (`api/main.py`): границы, ошибки, XSS, гонки.

Дополняют TDD-контракт (`tests/test_api_tdd.py`) кейсами, которые обычно
остаются за пределами happy path:

* **Границы ввода** — пустые и пробельные строки, превышение лимитов длины,
  граничные значения `limit`/`offset` (ожидается `422`, а не `500`);
* **Error paths** — потеря PostgreSQL (инъекция сбоя соединения → `503` в
  конверте `db_unavailable`, без стектрейса и DSN), несуществующие
  `folder_id`/`vacancy_id` (`404 not_found`), чужие значения enum (`422`);
* **Безопасность и XSS** — HTML/JS-пейлоады в теме письма и названии вакансии
  сохраняются и отдаются как данные (JSON, `text/html` не появляется),
  `javascript:`/`data:` в ссылках отклоняются или обнуляются;
* **Конкурентность** — два одновременных `PATCH`-запроса через
  `asyncio.gather`, параллельные `POST` одного предложения (идемпотентность);
* **Эксплуатация** — пробы `/healthz` (без БД) и `/readyz` (`SELECT 1`, 503 при
  отказе PostgreSQL), security-заголовки, отключение `/docs` при
  `ENV_MODE=production`, опциональная защита `X-API-Key`;
* **Мульти-аккаунтная почта** (`CONTRACT.md` §3, задача А) — три ящика из
  `mail_accounts`: `GET /mail/accounts` отдаёт только имена переменных окружения
  (`password_env_key`), пароль в ответ не попадает; фильтр `account_email` в
  папках и письмах; разбивка `mail.by_account` в сводке; воркер пропускает ящик
  без учётных данных и продолжает работать с остальными.
* **Контур РЖД** (`CONTRACT-RZHD.md`) — окно продажи 90 дней и паритет формул
  API↔вотчер; мульти-вузовый парсер каникул (СПбАУ активен, СПбПУ — шаблон до
  `enabled: true`, два плеча СПб ↔ Елец); CRUD `/rzhd/rules`; параметризация
  SQL и least privilege миграции `003`.

Сеть, БД и LLM не используются: шлюз и модель подменяются фейками из
`tests/test_api_tdd.py` (сборка приложения — та же `build_app`).

Запуск (Windows 11, из корня проекта):
    .\\.venv\\Scripts\\python.exe -m pytest tests\\test_api_tdd.py tests\\test_blind_spots.py -v
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import re
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
TESTS_DIR: Path = Path(__file__).resolve().parent
AGENTS_DIR: Path = PROJECT_ROOT / "agents"
for _candidate in (str(PROJECT_ROOT), str(TESTS_DIR), str(AGENTS_DIR)):
    if _candidate not in sys.path:
        sys.path.insert(0, _candidate)

import academic_calendar_watcher as acw  # noqa: E402 - импорт после правки sys.path
import mail_worker as mw  # noqa: E402 - импорт после правки sys.path
import rzhd_watcher as rw  # noqa: E402 - импорт после правки sys.path
from test_api_tdd import (  # noqa: E402 - переиспользуем фейки TDD-набора
    API_PREFIX,
    EMAIL_PAYLOAD,
    EMAIL_ROW,
    FOLDER_ROW,
    RULE_ROW,
    FakeGateway,
    FakeLlm,
    build_app,
    classification_json,
    client_for,
    error_code,
    run,
)

import api.main as api  # noqa: E402 - импорт после правки sys.path

# Пейлоады из OWASP-чек-листа: HTML-тег + JS, который не должен исполниться в UI.
XSS_PAYLOAD: str = "<script>alert('xss')</script>"
XSS_IMG_PAYLOAD: str = "<img src=x onerror=alert(1)>"
TICKET_PAYLOAD: dict[str, Any] = {
    "direction_from": "Москва",
    "direction_to": "Санкт-Петербург",
    "travel_date": "2027-01-09",
    "train_number": "004А",
    "car_type": "coupe",
}
VACANCY_PAYLOAD: dict[str, Any] = {
    "source": "hh.ru",
    "external_id": "blind-spot-1",
    "title": "C++ Developer",
    "company": "AlferSoft",
}
# Фиктивный ключ доступа для проверки заголовка X-API-Key (не секрет).
TEST_API_KEY: str = "unit-test-access-key"
API_KEY_HEADER: str = "X-API-Key"


def assert_json_error(response: httpx.Response, status: int) -> None:
    """Проверяет код ответа, JSON-конверт и отсутствие утечек стека/DSN."""
    assert response.status_code == status, f"{response.request.url}: {response.text[:300]}"
    assert response.headers["content-type"].startswith("application/json")
    lowered = response.text.lower()
    assert "traceback" not in lowered, "стектрейс не должен попадать в ответ"
    assert "unit-test" not in lowered, "пароль из DSN не должен попадать в ответ"


# ---------------------------------------------------------------------------
# 1. Границы ввода: пустые/пробельные строки.
# ---------------------------------------------------------------------------
def test_blank_strings_are_rejected_with_422() -> None:
    """Строки из одних пробелов — 422 на входе, а не мусор в БД и не вызов LLM."""

    async def scenario() -> None:
        gateway = FakeGateway()
        llm = FakeLlm()
        app = build_app(gateway=gateway, llm=llm)
        async with client_for(app) as client:
            cases: list[tuple[str, str, dict[str, Any]]] = [
                ("POST", f"{API_PREFIX}/vacancies", {"source": " ", "title": "C++ Developer"}),
                ("POST", f"{API_PREFIX}/vacancies", {"source": "hh.ru", "title": "   "}),
                ("POST", f"{API_PREFIX}/vacancies", {"source": "", "title": ""}),
                ("PATCH", f"{API_PREFIX}/vacancies/7", {"title": "   "}),
                (
                    "POST",
                    f"{API_PREFIX}/rzhd/tickets",
                    {**TICKET_PAYLOAD, "direction_from": "   "},
                ),
                (
                    "POST",
                    f"{API_PREFIX}/rzhd/tickets",
                    {**TICKET_PAYLOAD, "direction_to": "\t\n"},
                ),
                ("POST", f"{API_PREFIX}/ai/classify-preview", {"kind": "email", "text": ""}),
                ("POST", f"{API_PREFIX}/ai/classify-preview", {"kind": "email", "text": "   "}),
                (
                    "POST",
                    f"{API_PREFIX}/ai/classify-preview",
                    {"kind": "vacancy", "vacancy_title": "   ", "text": "Описание вакансии"},
                ),
            ]
            for method, url, payload in cases:
                response = await client.request(method, url, json=payload)
                assert_json_error(response, 422)

        assert gateway.called("create_vacancy") == [], "мусорные вакансии не должны доходить до БД"
        assert gateway.called("create_ticket") == [], "мусорные рейсы не должны доходить до БД"
        assert llm.calls == [], "пустое письмо не должно тратить токены LLM"

    run(scenario)


# ---------------------------------------------------------------------------
# 2. Границы ввода: максимальные длины.
# ---------------------------------------------------------------------------
def test_max_length_boundaries_return_422_not_500() -> None:
    """Ровно лимит — принимается, лимит + 1 символ — 422 (не 500)."""

    async def scenario() -> None:
        gateway = FakeGateway()
        llm = FakeLlm()
        app = build_app(gateway=gateway, llm=llm)
        async with client_for(app) as client:
            exact_title = await client.post(
                f"{API_PREFIX}/vacancies",
                json={**VACANCY_PAYLOAD, "external_id": "max-ok", "title": "я" * 300},
            )
            long_title = await client.post(
                f"{API_PREFIX}/vacancies",
                json={**VACANCY_PAYLOAD, "title": "я" * 301},
            )
            long_company = await client.post(
                f"{API_PREFIX}/vacancies",
                json={**VACANCY_PAYLOAD, "company": "к" * 301},
            )
            long_source = await client.post(
                f"{API_PREFIX}/vacancies",
                json={**VACANCY_PAYLOAD, "source": "s" * 65},
            )
            long_description = await client.post(
                f"{API_PREFIX}/vacancies",
                json={**VACANCY_PAYLOAD, "description": "d" * 20001},
            )
            patch_long_title = await client.patch(
                f"{API_PREFIX}/vacancies/7", json={"title": "я" * 301}
            )
            search_too_long = await client.get(
                f"{API_PREFIX}/vacancies", params={"q": "q" * 121}
            )
            ticket_direction = await client.post(
                f"{API_PREFIX}/rzhd/tickets",
                json={**TICKET_PAYLOAD, "direction_from": "m" * 121},
            )

            exact_subject = await client.post(
                f"{API_PREFIX}/ai/classify-preview",
                json={**EMAIL_PAYLOAD, "subject": "s" * 400, "persist": False},
            )
            long_subject = await client.post(
                f"{API_PREFIX}/ai/classify-preview",
                json={**EMAIL_PAYLOAD, "subject": "s" * 401},
            )
            long_text = await client.post(
                f"{API_PREFIX}/ai/classify-preview",
                json={**EMAIL_PAYLOAD, "text": "t" * 20001},
            )

        assert exact_title.status_code == 201, "300 символов — граница включительно"
        assert exact_subject.status_code == 200, "400 символов темы — граница включительно"
        for response in (
            long_title,
            long_company,
            long_source,
            long_description,
            patch_long_title,
            search_too_long,
            ticket_direction,
            long_subject,
            long_text,
        ):
            assert_json_error(response, 422)

    run(scenario)


# ---------------------------------------------------------------------------
# 3. Границы ввода: limit/offset пагинации.
# ---------------------------------------------------------------------------
def test_limit_and_offset_boundaries() -> None:
    """`limit` вне 1..200 и отрицательный `offset` — 422; границы 1 и 200 — 200."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        endpoints = ("/vacancies", "/emails", "/rzhd/tickets")
        async with client_for(app) as client:
            for path in endpoints:
                for bad in (0, -1, 201, 1000):
                    response = await client.get(f"{API_PREFIX}{path}", params={"limit": bad})
                    assert_json_error(response, 422)
                for good in (1, 200):
                    response = await client.get(f"{API_PREFIX}{path}", params={"limit": good})
                    assert response.status_code == 200, f"{path} limit={good}: {response.text}"
            bad_offset = await client.get(f"{API_PREFIX}/vacancies", params={"offset": -1})
            huge_offset = await client.get(
                f"{API_PREFIX}/vacancies", params={"offset": 10**9, "limit": 50}
            )

        assert_json_error(bad_offset, 422)
        assert huge_offset.status_code == 200
        assert huge_offset.json()["items"] == []
        limits = [call["limit"] for call in gateway.called("list_vacancies")]
        assert 1 in limits and 200 in limits, f"граничные значения не дошли до шлюза: {limits}"

    run(scenario)


# ---------------------------------------------------------------------------
# 4. Error paths: PostgreSQL недоступна (инъекция сбоя соединения).
# ---------------------------------------------------------------------------
class BrokenPool:
    """Пул, потерявший соединение: любое обращение падает как ``asyncpg`` при обрыве."""

    def __getattr__(self, name: str) -> Any:
        raise ConnectionRefusedError(f"connection refused ({name})")


def test_database_outage_returns_503_envelope_without_stacktrace() -> None:
    """Все ручки данных при упавшей БД отвечают 503 `db_unavailable` (не 500)."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway(down=True), llm=FakeLlm())
        requests: list[tuple[str, str, dict[str, Any] | None]] = [
            ("GET", f"{API_PREFIX}/dashboard/summary", None),
            ("GET", f"{API_PREFIX}/mail/folders", None),
            ("PATCH", f"{API_PREFIX}/mail/folders/12", {"scan_mode": "headers"}),
            ("GET", f"{API_PREFIX}/emails", None),
            ("GET", f"{API_PREFIX}/vacancies", None),
            ("POST", f"{API_PREFIX}/vacancies", VACANCY_PAYLOAD),
            ("PATCH", f"{API_PREFIX}/vacancies/7", {"is_ignored": True}),
            ("DELETE", f"{API_PREFIX}/vacancies/7", None),
            ("GET", f"{API_PREFIX}/rzhd/tickets", None),
            ("POST", f"{API_PREFIX}/rzhd/tickets", TICKET_PAYLOAD),
            ("GET", f"{API_PREFIX}/rzhd/rules", None),
            ("POST", f"{API_PREFIX}/rzhd/rules", dict(RZHD_RULE_PAYLOAD)),
            ("PATCH", f"{API_PREFIX}/rzhd/rules/3", {"is_active": False}),
            ("POST", f"{API_PREFIX}/ai/classify-preview", EMAIL_PAYLOAD),
        ]
        async with client_for(app) as client:
            for method, url, payload in requests:
                response = await client.request(method, url, json=payload)
                assert_json_error(response, 503)
                assert error_code(response) == "db_unavailable"
                assert "navigator_worker" not in response.text

    run(scenario)


def test_missing_database_pool_degrades_gracefully() -> None:
    """Пул не создан (нет `DATABASE_URL`): данные — 503, `/health` — 200 `degraded`."""

    async def scenario() -> None:
        app = build_app(gateway=None)
        async with client_for(app) as client:
            health = await client.get(f"{API_PREFIX}/health")
            summary = await client.get(f"{API_PREFIX}/dashboard/summary")
            folders = await client.get(f"{API_PREFIX}/mail/folders")
            emails = await client.get(f"{API_PREFIX}/emails")
            vacancies = await client.get(f"{API_PREFIX}/vacancies")

        assert health.status_code == 200
        assert health.json()["status"] == "degraded"
        assert health.json()["database"]["status"] == "unavailable"
        for response in (summary, folders, emails, vacancies):
            assert_json_error(response, 503)
            assert error_code(response) == "db_unavailable"

    run(scenario)


def test_broken_asyncpg_pool_is_translated_to_503() -> None:
    """Сырое исключение драйвера (`ConnectionRefusedError`) → 503, а не 500."""

    async def scenario() -> None:
        llm = FakeLlm()
        gateway = api.AsyncpgGateway(BrokenPool())
        app = build_app(gateway=gateway, llm=llm)
        async with client_for(app) as client:
            summary = await client.get(f"{API_PREFIX}/dashboard/summary")
            health = await client.get(f"{API_PREFIX}/health")
            classify = await client.post(f"{API_PREFIX}/ai/classify-preview", json=EMAIL_PAYLOAD)

        assert_json_error(summary, 503)
        assert error_code(summary) == "db_unavailable"
        assert "PostgreSQL: ConnectionRefusedError" in summary.json()["detail"]["message"]

        assert health.status_code == 200, "health обязан оставаться 200 даже при обрыве БД"
        assert health.json()["status"] == "degraded"

        assert_json_error(classify, 503)
        assert llm.calls == [], "без ai_instructions модель не зовём (контроль стоимости)"

    run(scenario)


def test_missing_llm_client_returns_502() -> None:
    """LLM-клиент не создан (нет ключа) → 502 `llm_unavailable`."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway, llm=None)
        async with client_for(app) as client:
            response = await client.post(f"{API_PREFIX}/ai/classify-preview", json=EMAIL_PAYLOAD)

        assert_json_error(response, 502)
        assert error_code(response) == "llm_unavailable"

    run(scenario)


# ---------------------------------------------------------------------------
# 5. Error paths: несуществующие идентификаторы и чужие enum.
# ---------------------------------------------------------------------------
def test_unknown_ids_return_404_not_found() -> None:
    """`folder_id`/`vacancy_id` вне БД (и вне RLS) — 404 в едином конверте."""

    async def scenario() -> None:
        gateway = FakeGateway()
        gateway.folders.clear()
        gateway.vacancies.clear()
        app = build_app(gateway=gateway)
        huge_id = 2**63 - 1
        async with client_for(app) as client:
            folder = await client.patch(
                f"{API_PREFIX}/mail/folders/999999", json={"scan_mode": "skip"}
            )
            patch_vacancy = await client.patch(
                f"{API_PREFIX}/vacancies/999999", json={"is_ignored": True}
            )
            delete_vacancy = await client.delete(f"{API_PREFIX}/vacancies/999999")
            delete_huge = await client.delete(f"{API_PREFIX}/vacancies/{huge_id}")

        for response, needle in (
            (folder, "999999"),
            (patch_vacancy, "999999"),
            (delete_vacancy, "999999"),
            (delete_huge, str(huge_id)),
        ):
            assert_json_error(response, 404)
            assert error_code(response) == "not_found"
            detail = response.json()["detail"]
            assert set(detail) == {"code", "message"}
            assert needle in detail["message"]

    run(scenario)


def test_invalid_enum_values_return_422() -> None:
    """`work_format="SPACE"` и прочие значения вне перечня — 422 на всех ручках."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            list_vacancies = await client.get(
                f"{API_PREFIX}/vacancies", params={"work_format": "SPACE"}
            )
            list_vacancies_upper = await client.get(
                f"{API_PREFIX}/vacancies", params={"work_format": "REMOTE"}
            )
            create_vacancy = await client.post(
                f"{API_PREFIX}/vacancies", json={**VACANCY_PAYLOAD, "work_format": "SPACE"}
            )
            create_status = await client.post(
                f"{API_PREFIX}/vacancies", json={**VACANCY_PAYLOAD, "status": "SPACE"}
            )
            patch_vacancy = await client.patch(
                f"{API_PREFIX}/vacancies/7", json={"work_format": "SPACE"}
            )
            ticket_car = await client.get(
                f"{API_PREFIX}/rzhd/tickets", params={"car_type": "SPACE"}
            )
            ticket_status = await client.get(
                f"{API_PREFIX}/rzhd/tickets", params={"status": "SPACE"}
            )
            email_category = await client.get(
                f"{API_PREFIX}/emails", params={"category": "SPACE"}
            )
            email_status = await client.get(f"{API_PREFIX}/emails", params={"status": "SPACE"})
            folder_mode = await client.patch(
                f"{API_PREFIX}/mail/folders/12", json={"scan_mode": "SPACE"}
            )

        for response in (
            list_vacancies,
            list_vacancies_upper,
            create_vacancy,
            create_status,
            patch_vacancy,
            ticket_car,
            ticket_status,
            email_category,
            email_status,
            folder_mode,
        ):
            assert_json_error(response, 422)

        assert gateway.called("create_vacancy") == [], "невалидный enum не должен писать в БД"

    run(scenario)


def test_malformed_json_and_wrong_types_return_422() -> None:
    """Битый JSON, неверные типы и числовые границы — 422, а не 500."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway())
        async with client_for(app) as client:
            broken_json = await client.post(
                f"{API_PREFIX}/vacancies",
                content=b'{"source": "hh.ru", "title": ',
                headers={"Content-Type": "application/json"},
            )
            array_body = await client.post(f"{API_PREFIX}/vacancies", json=["hh.ru"])
            no_fields = await client.post(f"{API_PREFIX}/vacancies", json={})
            wrong_type = await client.post(
                f"{API_PREFIX}/vacancies", json={"source": "hh.ru", "title": 123}
            )
            extra_field = await client.post(
                f"{API_PREFIX}/vacancies", json={**VACANCY_PAYLOAD, "owner": "me"}
            )
            bad_score = await client.post(
                f"{API_PREFIX}/vacancies", json={**VACANCY_PAYLOAD, "score": 101}
            )
            negative_salary = await client.post(
                f"{API_PREFIX}/vacancies", json={**VACANCY_PAYLOAD, "salary_min": -1}
            )
            negative_seats = await client.post(
                f"{API_PREFIX}/rzhd/tickets", json={**TICKET_PAYLOAD, "seats_available": -1}
            )
            negative_price = await client.post(
                f"{API_PREFIX}/rzhd/tickets", json={**TICKET_PAYLOAD, "price_rub": -0.01}
            )
            bad_bool = await client.get(f"{API_PREFIX}/vacancies", params={"is_ignored": "maybe"})
            bad_date = await client.get(
                f"{API_PREFIX}/rzhd/tickets", params={"travel_date_from": "26.12.2026"}
            )

        for response in (
            broken_json,
            array_body,
            no_fields,
            wrong_type,
            extra_field,
            bad_score,
            negative_salary,
            negative_seats,
            negative_price,
            bad_bool,
            bad_date,
        ):
            assert_json_error(response, 422)

    run(scenario)


# ---------------------------------------------------------------------------
# 6. Безопасность и XSS.
# ---------------------------------------------------------------------------
def test_xss_payload_in_vacancy_fields_is_stored_as_data() -> None:
    """`<script>` в названии/компании — это данные: JSON-ответ, без HTML и падений."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        payload = {
            **VACANCY_PAYLOAD,
            "external_id": "xss-1",
            "title": XSS_PAYLOAD,
            "company": XSS_IMG_PAYLOAD,
            "description": f"{XSS_PAYLOAD} {XSS_IMG_PAYLOAD}",
        }
        async with client_for(app) as client:
            created = await client.post(f"{API_PREFIX}/vacancies", json=payload)
            patched = await client.patch(
                f"{API_PREFIX}/vacancies/7", json={"title": XSS_IMG_PAYLOAD}
            )
            listed = await client.get(f"{API_PREFIX}/vacancies")

        assert created.status_code == 201, created.text[:300]
        created_body = created.json()
        assert created_body["title"] == XSS_PAYLOAD, "пейлоад сохраняется как есть (данные)"
        assert created_body["company"] == XSS_IMG_PAYLOAD
        assert "text/html" not in created.headers["content-type"]

        assert patched.status_code == 200
        assert patched.json()["title"] == XSS_IMG_PAYLOAD

        assert listed.status_code == 200
        titles = {row["title"] for row in listed.json()["items"]}
        assert XSS_PAYLOAD in titles, "API отдаёт пейлоад обратно строкой, а не разметкой"

        stored = [row for row in gateway.vacancies.values() if row["external_id"] == "xss-1"]
        assert len(stored) == 1
        assert stored[0]["description"].startswith(XSS_PAYLOAD)

    run(scenario)


def test_xss_payload_in_email_subject_reaches_llm_and_db_as_text() -> None:
    """Тема письма с `<script>`: LLM вызывается, запись сохраняется без искажений."""

    async def scenario() -> None:
        gateway = FakeGateway()
        llm = FakeLlm(default=classification_json("SPAM"))
        app = build_app(gateway=gateway, llm=llm)
        payload = {
            **EMAIL_PAYLOAD,
            "subject": f"Счёт: {XSS_PAYLOAD}",
            "sender": f"{XSS_IMG_PAYLOAD}@evil.example",
            "text": f"Тело письма {XSS_PAYLOAD} и {XSS_IMG_PAYLOAD}",
        }
        async with client_for(app) as client:
            response = await client.post(f"{API_PREFIX}/ai/classify-preview", json=payload)

        assert response.status_code == 200, response.text[:300]
        assert "text/html" not in response.headers["content-type"]
        body = response.json()
        assert body["classification"]["category"] == "SPAM"
        assert body["classification"]["priority"] == "LOW"
        saved = gateway.saved_emails[0]
        assert saved["subject"] == payload["subject"]
        assert saved["sender"] == payload["sender"]
        prompt_text = llm.calls[0]["messages"][-1]["content"]
        assert XSS_PAYLOAD in prompt_text, "пейлоад уходит в промпт текстом, а не разметкой"

    run(scenario)


def test_dangerous_url_schemes_are_rejected_or_neutralized() -> None:
    """`javascript:`/`data:` в ссылках: вход — 422, ответ модели — `null`."""

    async def scenario() -> None:
        gateway = FakeGateway()
        llm = FakeLlm(
            default=classification_json(
                "SPAM_VALUABLE",
                spam_tag="promo",
                spam_url="javascript:alert(document.cookie)",
            )
        )
        app = build_app(gateway=gateway, llm=llm)
        async with client_for(app) as client:
            vacancy_js = await client.post(
                f"{API_PREFIX}/vacancies",
                json={**VACANCY_PAYLOAD, "url": "javascript:alert(1)"},
            )
            vacancy_data = await client.post(
                f"{API_PREFIX}/vacancies",
                json={**VACANCY_PAYLOAD, "url": "data:text/html,<script>alert(1)</script>"},
            )
            ticket_js = await client.post(
                f"{API_PREFIX}/rzhd/tickets",
                json={**TICKET_PAYLOAD, "booking_url": "javascript:alert(1)"},
            )
            classify = await client.post(f"{API_PREFIX}/ai/classify-preview", json=EMAIL_PAYLOAD)

        for response in (vacancy_js, vacancy_data, ticket_js):
            assert_json_error(response, 422)

        assert classify.status_code == 200, classify.text[:300]
        classification = classify.json()["classification"]
        assert classification["category"] == "SPAM_VALUABLE"
        assert classification["spam_url"] is None, "javascript: не должен попасть в UI"
        assert gateway.saved_spam[0]["spam_url"] is None

    run(scenario)


def test_html_in_path_is_not_reflected() -> None:
    """HTML в path-параметре и на несуществующем маршруте не отражается в ответе."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway())
        # Пейлоад без `/`: закодированный слэш разбил бы путь на сегменты (404 маршрута).
        encoded = "%3Cscript%3Ealert(1)%3Cscript%3E"
        async with client_for(app) as client:
            bad_vacancy_path = await client.patch(
                f"{API_PREFIX}/vacancies/{encoded}", json={"is_ignored": True}
            )
            bad_folder_path = await client.patch(
                f"{API_PREFIX}/mail/folders/{encoded}", json={"scan_mode": "skip"}
            )
            unknown = await client.get(f"/{encoded}")

        assert_json_error(bad_vacancy_path, 422)
        assert_json_error(bad_folder_path, 422)
        # 422 FastAPI (/docs/api_spec.md §2.2) отдаётся как JSON-данные: путь с HTML
        # попадает лишь в поле input, а Content-Type остаётся application/json —
        # браузер не рендерит такое тело как разметку.
        assert bad_vacancy_path.headers["content-type"].startswith("application/json")
        assert bad_folder_path.headers["content-type"].startswith("application/json")
        assert "text/html" not in bad_vacancy_path.headers["content-type"]
        assert isinstance(bad_vacancy_path.json()["detail"], list)

        assert unknown.status_code == 404
        assert unknown.headers["content-type"].startswith("application/json")
        assert "<script>" not in unknown.text

    run(scenario)


# ---------------------------------------------------------------------------
# 7. Конкурентность (race condition).
# ---------------------------------------------------------------------------
def test_concurrent_status_patches_are_consistent() -> None:
    """Два одновременных PATCH статуса: без падений, финальное состояние целостно."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            viewed, applied = await asyncio.gather(
                client.patch(f"{API_PREFIX}/vacancies/7", json={"status": "viewed"}),
                client.patch(f"{API_PREFIX}/vacancies/7", json={"status": "applied"}),
            )
            final = await client.get(f"{API_PREFIX}/vacancies", params={"limit": 200})

        assert viewed.status_code == 200, viewed.text[:300]
        assert applied.status_code == 200, applied.text[:300]
        assert viewed.json()["id"] == applied.json()["id"] == 7
        assert viewed.json()["status"] == "viewed"
        assert applied.json()["status"] == "applied"

        assert final.status_code == 200
        rows = [row for row in final.json()["items"] if row["id"] == 7]
        assert len(rows) == 1, "гонка не должна плодить дубли строк"
        assert rows[0]["status"] in {"viewed", "applied"}
        assert len(gateway.called("update_vacancy")) == 2

    run(scenario)


def test_concurrent_identical_creates_are_idempotent() -> None:
    """Два одновременных POST одного предложения: 201 + 200 и ровно одна строка."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        payload = {**VACANCY_PAYLOAD, "external_id": "race-1", "title": "Гонка UPSERT"}
        async with client_for(app) as client:
            first, second = await asyncio.gather(
                client.post(f"{API_PREFIX}/vacancies", json=payload),
                client.post(f"{API_PREFIX}/vacancies", json=payload),
            )
            listed = await client.get(f"{API_PREFIX}/vacancies", params={"q": "Гонка UPSERT"})

        statuses = sorted([first.status_code, second.status_code])
        assert statuses == [200, 201], f"ожидались 200 и 201, получено {statuses}"
        duplicates = [
            row
            for row in gateway.vacancies.values()
            if row["source"] == payload["source"] and row["external_id"] == "race-1"
        ]
        assert len(duplicates) == 1, "UPSERT не должен создавать дубли"
        assert listed.json()["total"] == 1

    run(scenario)


def test_concurrent_folder_updates_and_reads_do_not_crash() -> None:
    """Параллельные PATCH папки и чтения: все ответы 200, режим из контракта."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        modes = ["headers", "skip", "full", "headers", "skip"]
        async with client_for(app) as client:
            responses = await asyncio.gather(
                *(
                    client.patch(f"{API_PREFIX}/mail/folders/12", json={"scan_mode": mode})
                    for mode in modes
                ),
                *(
                    client.get(f"{API_PREFIX}/mail/folders", params={"account_id": 1})
                    for _ in modes
                ),
            )
            final = await client.get(f"{API_PREFIX}/mail/folders", params={"account_id": 1})

        assert all(response.status_code == 200 for response in responses)
        assert final.status_code == 200
        items = final.json()["items"]
        assert len(items) == 1, "папка одна, дублей быть не должно"
        assert items[0]["scan_mode"] in {"full", "headers", "skip"}

    run(scenario)


# ---------------------------------------------------------------------------
# 8. Эксплуатация: health-пробы, security-заголовки, production-режим, X-API-Key.
# ---------------------------------------------------------------------------
def test_healthz_liveness_does_not_touch_database() -> None:
    """`GET /healthz` — 200 `{"status": "ok"}` без единого обращения к PostgreSQL."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.get("/healthz")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert gateway.called("ping") == [], "liveness-проба не должна ходить в БД"
        assert gateway.calls == [], "liveness-проба не должна дергать шлюз вообще"

    run(scenario)


def test_readyz_runs_select_1_and_reports_ready() -> None:
    """`GET /readyz` — 200 `{"status": "ok"}` после реального `SELECT 1` (ping)."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.get("/readyz")

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert len(gateway.called("ping")) == 1, "readiness обязана сделать SELECT 1"

    run(scenario)


def test_readyz_returns_503_when_database_is_unavailable() -> None:
    """`GET /readyz`: БД упала или пул не создан → 503 `db_unavailable`, без DSN."""

    async def scenario() -> None:
        app_down = build_app(gateway=FakeGateway(down=True))
        app_no_pool = build_app(gateway=None)
        async with client_for(app_down) as client:
            down = await client.get("/readyz")
            down_healthz = await client.get("/healthz")
        async with client_for(app_no_pool) as client:
            no_pool = await client.get("/readyz")
            no_pool_healthz = await client.get("/healthz")

        assert_json_error(down, 503)
        assert error_code(down) == "db_unavailable"
        assert_json_error(no_pool, 503)
        assert error_code(no_pool) == "db_unavailable"
        assert "navigator_worker" not in down.text
        assert down_healthz.status_code == 200, "живость процесса не зависит от БД"
        assert no_pool_healthz.status_code == 200

    run(scenario)


def test_readyz_with_broken_asyncpg_pool_returns_503() -> None:
    """Сырое исключение драйвера в `SELECT 1` → 503, а не 500."""

    async def scenario() -> None:
        gateway = api.AsyncpgGateway(BrokenPool())
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.get("/readyz")

        assert_json_error(response, 503)
        assert error_code(response) == "db_unavailable"

    run(scenario)


def test_security_headers_present_on_every_response() -> None:
    """Заголовки `nosniff`/`DENY`/`no-referrer` есть и на 200, и на 4xx/5xx."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway(down=True))
        async with client_for(app) as client:
            ok = await client.get("/healthz")
            invalid = await client.patch(
                f"{API_PREFIX}/vacancies/abc", json={"is_ignored": True}
            )
            missing = await client.get("/no-such-route")
            unavailable = await client.get("/readyz")

        assert ok.status_code == 200
        assert invalid.status_code == 422
        assert missing.status_code == 404
        assert unavailable.status_code == 503
        for response in (ok, invalid, missing, unavailable):
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["x-frame-options"] == "DENY"
            assert response.headers["referrer-policy"] == "no-referrer"

    run(scenario)



def test_swagger_enabled_in_development_and_disabled_in_production() -> None:
    """`ENV_MODE=production` закрывает `/docs`, `/redoc`, `/openapi.json`; в dev — открыты."""

    async def scenario() -> None:
        dev_app = build_app(gateway=FakeGateway())
        prod_app = build_app(gateway=FakeGateway(), env_mode="production", api_access_key=TEST_API_KEY)
        async with client_for(dev_app) as client:
            dev_docs = await client.get("/docs")
            dev_redoc = await client.get("/redoc")
            dev_openapi = await client.get("/openapi.json")
        async with client_for(prod_app) as client:
            prod_docs = await client.get("/docs")
            prod_redoc = await client.get("/redoc")
            prod_openapi = await client.get("/openapi.json")
            prod_healthz = await client.get("/healthz")
            prod_readyz = await client.get("/readyz")
            prod_api = await client.get(f"{API_PREFIX}/health", headers={API_KEY_HEADER: TEST_API_KEY})

        assert dev_docs.status_code == 200
        assert dev_redoc.status_code == 200
        assert dev_openapi.status_code == 200
        for response in (prod_docs, prod_redoc, prod_openapi):
            assert response.status_code == 404, f"в production {response.request.url} закрыт"
        assert prod_healthz.status_code == 200
        assert prod_readyz.status_code == 200
        assert prod_api.status_code == 200, "ENV_MODE не должен ломать ручки данных"

    run(scenario)


def test_openapi_mode_does_not_expose_health_probes() -> None:
    """`/healthz` и `/readyz` не попадают в OpenAPI — контракт `/api/v1/*` не меняется."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway())
        async with client_for(app) as client:
            response = await client.get("/openapi.json")

        assert response.status_code == 200
        paths = set(response.json()["paths"])
        assert "/healthz" not in paths
        assert "/readyz" not in paths

    run(scenario)


def test_api_key_is_optional_without_env_variable() -> None:
    """Без `API_ACCESS_KEY` работает открытый режим локальной разработки."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway(), api_access_key="")
        async with client_for(app) as client:
            response = await client.get(f"{API_PREFIX}/vacancies")

        assert response.status_code == 200, "открытый режим не должен требовать ключ"

    run(scenario)


def test_api_key_guards_api_v1_but_not_health_probes() -> None:
    """С `API_ACCESS_KEY`: `/api/v1/*` без/с неверным ключом → 401, пробы открыты."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway(), api_access_key=TEST_API_KEY)
        async with client_for(app) as client:
            no_key = await client.get(f"{API_PREFIX}/vacancies")
            wrong_key = await client.get(
                f"{API_PREFIX}/vacancies", headers={API_KEY_HEADER: "wrong-key"}
            )
            wrong_post = await client.post(f"{API_PREFIX}/vacancies", json=VACANCY_PAYLOAD)
            right_key = await client.get(
                f"{API_PREFIX}/vacancies", headers={API_KEY_HEADER: TEST_API_KEY}
            )
            right_post = await client.post(
                f"{API_PREFIX}/vacancies",
                json=VACANCY_PAYLOAD,
                headers={API_KEY_HEADER: TEST_API_KEY},
            )
            probe_healthz = await client.get("/healthz")
            probe_readyz = await client.get("/readyz")
            preflight = await client.options(
                f"{API_PREFIX}/vacancies",
                headers={
                    "Origin": "http://localhost:3000",
                    "Access-Control-Request-Method": "GET",
                    "Access-Control-Request-Headers": API_KEY_HEADER,
                },
            )

        for response in (no_key, wrong_key, wrong_post):
            assert_json_error(response, 401)
            assert error_code(response) == "unauthorized"
            assert TEST_API_KEY not in response.text, "ключ не должен эхо-иться в ответе"
            assert response.headers["x-content-type-options"] == "nosniff"
        assert no_key.headers["www-authenticate"] == "ApiKey"
        assert right_key.status_code == 200
        assert right_post.status_code == 201, right_post.text[:300]
        assert probe_healthz.status_code == 200
        assert probe_readyz.status_code == 200
        assert preflight.status_code == 200, "CORS-preflight не должен требовать ключ"

    run(scenario)


def test_change_me_placeholder_secret_is_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Плейсхолдер `CHANGE_ME` из `.env.example` не считается секретом (fail-closed)."""

    monkeypatch.setenv("API_ACCESS_KEY", "CHANGE_ME")
    monkeypatch.setenv("ENV_DEEPSEEK_API_KEY", "change_me")
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    settings = api.ApiSettings.from_env(load_env=False)

    assert settings.api_access_key == ""
    assert settings.api_key == ""
    assert settings.ready is False
    assert api.clean_secret("  CHANGE_ME  ") == ""
    assert api.clean_secret("unit-test-access-key") == "unit-test-access-key"


def test_production_without_valid_api_key_is_fail_closed() -> None:
    """`ENV_MODE=production` без валидного `API_ACCESS_KEY` (пусто/`CHANGE_ME`) → 401."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway(), env_mode="production", api_access_key="CHANGE_ME")
        async with client_for(app) as client:
            blocked = await client.get(f"{API_PREFIX}/vacancies")
            blocked_health = await client.get(f"{API_PREFIX}/health")
            probe_healthz = await client.get("/healthz")
            probe_readyz = await client.get("/readyz")

        for response in (blocked, blocked_health):
            assert_json_error(response, 401)
            assert error_code(response) == "unauthorized"
        assert probe_healthz.status_code == 200, "проба /healthz не должна требовать ключ"
        assert probe_readyz.status_code == 200, "проба /readyz не должна требовать ключ"

    run(scenario)


def test_startup_log_masks_secrets_in_exception_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`_startup` маскирует секреты в `print(...)` при сбое создания LLM-клиента."""
    secret = "sk-live-startup-secret-123"

    def _broken_llm(settings: Any) -> Any:
        raise RuntimeError(f"клиент не создан: Bearer {secret}")

    monkeypatch.setattr(api, "OpenRouterLlmClient", _broken_llm)
    settings = api.ApiSettings(api_key="unit-test-key", database_url="")

    async def scenario() -> None:
        app = api.FastAPI()
        await api._startup(app, settings)

    run(scenario)
    captured = capsys.readouterr()
    assert secret not in captured.out, "секрет из исключения не должен попадать в лог"
    assert "***" in captured.out, "маска mask_secrets должна быть применена к тексту исключения"


def test_api_key_protects_legacy_health_route_under_api_v1() -> None:
    """`/api/v1/health` — ручка данных под `/api/v1/*`, значит тоже за ключом."""

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway(), api_access_key=TEST_API_KEY)
        async with client_for(app) as client:
            without_key = await client.get(f"{API_PREFIX}/health")
            with_key = await client.get(
                f"{API_PREFIX}/health", headers={API_KEY_HEADER: TEST_API_KEY}
            )

        assert without_key.status_code == 401
        assert_json_error(without_key, 401)
        assert with_key.status_code == 200
        assert with_key.json()["status"] == "ok"

    run(scenario)


# ---------------------------------------------------------------------------
# 9. Синхронизация папок: POST /api/v1/mail/sync-folders.
# ---------------------------------------------------------------------------
def _sync_run(**overrides: Any) -> api.FolderSyncRun:
    """Успешный итог запуска воркера с точечными переопределениями полей."""
    values: dict[str, Any] = {
        "exit_code": 0,
        "folders_saved": 19,
        "failures": 0,
        "duration_ms": 42,
        "detail": "SYNC-FOLDERS: ящиков=1, папок сохранено=19, ошибок=0",
    }
    values.update(overrides)
    return api.FolderSyncRun(**values)


def _patch_folder_sync(monkeypatch: pytest.MonkeyPatch, run: api.FolderSyncRun) -> None:
    """Подменяет запуск подпроцесса `mail_worker.py --sync-folders` готовым итогом."""

    async def _fake() -> api.FolderSyncRun:
        return run

    monkeypatch.setattr(api, "run_folder_sync", _fake)


def test_sync_folders_ok_returns_counters_and_db_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Успешный запуск воркера → 200, счётчики и `folders_total` из PostgreSQL."""
    _patch_folder_sync(monkeypatch, _sync_run())

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.post(f"{API_PREFIX}/mail/sync-folders")

        assert response.status_code == 200, response.text[:300]
        body = response.json()
        assert body["status"] == "ok"
        assert body["exit_code"] == 0
        assert body["folders_saved"] == 19
        assert body["failures"] == 0
        assert body["duration_ms"] == 42
        assert body["folders_total"] == 1, "folders_total берётся из снимка mail_folders"
        assert body["detail"].startswith("SYNC-FOLDERS:")
        assert gateway.called("list_folders"), "после синхронизации снимок перечитывается"

    run(scenario)


def test_sync_folders_partial_error_and_timeout_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`failures > 0` → `partial`; ненулевой код выхода и таймаут → `error`."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            _patch_folder_sync(monkeypatch, _sync_run(failures=2))
            partial = await client.post(f"{API_PREFIX}/mail/sync-folders")
            _patch_folder_sync(
                monkeypatch,
                _sync_run(
                    exit_code=2,
                    folders_saved=None,
                    detail="ошибка синхронизации (код выхода 2)",
                ),
            )
            failed = await client.post(f"{API_PREFIX}/mail/sync-folders")
            _patch_folder_sync(
                monkeypatch,
                _sync_run(
                    exit_code=-1,
                    folders_saved=None,
                    timed_out=True,
                    detail="таймаут синхронизации (180 с)",
                ),
            )
            timed_out = await client.post(f"{API_PREFIX}/mail/sync-folders")

        assert partial.status_code == 200
        assert partial.json()["status"] == "partial"
        assert partial.json()["failures"] == 2
        assert failed.status_code == 200
        assert failed.json()["status"] == "error"
        assert failed.json()["folders_saved"] is None
        assert timed_out.status_code == 200
        assert timed_out.json()["status"] == "error"
        assert timed_out.json()["exit_code"] == -1

    run(scenario)


def test_sync_folders_missing_worker_script_does_not_leak_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Скрипт воркера не найден: в `detail` нет внутреннего пути файловой системы."""
    secret_dir = "/opt/ai-dev-orchestrator/agents"
    monkeypatch.setattr(api, "FOLDER_SYNC_SCRIPT", Path(secret_dir) / "mail_worker.py")

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.post(f"{API_PREFIX}/mail/sync-folders")

        assert response.status_code == 200, response.text[:300]
        body = response.json()
        assert body["status"] == "error"
        assert body["detail"] == "скрипт синхронизации не найден"
        assert "mail_worker.py" not in response.text
        assert secret_dir not in response.text
        assert "Traceback" not in response.text

    run(scenario)


def test_folder_sync_detail_hides_worker_stderr_and_tracebacks() -> None:
    """Санитайзер `detail`: стектрейс и пути ФС из stderr воркера не попадают в ответ."""
    raw_stderr = (
        "Traceback (most recent call last):\n"
        '  File "/opt/ai-dev-orchestrator/agents/mail_worker.py", line 42, in main\n'
        "RuntimeError: IMAP login failed for secret-user@mail.ru\n"
    )
    assert api._folder_sync_detail(raw_stderr, 1) == "ошибка синхронизации (код выхода 1)"
    summary = "SYNC-FOLDERS: ящиков=1, папок сохранено=19, ошибок=0"
    assert api._folder_sync_detail(f"лог воркера\n{summary}\n", 0) == summary
    assert api._folder_sync_detail("", 0) is None


def test_sync_folders_database_unavailable_returns_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Синхронизация при упавшей БД: снимок папок прочитать нечем → 503 `db_unavailable`."""
    _patch_folder_sync(monkeypatch, _sync_run())

    async def scenario() -> None:
        app = build_app(gateway=FakeGateway(down=True))
        async with client_for(app) as client:
            response = await client.post(f"{API_PREFIX}/mail/sync-folders")

        assert_json_error(response, 503)
        assert error_code(response) == "db_unavailable"

    run(scenario)


# ---------------------------------------------------------------------------
# 10. Внутренние ошибки: 500 `internal_error` в едином конверте без утечек.
# ---------------------------------------------------------------------------
class ExplodingGateway(FakeGateway):
    """Шлюз с необработанной ошибкой (не `DatabaseUnavailable`) — сценарий 500."""

    async def list_folders(
        self,
        *,
        account_id: int | None = None,
        scan_mode: str | None = None,
        is_selectable: bool | None = None,
    ) -> list[dict[str, Any]]:
        raise RuntimeError(f"boom: {PROJECT_ROOT}/secret/internal/path.py")


def test_unhandled_exception_returns_500_envelope_without_details() -> None:
    """Необработанное исключение → 500 `internal_error` без пути ФС и текста ошибки."""

    async def scenario() -> None:
        app = build_app(gateway=ExplodingGateway())
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get(f"{API_PREFIX}/mail/folders")

        assert_json_error(response, 500)
        assert error_code(response) == "internal_error"
        detail = response.json()["detail"]
        assert set(detail) == {"code", "message"}
        assert "boom" not in response.text
        assert "path.py" not in response.text
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"

    run(scenario)


def test_llm_unavailable_error_does_not_leak_provider_details() -> None:
    """502 `llm_unavailable`: сырой текст исключения провайдера в ответ не попадает."""

    async def scenario() -> None:
        gateway = FakeGateway()
        secret = RuntimeError("provider says: token=sk-live-123 is invalid")
        llm = FakeLlm(
            responses={
                "deepseek-chat": [secret, secret, secret],
                "deepseek-reasoner": [secret, secret, secret],
            }
        )
        app = build_app(gateway=gateway, llm=llm)
        async with client_for(app) as client:
            response = await client.post(f"{API_PREFIX}/ai/classify-preview", json=EMAIL_PAYLOAD)

        assert_json_error(response, 502)
        assert error_code(response) == "llm_unavailable"
        assert "sk-live-123" not in response.text
        assert "RuntimeError" not in response.text
        assert "deepseek-chat#1" not in response.text

    run(scenario)


def test_llm_unavailable_log_masks_secrets(capsys: pytest.CaptureFixture[str]) -> None:
    """Лог `[api] LLM недоступна: ...` не печатает ключ провайдера в открытом виде (`capsys`)."""
    secret_key = "sk-live-0123456789abcdef"
    bodies: dict[str, str] = {}

    async def scenario() -> None:
        gateway = FakeGateway()
        failure = RuntimeError(
            f"provider says: Authorization: Bearer {secret_key}; "
            f"https://api.deepseek.com/v1/chat?token=tok-{secret_key}&api_key={secret_key}"
        )
        llm = FakeLlm(
            responses={
                "deepseek-chat": [failure, failure, failure],
                "deepseek-reasoner": [failure, failure, failure],
            }
        )
        app = build_app(gateway=gateway, llm=llm)
        async with client_for(app) as client:
            response = await client.post(f"{API_PREFIX}/ai/classify-preview", json=EMAIL_PAYLOAD)
        bodies["text"] = response.text

    run(scenario)
    captured = capsys.readouterr()

    assert "[api] LLM недоступна" in captured.out, "обработчик обязан писать причину в лог"
    assert "sk-live" not in bodies["text"], "ключ не должен попадать в ответ 502"
    assert "sk-live" not in captured.out, "ключ sk-live-… не должен попадать в stdout"
    assert "sk-live" not in captured.err
    assert "tok-" not in captured.out, "query-параметр token=… должен маскироваться"
    assert "***" in captured.out, "секреты заменяются на ***"
    assert api.mask_secrets(f"token={secret_key}") == "***"
    assert api.mask_secrets(f"Bearer {secret_key}") == "***"



# ---------------------------------------------------------------------------
# 14. Мульти-аккаунтная поддержка (CONTRACT.md §3, задача А).
# ---------------------------------------------------------------------------
MAILBOX_EMAILS: tuple[str, ...] = (
    "oshkines@mail.ru",
    "oshkines@yandex.ru",
    "evgeniy.oshkin@gmail.com",
)
# Фиктивные значения ENV_* (реальные секреты в тесты не попадают).
MAILBOX_ENV: dict[str, str] = {
    "ENV_MAIL_PRIMARY_USERNAME": "oshkines@mail.ru",
    "ENV_MAIL_PRIMARY_PASSWORD": "unit-test-primary-password",
    "ENV_MAIL_YANDEX_USERNAME": "oshkines@yandex.ru",
    "ENV_MAIL_YANDEX_PASSWORD": "unit-test-yandex-password",
    "ENV_MAIL_GMAIL_USERNAME": "evgeniy.oshkin@gmail.com",
    "ENV_MAIL_GMAIL_PASSWORD": "unit-test-gmail-password",
}
MAIL_ACCOUNT_ROWS: tuple[dict[str, Any], ...] = (
    {
        "id": 1,
        "email": "oshkines@mail.ru",
        "label": "Main Mail.ru mailbox",
        "imap_host": "imap.mail.ru",
        "imap_port": 993,
        "is_active": True,
        "last_sync_at": datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc),
        "last_error": None,
        "folders_synced": 19,
        "password_env_key": "ENV_MAIL_PRIMARY_PASSWORD",
        "username_env_key": "ENV_MAIL_PRIMARY_USERNAME",
    },
    {
        "id": 2,
        "email": "oshkines@yandex.ru",
        "label": "Yandex mailbox",
        "imap_host": "imap.yandex.ru",
        "imap_port": 993,
        "is_active": True,
        "last_sync_at": datetime(2026, 12, 19, 8, 5, tzinfo=timezone.utc),
        "last_error": None,
        "folders_synced": 7,
        "password_env_key": "ENV_MAIL_YANDEX_PASSWORD",
        "username_env_key": "ENV_MAIL_YANDEX_USERNAME",
    },
    {
        "id": 3,
        "email": "evgeniy.oshkin@gmail.com",
        "label": "Gmail mailbox",
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "is_active": True,
        "last_sync_at": None,
        "last_error": "IMAP: connection refused",
        "folders_synced": 0,
        "password_env_key": "ENV_MAIL_GMAIL_PASSWORD",
        "username_env_key": "ENV_MAIL_GMAIL_USERNAME",
    },
)
# Разбивка сводки по ящикам: суммы согласованы с общими счётчиками §4.2.
BY_ACCOUNT_ROWS: tuple[dict[str, Any], ...] = (
    {
        "account_id": 1,
        "account_email": "oshkines@mail.ru",
        "folders_synced": 19,
        "folders_watched": 19,
        "folders_skipped": 0,
        "emails_total": 2,
        "emails_new": 1,
        "emails_classified": 1,
        "last_sync_at": datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc),
    },
    {
        "account_id": 2,
        "account_email": "oshkines@yandex.ru",
        "folders_synced": 7,
        "folders_watched": 7,
        "folders_skipped": 0,
        "emails_total": 1,
        "emails_new": 0,
        "emails_classified": 1,
        "last_sync_at": datetime(2026, 12, 19, 8, 5, tzinfo=timezone.utc),
    },
    {
        "account_id": 3,
        "account_email": "evgeniy.oshkin@gmail.com",
        "folders_synced": 0,
        "folders_watched": 0,
        "folders_skipped": 0,
        "emails_total": 0,
        "emails_new": 0,
        "emails_classified": 0,
        "last_sync_at": None,
    },
)


def set_mailbox_env(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    """Проставляет фиктивные значения ``ENV_MAIL_*`` для трёх ящиков."""
    for name, value in {**MAILBOX_ENV, **overrides}.items():
        monkeypatch.setenv(name, value)


class MultiAccountGateway(FakeGateway):
    """Двойник шлюза с тремя ящиками: ``list_mail_accounts`` и фильтр ``account_email``.

    Повторяет поведение :class:`api.main.AsyncpgGateway` после задачи А:
    ``account_email`` в папках и письмах, разбивка ``mail.by_account`` в сводке.
    """

    def __init__(self, *, down: bool = False) -> None:
        super().__init__(down=down)
        self.accounts: list[dict[str, Any]] = [dict(row) for row in MAIL_ACCOUNT_ROWS]
        self.folders = {
            11: {**FOLDER_ROW, "id": 11, "account_id": 1, "name": "INBOX",
                 "account_email": MAILBOX_EMAILS[0]},
            12: {**FOLDER_ROW, "id": 12, "account_id": 2, "name": "INBOX",
                 "account_email": MAILBOX_EMAILS[1]},
            13: {**FOLDER_ROW, "id": 13, "account_id": 3, "name": "INBOX",
                 "account_email": MAILBOX_EMAILS[2]},
        }
        self.emails = [
            {**EMAIL_ROW, "id": 55, "account_id": 1, "status": "classified",
             "account_email": MAILBOX_EMAILS[0],
             "created_at": datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)},
            {**EMAIL_ROW, "id": 56, "account_id": 1, "status": "new",
             "account_email": MAILBOX_EMAILS[0],
             "created_at": datetime(2026, 12, 19, 9, 5, tzinfo=timezone.utc)},
            {**EMAIL_ROW, "id": 57, "account_id": 2, "status": "classified",
             "account_email": MAILBOX_EMAILS[1],
             "created_at": datetime(2026, 12, 19, 9, 10, tzinfo=timezone.utc)},
        ]

    # -- ящики -------------------------------------------------------------
    async def list_mail_accounts(
        self,
        *,
        is_active: bool | None = None,
        account_email: str | None = None,
    ) -> list[dict[str, Any]]:
        self._log("list_mail_accounts", is_active=is_active, account_email=account_email)
        rows = [dict(row) for row in self.accounts]
        if is_active is not None:
            rows = [row for row in rows if row["is_active"] is is_active]
        if account_email:
            rows = [row for row in rows if row["email"] == account_email.lower()]
        return rows

    # -- папки с фильтром по адресу ящика ---------------------------------
    async def list_folders(
        self,
        *,
        account_id: int | None = None,
        scan_mode: str | None = None,
        is_selectable: bool | None = None,
        account_email: str | None = None,
    ) -> list[dict[str, Any]]:
        self._log(
            "list_folders",
            account_id=account_id,
            scan_mode=scan_mode,
            is_selectable=is_selectable,
            account_email=account_email,
        )
        rows = [dict(row) for row in self.folders.values()]
        if account_id is not None:
            rows = [row for row in rows if row["account_id"] == account_id]
        if scan_mode is not None:
            rows = [row for row in rows if row["scan_mode"] == scan_mode]
        if is_selectable is not None:
            rows = [row for row in rows if row["is_selectable"] is is_selectable]
        if account_email:
            rows = [row for row in rows if row["account_email"] == account_email.lower()]
        return rows

    # -- лента писем с фильтром по адресу ящика ---------------------------
    async def list_emails(
        self,
        *,
        limit: int,
        category: str | None = None,
        folder_id: int | None = None,
        status: str | None = None,
        account_email: str | None = None,
    ) -> list[dict[str, Any]]:
        self._log(
            "list_emails",
            limit=limit,
            category=category,
            folder_id=folder_id,
            status=status,
            account_email=account_email,
        )
        rows = [dict(row) for row in self.emails]
        if category is not None:
            rows = [row for row in rows if row["category"] == category]
        if folder_id is not None:
            rows = [row for row in rows if row["folder_id"] == folder_id]
        if status is not None:
            rows = [row for row in rows if row["status"] == status]
        if account_email:
            rows = [row for row in rows if row["account_email"] == account_email.lower()]
        rows.sort(key=lambda row: row["created_at"], reverse=True)
        return rows[:limit]

    # -- сводка с разбивкой по ящикам --------------------------------------
    async def fetch_dashboard(self) -> dict[str, Any]:
        data = await super().fetch_dashboard()
        mail = dict(data["mail"])
        mail.update(
            {
                "accounts": len(self.accounts),
                "folders_synced": 26,
                "folders_watched": 26,
                "folders_skipped": 0,
                "emails_total": 3,
                "emails_new": 1,
                "emails_classified": 2,
                "by_account": [dict(row) for row in BY_ACCOUNT_ROWS],
            }
        )
        data["mail"] = mail
        return data


def test_mail_accounts_returns_three_mailboxes_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`GET /mail/accounts`: 3 ящика, `password_env_key` — имя переменной, пароля нет."""
    set_mailbox_env(monkeypatch)

    async def scenario() -> None:
        gateway = MultiAccountGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.get(f"{API_PREFIX}/mail/accounts")
            filtered = await client.get(
                f"{API_PREFIX}/mail/accounts", params={"account_email": "OSHkines@Yandex.RU"}
            )
            invalid = await client.get(
                f"{API_PREFIX}/mail/accounts", params={"account_email": "not-an-email"}
            )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == 3
        items = body["items"]
        assert [item["id"] for item in items] == [1, 2, 3], "сортировка ORDER BY id"
        assert [item["email"] for item in items] == list(MAILBOX_EMAILS)
        assert [item["password_env_key"] for item in items] == [
            "ENV_MAIL_PRIMARY_PASSWORD",
            "ENV_MAIL_YANDEX_PASSWORD",
            "ENV_MAIL_GMAIL_PASSWORD",
        ]
        assert [item["username_env_key"] for item in items] == [
            "ENV_MAIL_PRIMARY_USERNAME",
            "ENV_MAIL_YANDEX_USERNAME",
            "ENV_MAIL_GMAIL_USERNAME",
        ]
        assert all(item["has_credentials"] is True for item in items)
        assert items[0]["folders_synced"] == 19
        assert items[2]["last_error"] == "IMAP: connection refused"
        # Значения секретов в ответ не попадают — только имена переменных.
        for name, value in MAILBOX_ENV.items():
            if name.endswith("_PASSWORD"):
                assert value not in response.text, f"значение {name} утекло в ответ"
        assert "unit-test-" not in response.text

        assert filtered.status_code == 200
        assert [item["email"] for item in filtered.json()["items"]] == ["oshkines@yandex.ru"]
        assert gateway.called("list_mail_accounts")[-1]["account_email"] == "oshkines@yandex.ru"
        assert_json_error(invalid, 422)

    run(scenario)


def test_mail_accounts_has_credentials_false_without_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`has_credentials=false`, если переменная не задана или равна `CHANGE_ME`."""
    set_mailbox_env(monkeypatch)

    async def scenario() -> None:
        monkeypatch.delenv("ENV_MAIL_YANDEX_PASSWORD", raising=False)
        monkeypatch.setenv("ENV_MAIL_GMAIL_PASSWORD", "CHANGE_ME")
        gateway = MultiAccountGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.get(f"{API_PREFIX}/mail/accounts")

        assert response.status_code == 200
        flags = {item["email"]: item["has_credentials"] for item in response.json()["items"]}
        assert flags["oshkines@mail.ru"] is True
        assert flags["oshkines@yandex.ru"] is False
        assert flags["evgeniy.oshkin@gmail.com"] is False
        assert "CHANGE_ME" not in response.text
        assert "unit-test-" not in response.text

    run(scenario)


def test_mail_accounts_db_unavailable_returns_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """Недоступная PostgreSQL → `503 db_unavailable` в едином конверте ошибок."""
    set_mailbox_env(monkeypatch)

    async def scenario() -> None:
        gateway = MultiAccountGateway(down=True)
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.get(f"{API_PREFIX}/mail/accounts")

        assert_json_error(response, 503)
        assert error_code(response) == "db_unavailable"
        assert set(response.json()["detail"]) == {"code", "message"}

    run(scenario)


def test_mail_folders_expose_and_filter_account_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Папки отдают `account_email`; фильтр `?account_email=` сужает выборку, мусор → 422."""
    set_mailbox_env(monkeypatch)

    async def scenario() -> None:
        gateway = MultiAccountGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            all_folders = await client.get(f"{API_PREFIX}/mail/folders")
            filtered = await client.get(
                f"{API_PREFIX}/mail/folders", params={"account_email": "Oshkines@Yandex.RU"}
            )
            combined = await client.get(
                f"{API_PREFIX}/mail/folders",
                params={"account_email": "oshkines@yandex.ru", "account_id": 1},
            )
            invalid = await client.get(
                f"{API_PREFIX}/mail/folders", params={"account_email": "yandex.ru"}
            )
            patched = await client.patch(
                f"{API_PREFIX}/mail/folders/12", json={"scan_mode": "headers"}
            )

        assert all_folders.status_code == 200, all_folders.text
        payload = all_folders.json()
        assert payload["total"] == 3
        assert [item["account_email"] for item in payload["items"]] == list(MAILBOX_EMAILS)

        assert filtered.status_code == 200, filtered.text
        assert [item["account_id"] for item in filtered.json()["items"]] == [2]
        assert filtered.json()["total"] == 1, "total = число элементов в ответе"
        assert gateway.called("list_folders")[-1]["account_email"] == "oshkines@yandex.ru"

        assert combined.json()["items"] == [], "фильтры комбинируются по AND"
        assert_json_error(invalid, 422)

        assert patched.status_code == 200, patched.text
        assert patched.json()["account_email"] == "oshkines@yandex.ru"
        assert patched.json()["scan_mode"] == "headers"

    run(scenario)


def test_emails_expose_and_filter_account_email(monkeypatch: pytest.MonkeyPatch) -> None:
    """Лента писем отдаёт `account_email` и фильтрует по нему (CONTRACT.md A-4)."""
    set_mailbox_env(monkeypatch)

    async def scenario() -> None:
        gateway = MultiAccountGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            all_emails = await client.get(f"{API_PREFIX}/emails")
            filtered = await client.get(
                f"{API_PREFIX}/emails", params={"account_email": "OSHkines@Mail.RU"}
            )
            invalid = await client.get(
                f"{API_PREFIX}/emails", params={"account_email": "no-at-sign"}
            )

        assert all_emails.status_code == 200, all_emails.text
        items = all_emails.json()["items"]
        assert [item["id"] for item in items] == [57, 56, 55], "created_at DESC"
        assert all(item["account_email"] in MAILBOX_EMAILS for item in items)
        assert "account_email" in items[0]

        assert filtered.status_code == 200, filtered.text
        assert {item["id"] for item in filtered.json()["items"]} == {55, 56}
        assert gateway.called("list_emails")[-1]["account_email"] == "oshkines@mail.ru"
        assert_json_error(invalid, 422)

    run(scenario)


def test_dashboard_summary_has_by_account_breakdown() -> None:
    """Сводка содержит `mail.by_account` из 3 элементов; старые поля на месте."""

    async def scenario() -> None:
        gateway = MultiAccountGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            response = await client.get(f"{API_PREFIX}/dashboard/summary")

        assert response.status_code == 200, response.text
        mail = response.json()["mail"]
        for field in (
            "accounts",
            "folders_synced",
            "folders_watched",
            "folders_skipped",
            "emails_total",
            "emails_new",
            "emails_classified",
            "last_sync_at",
        ):
            assert field in mail, f"старое поле {field} пропало из сводки"

        by_account = mail["by_account"]
        assert [row["account_id"] for row in by_account] == [1, 2, 3], "ORDER BY account_id"
        assert [row["account_email"] for row in by_account] == list(MAILBOX_EMAILS)
        assert sum(row["emails_total"] for row in by_account) == mail["emails_total"]
        assert sum(row["folders_synced"] for row in by_account) == mail["folders_synced"]
        assert by_account[2]["last_sync_at"] is None
        assert by_account[2]["emails_total"] == 0, "ящик без писем присутствует с нулями"

    run(scenario)


class _DashboardPool:
    """Минимальный пул asyncpg: пишет выполненные SQL и отдаёт строки разбивки."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        self.queries.append(str(query))
        if _is_by_account_sql(str(query)):
            return [dict(BY_ACCOUNT_ROWS[0])]
        return []

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any]:
        self.queries.append(str(query))
        return {}


def _is_by_account_sql(query: str) -> bool:
    """SQL разбивки сводки по ящикам: агрегат от ``mail_accounts`` + ``account_email``."""
    return "FROM mail_accounts a" in query and "AS account_email" in query


def test_dashboard_by_account_is_single_sql_aggregate() -> None:
    """Разбивка по ящикам считается одним SQL-агрегатом, без N+1."""

    async def scenario() -> None:
        pool = _DashboardPool()
        gateway = api.AsyncpgGateway(pool)
        data = await gateway.fetch_dashboard()

        aggregates = [query for query in pool.queries if _is_by_account_sql(query)]
        assert len(aggregates) == 1, "разбивка по ящикам должна быть одним запросом"
        assert "GROUP BY f.account_id" in aggregates[0]
        assert "GROUP BY em.account_id" in aggregates[0]
        row = data["mail"]["by_account"][0]
        assert row["account_id"] == 1
        assert row["account_email"] == "oshkines@mail.ru"
        assert row["folders_synced"] == 19
        assert row["emails_total"] == 2

    run(scenario)


def test_mail_account_sql_exposes_env_key_names_not_passwords() -> None:
    """SQL ящиков отдаёт имена переменных окружения, а не значения паролей."""
    sql = api.SQL_MAIL_ACCOUNT_SELECT
    assert "env_password_key AS password_env_key" in sql
    remainder = sql.replace("env_password_key AS password_env_key", "").replace(
        "username_env_key", ""
    )
    assert "password" not in remainder.lower(), "колонок с паролем в ответе быть не должно"
    assert "FROM mail_accounts a" in sql, "выборка под RLS: только is_active"
    assert "ORDER BY a.id" in api.SQL_DASHBOARD_MAIL_BY_ACCOUNT


def test_list_mail_accounts_sql_is_parameterized() -> None:
    """Фильтры уходят параметрами ``$N``, ввод не подставляется в текст SQL."""
    queries: list[tuple[str, tuple[Any, ...]]] = []

    class SelectPool:
        """Пул asyncpg: запоминает SQL и его аргументы."""

        async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
            queries.append((str(query), args))
            return []

    async def scenario() -> None:
        gateway = api.AsyncpgGateway(SelectPool())
        await gateway.list_mail_accounts(is_active=True, account_email="OSHkines@Mail.RU")

    run(scenario)
    query, args = queries[0]
    assert "ORDER BY a.id" in query
    assert "a.is_active = $1" in query
    assert "lower(a.email) = $2" in query
    assert args == (True, "oshkines@mail.ru")
    assert "oshkines@mail.ru" not in query, "адрес не подставляется в текст SQL"


# ---------------------------------------------------------------------------
# 15. Воркер: мульти-аккаунтный цикл на моках (CONTRACT.md A-1).
# ---------------------------------------------------------------------------
def worker_settings() -> Any:
    """Минимальные настройки воркера: без сети, без ``.env`` и без ключей."""
    return mw.Settings(
        config_path=Path("config/orchestrator.json"),
        enabled=True,
        ai=mw.AISettings(),
        core=mw.CoreSettings(),
        limits=mw.Limits(),
        reconnect=mw.ReconnectSettings(),
        providers=(),
    )


def mailbox_accounts() -> list[Any]:
    """Три активных ящика из ``mail_accounts`` (id 1..3), как их отдаёт RLS."""
    return [
        mw.MailAccount(
            id=1,
            email="oshkines@mail.ru",
            imap_host="imap.mail.ru",
            label="Main Mail.ru mailbox",
            env_password_key="ENV_MAIL_PRIMARY_PASSWORD",
            username_env_key="ENV_MAIL_PRIMARY_USERNAME",
        ),
        mw.MailAccount(
            id=2,
            email="oshkines@yandex.ru",
            imap_host="imap.yandex.ru",
            label="Yandex mailbox",
            env_password_key="ENV_MAIL_YANDEX_PASSWORD",
            username_env_key="ENV_MAIL_YANDEX_USERNAME",
        ),
        mw.MailAccount(
            id=3,
            email="evgeniy.oshkin@gmail.com",
            imap_host="imap.gmail.com",
            label="Gmail mailbox",
            env_password_key="ENV_MAIL_GMAIL_PASSWORD",
            username_env_key="ENV_MAIL_GMAIL_USERNAME",
        ),
    ]


def test_mail_account_password_is_read_only_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """`MailAccount.password` берёт значение из `os.environ`, в `repr`/`str` пароля нет."""
    set_mailbox_env(monkeypatch)
    account = mailbox_accounts()[1]

    assert account.password == "unit-test-yandex-password"
    assert account.username == "oshkines@yandex.ru"
    assert account.has_credentials is True
    assert "unit-test-yandex-password" not in repr(account)
    assert "unit-test-yandex-password" not in str(account)

    provider = account.to_provider()
    assert provider.password == "unit-test-yandex-password"
    assert "unit-test-yandex-password" not in repr(provider)
    assert provider.masked_account == "o***@yandex.ru"

    # Пустое окружение и плейсхолдер CHANGE_ME — «учётных данных нет».
    monkeypatch.delenv("ENV_MAIL_YANDEX_PASSWORD", raising=False)
    assert account.password == ""
    assert account.has_credentials is False
    assert account.missing_credential_vars == ("ENV_MAIL_YANDEX_PASSWORD",)

    monkeypatch.setenv("ENV_MAIL_YANDEX_PASSWORD", "CHANGE_ME")
    assert account.password == ""
    assert account.has_credentials is False


def test_worker_skips_mailbox_without_credentials_and_keeps_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ящик без пароля пропускается с маской в stderr, остальные продолжают работу."""
    set_mailbox_env(monkeypatch)
    monkeypatch.delenv("ENV_MAIL_YANDEX_PASSWORD", raising=False)

    class AccountGateway:
        """Шлюз воркера: отдаёт три активных ящика, как RLS-политика."""

        async def fetch_active_accounts(self) -> list[Any]:
            return mailbox_accounts()

    result: dict[str, Any] = {}

    async def scenario() -> None:
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream):
            providers = await mw.resolve_providers(
                worker_settings(), argparse.Namespace(account=[]), AccountGateway()
            )
        result["providers"] = providers
        result["stderr"] = stream.getvalue()

    run(scenario)
    providers = result["providers"]
    diagnostics = result["stderr"]

    assert [provider.account_id for provider in providers] == [1, 3]
    assert [provider.id for provider in providers] == ["oshkines@mail.ru", "evgeniy.oshkin@gmail.com"]
    assert all(provider.has_credentials for provider in providers)
    assert "o***@yandex.ru" in diagnostics, "в диагностике — маска адреса"
    assert "oshkines@yandex.ru" not in diagnostics, "полный адрес в лог не попадает"
    assert "ENV_MAIL_YANDEX_PASSWORD" in diagnostics, "указывается имя переменной"
    assert "unit-test-" not in diagnostics, "значения секретов не логируются"


def test_folder_sync_walks_every_account_and_touches_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--sync-folders`: обходит все ящики; ошибка одного не мешает остальным."""
    set_mailbox_env(monkeypatch)
    touched: list[tuple[int, str | None]] = []

    class SyncGateway:
        """Шлюз с одним методом: фиксирует `touch_account` по каждому ящику."""

        async def touch_account(self, account_id: int, *, error: str | None = None) -> None:
            touched.append((account_id, error))

    class FakeMailboxWorker:
        """Воркер одного ящика: второй ящик «падает» на IMAP LIST."""

        def __init__(
            self, settings: Any, provider: Any, *, gateway: Any = None, once: bool = False
        ) -> None:
            self.provider = provider

        async def folder_sync(self) -> int:
            if self.provider.account_id == 2:
                raise RuntimeError("IMAP LIST timeout")
            return 5

    monkeypatch.setattr(mw, "MailboxWorker", FakeMailboxWorker)
    providers = [account.to_provider() for account in mailbox_accounts()]
    result: dict[str, Any] = {}

    async def scenario() -> None:
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream):
            result["code"] = await mw.run_folder_sync(
                worker_settings(), providers, gateway=SyncGateway()
            )
        result["stderr"] = stream.getvalue()

    run(scenario)

    assert result["code"] == mw.EXIT_OK
    assert "SYNC-FOLDERS: ящиков=3, папок сохранено=10, ошибок=1" in result["stderr"]
    assert touched == [(2, "RuntimeError: IMAP LIST timeout")], "статус пишется по каждому ящику"


def test_touch_account_sanitizes_error_text() -> None:
    """`last_error` не содержит пароля DSN и обрезается до 500 символов."""
    executed: list[tuple[str, tuple[Any, ...]]] = []

    class ExecutePool:
        """Пул asyncpg: запоминает выполненный UPDATE и его аргументы."""

        async def execute(self, query: str, *args: Any) -> str:
            executed.append((str(query), args))
            return "UPDATE 1"

    async def scenario() -> None:
        gateway = mw.AsyncpgGateway(ExecutePool())
        await gateway.touch_account(
            3,
            error=(
                "connect failed: postgresql://navigator_worker:unit-test-dsn@127.0.0.1:5432/db "
                f"token=unit-test-token {'x' * 600}"
            ),
        )

    run(scenario)
    assert len(executed) == 1
    account_id, message = executed[0][1]
    assert account_id == 3
    assert message is not None
    assert len(message) <= 500, "last_error обрезается до 500 символов"
    assert "unit-test-dsn" not in message, "пароль DSN не попадает в last_error"
    assert "unit-test-token" not in message, "токен не попадает в last_error"
    assert "navigator_worker:***@" in message


def test_run_worker_isolates_crashed_mailbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """Падение одного ящика не отменяет остальные (`gather(return_exceptions=True)`)."""

    class FakeMailboxWorker:
        """Воркер одного ящика: третий ящик не может залогиниться."""

        def __init__(self, settings: Any, provider: Any, **kwargs: Any) -> None:
            self.provider = provider

        async def run(self) -> None:
            if self.provider.account_id == 3:
                raise RuntimeError("IMAP login failed")

    monkeypatch.setattr(mw, "MailboxWorker", FakeMailboxWorker)
    providers = [account.to_provider() for account in mailbox_accounts()]
    result: dict[str, Any] = {}

    async def scenario() -> None:
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream):
            result["code"] = await mw.run_worker(worker_settings(), providers, once=True)
        result["stderr"] = stream.getvalue()

    run(scenario)

    assert result["code"] == mw.EXIT_RUNTIME_ERROR, "частичный сбой в --once даёт код 1"
    assert "e***@gmail.com" in result["stderr"], "в логе — маска адреса"
    assert "evgeniy.oshkin@gmail.com" not in result["stderr"], "полный адрес в лог не попадает"
    assert "RuntimeError" in result["stderr"], "причина сбоя логируется"


# ---------------------------------------------------------------------------
# 16. Почтовый воркер: SINCE-фильтр и запрет удаления/перемещения писем.
# ---------------------------------------------------------------------------
IMAP_DAY_MONTHS: tuple[str, ...] = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


class _ImapResponse:
    """Ответ IMAP-команды (``result`` + ``lines``), как у ``aioimaplib``."""

    def __init__(self, result: str, lines: list[Any]) -> None:
        self.result = result
        self.lines = lines


class DateAwareImap:
    """Двойник IMAP: применяет ``SINCE``/``BEFORE`` к датам писем и журналирует команды."""

    def __init__(self, messages: dict[str, dict[str, Any]]) -> None:
        self.messages = messages
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def search(self, *criteria: str) -> _ImapResponse:
        self.calls.append(("search", tuple(criteria)))
        since: date | None = None
        before: date | None = None
        for index, token in enumerate(criteria):
            if token.upper() in {"SINCE", "BEFORE"} and index + 1 < len(criteria):
                day, month, year = criteria[index + 1].split("-")
                moment = date(int(year), IMAP_DAY_MONTHS.index(month) + 1, int(day))
                if token.upper() == "SINCE":
                    since = moment
                else:
                    before = moment
        seqs = [
            seq
            for seq, message in self.messages.items()
            if (since is None or message["date"] >= since)
            and (before is None or message["date"] < before)
        ]
        return _ImapResponse("OK", [" ".join(seqs).encode("ascii")])

    async def fetch(self, seq: str, part: str) -> _ImapResponse:
        self.calls.append(("fetch", (seq, part)))
        message = self.messages[seq]
        payload = message.get("header", b"") if "HEADER" in part else message.get("text", b"")
        meta = f"{seq} FETCH (BODY[] {{{len(payload)}}}".encode("ascii")
        return _ImapResponse("OK", [meta, payload, b")"])

    async def store(self, seq: str, *args: str) -> _ImapResponse:
        self.calls.append(("store", (seq, *args)))
        return _ImapResponse("OK", [b"stored"])

    async def expunge(self) -> _ImapResponse:
        """EXPUNGE: допустим только для папки «Спам» (проверяется в тестах)."""
        self.calls.append(("expunge", ()))
        return _ImapResponse("OK", [])

    async def move(self, seq: str, mailbox: str) -> _ImapResponse:  # pragma: no cover
        self.calls.append(("move", (seq, mailbox)))
        return _ImapResponse("OK", [])

    async def copy(self, seq: str, mailbox: str) -> _ImapResponse:  # pragma: no cover
        self.calls.append(("copy", (seq, mailbox)))
        return _ImapResponse("OK", [])

    def command_names(self) -> list[str]:
        return [name for name, _ in self.calls]


def _imap_message(
    *, date_value: date, message_id: str, subject: str, body: str
) -> dict[str, Any]:
    """Письмо для :class:`DateAwareImap`: заголовки с ``Date`` и тело."""
    header = (
        "From: Alice <alice@example.org>\r\n"
        "To: worker@test\r\n"
        f"Subject: {subject}\r\n"
        f"Date: {date_value.day:02d} {IMAP_DAY_MONTHS[date_value.month - 1]} "
        f"{date_value.year} 12:00:00 +0300\r\n"
        f"Message-ID: <{message_id}>\r\n"
        "MIME-Version: 1.0\r\n"
        'Content-Type: text/plain; charset="utf-8"\r\n'
        "Content-Transfer-Encoding: 8bit\r\n"
        "\r\n"
    ).encode("utf-8")
    return {"date": date_value, "header": header, "text": body.encode("utf-8")}


class WorkerGateway:
    """Мини-шлюз воркера: пишет записи emails/valuable_spam в память."""

    def __init__(self) -> None:
        self.email_records: list[Any] = []
        self.valuable: list[tuple[int, Any]] = []
        self.deleted: list[int] = []

    async def upsert_email(self, record: Any) -> int:
        self.email_records.append(record)
        return len(self.email_records)

    async def save_valuable_spam(self, email_id: int, record: Any) -> bool:
        self.valuable.append((email_id, record))
        return True

    async def mark_email_deleted(self, email_id: int) -> None:
        self.deleted.append(email_id)


class RecordingNotifier:
    """Двойник notifier ядра: всегда доставляет и копит payload-ы."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    async def send(self, payload: dict[str, Any]) -> bool:
        self.payloads.append(dict(payload))
        return True


def _provider(**overrides: Any) -> Any:
    """Провайдер IMAP для тестов воркера (фиктивный пароль из окружения не нужен)."""
    base: dict[str, Any] = {
        "id": "primary",
        "host": "imap.mail.ru",
        "username": "user@mail.ru",
        "password": "unit-test-pass",
        "mailbox": "INBOX",
        "account_id": 1,
    }
    base.update(overrides)
    return mw.ProviderSettings(**base)


def _worker_settings(provider: Any, **overrides: Any) -> Any:
    """Настройки воркера с одним провайдером и переопределениями."""
    return replace(worker_settings(), providers=(provider,), **overrides)


def _classifier(category: str, *, summary: str = "ok") -> Any:
    """Фабрика классификатора-фейка для каскада воркера."""

    async def classify(client: Any, ai: Any, envelope: Any, snippet: str) -> Any:
        return mw.Classification(category=category, priority="HIGH", reason="test", summary=summary)

    return classify


def test_mail_worker_since_filter_skips_old_archive() -> None:
    """Письма старше `max_age_days` не разбираются: IMAP `UNSEEN SINCE <дата>`."""
    today = date.today()
    imap = DateAwareImap(
        {
            "1": _imap_message(
                date_value=today - timedelta(days=400),
                message_id="old-2014@example.org",
                subject="Old archive 2014",
                body="very old message",
            ),
            "2": _imap_message(
                date_value=today - timedelta(days=5),
                message_id="fresh@example.org",
                subject="Fresh message",
                body="fresh text",
            ),
        }
    )
    provider = _provider()
    settings = _worker_settings(provider, limits=mw.Limits(max_age_days=30))
    gateway = WorkerGateway()
    worker = mw.MailboxWorker(
        settings,
        provider,
        ai_client=object(),
        notifier=RecordingNotifier(),
        imap_factory=lambda _provider: imap,
        classifier=_classifier("VACANCY"),
        gateway=gateway,
        once=True,
    )
    result: dict[str, Any] = {}

    async def scenario() -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            result["processed"] = await worker.poll_once(imap)

    run(scenario)
    processed = result["processed"]

    searches = [args for name, args in imap.calls if name == "search"]
    assert searches, "воркер обязан вызвать SEARCH"
    criteria = searches[0]
    assert criteria[0] == "UNSEEN"
    assert criteria[1].upper() == "SINCE"
    cutoff_expected = today - timedelta(days=30)
    day, month, year = criteria[2].split("-")
    cutoff = date(int(year), IMAP_DAY_MONTHS.index(month) + 1, int(day))
    assert abs((cutoff - cutoff_expected).days) <= 1, f"SINCE={criteria[2]}"
    # Старое письмо #1 не попало в SEARCH и не обрабатывалось вовсе.
    assert processed == 1, processed
    assert len(gateway.email_records) == 1
    record = gateway.email_records[0]
    assert "fresh@example.org" in record.external_id
    assert record.subject == "Fresh message"
    assert record.folder_name == "INBOX", "реальное имя папки IMAP сохраняется в БД"
    store_seqs = [args[0] for name, args in imap.calls if name == "store"]
    assert store_seqs == ["2"], "старое письмо не помечается и не трогается"
    assert all("Seen" in str(args) for name, args in imap.calls if name == "store")

    # Чистые хелперы критерия: фиксированная дата и отключение фильтра.
    assert mw.imap_since_date(30, today=date(2026, 12, 19)) == "19-Nov-2026"
    assert mw.build_search_criteria(("UNSEEN",), 30, today=date(2026, 12, 19)) == (
        "UNSEEN",
        "SINCE",
        "19-Nov-2026",
    )
    assert mw.build_search_criteria(("UNSEEN",), 0, today=date(2026, 12, 19)) == ("UNSEEN",)


def test_mail_worker_never_deletes_or_moves_messages() -> None:
    """SPAM_VALUABLE: в ящике только `\\Seen`, письмо остаётся во «Входящих»."""
    today = date.today()
    provider = _provider()
    settings = _worker_settings(provider)
    assert settings.allow_move_or_delete is False, "удаление запрещено по умолчанию"
    imap = DateAwareImap(
        {
            "1": _imap_message(
                date_value=today,
                message_id="promo@example.org",
                subject="Promo SALE50",
                body="Sale 50%",
            )
        }
    )
    gateway = WorkerGateway()
    worker = mw.MailboxWorker(
        settings,
        provider,
        ai_client=object(),
        notifier=RecordingNotifier(),
        imap_factory=lambda _provider: imap,
        classifier=_classifier("SPAM_VALUABLE", summary="Promo SALE50"),
        gateway=gateway,
        once=True,
    )

    async def scenario() -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            await worker.poll_once(imap)

    run(scenario)

    assert gateway.deleted == [], "mark_email_deleted не вызывается"
    assert gateway.email_records[0].status == "classified"
    assert gateway.email_records[0].is_deleted is False
    assert gateway.email_records[0].folder_name == "INBOX"
    assert gateway.valuable and gateway.valuable[0][1].folder_name == "INBOX"
    store_calls = [args for name, args in imap.calls if name == "store"]
    assert store_calls == [("1", "+FLAGS", r"(\Seen)")], store_calls
    assert "Deleted" not in str(store_calls), "флаг \\Deleted без allow_move_or_delete запрещён"
    commands = imap.command_names()
    for forbidden in ("expunge", "move", "copy"):
        assert forbidden not in commands, f"команда {forbidden} запрещена"

    # Явное allow_move_or_delete=true возвращает легаси-ветку (только осознанно).
    legacy_imap = DateAwareImap(
        {
            "1": _imap_message(
                date_value=today,
                message_id="promo2@example.org",
                subject="Promo SALE60",
                body="Sale 60%",
            )
        }
    )
    legacy_gateway = WorkerGateway()
    legacy_settings = replace(settings, allow_move_or_delete=True)
    legacy_worker = mw.MailboxWorker(
        legacy_settings,
        provider,
        ai_client=object(),
        notifier=RecordingNotifier(),
        imap_factory=lambda _provider: legacy_imap,
        classifier=_classifier("SPAM_VALUABLE", summary="Promo SALE60"),
        gateway=legacy_gateway,
        once=True,
    )

    async def legacy_scenario() -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            await legacy_worker.poll_once(legacy_imap)

    run(legacy_scenario)
    legacy_stores = [args for name, args in legacy_imap.calls if name == "store"]
    assert any("Deleted" in str(args) for args in legacy_stores), "явное разрешение работает"
    assert legacy_gateway.deleted == [1]


def test_mail_worker_inbox_never_purges_old_messages() -> None:
    """«Входящие»: даже при `allow_spam_purge=true` удаление и EXPUNGE запрещены."""
    today = date.today()
    provider = _provider()
    settings = _worker_settings(provider, allow_spam_purge=True)
    assert settings.allow_spam_purge is True
    assert settings.limits.spam_cleanup_days == 30
    imap = DateAwareImap(
        {
            "1": _imap_message(
                date_value=today - timedelta(days=400),
                message_id="archive@example.org",
                subject="Old archive",
                body="very old",
            ),
            "2": _imap_message(
                date_value=today - timedelta(days=3),
                message_id="fresh@example.org",
                subject="Fresh",
                body="fresh text",
            ),
        }
    )
    gateway = WorkerGateway()
    worker = mw.MailboxWorker(
        settings,
        provider,
        ai_client=object(),
        notifier=RecordingNotifier(),
        imap_factory=lambda _provider: imap,
        classifier=_classifier("VACANCY"),
        gateway=gateway,
        once=True,
    )

    async def scenario() -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            await worker.poll_once(imap)

    run(scenario)

    searches = [args for name, args in imap.calls if name == "search"]
    assert len(searches) == 1, searches
    assert searches[0][:2] == ("UNSEEN", "SINCE"), searches
    assert "BEFORE" not in str(searches), "во «Входящих» BEFORE-поиск не выполняется"
    stores = [args for name, args in imap.calls if name == "store"]
    assert stores == [("2", "+FLAGS", r"(\Seen)")], stores
    assert "Deleted" not in str(stores), "флаг \\Deleted во «Входящих» запрещён"
    commands = imap.command_names()
    for forbidden in ("expunge", "move", "copy"):
        assert forbidden not in commands, f"команда {forbidden} во «Входящих» запрещена"
    assert len(gateway.email_records) == 1
    assert "fresh@example.org" in gateway.email_records[0].external_id


def test_mail_worker_spam_folder_purges_only_old_messages() -> None:
    """Папка «Спам»: свежие письма разбираются, старше 30 дней — `\\Deleted` + EXPUNGE."""
    today = date.today()
    provider = _provider(mailbox="Spam")
    settings = _worker_settings(provider, allow_spam_purge=True)
    assert mw.is_spam_folder(provider.mailbox)
    imap = DateAwareImap(
        {
            "1": _imap_message(
                date_value=today - timedelta(days=400),
                message_id="old-spam@example.org",
                subject="Old spam",
                body="old spam text",
            ),
            "2": _imap_message(
                date_value=today - timedelta(days=4),
                message_id="fresh-spam@example.org",
                subject="SALE 50%",
                body="Sale 50%",
            ),
        }
    )
    gateway = WorkerGateway()
    worker = mw.MailboxWorker(
        settings,
        provider,
        ai_client=object(),
        notifier=RecordingNotifier(),
        imap_factory=lambda _provider: imap,
        classifier=_classifier("SPAM_VALUABLE", summary="Promo SALE50"),
        gateway=gateway,
        once=True,
    )

    async def scenario() -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            await worker.poll_once(imap)

    run(scenario)

    searches = [args for name, args in imap.calls if name == "search"]
    assert len(searches) == 2, searches
    assert searches[0][:2] == ("UNSEEN", "SINCE"), "свежий спам читается как обычно"
    assert searches[1][0].upper() == "BEFORE", "старый спам ищется по BEFORE"
    cutoff_day, cutoff_month, cutoff_year = searches[1][1].split("-")
    cutoff = date(int(cutoff_year), IMAP_DAY_MONTHS.index(cutoff_month) + 1, int(cutoff_day))
    assert abs((cutoff - (today - timedelta(days=30))).days) <= 1, f"BEFORE={searches[1][1]}"

    stores = [args for name, args in imap.calls if name == "store"]
    assert ("2", "+FLAGS", r"(\Seen)") in stores, stores
    assert ("1", "+FLAGS", r"(\Deleted)") in stores, stores
    commands = imap.command_names()
    assert commands.count("expunge") == 1, "старый спам удаляется ровно одним EXPUNGE"
    # Старое письмо не классифицировалось: в журнал и valuable_spam попало только свежее.
    assert len(gateway.email_records) == 1
    assert "fresh-spam@example.org" in gateway.email_records[0].external_id
    assert gateway.email_records[0].folder_name == "Spam"
    assert len(gateway.valuable) == 1
    assert "fresh-spam@example.org" in gateway.valuable[0][1].external_id
    assert gateway.deleted == [], "журнал emails не помечает старое спам-письмо удалённым"

    # allow_spam_purge=false: очистка не выполняется даже в «Спаме».
    off_imap = DateAwareImap(
        {
            "1": _imap_message(
                date_value=today - timedelta(days=400),
                message_id="old-spam2@example.org",
                subject="Old spam 2",
                body="old spam text",
            )
        }
    )
    off_worker = mw.MailboxWorker(
        _worker_settings(provider),
        provider,
        ai_client=object(),
        notifier=RecordingNotifier(),
        imap_factory=lambda _provider: off_imap,
        classifier=_classifier("SPAM_VALUABLE", summary="Promo"),
        gateway=WorkerGateway(),
        once=True,
    )

    async def off_scenario() -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            await off_worker.poll_once(off_imap)

    run(off_scenario)
    off_stores = [args for name, args in off_imap.calls if name == "store"]
    assert "expunge" not in off_imap.command_names(), "без allow_spam_purge EXPUNGE запрещён"
    assert "Deleted" not in str(off_stores), off_stores


def test_mail_worker_config_sets_depth_and_forbids_delete() -> None:
    """Боевой config: `max_age_days=30`, `allow_move_or_delete=false`, очистка «Спама» 30 дней."""
    settings = mw.load_settings(PROJECT_ROOT / "config" / "orchestrator.json")
    assert settings.limits.max_age_days == 30
    assert settings.allow_move_or_delete is False
    assert mw.DEFAULT_MAX_AGE_DAYS == 30
    assert settings.limits.spam_cleanup_days == 30
    assert settings.allow_spam_purge is True
    assert mw.DEFAULT_SPAM_CLEANUP_DAYS == 30


# ---------------------------------------------------------------------------
# 17. РЖД: окно продажи 90 дней — границы статусов и паритет API <-> вотчер.
# ---------------------------------------------------------------------------
def test_rzhd_window_status_boundaries() -> None:
    """Окно 90 дней: expired/waiting_window/pre_open_burst/active_watch и паритет формул."""
    today = date(2027, 1, 10)
    days_before = 90
    cases: tuple[tuple[date, str], ...] = (
        (today - timedelta(days=1), "expired"),  # поезд уже ушёл
        (today + timedelta(days=days_before + 4), "waiting_window"),  # 4 дня до открытия
        (today + timedelta(days=days_before + 3), "pre_open_burst"),  # ровно 3 дня
        (today + timedelta(days=days_before + 1), "pre_open_burst"),  # 1 день
        (today + timedelta(days=days_before), "active_watch"),  # 0 дней - продажа открылась
        (today, "active_watch"),  # день поездки - ещё продаётся
    )
    for target, expected in cases:
        status_api = api.rzhd_window_status(target, days_before, today=today)
        window = rw.compute_window(target, days_before, today=today)
        assert status_api == expected, f"{target}: {status_api} != {expected}"
        assert window.status == expected, f"{target}: {window.status} != {expected}"
        # Паритет формул: API и вотчер считают одно и то же окно.
        opened = api.rzhd_sales_open_date(target, days_before)
        assert opened == rw.sales_open_date(target, days_before)
        assert opened == target - timedelta(days=days_before)
        assert (opened - today).days == window.days_until_open
        assert rw.is_watchable(window) is (expected in {"pre_open_burst", "active_watch"})

    # Окно по умолчанию - ровно 90 дней (РЖД открывает продажу за 90 суток).
    assert rw.DEFAULT_DAYS_BEFORE_OPEN == 90
    assert api.RZHD_DEFAULT_DAYS_BEFORE_OPEN == 90
    far_target = today + timedelta(days=200)
    assert rw.compute_window(far_target, today=today).sales_open_date == (
        far_target - timedelta(days=90)
    )
    # Границы не зависят от литерала 90: days_before_open из правила сдвигает окно.
    assert api.rzhd_window_status(today + timedelta(days=34), 30, today=today) == "waiting_window"
    assert api.rzhd_window_status(today + timedelta(days=31), 30, today=today) == "pre_open_burst"
    assert api.rzhd_window_status(today + timedelta(days=30), 30, today=today) == "active_watch"


def test_rzhd_lower_berth_preference_in_offers_and_notification() -> None:
    """`prefer_lower_berth: true`: нижние полки считаются, идут первыми и видны в тексте."""
    settings = rw.load_rzhd_settings(PROJECT_ROOT / "config" / "orchestrator.json")
    assert settings.prefer_lower_berth is True, "в боевом конфиге приоритет нижних полок включён"

    payload: dict[str, Any] = {
        "Trains": [
            {
                "number": "001A",
                "date0": "2027-01-09",
                "Cars": [
                    {"type": "СВ", "freeSeats": 3, "tariff": 1000},
                    {"type": "Плацкарт", "freeSeats": 4, "tariff": 3000},
                ],
            },
            {
                "number": "002A",
                "date0": "2027-01-09",
                "Cars": [
                    {"type": "Купе", "freeSeats": 6, "tariff": 9000, "lowerSeats": 4},
                    {"type": "Купе", "freeSeats": 2, "tariff": 5000, "seats": [1, 2]},
                ],
            },
        ]
    }
    offers = rw.parse_prices_payload(payload, travel_date=date(2027, 1, 9))
    by_key = {
        (offer.train_number, offer.car_type, offer.seats_available): offer for offer in offers
    }
    assert by_key[("001A", "sv", 3)].lower_seats_available == 0, "в СВ нижние полки не считаем"
    assert by_key[("001A", "platzkart", 4)].lower_seats_available == 2, "нечётные 1,3,5... -> 2"
    assert by_key[("002A", "coupe", 6)].lower_seats_available == 4, "поле lowerSeats из ответа РЖД"
    assert by_key[("002A", "coupe", 2)].lower_seats_available == 1, "список мест [1, 2] -> одно нижнее"

    rule = rw.WatchRule(
        from_station="Санкт-Петербург",
        to_station="Елец",
        target_date=date(2027, 1, 9),
        car_types=("coupe", "platzkart", "sv"),
    )
    cheapest = rw.select_offers(offers, rule)
    assert [offer.price_rub for offer in cheapest] == [1000.0, 3000.0, 5000.0, 9000.0]
    preferred = rw.select_offers(offers, rule, prefer_lower_berth=True)
    assert [offer.lower_seats_available for offer in preferred] == [2, 1, 4, 0], (
        "сначала предложения с нижними полками (по цене), СВ без нижних - в конце"
    )
    assert preferred[-1].car_type == "sv"

    window = rw.compute_window(rule.target_date, today=date(2026, 12, 1))
    message = rw.format_offer_message(rule, window, preferred)
    assert "нижних мест 2" in message and "нижних мест 0" in message
    assert message.index("001A, platzkart") < message.index("001A, sv"), (
        "в тексте уведомления нижние полки тоже идут первыми"
    )


# ---------------------------------------------------------------------------
# 18. Парсер учебных графиков: два вуза (СПбАУ активен, СПбПУ - шаблон), два плеча.
# ---------------------------------------------------------------------------
class CalendarFetcherStub:
    """Двойник загрузчика графика: отдаёт заданный текст без сети."""

    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.seen: list[str] = []

    async def fetch_source_text(self, source: Any) -> str:
        self.seen.append(source.source_id)
        return self.pages.get(source.source_id, "")


class RulesGatewayStub:
    """Двойник RzhdGateway: копит правила в памяти (UPSERT-ключ не нужен)."""

    def __init__(self) -> None:
        self.rules: list[Any] = []

    async def upsert_rule(self, rule: Any) -> int:
        self.rules.append(rule)
        return len(self.rules)


def test_academic_calendar_watcher_multi_university_and_two_legs() -> None:
    """`spbau` активен, `spbstu` включается `enabled: true`; плечи СПб <-> Елец."""
    settings = acw.load_calendar_settings(PROJECT_ROOT / "config" / "orchestrator.json")
    sources = settings.sources
    assert set(sources) == {"spbau", "spbstu"}, "в конфиге оба вуза"
    spbau, spbstu = sources["spbau"], sources["spbstu"]
    assert spbau.enabled is True, "СПбАУ (Алфёровский университет) активен"
    assert spbstu.enabled is False, "СПбПУ Петра Великого - шаблон до enabled: true"
    assert [source.source_id for source in acw.select_enabled_sources(sources)] == ["spbau"]
    assert spbau.days_before_open == 90 and spbstu.days_before_open == 90
    assert (spbau.from_station, spbau.to_station) == ("Санкт-Петербург", "Елец")
    assert (spbstu.from_station, spbstu.to_station) == ("Санкт-Петербург", "Елец")
    assert "СПбАУ" in spbau.university_name and "СПбПУ" in spbstu.university_name
    assert all(url.startswith("https://") for url in spbau.urls + spbstu.urls)
    assert spbau.max_price_rub is None and spbstu.max_price_rub is None

    winter = [
        acw.VacationPeriod(
            title="Зимние каникулы", start_date=date(2026, 12, 26), end_date=date(2027, 1, 9)
        )
    ]
    drafts = acw.build_rule_drafts(spbau, winter, today=date(2026, 12, 1))
    assert len(drafts) == 2, "на каждый период - два плеча поездки"
    outbound, inbound = drafts
    assert (outbound.from_station, outbound.to_station) == ("Санкт-Петербург", "Елец")
    assert outbound.target_date == date(2026, 12, 26), "туда - в первый день каникул"
    assert (inbound.from_station, inbound.to_station) == ("Елец", "Санкт-Петербург")
    assert inbound.target_date == date(2027, 1, 8), "обратно - накануне выхода на учёбу"
    assert {outbound.source_id, inbound.source_id} == {"spbau"}
    assert outbound.days_before_open == 90 and inbound.days_before_open == 90
    assert outbound.student_label == "Сын (СПбАУ)"
    assert inbound.student_label == "Сын (СПбАУ)"
    assert outbound.academic_period == "Зимние каникулы"
    assert list(outbound.car_types) == ["coupe", "platzkart"]
    # Прошедшие периоды в правила не превращаются.
    past = [
        acw.VacationPeriod(
            title="Осенние каникулы", start_date=date(2026, 10, 26), end_date=date(2026, 11, 8)
        )
    ]
    assert acw.build_rule_drafts(spbau, past, today=date(2026, 12, 1)) == []

    # Включение СПбПУ - только данными (`enabled: true`), без правки Python-кода.
    sources_on = {**sources, "spbstu": replace(spbstu, enabled=True)}
    assert {source.source_id for source in acw.select_enabled_sources(sources_on)} == {
        "spbau",
        "spbstu",
    }
    calendar_html = (
        "<html><body><script>var x=1;</script>"
        "<p>Зимние каникулы: 26.12.2026 - 09.01.2027</p></body></html>"
    )

    async def extract(source: Any, text: str) -> Any:
        return acw.VacationSchedule(periods=winter)

    fetcher = CalendarFetcherStub({"spbau": calendar_html, "spbstu": calendar_html})
    gateway = RulesGatewayStub()
    watcher = acw.AcademicCalendarWatcher(
        settings,
        sources=acw.select_enabled_sources(sources_on),
        fetcher=fetcher,
        extractor=extract,
        gateway=gateway,
    )
    result: dict[str, Any] = {}

    async def scenario() -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            result["summary"] = await watcher.process_once(today=date(2026, 12, 1))

    run(scenario)
    summary = result["summary"]
    assert summary["sources"] == 2, "оба вуза обойдены"
    assert summary["stored"] == 4, "2 вуза x 2 плеча"
    assert {rule.source_id for rule in gateway.rules} == {"spbau", "spbstu"}
    labels = {rule.source_id: rule.student_label for rule in gateway.rules}
    assert labels == {"spbau": "Сын (СПбАУ)", "spbstu": "Дочка (СПбПУ)"}

    # HTML/PDF разбираются без браузера (Playwright/Chromium не нужен).
    page_text = acw.html_to_text(calendar_html)
    assert "Зимние каникулы" in page_text
    assert "var x=1" not in page_text, "скрипты вырезаются из текста страницы"
    links = acw.find_pdf_links(
        '<a href="/files/grafik.pdf">PDF</a><a href="/page.html">HTML</a>',
        "https://spbau.ru/education/",
    )
    assert links == ["https://spbau.ru/files/grafik.pdf"]
    pdf = (
        b"%PDF-1.4\n1 0 obj\nstream\nBT /F1 12 Tf (Winter holidays) Tj ET\n"
        b"endstream\nendobj\n%%EOF"
    )
    assert acw.extract_pdf_text(pdf) == "Winter holidays"

    # `args` воркеров из конфига принимаются их CLI (иначе ядро получит argparse exit 2).
    document = rw.load_config_document(PROJECT_ROOT / "config" / "orchestrator.json")
    block = rw.extract_rzhd_block(document)
    parsed = rw.build_parser().parse_args([str(arg) for arg in block["args"]])
    assert parsed.once is True
    assert rw.monitoring_labels(parsed) == {
        "from": "SPB",
        "to": "YEL",
        "car_types": ["coupe", "platzkart"],
        "purpose": "university-holidays",
        "prefer_lower_berth": True,
    }
    calendar_worker = [
        worker for worker in document["workers"] if worker["id"] == "academic_calendar_watcher"
    ]
    assert len(calendar_worker) == 1, "воркер парсера графиков объявлен в конфиге"
    assert acw.build_parser().parse_args(list(calendar_worker[0]["args"])).once is True


# ---------------------------------------------------------------------------
# 19. CRUD /api/v1/rzhd/rules: окно продажи, UPSERT, мягкое отключение, 422/404.
# ---------------------------------------------------------------------------
RZHD_RULE_PAYLOAD: dict[str, Any] = {
    "source_id": "manual",
    "from_station": "Санкт-Петербург",
    "to_station": "Елец",
    "target_date": "2027-03-01",
    "student_label": "Вручную",
    "car_types": ["coupe", "platzkart"],
    "max_price_rub": 6000,
    "days_before_open": 90,
}


def test_rzhd_rules_crud_endpoints() -> None:
    """GET/POST/PATCH /rzhd/rules: окно 90 дней, UPSERT без дублей, `is_active`, 422/404/503."""

    async def scenario() -> None:
        gateway = FakeGateway()
        app = build_app(gateway=gateway)
        async with client_for(app) as client:
            listing = await client.get(f"{API_PREFIX}/rzhd/rules")
            assert listing.status_code == 200, listing.text
            body = listing.json()
            assert body["total"] == 1
            rule = body["items"][0]
            target = date.fromisoformat(rule["target_date"])
            assert rule["source_id"] == "spbau"
            assert rule["sales_open_date"] == (target - timedelta(days=90)).isoformat()
            assert rule["days_until_open"] == (
                target - timedelta(days=90) - date.today()
            ).days
            assert rule["window_status"] == api.rzhd_window_status(
                target, rule["days_before_open"]
            )

            # Фильтры по источнику/активности и валидация query -> 422.
            by_source = await client.get(
                f"{API_PREFIX}/rzhd/rules", params={"source_id": "spbau"}
            )
            assert by_source.status_code == 200 and by_source.json()["total"] == 1
            manual = await client.get(
                f"{API_PREFIX}/rzhd/rules", params={"source_id": "manual"}
            )
            assert manual.json()["total"] == 0
            inactive = await client.get(
                f"{API_PREFIX}/rzhd/rules", params={"is_active": False}
            )
            assert inactive.json()["total"] == 0
            bad_source = await client.get(
                f"{API_PREFIX}/rzhd/rules", params={"source_id": "SPB AU!"}
            )
            assert bad_source.status_code == 422

            # POST: создание ручного правила -> 201 и поля окна продажи.
            created = await client.post(f"{API_PREFIX}/rzhd/rules", json=RZHD_RULE_PAYLOAD)
            assert created.status_code == 201, created.text
            created_body = created.json()
            assert created_body["id"] != rule["id"]
            assert created_body["source_id"] == "manual"
            assert created_body["car_types"] == ["coupe", "platzkart"]
            assert created_body["sales_open_date"] == "2026-12-01", "2027-03-01 - 90 дней"
            assert created_body["max_price_rub"] == 6000.0

            # Повторный POST того же ключа -> 200 и без дубля (UPSERT).
            again = await client.post(
                f"{API_PREFIX}/rzhd/rules", json={**RZHD_RULE_PAYLOAD, "max_price_rub": 5500}
            )
            assert again.status_code == 200, again.text
            assert again.json()["id"] == created_body["id"]
            assert again.json()["max_price_rub"] == 5500.0
            after_upsert = await client.get(f"{API_PREFIX}/rzhd/rules")
            assert after_upsert.json()["total"] == 2, "UPSERT не плодит дубли"

            # 422: пробельные станции, одинаковый маршрут, чужой вагон, пустой список, extra.
            bad_payloads: tuple[dict[str, Any], ...] = (
                {**RZHD_RULE_PAYLOAD, "from_station": "   "},
                {**RZHD_RULE_PAYLOAD, "to_station": " Санкт-Петербург "},
                {**RZHD_RULE_PAYLOAD, "car_types": ["wagon"]},
                {**RZHD_RULE_PAYLOAD, "car_types": []},
                {**RZHD_RULE_PAYLOAD, "days_before_open": 400},
                {**RZHD_RULE_PAYLOAD, "target_date": "01.03.2027"},
                {**RZHD_RULE_PAYLOAD, "source_id": "SPB AU"},
                {**RZHD_RULE_PAYLOAD, "unknown_field": 1},
            )
            for payload in bad_payloads:
                response = await client.post(f"{API_PREFIX}/rzhd/rules", json=payload)
                assert response.status_code == 422, f"{payload}: {response.text[:200]}"

            # PATCH: мягкое отключение (физического DELETE нет), параметры, 404/422.
            rule_url = f"{API_PREFIX}/rzhd/rules/{created_body['id']}"
            disabled = await client.patch(rule_url, json={"is_active": False})
            assert disabled.status_code == 200, disabled.text
            assert disabled.json()["is_active"] is False
            assert created_body["id"] in gateway.rules, "строка осталась в БД, DELETE не вызывался"
            assert not hasattr(gateway, "delete_rule"), "у шлюза нет удаления правил"

            patched = await client.patch(
                rule_url,
                json={"is_active": True, "max_price_rub": None, "car_types": ["sv"]},
            )
            assert patched.status_code == 200, patched.text
            assert patched.json()["is_active"] is True
            assert patched.json()["max_price_rub"] is None, "лимит цены снимается null"
            assert patched.json()["car_types"] == ["sv"]

            missing = await client.patch(
                f"{API_PREFIX}/rzhd/rules/9999", json={"is_active": False}
            )
            assert missing.status_code == 404 and error_code(missing) == "not_found"
            assert (await client.patch(rule_url, json={})).status_code == 422, "пустое тело"
            assert (await client.patch(rule_url, json={"hack": 1})).status_code == 422
            assert (
                await client.patch(rule_url, json={"days_before_open": 0})
            ).status_code == 422
            assert (
                await client.patch(rule_url, json={"max_price_rub": -1})
            ).status_code == 422
            assert (await client.patch(rule_url, json={"car_types": []})).status_code == 422

    run(scenario)

    # Сбой PostgreSQL -> 503 db_unavailable в едином конверте, без стектрейса.
    async def down_scenario() -> None:
        app = build_app(gateway=FakeGateway(down=True))
        async with client_for(app) as client:
            listing = await client.get(f"{API_PREFIX}/rzhd/rules")
            created = await client.post(f"{API_PREFIX}/rzhd/rules", json=RZHD_RULE_PAYLOAD)
            patched = await client.patch(
                f"{API_PREFIX}/rzhd/rules/3", json={"is_active": False}
            )
        for response in (listing, created, patched):
            assert_json_error(response, 503)
            assert error_code(response) == "db_unavailable"

    run(down_scenario)


# ---------------------------------------------------------------------------
# 20. Параметризация SQL правил РЖД и least privilege миграции 003.
# ---------------------------------------------------------------------------
class RecordingPool:
    """Пул, записывающий SQL и аргументы (проверка параметризации PATCH)."""

    def __init__(self, row: dict[str, Any]) -> None:
        self.row = row
        self.queries: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        self.queries.append((query, args))
        if "returning id" in query.lower():
            return {"id": self.row["id"]}
        return dict(self.row)


def test_rzhd_rule_sql_is_parameterized_and_migration_least_privilege() -> None:
    """PATCH - только whitelisted-колонки и `$N`; гранты/RLS 003 без DELETE и BYPASSRLS."""
    # 1. SQL правил в API: только позиционные параметры asyncpg, без DELETE.
    rule_sql = {
        "select": api.SQL_RULE_SELECT,
        "by_id": api.SQL_RULE_BY_ID,
        "insert": api.SQL_RULE_INSERT,
        "update_by_key": api.SQL_RULE_UPDATE_BY_KEY,
    }
    for name, sql in rule_sql.items():
        assert "%s" not in sql and "{" not in sql, f"{name}: подстановка строк запрещена"
        assert "DELETE" not in sql.upper(), f"{name}: DELETE вне контракта"
    for name, sql in (
        ("by_id", api.SQL_RULE_BY_ID),
        ("insert", api.SQL_RULE_INSERT),
        ("update_by_key", api.SQL_RULE_UPDATE_BY_KEY),
    ):
        assert "$1" in sql, f"{name}: ожидается параметр $1"
    assert "WHERE id = $1" in api.SQL_RULE_BY_ID
    assert {f"${index}" for index in range(1, 13)} <= set(
        re.findall(r"\$\d+", api.SQL_RULE_INSERT)
    )
    assert {f"${index}" for index in range(1, 13)} <= set(
        re.findall(r"\$\d+", api.SQL_RULE_UPDATE_BY_KEY)
    )
    assert "ON CONFLICT (source_id, from_station, to_station, target_date)" in (
        api.SQL_RULE_INSERT
    ), "UPSERT по ключу правила"

    # 2. Колонки PATCH - только из белого списка; неизвестные поля игнорируются.
    allowed_fields = {
        "is_active",
        "days_before_open",
        "car_types",
        "max_price_rub",
        "label",
        "student_label",
        "university_name",
        "academic_period",
        "target_date",
    }
    assert set(api.RULE_PATCH_COLUMNS) == allowed_fields
    assert set(api.RULE_PATCH_COLUMNS.values()) == allowed_fields, "column == field"
    assert "from_station" not in api.RULE_PATCH_COLUMNS, "ключ правила не меняется"
    assert "source_id" not in api.RULE_PATCH_COLUMNS, "источник не переписывается"

    async def patch_sql_scenario() -> None:
        pool = RecordingPool(dict(RULE_ROW))
        gateway = api.AsyncpgGateway(pool)
        updated = await gateway.update_rule(
            3,
            {"is_active": False, "student_label": "Тест", "evil; DROP TABLE x": 1},
        )
        assert updated is not None and updated["id"] == 3
        update_sql, update_args = pool.queries[0]
        assert update_sql.startswith("UPDATE rzhd_watch_rules SET ")
        assert "is_active = $2" in update_sql and "student_label = $3" in update_sql
        assert "WHERE id = $1" in update_sql
        assert "evil" not in update_sql and "DROP" not in update_sql.upper()
        assert update_args == (3, False, "Тест"), "значения уходят параметрами $N"
        assert pool.queries[1][0] == api.SQL_RULE_BY_ID and pool.queries[1][1] == (3,)

    run(patch_sql_scenario)

    # 3. SQL вотчера РЖД: параметры $N, мягкое отключение, без DELETE.
    watcher_sql = (
        rw.SQL_FETCH_RULES,
        rw.SQL_UPSERT_RULE,
        rw.SQL_TOUCH_RULE,
        rw.SQL_TICKET_INSERT,
        rw.SQL_TICKET_UPDATE_BY_KEY,
        rw.SQL_TICKET_NOTIFIED,
    )
    for sql in watcher_sql:
        assert "DELETE" not in sql.upper(), "строки не удаляются"
        assert "%s" not in sql and "{" not in sql
    for sql in watcher_sql[1:]:
        assert "$1" in sql, "значения уходят параметрами $N"
    assert "WHERE is_active" in rw.SQL_FETCH_RULES, "выключенные правила не опрашиваются"
    assert "ON CONFLICT (source_id, from_station, to_station, target_date)" in (
        rw.SQL_UPSERT_RULE
    )

    # 4. Миграция 003: аддитивная, navigator_worker без DELETE и без BYPASSRLS.
    migration = (
        PROJECT_ROOT / "db" / "migrations" / "003_rzhd_watch_rules.sql"
    ).read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS rzhd_watch_rules" in migration
    assert "days_before_open INTEGER     NOT NULL DEFAULT 90" in migration
    assert "CHECK (source_id ~ '^[a-z0-9_-]+$')" in migration
    assert "(source_id, from_station, to_station, target_date)" in migration
    assert "GRANT SELECT, INSERT, UPDATE ON rzhd_watch_rules TO navigator_worker;" in migration
    assert (
        "GRANT USAGE, SELECT ON SEQUENCE rzhd_watch_rules_id_seq TO navigator_worker;"
        in migration
    )
    assert (
        re.search(r"GRANT[^;]*\bDELETE\b[^;]*rzhd_watch_rules", migration, re.IGNORECASE) is None
    ), "DELETE роли не выдаётся"
    assert (
        re.search(r"(GRANT|ALTER\s+ROLE)[^;]*BYPASSRLS", migration, re.IGNORECASE) is None
    ), "BYPASSRLS роли не выдаётся"
    assert "ALTER TABLE rzhd_watch_rules ENABLE ROW LEVEL SECURITY;" in migration
    assert "CREATE POLICY rzhd_watch_rules_worker_all" in migration
    assert "USING (TRUE)" in migration and "WITH CHECK (TRUE)" in migration
    assert re.search(r"CREATE POLICY[^;]*TO navigator_worker", migration) is not None
    assert "schema_migrations" in migration and "003_rzhd_watch_rules" in migration
    # Аддитивность: другие таблицы миграция не меняет и ничего не удаляет.
    assert "DROP TABLE" not in migration.upper()
    assert "DROP COLUMN" not in migration.upper()
    assert set(re.findall(r"ALTER TABLE\s+(\w+)", migration)) == {"rzhd_watch_rules"}
    assert set(re.findall(r"GRANT[^;]*?\bON\s+(?:SEQUENCE\s+)?(\w+)", migration)) == {
        "rzhd_watch_rules",
        "rzhd_watch_rules_id_seq",
    }


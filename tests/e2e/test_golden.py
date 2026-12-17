"""Golden-сценарии E2E (Playwright): дашборд, почта, AI-классификация, вёрстка.

Сценарии описаны на естественном языке в ``golden/scenarios.md`` (G1–G4), здесь —
их исполняемая версия. Все тесты помечены ``@pytest.mark.e2e`` и по умолчанию
исключены из unit-прогона (``pytest.ini``: ``addopts = -m "not e2e"``), потому
что требуют запущенных Next.js (`web/`) и FastAPI (`api/main.py`).

Запуск (Windows 11, из корня проекта):
    .\\.venv\\Scripts\\python.exe -m pytest tests\\e2e\\test_golden.py -m e2e -v

Стенд:
    .\\.venv\\Scripts\\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000
    cd web; npm run dev          # http://127.0.0.1:3000

Переменные окружения:
    E2E_BASE_URL  — адрес фронтенда (по умолчанию http://127.0.0.1:3000);
    E2E_HEADED=1  — показать окно браузера (отладка);
    E2E_OPERATOR_PASSWORD — пароль оператора для POST /api/auth/login
                            (по умолчанию test-e2e-password; задайте тот же
                            OPERATOR_PASSWORD в окружении web/).

Авторизация: прокси-ручки Next.js (`/api/backend/**`, `/api/ai/**`) закрыты сессией
оператора, поэтому каждый golden-сценарий перед проверкой страниц логинится через
`POST /api/auth/login` (httpOnly cookie `nav_operator_session`).
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Browser, Page, Request, Route, sync_playwright

DEFAULT_BASE_URL: str = "http://127.0.0.1:3000"
DEFAULT_TIMEOUT_MS: int = 20_000
OPERATOR_PASSWORD_ENV: str = "E2E_OPERATOR_PASSWORD"
LOGIN_PATH: str = "/api/auth/login"
# LLM-каскад: 15 с × 3 попытки × 2 модели + backoff — ждём вердикт с запасом.
AI_TIMEOUT_MS: int = 150_000
DESKTOP_VIEWPORT: dict[str, int] = {"width": 1440, "height": 900}
MOBILE_VIEWPORT: dict[str, int] = {"width": 375, "height": 812}
# Почта: на свежей БД без запущенного mail-воркера в `mail_folders` может быть
# 0 записей (пустое состояние карточки), после синхронизации — N >= 1 папок.
# G1/G2 читают фактическое число папок из отрисованных карточек и сверяют с ним
# число плашек, поэтому сценарии не падают на чистой БД с 0 папок.
EMPTY_MAIL_FOLDERS_TEXT: str = "В mail_folders пока нет записей."
FOLDER_TOTAL_IN_SUBTITLE: re.Pattern[str] = re.compile(r"папок в PostgreSQL:\s*(\d+)")
FOLDER_COUNTER: re.Pattern[str] = re.compile(r"(\d+)\s*IMAP-папок в PostgreSQL")
FOLDER_SYNCED_COUNTER: re.Pattern[str] = re.compile(r"Папок синхронизировано\s*(\d+)")
AI_CATEGORIES: frozenset[str] = frozenset(
    {"WHITELIST", "CRITICAL", "VACANCY", "SPAM_VALUABLE", "SPAM"}
)
SCAN_MODES: tuple[str, ...] = ("full", "headers", "skip")
# Форма /email ходит в Route Handler Next.js (`/api/ai/classify-preview`), который
# проксирует вызов в FastAPI (`/api/v1/ai/classify-preview`) — перехватываем оба.
AI_ENDPOINT_PATTERN: re.Pattern[str] = re.compile(r"/api/(?:v1/)?ai/classify-preview$")

# Явное сохранение скриншотов: `pytest-playwright` вычищает свою выходную папку
# (`--output=docs/e2e-artifacts`) у PASSED-тестов, поэтому golden-сценарии сами
# кладут кадры в `docs/e2e-artifacts/` — доказательства коммитятся с README.
ARTIFACTS_DIR: Path = Path(__file__).resolve().parents[2] / "docs" / "e2e-artifacts"

# Враждебные данные для G4: HTML-теги и JS в полях ответа AI-эндпоинта.
XSS_SUMMARY: str = "<script>alert('xss')</script> и <img src=x onerror=alert(1)>"
XSS_TAG: str = "<b>promo</b>"
MOCK_AI_PAYLOAD: dict[str, Any] = {
    "kind": "email",
    "classification": {
        "category": "SPAM_VALUABLE",
        "priority": "HIGH",
        "summary": XSS_SUMMARY,
        "spam_tag": XSS_TAG,
        "spam_url": "https://example.com/promo",
        "work_format": None,
    },
    "ai": {
        "provider": "deepseek",
        "model": "deepseek-chat",
        "used_model": "deepseek-chat",
        "fallback_model": "deepseek-reasoner",
        "fallback_used": False,
        "attempts": 1,
        "max_tokens": 400,
        "temperature": 0.1,
        "timeout_sec": 15.0,
        "latency_ms": 12,
        "json_mode": True,
    },
    "persisted": {"email_id": 1, "valuable_spam_id": 2, "vacancy_id": None},
}

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------------------
# Фикстуры: доступность стенда, браузер Chromium, страница с трекингом ошибок.
# ---------------------------------------------------------------------------
def _assert_reachable(url: str) -> None:
    """``pytest.skip`` с понятной подсказкой, если фронтенд не поднят."""
    parts = urlsplit(url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=2.0):
            return
    except OSError as exc:
        pytest.skip(
            f"E2E-стенд {url} недоступен ({exc}). Запустите web/ (npm run dev) и "
            "uvicorn api.main:app --host 127.0.0.1 --port 8000, либо задайте E2E_BASE_URL."
        )


@pytest.fixture(scope="session")
def base_url() -> str:
    """Адрес запущенного фронтенда (проверяется TCP-подключением)."""
    url = os.environ.get("E2E_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/")
    _assert_reachable(url)
    return url


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    """Один Chromium на весь прогон (headless по умолчанию)."""
    headed = os.environ.get("E2E_HEADED", "").strip().lower() in {"1", "true", "yes"}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not headed)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture()
def page_errors() -> list[str]:
    """Список JS-исключений и диалогов ``alert`` — доказательство, что пейлоад не исполнился."""
    return []


@pytest.fixture()
def page(browser: Browser, page_errors: list[str]) -> Iterator[Page]:
    """Страница 1440×900 с перехватом JS-ошибок и модальных окон."""
    context = browser.new_context(viewport=DESKTOP_VIEWPORT, locale="ru-RU")
    page = context.new_page()
    page.set_default_timeout(DEFAULT_TIMEOUT_MS)
    page.on("pageerror", lambda exc: page_errors.append(f"pageerror: {exc}"))

    def _on_dialog(dialog: Any) -> None:
        page_errors.append(f"dialog: {dialog.message}")
        dialog.dismiss()

    page.on("dialog", _on_dialog)
    try:
        yield page
    finally:
        context.close()


# ---------------------------------------------------------------------------
# Вспомогательные проверки страницы.
# ---------------------------------------------------------------------------
def api_state(page: Page) -> str:
    """Возвращает ``data-state`` бейджа статуса API: ``online`` или ``offline``."""
    badge = page.locator('[data-testid="api-status"]').first
    badge.wait_for(state="visible")
    state = (badge.get_attribute("data-state") or "").strip()
    assert state in {"online", "offline"}, f"неожиданный data-state бейджа API: {state!r}"
    return state


def api_badge_text(page: Page) -> str:
    """Текст бейджа статуса API (``API online`` / ``API offline / fallback``)."""
    return page.locator('[data-testid="api-status"]').first.inner_text()


def card(page: Page, test_id: str) -> Any:
    """Bento-карточка по ``data-testid`` (дожидается появления в DOM)."""
    locator = page.locator(f'[data-testid="{test_id}"]').first
    locator.wait_for(state="attached")
    return locator


def wait_for_count(locator: Any, expected: int, *, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> int:
    """Ждёт, пока ``locator`` отдаст ровно ``expected`` элементов (SSR + гидратация)."""
    deadline = time.monotonic() + timeout_ms / 1000
    last = -1
    while time.monotonic() < deadline:
        last = locator.count()
        if last == expected:
            return last
        locator.page.wait_for_timeout(200)
    raise AssertionError(f"ожидалось элементов: {expected}, фактически: {last}")


def assert_no_horizontal_scroll(page: Page) -> None:
    """Проверяет, что документ не шире viewport (нет горизонтальной прокрутки)."""
    page.wait_for_timeout(300)  # дать шрифтам и CSS-сетке устояться
    metrics: dict[str, int] = page.evaluate(
        "() => ({"
        " scrollWidth: document.documentElement.scrollWidth,"
        " clientWidth: document.documentElement.clientWidth,"
        " bodyScrollWidth: document.body.scrollWidth"
        "})"
    )
    assert metrics["scrollWidth"] <= metrics["clientWidth"] + 1, (
        f"горизонтальный скролл при ширине {metrics['clientWidth']}px: "
        f"scrollWidth={metrics['scrollWidth']}, bodyScrollWidth={metrics['bodyScrollWidth']}"
    )


def goto(page: Page, url: str) -> None:
    """Открывает страницу и проверяет, что сервер ответил 2xx/3xx."""
    response = page.goto(url, wait_until="domcontentloaded")
    assert response is not None, f"нет HTTP-ответа на {url}"
    assert response.ok, f"{url} вернул HTTP {response.status}"


def operator_login(page: Page, base_url: str) -> None:
    """Логин оператора: `POST /api/auth/login` → httpOnly cookie сессии в контексте.

    Прокси-ручки Next.js (`/api/backend/**`, `/api/ai/**`) без сессии отвечают
    `401 unauthorized`, поэтому golden-сценарии авторизуются до открытия страниц.
    Пароль берётся из `E2E_OPERATOR_PASSWORD` (дефолт — `test-e2e-password`).
    """
    password = os.getenv(OPERATOR_PASSWORD_ENV, "test-e2e-password").strip()
    response = page.request.post(f"{base_url}{LOGIN_PATH}", data={"password": password})
    if response.status == 401:
        pytest.fail(
            f"POST {LOGIN_PATH} → 401: пароль оператора отклонён. "
            f"Сверьте {OPERATOR_PASSWORD_ENV} с OPERATOR_PASSWORD в окружении web/ "
            "(по умолчанию в e2e — test-e2e-password; пустое значение и "
            "плейсхолдер CHANGE_ME отключены — fail-closed)."
        )
    assert response.ok, f"POST {LOGIN_PATH} → HTTP {response.status}: {response.text()[:200]}"


# ---------------------------------------------------------------------------
# G1. Главный дашборд `/`: бейдж API и папки почты из PostgreSQL.
# ---------------------------------------------------------------------------
def test_g1_dashboard_api_badge_and_mail_folders(
    page: Page, base_url: str, page_errors: list[str]
) -> None:
    """G1: `API online` + папки из PostgreSQL (0 или больше), либо fallback при offline."""
    operator_login(page, base_url)
    goto(page, f"{base_url}/")
    state = api_state(page)
    badge_text = api_badge_text(page)
    folders_card = card(page, "api-folders-card")
    folders_text = folders_card.inner_text()
    mail_card_text = card(page, "api-mail-card").inner_text()

    if state == "online":
        assert "API online" in badge_text, f"бейдж online, но текст: {badge_text!r}"
        # Карточка «Папки IMAP» печатает подзаголовок `GET /api/v1/mail/folders`,
        # а ниже — плашки папок (`data-testid="mail-folder-chip"`). На свежей БД
        # без запущенного почтового воркера `mail_folders` пуста: вместо плашек
        # выводится «В mail_folders пока нет записей.», подписи
        # `папок в PostgreSQL: 0` в этой карточке нет — счётчик печатает
        # карточка «Почтовый ящик» (`api-mail-card`).
        chips = folders_card.locator('[data-testid="mail-folder-chip"]')
        if EMPTY_MAIL_FOLDERS_TEXT in folders_text:
            folder_count = 0
            assert "GET /api/v1/mail/folders" in folders_text, folders_text[:300]
            assert chips.count() == 0, "при 0 папок плашки в карточке не рендерятся"
        else:
            # Непустой список: N берём из счётчика `папок в PostgreSQL: N`.
            # В карточке «Папки IMAP» его нет, поэтому при отсутствии ищем
            # счётчик в карточке «Почтовый ящик», где он отрисован подзаголовком.
            folders_match = FOLDER_TOTAL_IN_SUBTITLE.search(folders_text)
            if folders_match is None:
                folders_match = FOLDER_TOTAL_IN_SUBTITLE.search(mail_card_text)
            assert folders_match is not None, (
                "нет счётчика «папок в PostgreSQL» ни в «Папки IMAP», ни в "
                f"«Почтовый ящик»: {folders_text[:200]!r} / {mail_card_text[:200]!r}"
            )
            folder_count = int(folders_match.group(1))
            assert folder_count > 0, (
                f"плашки папок есть, а счётчик «папок в PostgreSQL»: {folder_count}"
            )
            wait_for_count(chips, folder_count)
            first_chip = chips.first.inner_text()
            assert any(mode in first_chip for mode in SCAN_MODES), (
                f"нет scan_mode в плашке: {first_chip!r}"
            )

        assert "Папок синхронизировано" in mail_card_text, mail_card_text[:300]
        synced_match = FOLDER_SYNCED_COUNTER.search(mail_card_text)
        assert synced_match is not None, (
            f"нет числа «Папок синхронизировано» в карточке «Почтовый ящик»: {mail_card_text[:300]}"
        )
        assert int(synced_match.group(1)) >= 0
    else:
        assert "API offline / fallback" in badge_text, f"бейдж offline, но текст: {badge_text!r}"
        assert "fallback: список недоступен" in folders_text, folders_text[:300]
        assert "Список папок появится" in folders_text
        assert "MOCK-счётчики" in card(page, "api-mail-card").inner_text()

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS_DIR / "g1-dashboard.png"), full_page=True)

    assert page_errors == [], f"ошибки на странице дашборда: {page_errors}"


# ---------------------------------------------------------------------------
# G2. Страница `/email`: реальные папки IMAP и счётчики писем.
# ---------------------------------------------------------------------------
def test_g2_email_folders_and_counters(
    page: Page, base_url: str, page_errors: list[str]
) -> None:
    """G2: список папок IMAP со счётчиками и живые счётчики писем (или fallback)."""
    operator_login(page, base_url)
    goto(page, f"{base_url}/email")
    state = api_state(page)
    badge_text = api_badge_text(page)
    folders_card = card(page, "email-folders-card")
    list_card = card(page, "email-folders-list-card")
    counter_cards = ("email-total-card", "email-actionable-card", "email-rejected-card")

    if state == "online":
        assert "API online" in badge_text, f"бейдж online, но текст: {badge_text!r}"

        folders_text = folders_card.inner_text()
        assert "IMAP-папок в PostgreSQL" in folders_text, folders_text[:300]
        counter_match = FOLDER_COUNTER.search(folders_text)
        assert counter_match is not None, (
            f"нет числа папок в карточке «Папки ящика»: {folders_text[:300]}"
        )
        folder_total = int(counter_match.group(1))
        assert folder_total >= 0, f"отрицательное число папок: {folder_total}"

        list_text = list_card.inner_text()
        assert f"GET /api/v1/mail/folders · {folder_total}" in list_text, list_text[:300]
        chips = list_card.locator("ul > li")
        if folder_total == 0:
            assert EMPTY_MAIL_FOLDERS_TEXT in list_text, list_text[:300]
            assert chips.count() == 0, "при 0 папок плашки папок не рендерятся"
        else:
            wait_for_count(chips, folder_total)
            first_chip = chips.first.inner_text().strip()
            assert first_chip, "плашка папки пуста"
            assert any(mode in first_chip for mode in SCAN_MODES), f"нет scan_mode: {first_chip!r}"
            tooltip = chips.first.get_attribute("title") or ""
            assert "IMAP:" in tooltip and "писем:" in tooltip, f"нет подсказки папки: {tooltip!r}"

        for test_id in counter_cards:
            counter_text = card(page, test_id).inner_text()
            assert re.search(r"\d", counter_text), f"{test_id}: счётчик не отрисован ({counter_text!r})"
        assert "GET /api/v1/emails" in card(page, "email-list-card").inner_text()
    else:
        assert "API offline / fallback" in badge_text, f"бейдж offline, но текст: {badge_text!r}"
        assert "Список папок недоступен: FastAPI не ответил." in list_card.inner_text()
        assert "mail/folders недоступен" in list_card.inner_text()
        for test_id in counter_cards:
            counter_text = card(page, test_id).inner_text()
            assert "—" in counter_text, f"{test_id}: нет прочерка в fallback ({counter_text!r})"
            assert not re.search(r"\d", counter_text), f"{test_id}: в fallback не должно быть чисел"

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS_DIR / "g2-email-folders.png"), full_page=True)

    assert page_errors == [], f"ошибки на странице /email: {page_errors}"


# ---------------------------------------------------------------------------
# G3. `/email`: AI-классификация письма (Structured Output).
# ---------------------------------------------------------------------------
def _wait_for_ai_result(page: Page, form: Any, result: Any) -> None:
    """Ждёт вердикт ИИ; ``SKIPPED`` только при недоступности внешней LLM (502).

    Пропуск допустим лишь для ``llm_unavailable`` / ``502`` (провайдер LLM не
    ответил). Любая другая ошибка формы (``401``, ``422``, ``500``, таймаут) —
    это дефект, поэтому тест падает ``pytest.fail``, а не маскируется ``skip``.
    """
    deadline = time.monotonic() + AI_TIMEOUT_MS / 1000
    status_locator = page.locator('[data-testid="ai-classify-status"]')
    while time.monotonic() < deadline:
        if result.count() > 0 and result.is_visible():
            return
        status_text = status_locator.inner_text().strip()
        if form.get_attribute("data-state") == "error":
            if "llm_unavailable" in status_text or "502" in status_text:
                pytest.skip(f"LLM недоступна на стенде (502 llm_unavailable): {status_text}")
            pytest.fail(f"AI-классификация вернула ошибку: {status_text}")
        page.wait_for_timeout(500)
    pytest.fail("вердикт ИИ не появился за отведённое время (LLM не ответила)")


def test_g3_ai_classification_verdict(
    page: Page, base_url: str, page_errors: list[str]
) -> None:
    """G3: текст письма → кнопка → структурированный вердикт с категорией и выжимкой."""
    operator_login(page, base_url)
    goto(page, f"{base_url}/email")
    if api_state(page) != "online":
        pytest.fail("G3 требует работающий FastAPI (бейдж API offline / fallback)")

    form = page.locator('[data-testid="ai-classify-form"]').first
    form.wait_for(state="visible")
    page.locator('[data-testid="ai-classify-subject"]').fill("Промокод SALE5000 — только сегодня")
    page.locator('[data-testid="ai-classify-sender"]').fill("promo@shop.ru")
    page.locator('[data-testid="ai-classify-text"]').fill(
        "Дарим промокод SALE5000 на 5000 ₽ при заказе от 3000 ₽. "
        "Действует до воскресенья, подробности: https://shop.ru/promo"
    )
    page.locator('[data-testid="ai-classify-submit"]').click()

    result = page.locator('[data-testid="ai-classify-result"]').first
    _wait_for_ai_result(page, form, result)

    category = (result.get_attribute("data-category") or "").strip()
    priority = (result.get_attribute("data-priority") or "").strip()
    assert category in AI_CATEGORIES, f"категория вне контракта: {category!r}"
    assert priority in {"HIGH", "LOW"}, f"приоритет вне контракта: {priority!r}"

    verdict_text = result.inner_text()
    assert category in verdict_text, "плашка категории не отрисована"
    assert f"priority={priority}" in verdict_text, verdict_text[:300]
    # CSS `uppercase` у подписей <dt> отдаёт через inner_text() «SUMMARY» /
    # «PERSISTED», поэтому подписи сверяются без учёта регистра.
    assert "summary" in verdict_text.lower() and "persisted" in verdict_text.lower(), (
        verdict_text[:300]
    )
    assert form.get_attribute("data-state") == "success"

    summary_value = result.locator("dl > div").first.locator("dd").inner_text().strip()
    assert summary_value and summary_value != "—", "выжимка summary пуста"

    links = result.locator("a")
    if links.count() > 0:
        href = links.first.get_attribute("href") or ""
        assert href.startswith(("http://", "https://")), f"небезопасная ссылка в вердикте: {href!r}"
        assert links.first.get_attribute("rel") == "noreferrer"

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS_DIR / "g3-ai-verdict.png"), full_page=True)

    assert page_errors == [], f"ошибки на странице /email: {page_errors}"


# ---------------------------------------------------------------------------
# G4. Защищённая вёрстка (HTML как текст) и отсутствие скролла на 375px.
# ---------------------------------------------------------------------------
def _mock_ai_response(page: Page) -> None:
    """Подменяет ответ ``POST /api/ai/classify-preview`` (и прямой ``/api/v1``) враждебными данными."""

    def _handle(route: Route, request: Request) -> None:
        cors = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "*",
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Content-Type": "application/json; charset=utf-8",
        }
        if request.method == "OPTIONS":
            route.fulfill(status=204, headers=cors)
            return
        route.fulfill(
            status=200,
            headers=cors,
            body=json.dumps(MOCK_AI_PAYLOAD, ensure_ascii=False),
        )

    page.route(AI_ENDPOINT_PATTERN, _handle)


def test_g4_xss_payload_rendered_as_text_and_no_horizontal_scroll(
    page: Page, base_url: str, page_errors: list[str]
) -> None:
    """G4: HTML-теги из API видны текстом, скрипты не исполняются, 375px без скролла."""
    operator_login(page, base_url)
    page.set_viewport_size(MOBILE_VIEWPORT)
    _mock_ai_response(page)

    goto(page, f"{base_url}/email")
    assert_no_horizontal_scroll(page)

    submit = page.locator('[data-testid="ai-classify-submit"]').first
    submit.wait_for(state="visible")
    submit.click()

    form = page.locator('[data-testid="ai-classify-form"]').first
    result = page.locator('[data-testid="ai-classify-result"]').first
    result.wait_for(state="visible", timeout=DEFAULT_TIMEOUT_MS)

    assert result.get_attribute("data-category") == "SPAM_VALUABLE"
    form_state = form.get_attribute("data-state") or ""
    assert form_state == "success", f"состояние формы: {form_state!r}"

    rendered = result.inner_text()
    assert XSS_SUMMARY in rendered, f"HTML-теги не видны текстом: {rendered[:300]!r}"
    assert XSS_TAG in rendered, f"тег в spam_tag не отрисован текстом: {rendered[:300]!r}"
    assert result.locator("script").count() == 0, "в блоке вердикта появился <script>"
    assert result.locator("img").count() == 0, "в блоке вердикта появился <img> (onerror)"

    link = result.locator("a").first
    assert link.get_attribute("href") == "https://example.com/promo"
    assert link.get_attribute("rel") == "noreferrer"

    assert page_errors == [], f"пейлоад исполнился или дал JS-ошибку: {page_errors}"

    # Кадр снимается на /email до перехода на главную: на скриншоте виден
    # XSS-пейлоад, отрисованный текстом, на viewport 375px.
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ARTIFACTS_DIR / "g4-mobile-375px.png"), full_page=True)

    goto(page, f"{base_url}/")
    assert_no_horizontal_scroll(page)
    assert page_errors == [], f"ошибки на главной странице: {page_errors}"

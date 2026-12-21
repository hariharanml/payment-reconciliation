import httpx
from pathlib import Path

from app.config import get_settings
from app.notifications.digest import render_digest_html, render_digest_text
from app.notifications.resend_client import send_resend_email
from app.routers import api as api_router

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_python_version_file():
    pv = (REPO_ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert pv == "3.12.10"


def test_resend_client_200_ok():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.headers["Authorization"] == "Bearer re_test_key"
        return httpx.Response(200, json={"id": "msg_123"})

    result = send_resend_email(
        api_key="re_test_key",
        from_email="recon@example.com",
        to_email="finance@example.com",
        subject="Digest",
        html="<p>hi</p>",
        transport=httpx.MockTransport(handler),
        backoff_base_seconds=0.0,
    )
    assert result.ok is True
    assert result.message_id == "msg_123"
    assert result.attempts == 1
    assert calls == 1


def test_resend_client_retries_5xx_then_fails():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(502, text="bad gateway")

    result = send_resend_email(
        api_key="re_test_key",
        from_email="recon@example.com",
        to_email="finance@example.com",
        subject="Digest",
        html="<p>hi</p>",
        transport=httpx.MockTransport(handler),
        max_retries=2,
        backoff_base_seconds=0.0,
    )
    assert result.ok is False
    assert result.status_code == 502
    assert result.attempts == 3
    assert calls == 3


def test_resend_client_retries_timeout_then_fails():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out")

    result = send_resend_email(
        api_key="re_test_key",
        from_email="recon@example.com",
        to_email="finance@example.com",
        subject="Digest",
        html="<p>hi</p>",
        transport=httpx.MockTransport(handler),
        max_retries=2,
        backoff_base_seconds=0.0,
    )
    assert result.ok is False
    assert result.attempts == 3
    assert calls == 3
    assert "ReadTimeout" in (result.error or "")


def test_resend_client_no_retry_on_4xx():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403, json={"message": "forbidden"})

    result = send_resend_email(
        api_key="re_test_key",
        from_email="recon@example.com",
        to_email="finance@example.com",
        subject="Digest",
        html="<p>hi</p>",
        transport=httpx.MockTransport(handler),
        max_retries=2,
        backoff_base_seconds=0.0,
    )
    assert result.ok is False
    assert result.status_code == 403
    assert result.attempts == 1
    assert calls == 1


def test_resend_client_missing_api_key_graceful():
    result = send_resend_email(
        api_key="",
        from_email="recon@example.com",
        to_email="finance@example.com",
        subject="Digest",
        html="<p>hi</p>",
    )
    assert result.ok is False
    assert result.attempts == 0
    assert "RESEND_API_KEY not configured" in (result.error or "")


def test_digest_html_and_text_contain_tieout_and_counts():
    totals = {
        "expected_inr": "5480521.05",
        "fees_tax_inr": "85685.56",
        "refunds_inr": "32234.23",
        "chargebacks_inr": "3421.00",
        "in_transit_inr": "185327.35",
        "explained_exceptions_inr": "89132.78",
        "received_inr": "5084720.13",
        "unexplained_delta_inr": "0.00",
        "unexplained_delta_paise": 0,
    }
    counts = {"AMOUNT_MISMATCH": 5, "SETTLEMENT_MISSING_IN_BANK": 1}

    html = render_digest_html(totals, counts, dashboard_url="https://recon.example.com")
    text = render_digest_text(totals, counts, dashboard_url="https://recon.example.com")

    for needle in [
        "5480521.05",
        "5084720.13",
        "0.00",
        "AMOUNT_MISMATCH",
        "SETTLEMENT_MISSING_IN_BANK",
        "https://recon.example.com",
    ]:
        assert needle in html
        assert needle in text


def test_api_alerts_digest_missing_key_returns_200_failed(client, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    get_settings.cache_clear()
    try:
        resp = client.post("/api/alerts/digest")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "failed"
        assert body["ok"] is False
        assert "RESEND_API_KEY" in (body["error"] or "")
    finally:
        get_settings.cache_clear()


def test_api_alerts_digest_mocked_send_returns_200_sent(client, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_mock_key")
    monkeypatch.setenv("RESEND_DIGEST_TO", "finance@example.com")
    get_settings.cache_clear()

    def fake_send(**kwargs):
        return send_resend_email(
            **kwargs,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"id": "msg_ok"})),
            backoff_base_seconds=0.0,
        )

    monkeypatch.setattr(api_router, "send_resend_email", fake_send)
    try:
        resp = client.post("/api/alerts/digest")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "sent"
        assert body["ok"] is True
        assert body["message_id"] == "msg_ok"
        assert body["total_exceptions"] == 66
    finally:
        get_settings.cache_clear()

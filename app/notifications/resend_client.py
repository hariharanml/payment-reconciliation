"""Minimal Resend HTTP email client with bounded retry on 5xx / network errors."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

RESEND_EMAILS_URL = "https://api.resend.com/emails"


@dataclass(frozen=True)
class SendResult:
    ok: bool
    status_code: int | None = None
    message_id: str | None = None
    error: str | None = None
    attempts: int = 0


def send_resend_email(
    *,
    api_key: str,
    from_email: str,
    to_email: str,
    subject: str,
    html: str,
    text: str | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 10.0,
    max_retries: int = 2,
    backoff_base_seconds: float = 0.2,
) -> SendResult:
    """Send an email via Resend API.

    Retries up to ``max_retries`` times with exponential backoff on 5xx and
    network/timeout errors only. Never retries 4xx responses. Missing API key
    returns ``SendResult(ok=False, error="RESEND_API_KEY not configured", attempts=0)``.
    """
    if not api_key or not api_key.strip():
        logger.warning("RESEND_API_KEY not configured; skipping email send.")
        return SendResult(ok=False, error="RESEND_API_KEY not configured", attempts=0)

    payload: dict = {
        "from": from_email,
        "to": [to_email],
        "subject": subject,
        "html": html,
    }
    if text:
        payload["text"] = text

    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        "Content-Type": "application/json",
    }

    last_error = "unknown error"
    last_status: int | None = None
    attempts = 0

    with httpx.Client(transport=transport, timeout=timeout_seconds) as client:
        for attempt in range(max_retries + 1):
            attempts = attempt + 1
            try:
                resp = client.post(RESEND_EMAILS_URL, headers=headers, json=payload)
                last_status = resp.status_code

                if 200 <= resp.status_code < 300:
                    data = resp.json() if resp.content else {}
                    return SendResult(
                        ok=True,
                        status_code=resp.status_code,
                        message_id=data.get("id") if isinstance(data, dict) else None,
                        attempts=attempts,
                    )

                # Never retry 4xx client errors
                if 400 <= resp.status_code < 500:
                    return SendResult(
                        ok=False,
                        status_code=resp.status_code,
                        error=f"Resend returned {resp.status_code}: {resp.text[:200]}",
                        attempts=attempts,
                    )

                last_error = f"Resend returned {resp.status_code}"
            except (httpx.TimeoutException, httpx.NetworkError, httpx.TransportError) as exc:
                last_status = None
                last_error = f"{exc.__class__.__name__}: {exc}"

            if attempt < max_retries:
                time.sleep(backoff_base_seconds * (2**attempt))

    return SendResult(
        ok=False,
        status_code=last_status,
        error=last_error,
        attempts=attempts,
    )

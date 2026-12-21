#!/usr/bin/env python3
"""CLI to render and send the reconciliation exception digest email via Resend."""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.notifications.digest import render_digest_html, render_digest_text  # noqa: E402
from app.notifications.resend_client import send_resend_email  # noqa: E402
from app.services.reconcile_service import (  # noqa: E402
    DEFAULT_DATA_DIR,
    compute_reconciliation_from_files,
)


def main() -> None:
    settings = get_settings()
    _, exceptions, totals = compute_reconciliation_from_files(data_dir=DEFAULT_DATA_DIR)
    counts = dict(sorted(Counter(e.issue_type for e in exceptions).items()))

    to_email = (
        settings.resend_digest_to
        or settings.alert_recipient_email
        or settings.resend_from_email
    )
    html = render_digest_html(totals, counts, dashboard_url=settings.dashboard_url)
    text = render_digest_text(totals, counts, dashboard_url=settings.dashboard_url)
    result = send_resend_email(
        api_key=settings.resend_api_key,
        from_email=settings.resend_from_email,
        to_email=to_email,
        subject=f"Payment Reconciliation Digest ({len(exceptions)} exceptions)",
        html=html,
        text=text,
    )
    if result.ok:
        print(f"Digest sent (id={result.message_id}, attempts={result.attempts})")
    else:
        print(f"Digest not sent: {result.error} (attempts={result.attempts})")


if __name__ == "__main__":
    main()

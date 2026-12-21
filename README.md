# Payment Reconciliation

Deterministic reconciliation engine, live webhook receiver, and finance dashboard for an online beauty brand (~5,000 orders/month across Razorpay, Cashfree, and COD). Reconciles November 2026 store orders against gateway payments, refunds, chargebacks, settlement reports, courier COD remittances, bank statements, and real-time webhooks.

- **Repository:** https://github.com/hariharanml/payment-reconciliation
- **Live URL:** `<add Render URL after deploy>`
- **Reviewer access:** No login required for the dashboard; `/webhooks/payments` is protected by HMAC-SHA256 verification.

## Architecture

- **Backend:** Python 3.12.10 (`PYTHON_VERSION` / `.python-version`), FastAPI
- **Frontend:** Jinja2 + HTMX-compatible partials (no React, no CDN)
- **Database:** Supabase PostgreSQL (Session Pooler, IPv4 port 5432) via SQLAlchemy 2.x + Alembic
- **Email alerts:** Resend HTTP API (`POST /api/alerts/digest`, `scripts/send_digest.py`)
- **Core logic:** Deterministic Python engine (`BIGINT` paise, `TIMESTAMPTZ` UTC, zero LLM)

## Quick Start (Local)

```bash
python -m venv .venv
.venv\Scripts\activate      # Windows (or source .venv/bin/activate on Unix)
pip install -r requirements.txt
copy .env.example .env      # fill DATABASE_URL, WEBHOOK_SECRET, optional RESEND_*
alembic upgrade head
pytest -v
```

Start the app:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## Run Reconciliation

```bash
python scripts/reconcile.py
```

Generates `output/exceptions.csv` with exact header:

```
issue_type,order_id,payment_id,amount,explanation
```

- **November 2026 tie-out:** ₹5,480,521.05 gross expected → ₹5,084,720.13 net bank received (**₹0.00 unexplained delta**).
- **Exceptions:** 66 rows across 12 `issue_type`s (with 22 UTC-gap Razorpay payments automatically backfilled from webhooks and settlements).

## Replay Webhooks

```bash
python data/webhook_emitter.py --url <live-url>/webhooks/payments --secret <WEBHOOK_SECRET>
```

The receiver verifies `X-Signature` (`HMAC-SHA256` over raw request bytes), enforces `event_id` idempotency, rejects forged signatures with `401`, and guards against out-of-order downgrades (`captured` / `processed` are terminal).

## Tests

```bash
pytest -v
```

50+ tests pass across Modules 1–6 (schema/Alembic, normalizers/loaders, matchers/rules/tie-out/export, HMAC webhooks/replay, API/pages, Resend digest).

## Limitations

See [BUILD_LOG.md](BUILD_LOG.md) for known limitations, timezone findings, and engineering decisions.

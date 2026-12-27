
---

## 2. Project 02 — `payment-reconciliation` README


```markdown
# Payment Reconciliation

Deterministic reconciliation of monthly e-commerce payments across Razorpay, Cashfree, and COD — with HMAC-verified webhooks and a rupee-level totals tie-out.  
Track 02 submission for the Discover Pilgrim AI Intern Take-Home Challenge.

- **Live app:**  https://payment-reconciliation-hxeg.onrender.com
- **Required output:** [`output/exceptions.csv`](output/exceptions.csv) — 66 rows, 12 issue types, ₹0.00 unexplained delta
- **Build log:** [`BUILD_LOG.md`](BUILD_LOG.md) — problem, mermaid architecture diagram, decisions, edge cases, limitations, running cost

---

## What it does

An online beauty brand takes ~5,000 orders a month across two payment gateways and COD. Money arrives in three messy streams: gateway settlement batches (after fees/GST/refunds/chargebacks), COD courier remittances (~10 days, sometimes short or missing), and gateway webhooks. Today finance reconciles month-end in spreadsheets; problems surface weeks late or never.

This app answers, at any time:

1. **How much should have come in, how much did, what's in transit** — tie-out waterfall to the rupee on November 2026 IST (cutoff 2026-12-09).
2. **Every exception, prioritised** — 12 issue types, with `issue_type`, `order_id`, `payment_id`, `amount`, and a plain-English `explanation`.
3. **Real-time webhooks, safely** — HMAC-SHA256 verified over raw bytes, `event_id` idempotent, monotonic state (captured/processed never downgraded).

On the supplied dataset: **₹5,480,521.05** gross expected → **₹5,084,720.13** net bank received → **₹0.00 unexplained delta**. 66 exceptions across 12 issue types, 22 UTC-gap payments backfilled.

---

## Stack

- **FastAPI + Jinja2/HTMX** — single Python service
- **Supabase PostgreSQL** (Session Pooler) — 10 tables via SQLAlchemy 2.x + Alembic
- **Deterministic Python rule engine** — no LLM; every exception explainable
- **Resend** email digest (mocked in tests)
- **Render** deployment (Python 3.12.10 pinned via `.python-version` / `PYTHON_VERSION`)

---

## Required output — `output/exceptions.csv`

Header exactly: `issue_type,order_id,payment_id,amount,explanation`  
66 rows across 12 issue types, `amount` positive rupees with 2 decimals, deterministic sort, one plain-English sentence per explanation.

| `issue_type` | Count |
|---|---:|
| `DUPLICATE_PAYMENT` | 8 |
| `ORDER_MARKED_PAID_BUT_FAILED` | 5 |
| `SETTLEMENT_MISSING_IN_BANK` | 1 |
| `SETTLEMENT_AMOUNT_SHORT` | 1 |
| `AMOUNT_MISMATCH` | 5 |
| `CHARGEBACK_LOST` | 4 |
| `CHARGEBACK_OPEN` | 1 |
| `COD_REMITTANCE_MISSING` | 10 |
| `COD_REMITTANCE_SHORT` | 5 |
| `PAYMENT_NOT_SETTLED` | 7 |
| `REFUND_FAILED` | 4 |
| `ORPHAN_PAYMENT` | 15 |

Totals waterfall (₹):
Gross Expected Sales 5,480,521.05

Gateway Fees & GST 85,685.56

Settled Refunds 32,234.23

Chargeback Adjustments 3,421.00

In Transit (T+2 / T+10) 185,327.35

Explained Exceptions 89,132.78
= Net Bank Received 5,084,720.13
Unexplained Delta 0.00


---

## Try it live

- **Dashboard:** https://payment-reconciliation-hxeg.onrender.com/
- **Totals tie-out JSON:** https://payment-reconciliation-hxeg.onrender.com/api/totals
- **Exceptions table:** https://payment-reconciliation-hxeg.onrender.com/exceptions
- **Order trace example:** https://payment-reconciliation-hxeg.onrender.com/orders/PG100578
- **Webhook log:** https://payment-reconciliation-hxeg.onrender.com/webhooks
- **CSV download:** https://payment-reconciliation-hxeg.onrender.com/api/exceptions/export
- **Upload / reconcile console:** https://payment-reconciliation-hxeg.onrender.com/uploads

Webhook replay:

```bash
python data/webhook_emitter.py \
  --url https://payment-reconciliation-hxeg.onrender.com/webhooks/payments \
  --secret <WEBHOOK_SECRET>

  python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# create .env locally (see .env.example); never commit .env
python -m alembic upgrade head
python scripts\reconcile.py
uvicorn app.main:app --reload --port 8000

.venv\Scripts\python -m pytest tests\ -q

# Build Log — Payment Reconciliation

## Problem Statement & Users

An online beauty brand processes ~5,000 orders/month across Razorpay, Cashfree, and Cash on Delivery (COD). Gateways settle 1–2 days later after deducting fees, GST on fees, refunds, and chargebacks. COD couriers remit within 10 days of delivery (sometimes short). Refunds fail, customers double-pay, and webhooks arrive out of order or duplicated.

**Who it's for:** The finance team, replacing manual month-end spreadsheet reconciliation with a deterministic system that proves **every order was paid, every rupee reached the bank, and every refund reached the customer**.

## Architecture

```
Store Orders CSV       ──┐
Razorpay Payments CSV  ──┤
Cashfree Payments CSV  ──┤
Refunds CSV            ──┤
Chargebacks CSV        ──┼──▶ loaders.py ──▶ normalizers.py ──▶ matchers.py ──▶ rules.py ──▶ totals.py ──▶ export.py ──▶ output/exceptions.csv
Razorpay Settlements   ──┤                      (paise/UTC)       (joins +         (taxonomy)   (tie-out)     (CSV)
Cashfree Settlements   ──┤                                         backfill)
COD Remittances CSV    ──┤
Bank Statement CSV     ──┘

Gateway Webhooks ──▶ POST /webhooks/payments (HMAC raw-body verify) ──▶ webhook_events (PK idempotency)
                                                                     └──▶ gateway_payments / refunds (monotonic updates)

FastAPI App ──▶ Jinja2/HTMX Dashboard (/, /exceptions, /uploads, /webhooks, /orders/{id})
            ──▶ JSON API (/api/totals, /api/exceptions, /api/exceptions/export, /api/ingest/csv, /api/reconcile/run, /api/alerts/digest)
            ──▶ Resend Email Digest (httpx client, retry 5xx/network only)
```

## Key Decisions

1. **`BIGINT` paise for all money (never float):** All rupee strings convert via `Decimal` with `ROUND_HALF_UP` at ingestion. Webhook amounts are in rupees for both gateways and convert via `Decimal(str(amount)) * 100`.
2. **UTC instants, IST business day:** Timestamps stored as `TIMESTAMPTZ` (UTC); business dates derived in IST (`UTC+5:30`). November 2026 means `2026-11-01 00:00:00+05:30` to `2026-11-30 23:59:59+05:30` with settlement/bank cutoff `2026-12-09`.
3. **Deterministic engine (no LLM):** Pure Python rules, repeatable across months.
4. **UTC-gap backfill:** Razorpay's CSV export is filtered by UTC month, omitting 22 payments from `2026-11-01 00:00–05:30 IST`. `matchers.py` backfills them from `webhook_events.jsonl` and `razorpay_settlements.csv` (`source='webhook'` / `'settlement_backfill'`).
5. **Webhook security & idempotency:** Verify `X-Signature` with `hmac.compare_digest` over raw request bytes before JSON parsing; return `401` on invalid; insert `webhook_events` by `event_id` PRIMARY KEY; monotonic state machine never downgrades `captured → failed` or `processed → failed`.
6. **Net-bank-cash waterfall tie-out:**
   `Gross Expected = Net Bank Received + Fees & GST + Settled Refunds + Chargebacks + In Transit + Explained Exceptions` (`₹0.00` unexplained delta).
7. **No hardcoded IDs in `app/`:** All rules discover dynamically from data.

## Edge Cases Handled & Self-Found

- **60 replacement orders (`payment_method='none'`, `total=0.00`):** Excluded from expected denominator and not flagged.
- **15 orphan Razorpay payments (`ORPHAN_PAYMENT`):** Flagged in `exceptions.csv`; excluded from November expected sales and accounted for as extra inflows in the waterfall.
- **22 UTC-gap backfilled payments; 5 real unpaid orders (`ORDER_MARKED_PAID_BUT_FAILED`):** Store shows paid, only failed payment attempts exist.
- **1 missing UTR (`SETTLEMENT_MISSING_IN_BANK`):** `UTR231010945975` (₹79,720.43).
- **4 net-negative refund/adjustment settlement batches:** Properly matched via `credit_paise != 0` in `matchers.py` (prevented 4 false positives).
- **1 short bank credit (`SETTLEMENT_AMOUNT_SHORT`):** `UTR919520984634` (₹250.00 short).
- **4 failed refunds (`REFUND_FAILED`):** Store still shows `financial_status=refunded`; no settlement deduction found.
- **Chargebacks:** 4 lost (`CHARGEBACK_LOST` — 2 deducted, 2 post-cutoff Dec 19 / Dec 22), 1 open (`CHARGEBACK_OPEN`), 1 won with no deduction (ignored cleanly).
- **8 duplicate payments (`DUPLICATE_PAYMENT`)** and **5 underpayments (`AMOUNT_MISMATCH`, ₹50–₹200)**.
- **7 unsettled captured payments (`PAYMENT_NOT_SETTLED`, 12–37 days vs T+2 SLA).**
- **COD:** 5 short (`COD_REMITTANCE_SHORT`), 10 missing past T+10 (`COD_REMITTANCE_MISSING`), 163 within T+10 (`in_transit`).
- **Bank IMPS debits:** 7 `IMPS/COURIER CHARGES` debits cleanly classified as `other` (not COD remittances).
- **Webhooks:** Forged signature rejected (`401`); duplicates return `200 duplicate`; out-of-order returns `200 ignored_out_of_order`.

## What Didn't Work / Corrections

- **Net-negative settlement batches:** Initial `credit_paise > 0` filter flagged 4 refund-only batches as missing in bank. Fixed to `credit_paise != 0`.
- **`COD_REMITTANCE_LATE` naive UTC day-diff check:** Comparing `remittance_date - delivered_at.date()` (UTC) flagged 51 orders as 11 days late. Inspecting IST timestamps showed all 51 were delivered between `00:00–05:30 IST` and remitted at exactly **10 days IST** (`diff_ist` distribution is strictly 5–10 days, 0 rows > 10). Kept `ist_date_of()` and added a regression test.

## Known Limitations

- Single-tenant dashboard has no login/RBAC; `/webhooks/payments` is protected by HMAC-SHA256 only.
- Test coverage % is not measured (`pytest-cov` not installed); 50+ tests assert exact behavior.
- Bank narration matcher handles `NEFT/<UTR>/...` and `IMPS/<ref>/...` patterns only; unrelated business lines are intentionally excluded.
- Multi-month support: loaders accept any month and T+2/T+10 SLAs are configurable, though new months should be re-verified.
- No automated cron scheduling; reconciliation and digest sends are triggered via CLI or API.

## Running Cost

**₹0/month** — Render free tier, Supabase free tier, Resend free tier, zero LLM usage.

## Required Output

`output/exceptions.csv` — **66 rows**, exact 5 columns (`issue_type,order_id,payment_id,amount,explanation`), **12 issue types**, **₹0.00 unexplained delta** on **₹5,480,521.05** gross expected sales.

## Testing Summary

All tests run via `pytest -v` (50+ passing across Modules 1–6: schema/Alembic, normalizers/loaders, matchers/rules/totals/export, HMAC webhooks & replay, API & Jinja2 pages, Resend digest).

## Submission & Reviewer Access

- **Repo:** https://github.com/hariharanml/payment-reconciliation
- **Live URL:** `<add Render URL after deploy>`
- **Dashboard:** Open directly (no login required)
- **Webhook replay:** `python data/webhook_emitter.py --url <live-url>/webhooks/payments --secret <WEBHOOK_SECRET>`
- **Output CSV:** `output/exceptions.csv`

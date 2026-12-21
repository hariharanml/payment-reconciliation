# BUILD_LOG — Payment Reconciliation

**Project:** Discover Pilgrim AI Intern Take-Home Challenge — Track 02 ("Payment reconciliation")  
**Repo:** https://github.com/hariharanml/payment-reconciliation  
**Live URL:** https://payment-reconciliation-hxeg.onrender.com  
**Reconciles:** November 2026 (IST), cutoff 2026-12-09

---

## 1. Problem Statement & Target User

An online beauty brand takes ~5,000 orders a month. Customers pay via two gateways (Razorpay, Cashfree) or cash on delivery (COD). Money arrives in three messy streams: gateway settlement batches after fees/GST/refunds/chargebacks, COD courier remittances within ~10 days (sometimes short or missing), and gateway webhooks in real time. Today finance reconciles month-end in spreadsheets; problems surface weeks late or never.

**Primary User:** Finance / Revenue Operations team. They need to answer, at any time:
- How much money should have come in, how much did, and how much is still in transit.
- A prioritised list of every exception: what's wrong, which order or payment, how much money is at stake, and why the system thinks so.
- The same answers next month when new files arrive, without rewriting code.

---

## 2. Architecture & Data Flow

The system has **three separate entry paths** that converge on Supabase:
1. Batch CSV ingestion for historical/store, gateway, settlement, COD and bank data.
2. Real-time webhook ingestion for payment/refund state changes.
3. Finance-user/API actions for reconciliation, viewing results and sending the digest.

The webhook path **updates the database; it does not automatically start a reconciliation run**. Its updates are picked up by the next explicit `POST /api/reconcile/run` (or the reconcile action in `/uploads`).

```mermaid
flowchart TB
    %% External inputs and users
    subgraph EXT["External inputs and actors"]
        CSV["Nine CSV files<br/>Orders · gateway payments · refunds<br/>chargebacks · settlements · COD · bank"]
        GATEWAYS["Razorpay / Cashfree<br/>webhook events"]
        FINANCE["Finance / RevOps user"]
        RESEND["Resend email service"]
    end

    %% Application layer
    subgraph APP["FastAPI application"]
        subgraph CSVFLOW["A. Batch CSV ingestion"]
            UPLOAD["POST /api/ingest/csv<br/>or upload via /uploads"]
            NORMALIZE["Loaders + normalizers<br/>parse, validate, normalize dates<br/>convert amounts to integer paise"]
        end

        subgraph WEBHOOKFLOW["B. Real-time webhook ingestion"]
            RECEIVER["POST /webhooks/payments"]
            VERIFY{"HMAC-SHA256<br/>signature valid?"}
            REJECT["Reject with HTTP 401<br/>no state mutation"]
            IDEMPOTENCY["event_id idempotency<br/>+ monotonic state guards"]
            WEBHOOKWRITE["Write verified event<br/>and update payment/refund state"]
        end

        subgraph RECON["C. Reconciliation run"]
            TRIGGER["POST /api/reconcile/run<br/>or Run Reconcile in /uploads"]
            MATCH["Matchers<br/>link orders, payments, settlements,<br/>COD remittances, refunds and bank credits"]
            RULES["Deterministic rule engine<br/>classify 12 exception types"]
            TOTALS["Totals tie-out<br/>calculate unexplained delta"]
            EXPORT["Persist exceptions<br/>+ generate output/exceptions.csv"]
        end

        subgraph PRESENT["D. User-facing and notification layer"]
            UI["FastAPI + Jinja2 / HTMX"]
            READ["Dashboard, exceptions, order trace,<br/>webhook log and JSON/CSV API endpoints"]
            DIGEST["POST /api/alerts/digest<br/>build HTML/text digest from totals<br/>and exception counts"]
        end
    end

    %% Persistent data layer
    DB[("Supabase PostgreSQL<br/>10 tables: orders, payments, refunds,<br/>chargebacks, settlements, COD,<br/>bank transactions, webhook events,<br/>exceptions and related records")]

    %% Batch path
    CSV --> UPLOAD --> NORMALIZE -->|"idempotent upserts"| DB

    %% Webhook path
    GATEWAYS --> RECEIVER --> VERIFY
    VERIFY -->|"No"| REJECT
    VERIFY -->|"Yes"| IDEMPOTENCY --> WEBHOOKWRITE
    WEBHOOKWRITE -->|"webhook_events + gateway_payments + refunds"| DB

    %% Reconciliation path
    FINANCE --> UI
    UI -->|"upload / reconcile actions"| UPLOAD
    UI -->|"explicit run request"| TRIGGER
    TRIGGER -->|"read persisted records"| MATCH
    DB -->|"source records, including verified webhook updates"| MATCH
    MATCH --> RULES --> TOTALS --> EXPORT
    EXPORT -->|"persist exception rows"| DB
    EXPORT -->|"CSV artifact"| EXCEPTIONSFILE["output/exceptions.csv"]

    %% Read/query path
    DB --> READ
    READ --> UI
    FINANCE -->|"view results"| UI

    %% Email digest path
    UI -->|"request digest"| DIGEST
    DB -->|"latest tie-out + exception counts"| DIGEST
    DIGEST -->|"HTTPS POST /emails"| RESEND
    RESEND -->|"email delivery"| FINANCE

```

### How to read the architecture

- **Batch path:** the nine CSVs are submitted through `/uploads` or `POST /api/ingest/csv`. Loaders and normalizers validate the source formats, convert money to BIGINT paise, and upsert records into Supabase.
- **Webhook path:** gateway events enter `POST /webhooks/payments`. The receiver verifies the signature against the raw request body. Invalid signatures are rejected; valid events pass idempotency and monotonic-state checks before updating `webhook_events`, `gateway_payments` and `refunds`.
- **Reconciliation path:** a finance user explicitly starts a run through `/uploads` or `POST /api/reconcile/run`. Matchers read the persisted records, the rule engine classifies exceptions, and the totals module performs the tie-out. Results are persisted and `output/exceptions.csv` is generated.
- **Read path:** the dashboard and GET/API endpoints read the persisted reconciliation results and transaction records from Supabase.
- **Email path:** `POST /api/alerts/digest` builds the digest from the latest tie-out and exception counts, then sends it through Resend. This is a notification path, not part of transaction matching.

### Main database tables

`store_orders` · `gateway_payments` · `refunds` · `chargebacks` · `settlements` · `settlement_items` · `cod_remittances` · `bank_transactions` · `webhook_events` · `exceptions`

### Main user-facing routes

| Route | Purpose |
|---|---|
| `GET /` | Dashboard: waterfall + exception counts |
| `GET /exceptions` (+ `/partial`) | Filterable, paginated exceptions |
| `GET /uploads` | CSV upload and reconcile controls |
| `GET /webhooks` | Webhook event log |
| `GET /orders/{order_id}` | Order → payment → settlement → bank trace |
| `GET /api/totals` | Tie-out JSON (paise + INR) |
| `GET /api/exceptions` | Paginated exception JSON |
| `GET /api/exceptions/export` | CSV download |
| `POST /api/ingest/csv` | Idempotent CSV ingestion into Supabase |
| `POST /api/reconcile/run` | Run matchers, rules and totals; persist exceptions |
| `POST /api/alerts/digest` | Generate and send the Resend exception digest |

---

## 3. Key Decisions

- **All money stored as BIGINT paise.** Never float. Decimal `ROUND_HALF_UP` only at CSV/webhook ingestion. Eliminates rounding drift across the waterfall.
- **TIMESTAMPTZ (UTC) for instants, DATE (IST) for business day.** The "month" is IST: `2026-11-01 00:00:00+05:30` → `2026-11-30 23:59:59+05:30`. Settlement/COD SLA days computed on IST dates — naive UTC `.date()` would have produced 51 false `COD_REMITTANCE_LATE` rows (see §5).
- **Deterministic reconciliation engine, no LLM.** Finance needs rules it can audit and explain. Every exception has an `explanation` sentence and an `issue_type`.
- **Backfill UTC-gap Razorpay payments from webhooks + settlement reports.** Razorpay export is UTC-filtered; 22 IST-Nov-1 orders fall outside it but appear in `webhook_events.jsonl` and `razorpay_settlements.csv`. Backfilled so they aren't falsely flagged `PAYMENT_NOT_RECEIVED`.
- **Webhook receiver: HMAC-SHA256 over raw bytes before JSON parse** (`hmac.compare_digest`). Invalid/missing → `401`, no state mutation. `event_id` PK idempotency (ON CONFLICT DO NOTHING). Monotonic state: `captured`/`processed` are terminal; late failed events never downgrade. Webhook amounts are in **rupees** for both gateways — converted via Decimal to paise.
- **Totals tie-out waterfall:** Gross Expected = Net Bank Received + Gateway Fees & GST + Settled Refunds + Chargeback Adjustments + In Transit + Explained Exceptions. `unexplained_delta_paise` must be **0**; verified `0.00` on ₹5,480,521.05 gross expected.
- **No hardcoded order/payment IDs in `app/`.** All rules discover from data. Tests may assert known aggregate totals; those constants live only in `tests/`.

---

## 4. Edge Cases Handled & Self-Found

| Case | Handling |
|---|---|
| 60 replacement orders (`payment_method=none`, `total=0.00`) | Excluded from expected denominator; not flagged |
| 15 orphan Razorpay payments (orders not in Nov store_orders) | Flagged `ORPHAN_PAYMENT`; excluded from Nov expected; included in CSV for audit |
| 22 UTC-gap Razorpay payments (Nov 1 00:00–05:30 IST) | Backfilled from webhooks + settlements; not flagged |
| 5 prepaid orders `financial_status=paid` with only failed attempts | `ORDER_MARKED_PAID_BUT_FAILED` |
| Missing UTR `UTR231010945975` (₹79,720.43) | `SETTLEMENT_MISSING_IN_BANK` |
| Short credit `UTR919520984634` (₹250.00 diff) | `SETTLEMENT_AMOUNT_SHORT` |
| 4 failed refunds where store still says `refunded` | `REFUND_FAILED` |
| 4 lost chargebacks (2 deducted in settlement, 2 post-cutoff Dec 19/Dec 22) | `CHARGEBACK_LOST`; 1 open → `CHARGEBACK_OPEN` |
| 8 duplicate payments (same gateway) | `DUPLICATE_PAYMENT` |
| 5 underpayments (₹50–₹200 short vs order total) | `AMOUNT_MISMATCH` |
| 7 captured payments unsettled past T+2 (12–37 days) | `PAYMENT_NOT_SETTLED` |
| 5 COD short remittances | `COD_REMITTANCE_SHORT` |
| 10 delivered COD orders missing remittance past T+10 (163 within T+10 → in-transit) | `COD_REMITTANCE_MISSING` |
| COD_REMITTANCE_LATE boundary | Naive UTC day-diff gave 51 false positives. IST day-diff distribution = 0 rows > 10 days (max 10). Rule uses `ist_date_of()`; 0 false positives. |
| Won chargeback with no settlement deduction | Not flagged |
| Failed retry attempts where customer succeeded | Not flagged |
| Unrelated business NEFT/RTGS/ACH bank lines | Not flagged |
| Payments/COD within T+2 / T+10 window | In-transit, not exception |

---

## 5. What Didn't Work / AI Corrections

- **COD_REMITTANCE_LATE false positives (51):** Naive UTC `.date()` day-diff reported 51 late COD remittances. IST-aware day-diff showed 0 rows > 10 days (max 10 days). Rule corrected to `ist_date_of()`, boundary test added (`test_cod_remittance_late_uses_ist_date_not_utc`).
- **Webhook events initially flagged `orphan`:** First replay marked all `webhook_events` as `process_status=orphan` because the CSVs had only been loaded into local SQLite (not Supabase) — the live receiver correctly couldn't find `store_orders`. Fix: ingested all 9 CSVs into Supabase via `/uploads` (idempotent upserts), ran `POST /api/reconcile/run` on Supabase, then replayed the emitter — events now resolve against the populated `store_orders`. Historical orphan rows remain in `webhook_events` as an honest record of the earlier state.
- **`POST /api/ingest/csv` timeout on 9-file batch upload:** Render free tier request timeout (~60s) rolled over on a 9-file multipart request. Fixed by uploading one CSV at a time; each completes in a few seconds and is idempotent (upsert by natural key).
- **`/api/totals` returning expected values with empty `store_orders`:** caught during verification — reconciliation numbers tied out but Supabase tables were empty; led to the CSV ingest fix above.

---

## 6. Known Limitations

- **Dashboard has no login** — single-tenant, open `/`, `/exceptions`, `/uploads`, `/webhooks`. Webhook endpoint is HMAC-protected. Deliberate for the reviewer workflow; multi-tenant auth is a future addition.
- **Test coverage % not measured** — `pytest-cov` not installed; 54 pytest tests (Modules 1–6) with explicit behavioral assertions.
- **Bank statement matcher** handles `NEFT/UTR...` and `IMPS/<ref>/...` narration patterns only; other bank business lines are correctly excluded from exceptions. New bank formats would need new extractor regexes.
- **Multi-month support** — loaders accept any month; T+2/T+10 SLA days and cutoff date are configurable in `app/config.py`. Re-verification for a different month needs a fixture re-run.
- **No automated scheduling** — reconciliation is triggered via `POST /api/reconcile/run` or `/uploads`. A monthly cron is the next step.
- **Resend digest** — implemented and tested with mocked transport; live delivery not verified to a real inbox beyond the sandbox `onboarding@resend.dev` sender.

---

## 7. Running Cost Estimate

| Component | Tier / Mode | Monthly cost |
|---|---|---:|
| Web Hosting (Render) | Free Web Service | ₹0 |
| Database (Supabase Postgres, Session Pooler) | Free tier | ₹0 |
| Email (Resend) | Free tier | ₹0 |
| LLM API | None — deterministic rules | ₹0 |
| **Total** | | **~₹0 / month** |

---

## 8. Required Output Files

- **`output/exceptions.csv`** — 66 rows across 12 issue types; columns exactly `issue_type,order_id,payment_id,amount,explanation`; `amount` positive rupees with 2 decimals; deterministic sort (severity, issue_type, order_id, payment_id); one plain-English sentence per explanation. Generated by `scripts/reconcile.py` and by `POST /api/reconcile/run`.
- **`BUILD_LOG.md`** — this document.
- **`README.md`** — quick start, endpoints, webhook replay command.

---

## 9. Testing Summary

**54 pytest tests passing** (Modules 1–6):

- **M1 — Skeleton:** `/health`, all 10 tables created, Alembic upgrade/downgrade round-trip, database URL normalization (Session Pooler), constraint checks.
- **M2 — Loaders + normalizers:** paise/rupee edge cases (`"363.10"`, `"1,199.00"`, `"-1438.40"`, `"799.2"` webhook), IST↔UTC boundary at `2026-11-01T00:00:00+05:30`, Unix UTC, DD-MM-YYYY HH:MM:SS IST, DD/MM/YYYY, DD-Mon-YYYY, NEFT/UTR + IMPS extraction, `bank_row_hash` uniqueness, BOM/CRLF/blank-line handling, missing-header errors, int paise assertions on all 9 real CSVs.
- **M3 — Matchers + rules + totals + export:** UTC-gap backfill test, synthetic taxonomy coverage (one positive and one negative per issue type), non-exceptions produce nothing (replacements, won chargeback, within SLA, unrelated bank line), negative-net settlement batch matches bank, **real-dataset tie-out to zero unexplained delta and CSV contract validation**.
- **M4 — Webhook receiver:** HMAC valid → 200 + state; bad/missing sig → 401 + no mutation; duplicate event_id → 200 idempotent; out-of-order monotonic guards (payment + refund); forged event 401 in replay; full replay mirroring `data/webhook_emitter.py`.
- **M5 — API + UI + ingest:** dashboard tie-out rendering (`5480521.05`, `TIED OUT`), `/api/totals` (`expected_paise == 548052105`, `unexplained_delta_paise == 0`), `/api/exceptions` filter + pagination (`total == 66`, `AMOUNT_MISMATCH == 5`), `/api/exceptions/export` exact 5-column header (67 lines incl header), `/api/ingest/csv` idempotent upsert + 422 on empty/bad-header, `/api/reconcile/run` DB persistence with fingerprint uniqueness, `PATCH /api/exceptions/{id}`, `/exceptions` + `/exceptions/partial` + `/uploads` + `/webhooks` + `/orders/PG100578` render, 404 on unknown order.
- **M6 — Resend digest + deployment:** `.python-version` file check, Resend 200 / 5xx retry / timeout retry / 4xx no-retry / missing key no-crash, digest HTML + text rendering, `POST /api/alerts/digest` mocked send and missing-key path.

---

## 10. Submission & Reviewer Access

- **Live URL:** https://payment-reconciliation-hxeg.onrender.com
- **Repo:** https://github.com/hariharanml/payment-reconciliation
- **Dashboard:** open (no login) — `/`, `/exceptions`, `/uploads`, `/webhooks`, `/orders/{order_id}`
- **API:** `/api/totals`, `/api/exceptions`, `/api/exceptions/export`, `/api/ingest/csv`, `/api/reconcile/run`, `/api/alerts/digest`
- **Webhook endpoint:** `POST /webhooks/payments` — HMAC-SHA256 (`X-Signature`, `X-Event-Id`) verified with `WEBHOOK_SECRET` env var. Reviewer can replay with:
  ```
  python data/webhook_emitter.py --url https://payment-reconciliation-hxeg.onrender.com/webhooks/payments --secret <WEBHOOK_SECRET>
  ```
- **Required output:** `output/exceptions.csv` in repo root (git-committed) — 66 rows, 12 issue types, ₹0.00 unexplained delta on ₹5,480,521.05 gross expected.
- **Pre-loaded data:** all 9 CSVs ingested into Supabase via `/uploads` (5,000 store orders, 2,506 Razorpay payments, 1,041 Cashfree payments, 48 refunds, 6 chargebacks, 2,409 Razorpay settlement items, 994 Cashfree settlement items, 1,413 COD remittances, 227 bank transactions). Reconciliation run `run_2026-12-09_64494f85` persisted 66 exceptions to the `exceptions` table.
- **Recording:** 3–5 minute walkthrough — dashboard tie-out → `/api/totals` → `/exceptions` filters → `/orders/PG100578` trace → `/webhooks` → `/api/exceptions/export` CSV → limitations.
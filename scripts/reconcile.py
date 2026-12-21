#!/usr/bin/env python3
"""Run deterministic reconciliation across all data files and export output/exceptions.csv."""
from __future__ import annotations

import argparse
import sys
import uuid
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.engine.export import export_exceptions_csv  # noqa: E402
from app.engine.loaders import (  # noqa: E402
    load_bank_statement,
    load_cashfree_payments,
    load_cashfree_settlements,
    load_chargebacks,
    load_cod_remittances,
    load_razorpay_payments,
    load_razorpay_settlements,
    load_refunds,
    load_store_orders,
    load_webhook_events_jsonl,
)
from app.engine.matchers import build_match_context  # noqa: E402
from app.engine.rules import evaluate_rules  # noqa: E402
from app.engine.totals import compute_totals  # noqa: E402


def run_reconciliation(
    data_dir: Path,
    output_csv: Path,
    cutoff_date: date,
    persist_db: bool = False,
):
    orders = load_store_orders(data_dir / "store_orders.csv")
    rzp_pay = load_razorpay_payments(data_dir / "razorpay_payments.csv")
    cf_pay = load_cashfree_payments(data_dir / "cashfree_payments.csv")
    refunds = load_refunds(data_dir / "refunds.csv")
    chargebacks = load_chargebacks(data_dir / "chargebacks.csv")
    rzp_setl = load_razorpay_settlements(data_dir / "razorpay_settlements.csv")
    cf_setl = load_cashfree_settlements(data_dir / "cashfree_settlements.csv")
    cod_rem = load_cod_remittances(data_dir / "cod_remittances.csv")
    bank = load_bank_statement(data_dir / "bank_statement.csv")
    wh_path = data_dir / "webhook_events.jsonl"
    webhooks = load_webhook_events_jsonl(wh_path) if wh_path.exists() else []

    ctx = build_match_context(
        orders=orders,
        razorpay_payments=rzp_pay,
        cashfree_payments=cf_pay,
        refunds=refunds,
        chargebacks=chargebacks,
        razorpay_settlements=rzp_setl,
        cashfree_settlements=cf_setl,
        cod_remittances=cod_rem,
        bank_transactions=bank,
        webhook_events=webhooks,
        cutoff_date=cutoff_date,
    )
    exceptions = evaluate_rules(ctx)
    totals = compute_totals(ctx)
    row_count = export_exceptions_csv(exceptions, output_csv)

    if persist_db:
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        from app.db import SessionLocal
        from app.models import ReconciliationException

        run_id = f"run_{cutoff_date.isoformat()}_{uuid.uuid4().hex[:8]}"
        with SessionLocal() as db:
            for rec in exceptions:
                obj = ReconciliationException(
                    run_id=run_id,
                    issue_type=rec.issue_type,
                    severity=rec.severity,
                    order_id=rec.order_id,
                    payment_id=rec.payment_id,
                    amount_paise=rec.amount_paise,
                    explanation=rec.explanation,
                    status="open",
                    fingerprint=rec.fingerprint(run_id),
                )
                db.add(obj)
            db.commit()

    return ctx, exceptions, totals, row_count


def main() -> None:
    parser = argparse.ArgumentParser(description="Run payment reconciliation engine.")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--output", type=Path, default=ROOT / "output" / "exceptions.csv")
    parser.add_argument("--cutoff", type=date.fromisoformat, default=date(2026, 12, 9))
    parser.add_argument("--persist-db", action="store_true")
    args = parser.parse_args()

    ctx, exceptions, totals, row_count = run_reconciliation(
        data_dir=args.data_dir,
        output_csv=args.output,
        cutoff_date=args.cutoff,
        persist_db=args.persist_db,
    )

    print("=== WATERFALL TIE-OUT (INR) ===")
    print(f"  Gross Expected Sales      : {totals['expected_inr']:>12s}  ({totals['expected_paise']} paise)")
    print(f"  - Gateway Fees & GST      : {totals['fees_tax_inr']:>12s}  ({totals['fees_tax_paise']} paise)")
    print(f"  - Settled Refunds         : {totals['refunds_inr']:>12s}  ({totals['refunds_paise']} paise)")
    print(f"  - Chargeback Adjustments  : {totals['chargebacks_inr']:>12s}  ({totals['chargebacks_paise']} paise)")
    print(f"  - In Transit (T+2 / T+10) : {totals['in_transit_inr']:>12s}  ({totals['in_transit_paise']} paise)")
    print(f"  - Explained Exceptions    : {totals['explained_exceptions_inr']:>12s}  ({totals['explained_exceptions_paise']} paise)")
    print(f"  = Net Bank Cash Received  : {totals['received_inr']:>12s}  ({totals['received_paise']} paise)")
    print(f"  Unexplained Delta         : {totals['unexplained_delta_inr']:>12s}  ({totals['unexplained_delta_paise']} paise)")

    print(f"\n=== BACKFILL SUMMARY ===")
    print(f"  UTC-gap payments backfilled: {len(ctx.backfilled_payment_ids)}")

    print(f"\n=== EXCEPTIONS ({row_count} rows -> {args.output}) ===")
    counts = Counter(e.issue_type for e in exceptions)
    for issue_type, cnt in sorted(counts.items()):
        print(f"  {issue_type:34s}: {cnt}")


if __name__ == "__main__":
    main()

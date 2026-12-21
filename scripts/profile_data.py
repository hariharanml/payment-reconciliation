#!/usr/bin/env python3
"""Read-only data profiler using app.engine loaders and normalizers (no DB access)."""
from __future__ import annotations

import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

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
)
from app.engine.normalizers import IST, from_paise  # noqa: E402


def main() -> None:
    data_dir = ROOT / "data"

    orders = load_store_orders(data_dir / "store_orders.csv")
    rzp_pay = load_razorpay_payments(data_dir / "razorpay_payments.csv")
    cf_pay = load_cashfree_payments(data_dir / "cashfree_payments.csv")
    refunds = load_refunds(data_dir / "refunds.csv")
    chargebacks = load_chargebacks(data_dir / "chargebacks.csv")
    rzp_setl = load_razorpay_settlements(data_dir / "razorpay_settlements.csv")
    cf_setl = load_cashfree_settlements(data_dir / "cashfree_settlements.csv")
    cod_rem = load_cod_remittances(data_dir / "cod_remittances.csv")
    bank = load_bank_statement(data_dir / "bank_statement.csv")

    print("=== ROW COUNTS ===")
    for name, rows in [
        ("store_orders", orders),
        ("razorpay_payments", rzp_pay),
        ("cashfree_payments", cf_pay),
        ("refunds", refunds),
        ("chargebacks", chargebacks),
        ("razorpay_settlements", rzp_setl),
        ("cashfree_settlements", cf_setl),
        ("cod_remittances", cod_rem),
        ("bank_statement", bank),
    ]:
        print(f"  {name:24s}: {len(rows)}")

    expected_paise = sum(o["total_paise"] for o in orders)
    prepaid_paise = sum(o["total_paise"] for o in orders if o["payment_method"] == "prepaid")
    cod_paise = sum(o["total_paise"] for o in orders if o["payment_method"] == "cod")
    math_errors = sum(1 for o in orders if not o["math_ok"])
    print("\n=== GROSS EXPECTED ===")
    print(f"  Total expected          : {expected_paise} paise (INR {from_paise(expected_paise)})")
    print(f"  Prepaid expected        : {prepaid_paise} paise (INR {from_paise(prepaid_paise)})")
    print(f"  COD expected            : {cod_paise} paise (INR {from_paise(cod_paise)})")
    print(f"  Order math mismatches   : {math_errors}")

    # Captured payments indexed by order_id
    all_payments = rzp_pay + cf_pay
    captured_by_order: dict[str, list[dict]] = defaultdict(list)
    for p in all_payments:
        if p["status"] == "captured" and p["order_id"]:
            captured_by_order[p["order_id"]].append(p)

    order_ids = {o["order_id"] for o in orders}
    orphan_payments = [p for p in all_payments if p["status"] == "captured" and p["order_id"] not in order_ids]

    prepaid_no_cap = [
        o for o in orders if o["payment_method"] == "prepaid" and not captured_by_order.get(o["order_id"])
    ]
    utc_gap_boundary = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
    utc_gap_orders = [
        o
        for o in prepaid_no_cap
        if o["gateway"] == "razorpay" and o["created_at"] < utc_gap_boundary
    ]
    dup_orders = {oid: ps for oid, ps in captured_by_order.items() if oid in order_ids and len(ps) > 1}
    dup_payment_ids = [pid for pid, cnt in Counter(p["payment_id"] for p in all_payments).items() if cnt > 1]

    print("\n=== EARLY TRAP READS (ORDERS & PAYMENTS) ===")
    print(f"  Prepaid orders with no captured payment (CSV) : {len(prepaid_no_cap)}")
    print(f"    of which Nov 1 00:00-05:30 IST (UTC gap)    : {len(utc_gap_orders)}")
    print(f"  Orphan captured payments (order not in store) : {len(orphan_payments)}")
    print(f"  Orders with >1 captured payment               : {len(dup_orders)}")
    print(f"  Duplicate payment_ids across rows             : {len(dup_payment_ids)}")

    # Settlements vs Bank
    batch_net: dict[str, int] = defaultdict(int)
    for s in rzp_setl + cf_setl:
        batch_net[s["utr"]] += s["amount_paise"] - s["fee_paise"] - s["tax_paise"]

    bank_neft: dict[str, list[int]] = defaultdict(list)
    bank_imps: dict[str, list[int]] = defaultdict(list)
    for b in bank:
        if b["txn_type"] == "neft_settlement" and b["extracted_ref"]:
            bank_neft[b["extracted_ref"]].append(b["credit_paise"])
        elif b["txn_type"] == "imps_cod" and b["extracted_ref"]:
            bank_imps[b["extracted_ref"]].append(b["credit_paise"])

    missing_utrs = [utr for utr in sorted(batch_net) if utr not in bank_neft]
    short_utrs = [
        (utr, batch_net[utr], sum(bank_neft[utr]))
        for utr in sorted(batch_net)
        if utr in bank_neft and sum(bank_neft[utr]) != batch_net[utr]
    ]

    print("\n=== EARLY TRAP READS (SETTLEMENTS & BANK) ===")
    print(f"  Settlement batches (unique UTRs)              : {len(batch_net)}")
    print(f"  Bank NEFT settlement rows                     : {sum(len(v) for v in bank_neft.values())}")
    print(f"  UTRs missing in bank                          : {len(missing_utrs)}")
    for utr in missing_utrs:
        print(f"    - {utr}: INR {from_paise(batch_net[utr])}")
    print(f"  UTRs with amount mismatch vs bank             : {len(short_utrs)}")
    for utr, expected, actual in short_utrs:
        print(f"    - {utr}: settlement INR {from_paise(expected)} vs bank INR {from_paise(actual)} (diff {from_paise(expected - actual)})")

    # COD traps
    cod_short = [c for c in cod_rem if c["remitted_amount_paise"] < c["cod_collected_paise"]]
    cod_refs = {c["remittance_ref"] for c in cod_rem}
    imps_row_count = sum(len(v) for v in bank_imps.values())
    extra_imps_rows = imps_row_count - len(cod_refs)
    cod_order_ids = {c["order_id"] for c in cod_rem}
    cod_no_rem = [o for o in orders if o["payment_method"] == "cod" and o["order_id"] not in cod_order_ids]

    print("\n=== EARLY TRAP READS (COD) ===")
    print(f"  COD short remittances                         : {len(cod_short)}")
    print(f"  COD orders without remittance row             : {len(cod_no_rem)}")
    print(f"  Unique COD remittance_refs                    : {len(cod_refs)}")
    print(f"  Bank IMPS rows                                : {imps_row_count} (extra/dup vs refs: {extra_imps_rows})")

    if utc_gap_orders:
        first_ist = utc_gap_orders[0]["created_at"].astimezone(IST).isoformat()
        print(f"\n  Sample UTC-gap order: {utc_gap_orders[0]['order_id']} created_at IST={first_ist}")


if __name__ == "__main__":
    main()

import csv
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from app.engine.export import CSV_HEADER, export_exceptions_csv, render_exceptions_csv
from app.engine.matchers import build_match_context
from app.engine.rules import SEVERITY_RANK, evaluate_rules
from app.engine.totals import compute_totals
from scripts.reconcile import run_reconciliation

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _order(
    order_id="PG1",
    total=100000,
    pm="prepaid",
    gw="razorpay",
    fs="paid",
    created_at=None,
    delivered_at=None,
    tags=None,
    math_ok=True,
):
    dt = created_at or datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)
    return {
        "order_id": order_id,
        "created_at": dt,
        "created_date_ist": dt.date(),
        "customer_email": "u@example.com",
        "subtotal_paise": total,
        "discount_paise": 0,
        "shipping_paise": 0,
        "total_paise": total,
        "math_ok": math_ok,
        "payment_method": pm,
        "gateway": gw,
        "financial_status": fs,
        "fulfillment_status": "fulfilled",
        "delivery_status": "delivered",
        "delivered_at": delivered_at or dt,
        "tags": tags,
        "source_month": date(2026, 11, 1),
    }


def _pay(pid, oid, amt, gw="razorpay", status="captured", paid_at=None):
    return {
        "gateway": gw,
        "payment_id": pid,
        "order_id": oid,
        "amount_paise": amt,
        "currency": "INR",
        "status": status,
        "method": "upi",
        "fee_paise": 0,
        "tax_paise": 0,
        "paid_at": paid_at or datetime(2026, 11, 5, 10, 1, tzinfo=timezone.utc),
        "source": "csv",
    }


def _setl(sid, utr, entity_id, amt, gw="razorpay", item_type="payment", fee=0, tax=0, settled_on=None):
    return {
        "settlement_id": sid,
        "gateway": gw,
        "item_type": item_type,
        "entity_id": entity_id,
        "amount_paise": amt,
        "fee_paise": fee,
        "tax_paise": tax,
        "settled_on": settled_on or date(2026, 11, 7),
        "utr": utr,
    }


def _bank(txn_date, narration, txn_type, ref, credit=0, debit=0, balance=1000000):
    return {
        "txn_date": txn_date,
        "narration": narration,
        "txn_type": txn_type,
        "extracted_ref": ref,
        "credit_paise": credit,
        "debit_paise": debit,
        "balance_paise": balance,
        "row_hash": f"h-{narration}-{txn_date}-{credit}-{debit}",
    }


def test_matcher_backfills_utc_gap_from_webhook_and_settlement():
    orders = [_order("PG_GAP", 79920, created_at=datetime(2026, 10, 31, 18, 32, tzinfo=timezone.utc))]
    rzp_setl = [_setl("setl_1", "UTR1", "pay_GAP", 79920, fee=1598, tax=288)]
    webhooks = [
        {
            "gateway": "razorpay",
            "event_type": "payment.captured",
            "payment_id": "pay_GAP",
            "order_id": "PG_GAP",
            "refund_id": None,
            "amount_paise": 79920,
            "event_created_at": datetime(2026, 10, 31, 18, 32, tzinfo=timezone.utc),
        }
    ]
    bank = [_bank(date(2026, 11, 2), "NEFT/UTR1/RP", "neft_settlement", "UTR1", credit=78034)]
    ctx = build_match_context(
        orders, [], [], [], [], rzp_setl, [], [], bank, webhooks, cutoff_date=date(2026, 12, 9)
    )
    assert "pay_GAP" in ctx.backfilled_payment_ids
    assert evaluate_rules(ctx) == []
    assert compute_totals(ctx)["unexplained_delta_paise"] == 0


def test_rules_non_exceptions_produce_nothing():
    cutoff = date(2026, 12, 9)
    orders = [
        _order("PG_REPL", 0, pm="none", gw=None, fs="paid", tags="replacement"),
        _order("PG_RETRY", 50000, gw="razorpay", fs="paid"),
        _order("PG_IN_TRANSIT", 40000, gw="razorpay", fs="paid",
               created_at=datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)),
        _order("PG_COD_TRANSIT", 30000, pm="cod", gw=None, fs="pending",
               delivered_at=datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)),
    ]
    rzp_pay = [
        _pay("pay_fail", "PG_RETRY", 50000, status="failed"),
        _pay("pay_ok", "PG_RETRY", 50000, status="captured"),
        _pay("pay_transit", "PG_IN_TRANSIT", 40000, status="captured",
             paid_at=datetime(2026, 12, 8, 10, 5, tzinfo=timezone.utc)),
    ]
    rzp_setl = [_setl("s1", "UTR1", "pay_ok", 50000)]
    cbs = [
        {
            "dispute_id": "d_won",
            "gateway": "razorpay",
            "payment_id": "pay_ok",
            "amount_paise": 50000,
            "reason": "fraudulent",
            "status": "won",
            "opened_at": date(2026, 11, 20),
        }
    ]
    bank = [
        _bank(date(2026, 11, 7), "NEFT/UTR1/RP", "neft_settlement", "UTR1", credit=50000),
        _bank(date(2026, 11, 8), "ACH/GST PAYMENT", "other", None, debit=200000),
    ]
    ctx = build_match_context(orders, rzp_pay, [], [], cbs, rzp_setl, [], [], bank, cutoff_date=cutoff)
    assert evaluate_rules(ctx) == []
    assert compute_totals(ctx)["unexplained_delta_paise"] == 0


def test_rules_synthetic_taxonomy_coverage():
    cutoff = date(2026, 12, 9)
    orders = [
        _order("PG_MATH", 99900, math_ok=False),
        _order("PG_MISS", 50000, fs="pending"),
        _order("PG_PAID_FAIL", 60000, fs="paid"),
        _order("PG_DUP", 70000, fs="paid"),
        _order("PG_CROSS", 80000, fs="paid"),
        _order("PG_AMT", 90000, fs="paid"),
        _order("PG_COD_SHORT", 50000, pm="cod", gw=None, fs="pending",
               delivered_at=datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc)),
        _order("PG_COD_MISS", 40000, pm="cod", gw=None, fs="pending",
               delivered_at=datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)),
    ]
    rzp_pay = [
        _pay("p_math", "PG_MATH", 99900),
        _pay("p_pf_fail", "PG_PAID_FAIL", 60000, status="failed"),
        _pay("p_dup1", "PG_DUP", 70000),
        _pay("p_dup2", "PG_DUP", 70000),
        _pay("p_cross1", "PG_CROSS", 80000, gw="razorpay"),
        _pay("p_amt", "PG_AMT", 85000),
        _pay("p_orphan", "PG_OLD", 30000),
    ]
    cf_pay = [
        _pay("cf_cross2", "PG_CROSS", 80000, gw="cashfree"),
    ]
    rzp_setl = [
        _setl("s_ok", "UTR_OK", "p_math", 99900),
        _setl("s_short", "UTR_SHORT", "p_dup1", 70000),
        _setl("s_miss", "UTR_MISS", "p_dup2", 70000),
        _setl("s_adj", "UTR_OK", "d_unknown", -5000, item_type="adjustment"),
    ]
    refunds = [
        {
            "refund_id": "rf_fail",
            "gateway": "razorpay",
            "order_id": "PG_MATH",
            "payment_id": "p_math",
            "amount_paise": 10000,
            "status": "failed",
            "created_at": datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
            "source": "csv",
        },
        {
            "refund_id": "rf_unsetl",
            "gateway": "razorpay",
            "order_id": "PG_DUP",
            "payment_id": "p_dup1",
            "amount_paise": 10000,
            "status": "processed",
            "created_at": datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
            "source": "csv",
        },
    ]
    cod_rem = [
        {
            "courier": "Delhivery",
            "awb": "AWB1",
            "order_id": "PG_COD_SHORT",
            "cod_collected_paise": 50000,
            "remitted_amount_paise": 45000,
            "remittance_ref": "REM1",
            "remittance_date": date(2026, 11, 25),  # 15 days -> late
        }
    ]
    bank = [
        _bank(date(2026, 11, 7), "NEFT/UTR_OK/RP", "neft_settlement", "UTR_OK", credit=94900),
        _bank(date(2026, 11, 7), "NEFT/UTR_SHORT/RP", "neft_settlement", "UTR_SHORT", credit=69000),
        _bank(date(2026, 11, 7), "NEFT/UTR_EXTRA/RP", "neft_settlement", "UTR_EXTRA", credit=12345),
        _bank(date(2026, 11, 26), "IMPS/REM1/DEL", "imps_cod", "REM1", credit=44000),
        _bank(date(2026, 11, 26), "IMPS/REM1/DEL", "imps_cod", "REM1", credit=44000),  # dup bank credit
    ]
    webhooks = [
        {
            "gateway": "razorpay",
            "event_type": "payment.failed",
            "payment_id": "p_wh_orphan",
            "order_id": "PG_UNKNOWN_WH",
            "refund_id": None,
            "amount_paise": 11100,
            "event_created_at": datetime(2026, 11, 10, 10, 0, tzinfo=timezone.utc),
        }
    ]
    ctx = build_match_context(
        orders, rzp_pay, cf_pay, refunds, [], rzp_setl, [], cod_rem, bank, webhooks, cutoff_date=cutoff
    )
    types = {e.issue_type for e in evaluate_rules(ctx)}
    assert {
        "ORDER_MATH_MISMATCH",
        "PAYMENT_NOT_RECEIVED",
        "ORDER_MARKED_PAID_BUT_FAILED",
        "DUPLICATE_PAYMENT",
        "CROSS_GATEWAY_DOUBLE_PAY",
        "AMOUNT_MISMATCH",
        "ORPHAN_PAYMENT",
        "PAYMENT_NOT_SETTLED",
        "SETTLEMENT_MISSING_IN_BANK",
        "SETTLEMENT_AMOUNT_SHORT",
        "UNMATCHED_BANK_CREDIT",
        "REFUND_FAILED",
        "REFUND_NOT_SETTLED",
        "CHARGEBACK_DEDUCTED_WITHOUT_RECORD",
        "COD_REMITTANCE_SHORT",
        "COD_REMITTANCE_MISSING",
        "COD_REMITTANCE_LATE",
        "COD_BANK_AMOUNT_MISMATCH",
        "ORPHAN_WEBHOOK",
    }.issubset(types)


def test_negative_net_settlement_batch_matches_bank():
    bank = [_bank(date(2026, 12, 2), "NEFT/UTR_NEG/CF", "neft_settlement", "UTR_NEG", credit=-69900)]
    cf_setl = [_setl("s_neg", "UTR_NEG", "rf_1", -69900, gw="cashfree", item_type="refund")]
    ctx = build_match_context([], [], [], [], [], [], cf_setl, [], bank, cutoff_date=date(2026, 12, 9))
    excs = evaluate_rules(ctx)
    assert all(e.issue_type != "SETTLEMENT_MISSING_IN_BANK" for e in excs)


def test_cod_remittance_late_uses_ist_date_not_utc():
    # Delivered 2026-11-04T19:20:41Z == 2026-11-05T00:50:41+05:30 IST.
    # Remitted 2026-11-15 -> 10 days in IST (on time), 11 days in UTC (false positive if naive).
    orders = [
        _order(
            "PG_IST_OK",
            50000,
            pm="cod",
            gw=None,
            fs="pending",
            delivered_at=datetime(2026, 11, 4, 19, 20, 41, tzinfo=timezone.utc),
        ),
        _order(
            "PG_IST_LATE",
            50000,
            pm="cod",
            gw=None,
            fs="pending",
            delivered_at=datetime(2026, 11, 4, 19, 20, 41, tzinfo=timezone.utc),
        ),
    ]
    cod_rem = [
        {
            "courier": "Delhivery",
            "awb": "AWB_OK",
            "order_id": "PG_IST_OK",
            "cod_collected_paise": 50000,
            "remitted_amount_paise": 50000,
            "remittance_ref": "REM_OK",
            "remittance_date": date(2026, 11, 15),
        },
        {
            "courier": "Delhivery",
            "awb": "AWB_LATE",
            "order_id": "PG_IST_LATE",
            "cod_collected_paise": 50000,
            "remitted_amount_paise": 50000,
            "remittance_ref": "REM_LATE",
            "remittance_date": date(2026, 11, 16),  # 11 days in IST
        },
    ]
    bank = [
        _bank(date(2026, 11, 15), "IMPS/REM_OK/DEL", "imps_cod", "REM_OK", credit=50000),
        _bank(date(2026, 11, 16), "IMPS/REM_LATE/DEL", "imps_cod", "REM_LATE", credit=50000),
    ]
    ctx = build_match_context(orders, [], [], [], [], [], [], cod_rem, bank, cutoff_date=date(2026, 12, 9))
    late = [e for e in evaluate_rules(ctx) if e.issue_type == "COD_REMITTANCE_LATE"]
    assert [e.payment_id for e in late] == ["AWB_LATE"]
    assert late[0].severity == "info"
    assert compute_totals(ctx)["unexplained_delta_paise"] == 0


def test_real_dataset_reconciliation_ties_out_to_zero_and_csv_valid(tmp_path: Path):
    out_csv = tmp_path / "exceptions.csv"
    ctx, exceptions, totals, count = run_reconciliation(
        data_dir=DATA_DIR,
        output_csv=out_csv,
        cutoff_date=date(2026, 12, 9),
        persist_db=False,
    )

    assert totals["unexplained_delta_paise"] == 0
    assert totals["unexplained_delta_inr"] == "0.00"
    assert len(ctx.backfilled_payment_ids) == 22
    assert count == len(exceptions)

    # Verify no duplicate fingerprints
    fps = [e.fingerprint("run_test") for e in exceptions]
    assert len(fps) == len(set(fps))

    # Verify CSV format & deterministic sort
    with open(out_csv, newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == CSV_HEADER
    assert len(rows) == count + 1
    for row in rows[1:]:
        assert len(row) == 5
        amt = Decimal(row[3])
        assert amt >= 0
        assert "." in row[3] and len(row[3].split(".")[1]) == 2
        assert row[4].strip() != ""

    # Confirm severity ordering matches rendered CSV
    rendered_text = render_exceptions_csv(exceptions)
    assert rendered_text == out_csv.read_text(encoding="utf-8")
    ranks = [(-SEVERITY_RANK[e.severity], e.issue_type, e.order_id, e.payment_id) for e in exceptions]
    assert ranks == sorted(ranks)

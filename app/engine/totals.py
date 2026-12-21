"""Exact paise waterfall tie-out calculator (no DB access, no float arithmetic)."""
from __future__ import annotations

from typing import Any

from app.engine.matchers import MatchContext, ist_date_of
from app.engine.normalizers import from_paise


def compute_totals(ctx: MatchContext) -> dict[str, Any]:
    """Compute the exact net-bank-cash waterfall tie-out in integer paise and INR strings.

    Waterfall identity:
        expected_paise == (
            received_paise
            + fees_tax_paise
            + refunds_paise
            + chargebacks_paise
            + in_transit_paise
            + explained_exceptions_paise
        )
    """
    # 1. Gross expected sales (IST store orders for prepaid + cod; replacement total=0 excluded)
    expected_paise = sum(
        o["total_paise"] for o in ctx.orders if o["payment_method"] in ("prepaid", "cod")
    )

    # 2. Net bank cash received (matched NEFT gateway credits + matched IMPS COD credits)
    neft_received_paise = sum(
        ctx.bank_neft_by_utr[b.utr][0]["credit_paise"]
        for b in ctx.settlement_batches.values()
        if b.utr in ctx.bank_neft_by_utr
    )
    imps_received_paise = sum(
        ctx.bank_imps_by_ref[ref][0]["credit_paise"]
        for ref in ctx.cod_batches
        if ref in ctx.bank_imps_by_ref
    )
    received_paise = neft_received_paise + imps_received_paise

    # 3. Explicit reconciling lines from settlement items (positive = deducted from bank cash)
    all_items = [item for b in ctx.settlement_batches.values() for item in b.items]
    fees_tax_paise = sum(i["fee_paise"] + i["tax_paise"] for i in all_items)
    refunds_paise = sum(abs(i["amount_paise"]) for i in all_items if i["item_type"] == "refund")
    chargebacks_paise = sum(
        abs(i["amount_paise"]) for i in all_items if i["item_type"] == "adjustment"
    )

    # 4. In-transit amounts (within T+2 gateway SLA or T+10 COD SLA)
    gateway_in_transit_paise = 0
    payment_not_settled_paise = 0
    for p in ctx.unsettled_captured_payments:
        oid = p.get("order_id")
        if oid not in ctx.orders_by_id:
            continue
        age_days = (ctx.cutoff_date - ist_date_of(p["paid_at"])).days
        if age_days <= ctx.gateway_window_days:
            gateway_in_transit_paise += p["amount_paise"]
        else:
            payment_not_settled_paise += p["amount_paise"]

    cod_in_transit_paise = 0
    cod_missing_paise = 0
    for o in ctx.cod_orders_no_remittance:
        delivered_at = o.get("delivered_at")
        if not delivered_at:
            cod_in_transit_paise += o["total_paise"]
            continue
        age_days = (ctx.cutoff_date - ist_date_of(delivered_at)).days
        if age_days <= ctx.cod_window_days:
            cod_in_transit_paise += o["total_paise"]
        else:
            cod_missing_paise += o["total_paise"]

    in_transit_paise = gateway_in_transit_paise + cod_in_transit_paise

    # 5. Explained exceptions (signed net impact reconciling Gross Expected -> Net Bank Cash)
    payment_not_received_paise = 0
    amount_mismatch_signed_paise = 0
    duplicate_payment_paise = 0

    for o in ctx.orders:
        if o["payment_method"] != "prepaid" or o["total_paise"] <= 0:
            continue
        captured = ctx.captured_by_order.get(o["order_id"], [])
        if not captured:
            payment_not_received_paise += o["total_paise"]
            continue
        primary = captured[0]
        amount_mismatch_signed_paise += o["total_paise"] - primary["amount_paise"]
        for extra in captured[1:]:
            duplicate_payment_paise += extra["amount_paise"]

    settled_orphan_inflow_paise = sum(
        p["amount_paise"]
        for p in ctx.orphan_payments
        if (p["gateway"], "payment", p["payment_id"]) in ctx.settlement_items_by_key
    )

    settlement_missing_in_bank_paise = sum(
        b.net_amount_paise
        for b in ctx.settlement_batches.values()
        if b.utr not in ctx.bank_neft_by_utr
    )
    settlement_bank_diff_signed_paise = sum(
        b.net_amount_paise - ctx.bank_neft_by_utr[b.utr][0]["credit_paise"]
        for b in ctx.settlement_batches.values()
        if b.utr in ctx.bank_neft_by_utr
    )

    cod_short_signed_paise = 0
    for oid, rems in ctx.cod_by_order.items():
        order = ctx.orders_by_id.get(oid)
        if not order:
            continue
        remitted_total = sum(r["remitted_amount_paise"] for r in rems)
        cod_short_signed_paise += order["total_paise"] - remitted_total

    cod_missing_in_bank_paise = sum(
        sum(r["remitted_amount_paise"] for r in rems)
        for ref, rems in ctx.cod_batches.items()
        if ref not in ctx.bank_imps_by_ref
    )
    cod_bank_diff_signed_paise = sum(
        sum(r["remitted_amount_paise"] for r in rems) - ctx.bank_imps_by_ref[ref][0]["credit_paise"]
        for ref, rems in ctx.cod_batches.items()
        if ref in ctx.bank_imps_by_ref
    )

    # Extra bank credits are NOT included in received_paise above, so they don't distort received
    # unless explicitly reported; include them as 0 delta in waterfall and expose separately.
    unmatched_bank_credit_paise = sum(b["credit_paise"] for b in ctx.unmatched_bank_credits)

    explained_exceptions_paise = (
        payment_not_received_paise
        + amount_mismatch_signed_paise
        + payment_not_settled_paise
        + settlement_missing_in_bank_paise
        + settlement_bank_diff_signed_paise
        + cod_missing_paise
        + cod_short_signed_paise
        + cod_missing_in_bank_paise
        + cod_bank_diff_signed_paise
        - duplicate_payment_paise
        - settled_orphan_inflow_paise
    )

    reconciled_total_paise = (
        received_paise
        + fees_tax_paise
        + refunds_paise
        + chargebacks_paise
        + in_transit_paise
        + explained_exceptions_paise
    )
    unexplained_delta_paise = expected_paise - reconciled_total_paise

    breakdown_paise = {
        "payment_not_received_paise": payment_not_received_paise,
        "amount_mismatch_signed_paise": amount_mismatch_signed_paise,
        "payment_not_settled_paise": payment_not_settled_paise,
        "settlement_missing_in_bank_paise": settlement_missing_in_bank_paise,
        "settlement_bank_diff_signed_paise": settlement_bank_diff_signed_paise,
        "cod_missing_paise": cod_missing_paise,
        "cod_short_signed_paise": cod_short_signed_paise,
        "cod_missing_in_bank_paise": cod_missing_in_bank_paise,
        "cod_bank_diff_signed_paise": cod_bank_diff_signed_paise,
        "duplicate_payment_inflow_paise": -duplicate_payment_paise,
        "settled_orphan_inflow_paise": -settled_orphan_inflow_paise,
        "gateway_in_transit_paise": gateway_in_transit_paise,
        "cod_in_transit_paise": cod_in_transit_paise,
        "neft_received_paise": neft_received_paise,
        "imps_received_paise": imps_received_paise,
        "unmatched_bank_credit_paise": unmatched_bank_credit_paise,
    }

    return {
        "expected_paise": expected_paise,
        "received_paise": received_paise,
        "fees_tax_paise": fees_tax_paise,
        "refunds_paise": refunds_paise,
        "chargebacks_paise": chargebacks_paise,
        "in_transit_paise": in_transit_paise,
        "explained_exceptions_paise": explained_exceptions_paise,
        "unexplained_delta_paise": unexplained_delta_paise,
        "expected_inr": str(from_paise(expected_paise)),
        "received_inr": str(from_paise(received_paise)),
        "fees_tax_inr": str(from_paise(fees_tax_paise)),
        "refunds_inr": str(from_paise(refunds_paise)),
        "chargebacks_inr": str(from_paise(chargebacks_paise)),
        "in_transit_inr": str(from_paise(in_transit_paise)),
        "explained_exceptions_inr": str(from_paise(explained_exceptions_paise)),
        "unexplained_delta_inr": str(from_paise(unexplained_delta_paise)),
        "breakdown_paise": breakdown_paise,
        "breakdown_inr": {k.replace("_paise", "_inr"): str(from_paise(v)) for k, v in breakdown_paise.items()},
    }

"""Deterministic reconciliation rules producing ExceptionRecord items (no DB access)."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from app.engine.matchers import MatchContext, ist_date_of
from app.engine.normalizers import from_paise

SEVERITY_RANK: dict[str, int] = {
    "critical": 4,
    "high": 3,
    "medium": 2,
    "info": 1,
}


@dataclass(frozen=True)
class ExceptionRecord:
    issue_type: str
    order_id: str
    payment_id: str
    amount_paise: int  # always non-negative
    explanation: str
    severity: str

    def fingerprint(self, run_id: str = "") -> str:
        raw = "|".join([run_id, self.issue_type, self.order_id, self.payment_id])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sort_exceptions(records: list[ExceptionRecord]) -> list[ExceptionRecord]:
    """Deterministic sort: severity desc, then issue_type, order_id, payment_id."""
    return sorted(
        records,
        key=lambda r: (
            -SEVERITY_RANK.get(r.severity, 0),
            r.issue_type,
            r.order_id,
            r.payment_id,
        ),
    )


def evaluate_rules(ctx: MatchContext) -> list[ExceptionRecord]:
    """Evaluate all reconciliation rules against a MatchContext."""
    out: list[ExceptionRecord] = []

    # 1. Order math, missing/failed prepaid payments, duplicates, amount mismatches
    for order in ctx.orders:
        oid = order["order_id"]

        if not order.get("math_ok", True):
            expected_total = (
                order["subtotal_paise"] - order["discount_paise"] + order["shipping_paise"]
            )
            diff = abs(order["total_paise"] - expected_total)
            out.append(
                ExceptionRecord(
                    issue_type="ORDER_MATH_MISMATCH",
                    order_id=oid,
                    payment_id="",
                    amount_paise=diff,
                    explanation=(
                        f"Order total INR {from_paise(order['total_paise'])} does not equal "
                        f"subtotal - discount + shipping (INR {from_paise(expected_total)})."
                    ),
                    severity="high",
                )
            )

        # Skip zero-value replacement orders explicitly
        if order["payment_method"] == "none":
            continue

        if order["payment_method"] == "prepaid" and order["total_paise"] > 0:
            captured = ctx.captured_by_order.get(oid, [])
            failed = ctx.failed_by_order.get(oid, [])

            if not captured:
                latest_failed_id = failed[-1]["payment_id"] if failed else ""
                if order["financial_status"] == "paid" and failed:
                    out.append(
                        ExceptionRecord(
                            issue_type="ORDER_MARKED_PAID_BUT_FAILED",
                            order_id=oid,
                            payment_id=latest_failed_id,
                            amount_paise=order["total_paise"],
                            explanation=(
                                f"Store marks order paid, but only failed payment attempt(s) "
                                f"were found on {order['gateway']} with no captured payment."
                            ),
                            severity="critical",
                        )
                    )
                else:
                    out.append(
                        ExceptionRecord(
                            issue_type="PAYMENT_NOT_RECEIVED",
                            order_id=oid,
                            payment_id=latest_failed_id,
                            amount_paise=order["total_paise"],
                            explanation=(
                                f"No captured payment found in gateway CSVs, webhooks, or "
                                f"settlements for prepaid order on {order['gateway']}."
                            ),
                            severity="critical",
                        )
                    )
                continue

            # Primary payment amount mismatch check (0 paise tolerance)
            primary = captured[0]
            if primary["amount_paise"] != order["total_paise"]:
                diff = abs(order["total_paise"] - primary["amount_paise"])
                direction = "less" if primary["amount_paise"] < order["total_paise"] else "more"
                out.append(
                    ExceptionRecord(
                        issue_type="AMOUNT_MISMATCH",
                        order_id=oid,
                        payment_id=primary["payment_id"],
                        amount_paise=diff,
                        explanation=(
                            f"Captured payment INR {from_paise(primary['amount_paise'])} is "
                            f"INR {from_paise(diff)} {direction} than order total "
                            f"INR {from_paise(order['total_paise'])}."
                        ),
                        severity="high",
                    )
                )

            # Duplicate / cross-gateway double payments
            for extra in captured[1:]:
                if extra["gateway"] != primary["gateway"]:
                    out.append(
                        ExceptionRecord(
                            issue_type="CROSS_GATEWAY_DOUBLE_PAY",
                            order_id=oid,
                            payment_id=extra["payment_id"],
                            amount_paise=extra["amount_paise"],
                            explanation=(
                                f"Order captured on both {primary['gateway']} "
                                f"({primary['payment_id']}) and {extra['gateway']} "
                                f"({extra['payment_id']})."
                            ),
                            severity="critical",
                        )
                    )
                else:
                    out.append(
                        ExceptionRecord(
                            issue_type="DUPLICATE_PAYMENT",
                            order_id=oid,
                            payment_id=extra["payment_id"],
                            amount_paise=extra["amount_paise"],
                            explanation=(
                                f"Customer charged twice on {extra['gateway']} for this order "
                                f"(original payment {primary['payment_id']})."
                            ),
                            severity="critical",
                        )
                    )

    # 2. Orphan captured payments (order_id not in store_orders)
    for p in ctx.orphan_payments:
        settled = (p["gateway"], "payment", p["payment_id"]) in ctx.settlement_items_by_key
        setl_note = "settled in gateway payout" if settled else "not yet settled"
        out.append(
            ExceptionRecord(
                issue_type="ORPHAN_PAYMENT",
                order_id=p.get("order_id") or "",
                payment_id=p["payment_id"],
                amount_paise=p["amount_paise"],
                explanation=(
                    f"Captured {p['gateway']} payment ({setl_note}) references order "
                    f"{p.get('order_id') or 'UNKNOWN'}, which is not in store orders for this month."
                ),
                severity="medium",
            )
        )

    # 3. Captured payments not settled past T+2 (only for orders belonging to this store export)
    for p in ctx.unsettled_captured_payments:
        oid = p.get("order_id")
        if oid not in ctx.orders_by_id:
            continue
        paid_date_ist = ist_date_of(p["paid_at"])
        age_days = (ctx.cutoff_date - paid_date_ist).days
        if age_days > ctx.gateway_window_days:
            out.append(
                ExceptionRecord(
                    issue_type="PAYMENT_NOT_SETTLED",
                    order_id=oid,
                    payment_id=p["payment_id"],
                    amount_paise=p["amount_paise"],
                    explanation=(
                        f"Captured {p['gateway']} payment from {paid_date_ist.isoformat()} is "
                        f"unsettled after {age_days} days (SLA is T+{ctx.gateway_window_days})."
                    ),
                    severity="high",
                )
            )

    # 4. Settlement batches vs bank NEFT credits
    for sid, batch in sorted(ctx.settlement_batches.items()):
        bank_rows = ctx.bank_neft_by_utr.get(batch.utr)
        if not bank_rows:
            out.append(
                ExceptionRecord(
                    issue_type="SETTLEMENT_MISSING_IN_BANK",
                    order_id="",
                    payment_id=batch.utr,
                    amount_paise=abs(batch.net_amount_paise),
                    explanation=(
                        f"{batch.gateway.capitalize()} settlement batch {sid} (UTR {batch.utr}) "
                        f"dated {batch.settled_on.isoformat()} has no matching NEFT credit in bank statement."
                    ),
                    severity="critical",
                )
            )
            continue

        credited = bank_rows[0]["credit_paise"]
        if credited < batch.net_amount_paise:
            diff = batch.net_amount_paise - credited
            out.append(
                ExceptionRecord(
                    issue_type="SETTLEMENT_AMOUNT_SHORT",
                    order_id="",
                    payment_id=batch.utr,
                    amount_paise=diff,
                    explanation=(
                        f"{batch.gateway.capitalize()} settlement {sid} (UTR {batch.utr}) expected "
                        f"INR {from_paise(batch.net_amount_paise)} but bank credited "
                        f"INR {from_paise(credited)}."
                    ),
                    severity="high",
                )
            )
        elif credited > batch.net_amount_paise:
            diff = credited - batch.net_amount_paise
            out.append(
                ExceptionRecord(
                    issue_type="SETTLEMENT_AMOUNT_OVER",
                    order_id="",
                    payment_id=batch.utr,
                    amount_paise=diff,
                    explanation=(
                        f"{batch.gateway.capitalize()} settlement {sid} (UTR {batch.utr}) expected "
                        f"INR {from_paise(batch.net_amount_paise)} but bank credited "
                        f"INR {from_paise(credited)}."
                    ),
                    severity="medium",
                )
            )

    # 5. Unmatched / duplicate bank credits (NEFT/IMPS)
    for b in ctx.unmatched_bank_credits:
        ref = b.get("extracted_ref") or ""
        out.append(
            ExceptionRecord(
                issue_type="UNMATCHED_BANK_CREDIT",
                order_id="",
                payment_id=ref,
                amount_paise=b["credit_paise"],
                explanation=(
                    f"Bank credit of INR {from_paise(b['credit_paise'])} on "
                    f"{b['txn_date'].isoformat()} ({ref}) does not match a unique settlement or COD batch."
                ),
                severity="high",
            )
        )

    # 6. Refunds
    for r in ctx.refunds:
        if r["status"] == "failed":
            order = ctx.orders_by_id.get(r["order_id"])
            fs = order["financial_status"] if order else "unknown"
            out.append(
                ExceptionRecord(
                    issue_type="REFUND_FAILED",
                    order_id=r["order_id"],
                    payment_id=r["refund_id"],
                    amount_paise=r["amount_paise"],
                    explanation=(
                        f"Refund failed at gateway but store order still shows "
                        f"financial_status={fs}; no settlement deduction found."
                    ),
                    severity="high",
                )
            )
        elif r["status"] == "processed":
            key = (r["gateway"], r["refund_id"])
            if key not in ctx.refund_settlement_by_key:
                created_date_ist = ist_date_of(r["created_at"])
                age_days = (ctx.cutoff_date - created_date_ist).days
                if age_days > ctx.gateway_window_days:
                    out.append(
                        ExceptionRecord(
                            issue_type="REFUND_NOT_SETTLED",
                            order_id=r["order_id"],
                            payment_id=r["refund_id"],
                            amount_paise=r["amount_paise"],
                            explanation=(
                                f"Processed {r['gateway']} refund from {created_date_ist.isoformat()} "
                                f"has no matching deduction in settlements after {age_days} days."
                            ),
                            severity="medium",
                        )
                    )

    # 7. Chargebacks / disputes
    payment_to_order = {p["payment_id"]: (p.get("order_id") or "") for p in ctx.payments}
    for cb in ctx.chargebacks:
        key = (cb["gateway"], cb["dispute_id"])
        adj = ctx.adjustment_settlement_by_key.get(key)
        oid = payment_to_order.get(cb["payment_id"], "")

        if cb["status"] == "won":
            if adj is not None:
                out.append(
                    ExceptionRecord(
                        issue_type="CHARGEBACK_DEDUCTED_WITHOUT_RECORD",
                        order_id=oid,
                        payment_id=cb["dispute_id"],
                        amount_paise=abs(adj["amount_paise"]),
                        explanation=(
                            f"Won dispute {cb['dispute_id']} was unexpectedly deducted in "
                            f"{cb['gateway']} settlement {adj['settlement_id']}."
                        ),
                        severity="high",
                    )
                )
            continue

        if cb["status"] == "open":
            state = "deducted in settlement" if adj is not None else "pending deduction"
            out.append(
                ExceptionRecord(
                    issue_type="CHARGEBACK_OPEN",
                    order_id=oid,
                    payment_id=cb["dispute_id"],
                    amount_paise=cb["amount_paise"],
                    explanation=(
                        f"Open {cb['gateway']} dispute ({cb['reason']}) opened "
                        f"{cb['opened_at'].isoformat()} is {state}."
                    ),
                    severity="medium",
                )
            )
        elif cb["status"] == "lost":
            if adj is not None:
                state = f"deducted in settlement {adj['settlement_id']}"
            elif cb["opened_at"] > ctx.cutoff_date:
                state = f"post-cutoff ({cb['opened_at'].isoformat()}, after {ctx.cutoff_date.isoformat()})"
            else:
                state = "not yet deducted in settlement"
            out.append(
                ExceptionRecord(
                    issue_type="CHARGEBACK_LOST",
                    order_id=oid,
                    payment_id=cb["dispute_id"],
                    amount_paise=cb["amount_paise"],
                    explanation=(
                        f"Lost {cb['gateway']} dispute ({cb['reason']}) for payment "
                        f"{cb['payment_id']} is {state}."
                    ),
                    severity="high",
                )
            )

    for adj in ctx.orphan_adjustments:
        out.append(
            ExceptionRecord(
                issue_type="CHARGEBACK_DEDUCTED_WITHOUT_RECORD",
                order_id="",
                payment_id=adj["entity_id"],
                amount_paise=abs(adj["amount_paise"]),
                explanation=(
                    f"Settlement {adj['settlement_id']} deducted dispute adjustment "
                    f"{adj['entity_id']} with no matching chargeback record."
                ),
                severity="high",
            )
        )

    # 8. COD remittances
    for order in ctx.cod_orders_no_remittance:
        oid = order["order_id"]
        delivered_at = order.get("delivered_at")
        if not delivered_at:
            continue
        delivered_date_ist = ist_date_of(delivered_at)
        age_days = (ctx.cutoff_date - delivered_date_ist).days
        if age_days > ctx.cod_window_days:
            out.append(
                ExceptionRecord(
                    issue_type="COD_REMITTANCE_MISSING",
                    order_id=oid,
                    payment_id="",
                    amount_paise=order["total_paise"],
                    explanation=(
                        f"Delivered COD order ({delivered_date_ist.isoformat()}) has no courier "
                        f"remittance after {age_days} days (SLA is {ctx.cod_window_days} days)."
                    ),
                    severity="high",
                )
            )

    for oid, rems in sorted(ctx.cod_by_order.items()):
        order = ctx.orders_by_id.get(oid)
        for rem in rems:
            expected_base = (
                max(order["total_paise"], rem["cod_collected_paise"])
                if order
                else rem["cod_collected_paise"]
            )
            if rem["remitted_amount_paise"] < expected_base:
                short = expected_base - rem["remitted_amount_paise"]
                out.append(
                    ExceptionRecord(
                        issue_type="COD_REMITTANCE_SHORT",
                        order_id=oid,
                        payment_id=rem["awb"],
                        amount_paise=short,
                        explanation=(
                            f"{rem['courier']} remitted INR {from_paise(rem['remitted_amount_paise'])} "
                            f"against INR {from_paise(expected_base)} due for AWB {rem['awb']}."
                        ),
                        severity="high",
                    )
                )
            if order and order.get("delivered_at"):
                delivered_date_ist = ist_date_of(order["delivered_at"])
                days_taken = (rem["remittance_date"] - delivered_date_ist).days
                if days_taken > ctx.cod_window_days:
                    out.append(
                        ExceptionRecord(
                            issue_type="COD_REMITTANCE_LATE",
                            order_id=oid,
                            payment_id=rem["awb"],
                            amount_paise=rem["remitted_amount_paise"],
                            explanation=(
                                f"{rem['courier']} remitted COD {days_taken} days after delivery "
                                f"(SLA is {ctx.cod_window_days} days)."
                            ),
                            severity="info",
                        )
                    )

    for ref, rems in sorted(ctx.cod_batches.items()):
        batch_sum = sum(r["remitted_amount_paise"] for r in rems)
        bank_rows = ctx.bank_imps_by_ref.get(ref)
        if not bank_rows:
            out.append(
                ExceptionRecord(
                    issue_type="COD_REMITTANCE_MISSING_IN_BANK",
                    order_id="",
                    payment_id=ref,
                    amount_paise=batch_sum,
                    explanation=(
                        f"COD remittance batch {ref} totaling INR {from_paise(batch_sum)} "
                        f"has no matching IMPS credit in bank statement."
                    ),
                    severity="critical",
                )
            )
            continue
        credited = bank_rows[0]["credit_paise"]
        if credited != batch_sum:
            diff = abs(batch_sum - credited)
            out.append(
                ExceptionRecord(
                    issue_type="COD_BANK_AMOUNT_MISMATCH",
                    order_id="",
                    payment_id=ref,
                    amount_paise=diff,
                    explanation=(
                        f"COD remittance batch {ref} expected INR {from_paise(batch_sum)} "
                        f"but bank IMPS credit was INR {from_paise(credited)}."
                    ),
                    severity="high",
                )
            )

    # 9. Orphan webhooks not already explained by orphan_payments
    for evt in ctx.orphan_webhooks:
        out.append(
            ExceptionRecord(
                issue_type="ORPHAN_WEBHOOK",
                order_id=evt.get("order_id") or "",
                payment_id=evt.get("payment_id") or "",
                amount_paise=abs(evt.get("amount_paise") or 0),
                explanation=(
                    f"Webhook {evt['event_type']} on {evt['gateway']} references order "
                    f"{evt.get('order_id') or 'UNKNOWN'} not found in store orders."
                ),
                severity="medium",
            )
        )

    return sort_exceptions(out)

"""Deterministic join / matching engine (pure Python, no DB access)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.engine.normalizers import IST


@dataclass
class SettlementBatch:
    settlement_id: str
    gateway: str
    utr: str
    settled_on: date
    gross_amount_paise: int
    total_fee_paise: int
    total_tax_paise: int
    net_amount_paise: int
    items: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class MatchContext:
    """Structured output of all cross-domain deterministic joins."""

    cutoff_date: date
    gateway_window_days: int
    cod_window_days: int

    orders: list[dict[str, Any]]
    orders_by_id: dict[str, dict[str, Any]]
    payments: list[dict[str, Any]]  # includes backfilled UTC-gap payments
    backfilled_payment_ids: set[str]

    captured_by_order: dict[str, list[dict[str, Any]]]
    failed_by_order: dict[str, list[dict[str, Any]]]
    orphan_payments: list[dict[str, Any]]

    settlement_items_by_key: dict[tuple[str, str, str], dict[str, Any]]
    unsettled_captured_payments: list[dict[str, Any]]

    settlement_batches: dict[str, SettlementBatch]
    settlement_by_utr: dict[str, SettlementBatch]
    bank_neft_by_utr: dict[str, list[dict[str, Any]]]
    bank_imps_by_ref: dict[str, list[dict[str, Any]]]
    unmatched_bank_credits: list[dict[str, Any]]

    cod_by_order: dict[str, list[dict[str, Any]]]
    cod_batches: dict[str, list[dict[str, Any]]]
    cod_orders_no_remittance: list[dict[str, Any]]

    refunds: list[dict[str, Any]]
    refund_settlement_by_key: dict[tuple[str, str], dict[str, Any]]
    unsettled_refunds: list[dict[str, Any]]

    chargebacks: list[dict[str, Any]]
    adjustment_settlement_by_key: dict[tuple[str, str], dict[str, Any]]
    orphan_adjustments: list[dict[str, Any]]

    orphan_webhooks: list[dict[str, Any]]


def _backfill_missing_payments(
    payments: list[dict[str, Any]],
    settlement_items: list[dict[str, Any]],
    webhook_events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str]]:
    """Backfill captured payments missing from UTC-filtered gateway CSV exports.

    Uses verified webhook events and settlement payment items so orders placed
    in IST near a UTC month boundary (e.g. Nov 1 00:00-05:30 IST) are not
    falsely flagged as PAYMENT_NOT_RECEIVED.
    """
    existing_keys = {(p["gateway"], p["payment_id"]) for p in payments}
    wh_captured_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for evt in webhook_events:
        if evt.get("event_type") == "payment.captured" and evt.get("payment_id"):
            key = (evt["gateway"], evt["payment_id"])
            wh_captured_by_key.setdefault(key, evt)

    combined = list(payments)
    backfilled_ids: set[str] = set()

    # 1. Backfill from settlement items not present in gateway payment CSVs
    for s in settlement_items:
        if s["item_type"] != "payment":
            continue
        key = (s["gateway"], s["entity_id"])
        if key in existing_keys:
            continue
        wh = wh_captured_by_key.get(key)
        order_id = wh.get("order_id") if wh else None
        paid_at = wh["event_created_at"] if wh else None
        source = "webhook" if wh else "settlement_backfill"
        if paid_at is None:
            from datetime import datetime, timezone

            paid_at = datetime(
                s["settled_on"].year, s["settled_on"].month, s["settled_on"].day, tzinfo=timezone.utc
            )
        combined.append(
            {
                "gateway": s["gateway"],
                "payment_id": s["entity_id"],
                "order_id": order_id,
                "amount_paise": s["amount_paise"],
                "currency": "INR",
                "status": "captured",
                "method": "unknown",
                "fee_paise": s["fee_paise"],
                "tax_paise": s["tax_paise"],
                "paid_at": paid_at,
                "source": source,
            }
        )
        existing_keys.add(key)
        backfilled_ids.add(s["entity_id"])

    # 2. Backfill from captured webhooks not yet in CSV or settlements
    for key, evt in wh_captured_by_key.items():
        if key in existing_keys:
            continue
        if evt.get("amount_paise") is None:
            continue
        combined.append(
            {
                "gateway": evt["gateway"],
                "payment_id": evt["payment_id"],
                "order_id": evt.get("order_id"),
                "amount_paise": evt["amount_paise"],
                "currency": "INR",
                "status": "captured",
                "method": "unknown",
                "fee_paise": 0,
                "tax_paise": 0,
                "paid_at": evt["event_created_at"],
                "source": "webhook",
            }
        )
        existing_keys.add(key)
        backfilled_ids.add(evt["payment_id"])

    return combined, backfilled_ids


def build_match_context(
    orders: list[dict[str, Any]],
    razorpay_payments: list[dict[str, Any]],
    cashfree_payments: list[dict[str, Any]],
    refunds: list[dict[str, Any]],
    chargebacks: list[dict[str, Any]],
    razorpay_settlements: list[dict[str, Any]],
    cashfree_settlements: list[dict[str, Any]],
    cod_remittances: list[dict[str, Any]],
    bank_transactions: list[dict[str, Any]],
    webhook_events: list[dict[str, Any]] | None = None,
    *,
    cutoff_date: date,
    gateway_window_days: int = 2,
    cod_window_days: int = 10,
) -> MatchContext:
    """Join all normalized datasets deterministically and collect unmatched pools."""
    wh_events = webhook_events or []
    all_settlement_items = list(razorpay_settlements) + list(cashfree_settlements)
    raw_payments = list(razorpay_payments) + list(cashfree_payments)

    payments, backfilled_ids = _backfill_missing_payments(
        raw_payments, all_settlement_items, wh_events
    )

    orders_by_id = {o["order_id"]: o for o in orders}

    # 1. Order <-> Payments
    captured_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    failed_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    orphan_payments: list[dict[str, Any]] = []

    for p in payments:
        oid = p.get("order_id")
        if p["status"] == "captured":
            if oid and oid in orders_by_id:
                captured_by_order[oid].append(p)
            else:
                orphan_payments.append(p)
        else:
            if oid and oid in orders_by_id:
                failed_by_order[oid].append(p)

    # Sort each order's captured attempts deterministically by paid_at then payment_id
    for oid in captured_by_order:
        captured_by_order[oid].sort(key=lambda x: (x["paid_at"], x["payment_id"]))
    for oid in failed_by_order:
        failed_by_order[oid].sort(key=lambda x: (x["paid_at"], x["payment_id"]))

    # 2. Payment <-> Settlement items
    settlement_items_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for s in all_settlement_items:
        settlement_items_by_key[(s["gateway"], s["item_type"], s["entity_id"])] = s

    unsettled_captured_payments: list[dict[str, Any]] = []
    for p in payments:
        if p["status"] != "captured":
            continue
        key = (p["gateway"], "payment", p["payment_id"])
        if key not in settlement_items_by_key:
            unsettled_captured_payments.append(p)

    # 3. Settlement batches <-> Bank NEFT credits
    settlement_batches: dict[str, SettlementBatch] = {}
    settlement_by_utr: dict[str, SettlementBatch] = {}
    grouped_setl: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in all_settlement_items:
        grouped_setl[s["settlement_id"]].append(s)

    for sid, items in sorted(grouped_setl.items()):
        first = items[0]
        gross = sum(i["amount_paise"] for i in items)
        fee = sum(i["fee_paise"] for i in items)
        tax = sum(i["tax_paise"] for i in items)
        net = gross - fee - tax
        batch = SettlementBatch(
            settlement_id=sid,
            gateway=first["gateway"],
            utr=first["utr"],
            settled_on=first["settled_on"],
            gross_amount_paise=gross,
            total_fee_paise=fee,
            total_tax_paise=tax,
            net_amount_paise=net,
            items=items,
        )
        settlement_batches[sid] = batch
        settlement_by_utr[batch.utr] = batch

    bank_neft_by_utr: dict[str, list[dict[str, Any]]] = defaultdict(list)
    bank_imps_by_ref: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in bank_transactions:
        if b["txn_type"] == "neft_settlement" and b.get("extracted_ref") and b["credit_paise"] != 0:
            bank_neft_by_utr[b["extracted_ref"]].append(b)
        elif b["txn_type"] == "imps_cod" and b.get("extracted_ref") and b["credit_paise"] != 0:
            bank_imps_by_ref[b["extracted_ref"]].append(b)

    # 4. COD remittances <-> Bank IMPS credits
    cod_by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
    cod_batches: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in cod_remittances:
        cod_by_order[c["order_id"]].append(c)
        cod_batches[c["remittance_ref"]].append(c)

    cod_orders_no_remittance = [
        o for o in orders if o["payment_method"] == "cod" and o["order_id"] not in cod_by_order
    ]

    # Unmatched / duplicate bank credits (NEFT/IMPS)
    unmatched_bank_credits: list[dict[str, Any]] = []
    for utr, rows in sorted(bank_neft_by_utr.items()):
        if utr not in settlement_by_utr:
            unmatched_bank_credits.extend(rows)
        elif len(rows) > 1:
            # First row matches the batch; each additional row is a duplicate credit
            unmatched_bank_credits.extend(rows[1:])

    for ref, rows in sorted(bank_imps_by_ref.items()):
        if ref not in cod_batches:
            unmatched_bank_credits.extend(rows)
        elif len(rows) > 1:
            unmatched_bank_credits.extend(rows[1:])

    # 5. Refunds <-> Settlement refund deductions
    refund_settlement_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    unsettled_refunds: list[dict[str, Any]] = []
    for r in refunds:
        key = (r["gateway"], "refund", r["refund_id"])
        if key in settlement_items_by_key:
            refund_settlement_by_key[(r["gateway"], r["refund_id"])] = settlement_items_by_key[key]
        elif r["status"] == "processed":
            unsettled_refunds.append(r)

    # 6. Chargebacks <-> Settlement adjustments
    cb_by_key = {(c["gateway"], c["dispute_id"]): c for c in chargebacks}
    adjustment_settlement_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    orphan_adjustments: list[dict[str, Any]] = []
    for s in all_settlement_items:
        if s["item_type"] != "adjustment":
            continue
        k = (s["gateway"], s["entity_id"])
        if k in cb_by_key:
            adjustment_settlement_by_key[k] = s
        else:
            orphan_adjustments.append(s)

    # 7. Orphan webhooks (not in store_orders and not already explained by an orphan payment)
    orphan_payment_ids = {p["payment_id"] for p in orphan_payments}
    orphan_webhooks: list[dict[str, Any]] = []
    for evt in wh_events:
        oid = evt.get("order_id")
        pid = evt.get("payment_id")
        if oid and oid not in orders_by_id and pid not in orphan_payment_ids:
            orphan_webhooks.append(evt)

    return MatchContext(
        cutoff_date=cutoff_date,
        gateway_window_days=gateway_window_days,
        cod_window_days=cod_window_days,
        orders=orders,
        orders_by_id=orders_by_id,
        payments=payments,
        backfilled_payment_ids=backfilled_ids,
        captured_by_order=dict(captured_by_order),
        failed_by_order=dict(failed_by_order),
        orphan_payments=orphan_payments,
        settlement_items_by_key=settlement_items_by_key,
        unsettled_captured_payments=unsettled_captured_payments,
        settlement_batches=settlement_batches,
        settlement_by_utr=settlement_by_utr,
        bank_neft_by_utr=dict(bank_neft_by_utr),
        bank_imps_by_ref=dict(bank_imps_by_ref),
        unmatched_bank_credits=unmatched_bank_credits,
        cod_by_order=dict(cod_by_order),
        cod_batches=dict(cod_batches),
        cod_orders_no_remittance=cod_orders_no_remittance,
        refunds=refunds,
        refund_settlement_by_key=refund_settlement_by_key,
        unsettled_refunds=unsettled_refunds,
        chargebacks=chargebacks,
        adjustment_settlement_by_key=adjustment_settlement_by_key,
        orphan_adjustments=orphan_adjustments,
        orphan_webhooks=orphan_webhooks,
    )


def ist_date_of(dt) -> date:
    """Helper returning the IST local date for an aware datetime."""
    return dt.astimezone(IST).date()

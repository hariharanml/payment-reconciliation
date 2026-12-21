"""Database ingestion, reconciliation orchestration, and order-trace queries."""
from __future__ import annotations

import csv
import io
import uuid
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.engine.export import export_exceptions_csv
from app.engine.loaders import (
    LoaderValidationError,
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
from app.engine.matchers import MatchContext, build_match_context
from app.engine.normalizers import from_paise
from app.engine.rules import ExceptionRecord, evaluate_rules
from app.engine.totals import compute_totals
from app.models import (
    BankTransaction,
    Chargeback,
    CodRemittance,
    GatewayPayment,
    ReconciliationException,
    Refund,
    Settlement,
    SettlementItem,
    StoreOrder,
    WebhookEvent,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DATA_DIR = REPO_ROOT / "data"
DEFAULT_OUTPUT_CSV = REPO_ROOT / "output" / "exceptions.csv"
DEFAULT_CUTOFF = date(2026, 12, 9)

FILENAME_TO_TYPE: dict[str, str] = {
    "store_orders.csv": "store_orders",
    "razorpay_payments.csv": "razorpay_payments",
    "cashfree_payments.csv": "cashfree_payments",
    "refunds.csv": "refunds",
    "chargebacks.csv": "chargebacks",
    "razorpay_settlements.csv": "razorpay_settlements",
    "cashfree_settlements.csv": "cashfree_settlements",
    "cod_remittances.csv": "cod_remittances",
    "bank_statement.csv": "bank_statement",
}

HEADER_SIGNATURES: list[tuple[str, set[str]]] = [
    ("store_orders", {"order_id", "subtotal", "discount", "shipping", "financial_status"}),
    ("razorpay_payments", {"id", "order_receipt", "amount", "fee", "tax"}),
    ("cashfree_payments", {"cf_payment_id", "payment_amount", "service_charge", "service_tax"}),
    ("refunds", {"refund_id", "gateway", "order_id", "payment_id"}),
    ("chargebacks", {"dispute_id", "reason", "opened_at"}),
    ("razorpay_settlements", {"settlement_id", "type", "entity_id", "utr"}),
    ("cashfree_settlements", {"settlement_id", "transfer_type", "reference_id", "utr_no"}),
    ("cod_remittances", {"courier", "awb", "cod_collected", "remittance_ref"}),
    ("bank_statement", {"date", "narration", "credit", "debit", "balance"}),
]


def detect_csv_type(filename: str | None, raw_bytes: bytes) -> str:
    """Detect which of the 9 supported CSV schemas an upload matches."""
    if filename:
        base = Path(filename).name.lower()
        if base in FILENAME_TO_TYPE:
            return FILENAME_TO_TYPE[base]

    try:
        text = raw_bytes.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        headers = {h.strip() for h in next(reader, []) if h is not None}
    except Exception as exc:
        raise LoaderValidationError(f"Unable to read CSV header: {exc}") from exc

    for ftype, required in HEADER_SIGNATURES:
        if required.issubset(headers):
            return ftype

    raise LoaderValidationError(
        f"Could not detect CSV file type for '{filename or 'upload'}'. "
        f"Found columns: {', '.join(sorted(headers)) or 'none'}"
    )


def _upsert_settlement_batches(db: Session, rows: list[dict[str, Any]]) -> None:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        grouped[r["settlement_id"]].append(r)

    for sid, items in grouped.items():
        first = items[0]
        gross = sum(i["amount_paise"] for i in items)
        fee = sum(i["fee_paise"] for i in items)
        tax = sum(i["tax_paise"] for i in items)
        net = gross - fee - tax

        existing_batch = db.get(Settlement, sid)
        if existing_batch is None:
            db.add(
                Settlement(
                    settlement_id=sid,
                    gateway=first["gateway"],
                    utr=first["utr"],
                    settled_on=first["settled_on"],
                    gross_amount_paise=gross,
                    total_fee_paise=fee,
                    total_tax_paise=tax,
                    net_amount_paise=net,
                )
            )
            db.flush()
        else:
            existing_batch.gross_amount_paise = gross
            existing_batch.total_fee_paise = fee
            existing_batch.total_tax_paise = tax
            existing_batch.net_amount_paise = net

        for i in items:
            exists = db.scalar(
                select(SettlementItem).where(
                    SettlementItem.settlement_id == sid,
                    SettlementItem.item_type == i["item_type"],
                    SettlementItem.entity_id == i["entity_id"],
                )
            )
            if exists is None:
                db.add(
                    SettlementItem(
                        settlement_id=sid,
                        gateway=i["gateway"],
                        item_type=i["item_type"],
                        entity_id=i["entity_id"],
                        amount_paise=i["amount_paise"],
                        fee_paise=i["fee_paise"],
                        tax_paise=i["tax_paise"],
                        settled_on=i["settled_on"],
                    )
                )


def ingest_csv_bytes(
    db: Session,
    filename: str | None,
    raw_bytes: bytes,
    explicit_type: str | None = None,
) -> dict[str, Any]:
    """Parse and idempotently upsert a single uploaded CSV into the database."""
    if not raw_bytes or not raw_bytes.strip():
        raise LoaderValidationError(f"Uploaded file '{filename or 'upload'}' is empty.")

    ftype = (explicit_type or "").strip().lower() or detect_csv_type(filename, raw_bytes)
    upserted = 0

    if ftype == "store_orders":
        rows = load_store_orders(raw_bytes)
        for r in rows:
            data = {k: v for k, v in r.items() if k != "math_ok"}
            obj = db.get(StoreOrder, data["order_id"])
            if obj is None:
                db.add(StoreOrder(**data))
            else:
                for k, v in data.items():
                    setattr(obj, k, v)
            upserted += 1

    elif ftype in ("razorpay_payments", "cashfree_payments"):
        rows = (
            load_razorpay_payments(raw_bytes)
            if ftype == "razorpay_payments"
            else load_cashfree_payments(raw_bytes)
        )
        for r in rows:
            obj = db.scalar(
                select(GatewayPayment).where(
                    GatewayPayment.gateway == r["gateway"],
                    GatewayPayment.payment_id == r["payment_id"],
                )
            )
            if obj is None:
                db.add(GatewayPayment(**r))
            else:
                # Preserve captured status monotonically
                if obj.status != "captured" or r["status"] == "captured":
                    obj.status = r["status"]
                obj.amount_paise = r["amount_paise"]
                obj.fee_paise = r["fee_paise"]
                obj.tax_paise = r["tax_paise"]
                obj.method = r["method"]
                obj.order_id = r["order_id"] or obj.order_id
            upserted += 1

    elif ftype == "refunds":
        rows = load_refunds(raw_bytes)
        for r in rows:
            obj = db.get(Refund, r["refund_id"])
            if obj is None:
                db.add(Refund(**r))
            else:
                if obj.status != "processed" or r["status"] == "processed":
                    obj.status = r["status"]
                obj.amount_paise = r["amount_paise"]
            upserted += 1

    elif ftype == "chargebacks":
        rows = load_chargebacks(raw_bytes)
        for r in rows:
            obj = db.get(Chargeback, r["dispute_id"])
            if obj is None:
                db.add(Chargeback(**r))
            else:
                obj.status = r["status"]
                obj.amount_paise = r["amount_paise"]
                obj.reason = r["reason"]
            upserted += 1

    elif ftype in ("razorpay_settlements", "cashfree_settlements"):
        rows = (
            load_razorpay_settlements(raw_bytes)
            if ftype == "razorpay_settlements"
            else load_cashfree_settlements(raw_bytes)
        )
        _upsert_settlement_batches(db, rows)
        upserted = len(rows)

    elif ftype == "cod_remittances":
        rows = load_cod_remittances(raw_bytes)
        for r in rows:
            obj = db.scalar(select(CodRemittance).where(CodRemittance.awb == r["awb"]))
            if obj is None:
                db.add(CodRemittance(**r))
            else:
                obj.cod_collected_paise = r["cod_collected_paise"]
                obj.remitted_amount_paise = r["remitted_amount_paise"]
                obj.remittance_ref = r["remittance_ref"]
                obj.remittance_date = r["remittance_date"]
            upserted += 1

    elif ftype == "bank_statement":
        rows = load_bank_statement(raw_bytes)
        for r in rows:
            exists = db.scalar(
                select(BankTransaction).where(BankTransaction.row_hash == r["row_hash"])
            )
            if exists is None:
                db.add(BankTransaction(**r))
                upserted += 1
    else:
        raise LoaderValidationError(f"Unsupported CSV file type: '{ftype}'.")

    db.commit()
    return {"file": filename or ftype, "file_type": ftype, "upserted": upserted}


def _load_inputs_from_files(data_dir: Path) -> dict[str, list[dict[str, Any]]]:
    wh_path = data_dir / "webhook_events.jsonl"
    return {
        "orders": load_store_orders(data_dir / "store_orders.csv"),
        "razorpay_payments": load_razorpay_payments(data_dir / "razorpay_payments.csv"),
        "cashfree_payments": load_cashfree_payments(data_dir / "cashfree_payments.csv"),
        "refunds": load_refunds(data_dir / "refunds.csv"),
        "chargebacks": load_chargebacks(data_dir / "chargebacks.csv"),
        "razorpay_settlements": load_razorpay_settlements(data_dir / "razorpay_settlements.csv"),
        "cashfree_settlements": load_cashfree_settlements(data_dir / "cashfree_settlements.csv"),
        "cod_remittances": load_cod_remittances(data_dir / "cod_remittances.csv"),
        "bank_transactions": load_bank_statement(data_dir / "bank_statement.csv"),
        "webhook_events": load_webhook_events_jsonl(wh_path) if wh_path.exists() else [],
    }


def compute_reconciliation_from_files(
    data_dir: Path = DEFAULT_DATA_DIR,
    cutoff_date: date = DEFAULT_CUTOFF,
) -> tuple[MatchContext, list[ExceptionRecord], dict[str, Any]]:
    inputs = _load_inputs_from_files(data_dir)
    ctx = build_match_context(
        orders=inputs["orders"],
        razorpay_payments=inputs["razorpay_payments"],
        cashfree_payments=inputs["cashfree_payments"],
        refunds=inputs["refunds"],
        chargebacks=inputs["chargebacks"],
        razorpay_settlements=inputs["razorpay_settlements"],
        cashfree_settlements=inputs["cashfree_settlements"],
        cod_remittances=inputs["cod_remittances"],
        bank_transactions=inputs["bank_transactions"],
        webhook_events=inputs["webhook_events"],
        cutoff_date=cutoff_date,
    )
    exceptions = evaluate_rules(ctx)
    totals = compute_totals(ctx)
    return ctx, exceptions, totals


def run_and_persist_reconciliation(
    db: Session,
    data_dir: Path = DEFAULT_DATA_DIR,
    output_csv: Path = DEFAULT_OUTPUT_CSV,
    cutoff_date: date = DEFAULT_CUTOFF,
) -> dict[str, Any]:
    """Run full reconciliation, export output/exceptions.csv, and persist exceptions to DB."""
    ctx, exceptions, totals = compute_reconciliation_from_files(
        data_dir=data_dir, cutoff_date=cutoff_date
    )
    export_exceptions_csv(exceptions, output_csv)

    run_id = f"run_{cutoff_date.isoformat()}_{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)
    seen_fps: set[str] = set()
    for rec in exceptions:
        fp = rec.fingerprint(run_id)
        if fp in seen_fps:
            continue
        seen_fps.add(fp)
        db.add(
            ReconciliationException(
                run_id=run_id,
                issue_type=rec.issue_type,
                severity=rec.severity,
                order_id=rec.order_id,
                payment_id=rec.payment_id,
                amount_paise=rec.amount_paise,
                explanation=rec.explanation,
                status="open",
                fingerprint=fp,
                created_at=now,
            )
        )
    db.commit()

    counts: dict[str, int] = defaultdict(int)
    for rec in exceptions:
        counts[rec.issue_type] += 1

    return {
        "run_id": run_id,
        "cutoff_date": cutoff_date.isoformat(),
        "total_exceptions": len(exceptions),
        "counts_by_type": dict(sorted(counts.items())),
        "backfilled_payments": len(ctx.backfilled_payment_ids),
        "totals": totals,
        "output_csv": str(output_csv),
    }


def get_latest_run_info(db: Session) -> tuple[str | None, datetime | None]:
    row = db.execute(
        select(ReconciliationException.run_id, ReconciliationException.created_at)
        .order_by(ReconciliationException.created_at.desc(), ReconciliationException.id.desc())
        .limit(1)
    ).first()
    if not row:
        return None, None
    return row[0], row[1]


def get_webhook_health(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(WebhookEvent.process_status, func.count())
        .group_by(WebhookEvent.process_status)
    ).all()
    counts = {status: int(cnt) for status, cnt in rows}
    counts["total"] = sum(counts.values())
    return counts


def get_order_trace(order_id: str, db: Session, data_dir: Path = DEFAULT_DATA_DIR) -> dict[str, Any] | None:
    """Build a complete trace for one order (order -> payments -> settlement -> bank -> refunds/CB/COD/webhooks)."""
    ctx, exceptions, _ = compute_reconciliation_from_files(data_dir=data_dir)
    order = ctx.orders_by_id.get(order_id)
    if order is None:
        return None

    payments = ctx.captured_by_order.get(order_id, []) + ctx.failed_by_order.get(order_id, [])
    payment_ids = {p["payment_id"] for p in payments}

    settlement_rows = []
    bank_rows = []
    seen_utrs: set[str] = set()
    for p in payments:
        item = ctx.settlement_items_by_key.get((p["gateway"], "payment", p["payment_id"]))
        if item:
            settlement_rows.append(item)
            utr = item["utr"]
            if utr not in seen_utrs:
                seen_utrs.add(utr)
                bank_rows.extend(ctx.bank_neft_by_utr.get(utr, []))

    cod_rows = ctx.cod_by_order.get(order_id, [])
    seen_refs: set[str] = set()
    for c in cod_rows:
        ref = c["remittance_ref"]
        if ref not in seen_refs:
            seen_refs.add(ref)
            bank_rows.extend(ctx.bank_imps_by_ref.get(ref, []))

    refund_rows = [r for r in ctx.refunds if r["order_id"] == order_id]
    cb_rows = [cb for cb in ctx.chargebacks if cb["payment_id"] in payment_ids]
    order_excs = [e for e in exceptions if e.order_id == order_id]

    wh_rows = db.scalars(
        select(WebhookEvent)
        .where(WebhookEvent.order_id == order_id)
        .order_by(WebhookEvent.received_at.desc())
        .limit(50)
    ).all()

    return {
        "order": order,
        "payments": payments,
        "settlement_items": settlement_rows,
        "bank_rows": bank_rows,
        "cod_remittances": cod_rows,
        "refunds": refund_rows,
        "chargebacks": cb_rows,
        "exceptions": order_excs,
        "webhooks": wh_rows,
        "from_paise": from_paise,
    }

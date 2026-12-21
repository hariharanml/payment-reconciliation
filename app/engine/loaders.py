"""CSV and JSONL loaders returning normalized typed dictionaries (no DB access)."""
from __future__ import annotations

import csv
import io
import json
from datetime import date
from pathlib import Path
from typing import Any, TextIO

from app.engine.normalizers import (
    bank_row_hash,
    classify_bank_narration,
    normalize_gateway_payment_method,
    parse_dd_mon_yyyy,
    parse_ddmmyyyy,
    parse_iso_date,
    parse_ist_dd_mm_yyyy_hms,
    parse_ist_iso,
    parse_unix_utc,
    to_paise,
    webhook_amount_to_paise,
)

SourceType = str | Path | io.TextIOBase | TextIO | bytes


class LoaderValidationError(ValueError):
    """Raised when a CSV file is missing required headers or fails basic parsing."""


def _open_csv_rows(source: SourceType, required_columns: set[str], label: str) -> list[dict[str, str]]:
    """Read a CSV source with utf-8-sig and newline='', validate headers, strip fields."""
    if isinstance(source, bytes):
        text_stream: TextIO = io.StringIO(source.decode("utf-8-sig"), newline="")
        should_close = True
    elif isinstance(source, (str, Path)):
        text_stream = open(source, mode="r", encoding="utf-8-sig", newline="")
        should_close = True
    else:
        text_stream = source
        should_close = False

    try:
        reader = csv.DictReader(text_stream)
        if reader.fieldnames is None:
            raise LoaderValidationError(f"{label}: CSV file has no header row.")
        normalized_headers = {h.strip() for h in reader.fieldnames if h is not None}
        missing = sorted(required_columns - normalized_headers)
        if missing:
            raise LoaderValidationError(
                f"{label}: missing required columns: {', '.join(missing)}"
            )

        rows: list[dict[str, str]] = []
        for raw_row in reader:
            cleaned = {
                k.strip(): (v.strip() if isinstance(v, str) else "")
                for k, v in raw_row.items()
                if k is not None
            }
            # Skip completely blank lines
            if not any(cleaned.values()):
                continue
            rows.append(cleaned)
        return rows
    finally:
        if should_close:
            text_stream.close()


def _parse_int_paise(raw: str, field: str, label: str) -> int:
    s = raw.strip().replace(",", "")
    if not s:
        return 0
    try:
        return int(s)
    except ValueError as exc:
        raise LoaderValidationError(
            f"{label}: expected integer paise for '{field}', got {raw!r}"
        ) from exc


def load_store_orders(source: SourceType) -> list[dict[str, Any]]:
    """Load store_orders.csv with paise money and UTC + IST local date."""
    required = {
        "order_id",
        "created_at",
        "customer_email",
        "subtotal",
        "discount",
        "shipping",
        "total",
        "payment_method",
        "gateway",
        "financial_status",
        "fulfillment_status",
        "delivery_status",
        "delivered_at",
        "tags",
    }
    raw_rows = _open_csv_rows(source, required, "store_orders")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        created_utc, created_date_ist = parse_ist_iso(r["created_at"])
        delivered_utc = parse_ist_iso(r["delivered_at"])[0] if r["delivered_at"] else None

        subtotal_paise = to_paise(r["subtotal"])
        discount_paise = to_paise(r["discount"])
        shipping_paise = to_paise(r["shipping"])
        total_paise = to_paise(r["total"])
        math_ok = total_paise == (subtotal_paise - discount_paise + shipping_paise)

        gateway_raw = r["gateway"].lower() or None
        tags_raw = r["tags"] or None
        out.append(
            {
                "order_id": r["order_id"],
                "created_at": created_utc,
                "created_date_ist": created_date_ist,
                "customer_email": r["customer_email"],
                "subtotal_paise": subtotal_paise,
                "discount_paise": discount_paise,
                "shipping_paise": shipping_paise,
                "total_paise": total_paise,
                "math_ok": math_ok,
                "payment_method": r["payment_method"].lower(),
                "gateway": gateway_raw,
                "financial_status": r["financial_status"].lower(),
                "fulfillment_status": r["fulfillment_status"].lower(),
                "delivery_status": r["delivery_status"].lower(),
                "delivered_at": delivered_utc,
                "tags": tags_raw,
                "source_month": date(created_date_ist.year, created_date_ist.month, 1),
            }
        )
    return out


def load_razorpay_payments(source: SourceType) -> list[dict[str, Any]]:
    """Load razorpay_payments.csv (amounts already integer paise, created_at Unix UTC)."""
    required = {
        "id",
        "order_receipt",
        "amount",
        "currency",
        "status",
        "method",
        "fee",
        "tax",
        "created_at",
    }
    raw_rows = _open_csv_rows(source, required, "razorpay_payments")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        status_raw = r["status"].lower()
        status = "captured" if status_raw == "captured" else "failed"
        out.append(
            {
                "gateway": "razorpay",
                "payment_id": r["id"],
                "order_id": r["order_receipt"] or None,
                "amount_paise": _parse_int_paise(r["amount"], "amount", "razorpay_payments"),
                "currency": (r["currency"] or "INR").upper(),
                "status": status,
                "method": normalize_gateway_payment_method(r["method"]),
                "fee_paise": _parse_int_paise(r["fee"], "fee", "razorpay_payments"),
                "tax_paise": _parse_int_paise(r["tax"], "tax", "razorpay_payments"),
                "paid_at": parse_unix_utc(r["created_at"]),
                "source": "csv",
            }
        )
    return out


def load_cashfree_payments(source: SourceType) -> list[dict[str, Any]]:
    """Load cashfree_payments.csv (amounts in rupees, payment_time DD-MM-YYYY HH:MM:SS IST)."""
    required = {
        "cf_payment_id",
        "order_id",
        "payment_amount",
        "payment_currency",
        "payment_status",
        "payment_group",
        "payment_time",
        "service_charge",
        "service_tax",
    }
    raw_rows = _open_csv_rows(source, required, "cashfree_payments")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        status_raw = r["payment_status"].upper()
        status = "captured" if status_raw == "SUCCESS" else "failed"
        out.append(
            {
                "gateway": "cashfree",
                "payment_id": r["cf_payment_id"],
                "order_id": r["order_id"] or None,
                "amount_paise": to_paise(r["payment_amount"]),
                "currency": (r["payment_currency"] or "INR").upper(),
                "status": status,
                "method": normalize_gateway_payment_method(r["payment_group"]),
                "fee_paise": to_paise(r["service_charge"]),
                "tax_paise": to_paise(r["service_tax"]),
                "paid_at": parse_ist_dd_mm_yyyy_hms(r["payment_time"]),
                "source": "csv",
            }
        )
    return out


def load_refunds(source: SourceType) -> list[dict[str, Any]]:
    """Load refunds.csv (amounts in rupees, created_at ISO 8601 IST)."""
    required = {"refund_id", "gateway", "order_id", "payment_id", "amount", "status", "created_at"}
    raw_rows = _open_csv_rows(source, required, "refunds")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        created_utc, _ = parse_ist_iso(r["created_at"])
        out.append(
            {
                "refund_id": r["refund_id"],
                "gateway": r["gateway"].lower(),
                "order_id": r["order_id"],
                "payment_id": r["payment_id"],
                "amount_paise": to_paise(r["amount"]),
                "status": r["status"].lower(),
                "created_at": created_utc,
                "source": "csv",
            }
        )
    return out


def load_chargebacks(source: SourceType) -> list[dict[str, Any]]:
    """Load chargebacks.csv (amounts in rupees, opened_at YYYY-MM-DD)."""
    required = {"dispute_id", "gateway", "payment_id", "amount", "reason", "status", "opened_at"}
    raw_rows = _open_csv_rows(source, required, "chargebacks")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        out.append(
            {
                "dispute_id": r["dispute_id"],
                "gateway": r["gateway"].lower(),
                "payment_id": r["payment_id"],
                "amount_paise": to_paise(r["amount"]),
                "reason": r["reason"],
                "status": r["status"].lower(),
                "opened_at": parse_iso_date(r["opened_at"]),
            }
        )
    return out


def load_razorpay_settlements(source: SourceType) -> list[dict[str, Any]]:
    """Load razorpay_settlements.csv (amounts/fee/tax already integer paise, YYYY-MM-DD)."""
    required = {"settlement_id", "type", "entity_id", "amount", "fee", "tax", "settled_on", "utr"}
    raw_rows = _open_csv_rows(source, required, "razorpay_settlements")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        out.append(
            {
                "settlement_id": r["settlement_id"],
                "gateway": "razorpay",
                "item_type": r["type"].lower(),
                "entity_id": r["entity_id"],
                "amount_paise": _parse_int_paise(r["amount"], "amount", "razorpay_settlements"),
                "fee_paise": _parse_int_paise(r["fee"], "fee", "razorpay_settlements"),
                "tax_paise": _parse_int_paise(r["tax"], "tax", "razorpay_settlements"),
                "settled_on": parse_iso_date(r["settled_on"]),
                "utr": r["utr"].upper(),
            }
        )
    return out


def load_cashfree_settlements(source: SourceType) -> list[dict[str, Any]]:
    """Load cashfree_settlements.csv (amounts in rupees, settlement_date DD/MM/YYYY)."""
    required = {
        "settlement_id",
        "transfer_type",
        "reference_id",
        "amount",
        "service_charge",
        "service_tax",
        "settlement_date",
        "utr_no",
    }
    raw_rows = _open_csv_rows(source, required, "cashfree_settlements")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        out.append(
            {
                "settlement_id": r["settlement_id"],
                "gateway": "cashfree",
                "item_type": r["transfer_type"].lower(),
                "entity_id": r["reference_id"],
                "amount_paise": to_paise(r["amount"]),
                "fee_paise": to_paise(r["service_charge"]),
                "tax_paise": to_paise(r["service_tax"]),
                "settled_on": parse_ddmmyyyy(r["settlement_date"]),
                "utr": r["utr_no"].upper(),
            }
        )
    return out


def load_cod_remittances(source: SourceType) -> list[dict[str, Any]]:
    """Load cod_remittances.csv (amounts in rupees, remittance_date YYYY-MM-DD)."""
    required = {
        "courier",
        "awb",
        "order_id",
        "cod_collected",
        "remitted_amount",
        "remittance_ref",
        "remittance_date",
    }
    raw_rows = _open_csv_rows(source, required, "cod_remittances")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        out.append(
            {
                "courier": r["courier"],
                "awb": r["awb"],
                "order_id": r["order_id"],
                "cod_collected_paise": to_paise(r["cod_collected"]),
                "remitted_amount_paise": to_paise(r["remitted_amount"]),
                "remittance_ref": r["remittance_ref"],
                "remittance_date": parse_iso_date(r["remittance_date"]),
            }
        )
    return out


def load_bank_statement(source: SourceType) -> list[dict[str, Any]]:
    """Load bank_statement.csv (date DD-Mon-YYYY, narration classification + row_hash)."""
    required = {"date", "narration", "credit", "debit", "balance"}
    raw_rows = _open_csv_rows(source, required, "bank_statement")
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        txn_date = parse_dd_mon_yyyy(r["date"])
        narration = r["narration"]
        txn_type, extracted_ref = classify_bank_narration(narration)
        credit_paise = to_paise(r["credit"])
        debit_paise = to_paise(r["debit"])
        balance_paise = to_paise(r["balance"])
        out.append(
            {
                "txn_date": txn_date,
                "narration": narration,
                "txn_type": txn_type,
                "extracted_ref": extracted_ref,
                "credit_paise": credit_paise,
                "debit_paise": debit_paise,
                "balance_paise": balance_paise,
                "row_hash": bank_row_hash(
                    txn_date, narration, credit_paise, debit_paise, balance_paise
                ),
            }
        )
    return out


def load_webhook_events_jsonl(source: str | Path) -> list[dict[str, Any]]:
    """Load webhook_events.jsonl (rupee amounts converted to paise, ISO IST -> UTC)."""
    out: list[dict[str, Any]] = []
    with open(source, mode="r", encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            raw = json.loads(line)
            event_utc, _ = parse_ist_iso(raw["at"])
            out.append(
                {
                    "gateway": str(raw.get("gateway", "")).lower(),
                    "event_type": str(raw.get("event", "")),
                    "payment_id": raw.get("payment_id"),
                    "order_id": raw.get("order_id"),
                    "refund_id": raw.get("refund_id"),
                    "amount_paise": webhook_amount_to_paise(raw["amount"])
                    if "amount" in raw and raw["amount"] is not None
                    else None,
                    "event_created_at": event_utc,
                }
            )
    return out

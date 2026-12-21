"""Webhook signature verification, idempotency, and monotonic state updates."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.engine.normalizers import parse_ist_iso, webhook_amount_to_paise
from app.models import GatewayPayment, Refund, StoreOrder, WebhookEvent


def compute_signature(secret: str, raw_body: bytes) -> str:
    """Compute lowercase hex HMAC-SHA256 matching data/webhook_emitter.py."""
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, raw_body: bytes, signature_header: str | None) -> bool:
    """Constant-time verification of X-Signature against the raw request body bytes."""
    if not secret or not signature_header:
        return False
    expected = compute_signature(secret, raw_body)
    return hmac.compare_digest(expected, signature_header.strip().lower())


def _safe_parse_json(raw_body: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {"raw": parsed}
    except Exception:
        return {"raw_parse_error": True}


def _record_rejected_event(
    db: Session,
    event_id_header: str | None,
    raw_body: bytes,
) -> None:
    payload = _safe_parse_json(raw_body)
    event_id = (event_id_header or payload.get("id") or f"rejected_{hashlib.sha256(raw_body).hexdigest()[:16]}")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    now = datetime.now(timezone.utc)
    try:
        evt_created_at = parse_ist_iso(payload["created_at"])[0] if payload.get("created_at") else now
    except Exception:
        evt_created_at = now

    evt = WebhookEvent(
        event_id=str(event_id),
        event_type=str(payload.get("type") or "unknown"),
        gateway=str(data.get("gateway") or "unknown").lower(),
        payment_id=data.get("payment_id"),
        order_id=data.get("order_id"),
        refund_id=data.get("refund_id"),
        amount_paise=None,
        event_created_at=evt_created_at,
        received_at=now,
        signature_valid=False,
        payload_json=payload,
        process_status="rejected_sig",
        processed_at=now,
    )
    db.add(evt)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def _apply_payment_event(
    db: Session,
    *,
    gateway: str,
    payment_id: str,
    order_id: str | None,
    amount_paise: int,
    new_status: str,
    event_created_at: datetime,
) -> str:
    """Apply payment webhook with monotonic transition guard (captured is terminal)."""
    existing = db.scalar(
        select(GatewayPayment).where(
            GatewayPayment.gateway == gateway,
            GatewayPayment.payment_id == payment_id,
        )
    )
    if existing is None:
        db.add(
            GatewayPayment(
                gateway=gateway,
                payment_id=payment_id,
                order_id=order_id,
                amount_paise=amount_paise,
                currency="INR",
                status=new_status,
                method="unknown",
                fee_paise=0,
                tax_paise=0,
                paid_at=event_created_at,
                source="webhook",
            )
        )
        return "processed"

    # Never downgrade captured -> failed (out-of-order protection)
    if existing.status == "captured" and new_status == "failed":
        return "ignored_out_of_order"

    if existing.status == "failed" and new_status == "captured":
        existing.status = "captured"
        existing.amount_paise = amount_paise
        if order_id and not existing.order_id:
            existing.order_id = order_id
        existing.paid_at = event_created_at
        return "processed"

    return "processed"


def _apply_refund_event(
    db: Session,
    *,
    gateway: str,
    refund_id: str,
    order_id: str,
    payment_id: str,
    amount_paise: int,
    new_status: str,
    event_created_at: datetime,
) -> str:
    """Apply refund webhook with monotonic transition guard (processed is terminal)."""
    existing = db.get(Refund, refund_id)
    if existing is None:
        db.add(
            Refund(
                refund_id=refund_id,
                gateway=gateway,
                order_id=order_id,
                payment_id=payment_id,
                amount_paise=amount_paise,
                status=new_status,
                created_at=event_created_at,
                source="webhook",
            )
        )
        return "processed"

    # Never downgrade processed -> failed (out-of-order protection)
    if existing.status == "processed" and new_status == "failed":
        return "ignored_out_of_order"

    if existing.status == "failed" and new_status == "processed":
        existing.status = "processed"
        existing.amount_paise = amount_paise
        existing.created_at = event_created_at
        return "processed"

    return "processed"


def process_webhook_event(
    db: Session,
    *,
    secret: str,
    raw_body: bytes,
    event_id_header: str | None,
    signature_header: str | None,
) -> tuple[int, dict[str, Any]]:
    """Verify signature, enforce idempotency, and apply monotonic state updates."""
    # 1. Verify HMAC-SHA256 against raw request bytes BEFORE trusting JSON
    if not verify_signature(secret, raw_body, signature_header):
        _record_rejected_event(db, event_id_header, raw_body)
        return 401, {"status": "rejected", "reason": "invalid_signature"}

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return 400, {"status": "rejected", "reason": "invalid_json"}

    if not isinstance(payload, dict):
        return 400, {"status": "rejected", "reason": "invalid_payload"}

    event_id = str(event_id_header or payload.get("id") or "").strip()
    event_type = str(payload.get("type") or "").strip()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    gateway = str(data.get("gateway") or "").strip().lower()
    payment_id = data.get("payment_id")
    order_id = data.get("order_id")
    refund_id = data.get("refund_id")
    amount_raw = data.get("amount")

    if not event_id or not event_type or not gateway:
        return 400, {"status": "rejected", "reason": "missing_required_fields"}

    amount_paise = webhook_amount_to_paise(amount_raw) if amount_raw is not None else None
    event_created_at, _ = parse_ist_iso(payload["created_at"])
    now = datetime.now(timezone.utc)

    # 2. Idempotency check (PRIMARY KEY on webhook_events.event_id)
    evt = WebhookEvent(
        event_id=event_id,
        event_type=event_type,
        gateway=gateway,
        payment_id=payment_id,
        order_id=order_id,
        refund_id=refund_id,
        amount_paise=amount_paise,
        event_created_at=event_created_at,
        received_at=now,
        signature_valid=True,
        payload_json=payload,
        process_status="processed",
        processed_at=now,
    )
    db.add(evt)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return 200, {"status": "duplicate", "event_id": event_id}

    # 3. Apply monotonic domain updates
    status_result = "processed"
    if event_type in ("payment.captured", "payment.failed") and payment_id and amount_paise is not None:
        new_status = "captured" if event_type == "payment.captured" else "failed"
        status_result = _apply_payment_event(
            db,
            gateway=gateway,
            payment_id=str(payment_id),
            order_id=str(order_id) if order_id else None,
            amount_paise=amount_paise,
            new_status=new_status,
            event_created_at=event_created_at,
        )
    elif (
        event_type in ("refund.processed", "refund.failed")
        and refund_id
        and payment_id
        and order_id
        and amount_paise is not None
    ):
        new_status = "processed" if event_type == "refund.processed" else "failed"
        status_result = _apply_refund_event(
            db,
            gateway=gateway,
            refund_id=str(refund_id),
            order_id=str(order_id),
            payment_id=str(payment_id),
            amount_paise=amount_paise,
            new_status=new_status,
            event_created_at=event_created_at,
        )

    # Mark orphan if order_id isn't in store_orders yet (only if not already ignored_out_of_order)
    if status_result == "processed" and order_id:
        known_order = db.get(StoreOrder, str(order_id))
        if known_order is None:
            status_result = "orphan"

    evt.process_status = status_result
    evt.processed_at = datetime.now(timezone.utc)
    db.commit()
    return 200, {"status": status_result, "event_id": event_id}

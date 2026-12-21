"""JSON API routes for totals, exceptions, CSV ingestion, and reconciliation runs."""
from __future__ import annotations

from collections import Counter
import io
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.engine.export import render_exceptions_csv
from app.engine.loaders import LoaderValidationError
from app.engine.normalizers import from_paise
from app.models import ReconciliationException
from app.notifications.digest import render_digest_html, render_digest_text
from app.notifications.resend_client import send_resend_email
from app.services.reconcile_service import (
    DEFAULT_DATA_DIR,
    DEFAULT_OUTPUT_CSV,
    compute_reconciliation_from_files,
    get_latest_run_info,
    ingest_csv_bytes,
    run_and_persist_reconciliation,
)

router = APIRouter(prefix="/api", tags=["api"])


class ExceptionStatusUpdate(BaseModel):
    status: Literal["open", "acknowledged", "resolved"]


@router.get("/totals")
def get_totals():
    """Return the exact net-bank-cash waterfall tie-out in paise and INR."""
    _, _, totals = compute_reconciliation_from_files(data_dir=DEFAULT_DATA_DIR)
    return totals


@router.get("/exceptions")
def list_exceptions(
    issue_type: str | None = Query(default=None),
    severity: str | None = Query(default=None),
    order_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Paginated, filterable list of reconciliation exceptions."""
    latest_run_id, _ = get_latest_run_info(db)

    if latest_run_id is not None:
        stmt = select(ReconciliationException).where(ReconciliationException.run_id == latest_run_id)
        if issue_type:
            stmt = stmt.where(ReconciliationException.issue_type == issue_type)
        if severity:
            stmt = stmt.where(ReconciliationException.severity == severity)
        if order_id:
            stmt = stmt.where(ReconciliationException.order_id.ilike(f"%{order_id}%"))
        if status:
            stmt = stmt.where(ReconciliationException.status == status)

        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(ReconciliationException.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        items = [
            {
                "id": r.id,
                "run_id": r.run_id,
                "issue_type": r.issue_type,
                "severity": r.severity,
                "order_id": r.order_id,
                "payment_id": r.payment_id,
                "amount_paise": r.amount_paise,
                "amount_inr": str(from_paise(r.amount_paise)),
                "explanation": r.explanation,
                "status": r.status,
            }
            for r in rows
        ]
        return {"total": total, "page": page, "page_size": page_size, "items": items}

    # Fallback: compute live from files if DB has not persisted a run yet
    _, exceptions, _ = compute_reconciliation_from_files(data_dir=DEFAULT_DATA_DIR)
    filtered = exceptions
    if issue_type:
        filtered = [e for e in filtered if e.issue_type == issue_type]
    if severity:
        filtered = [e for e in filtered if e.severity == severity]
    if order_id:
        needle = order_id.lower()
        filtered = [e for e in filtered if needle in e.order_id.lower()]
    if status and status != "open":
        filtered = []

    total = len(filtered)
    start = (page - 1) * page_size
    page_items = filtered[start : start + page_size]
    items = [
        {
            "id": None,
            "run_id": None,
            "issue_type": e.issue_type,
            "severity": e.severity,
            "order_id": e.order_id,
            "payment_id": e.payment_id,
            "amount_paise": e.amount_paise,
            "amount_inr": str(from_paise(e.amount_paise)),
            "explanation": e.explanation,
            "status": "open",
        }
        for e in page_items
    ]
    return {"total": total, "page": page, "page_size": page_size, "items": items}


@router.get("/exceptions/export")
def export_exceptions_endpoint():
    """Stream exceptions.csv with the exact required 5-column header."""
    if DEFAULT_OUTPUT_CSV.exists():
        content = DEFAULT_OUTPUT_CSV.read_text(encoding="utf-8")
    else:
        _, exceptions, _ = compute_reconciliation_from_files(data_dir=DEFAULT_DATA_DIR)
        content = render_exceptions_csv(exceptions)

    return StreamingResponse(
        io.StringIO(content),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="exceptions.csv"'},
    )


@router.patch("/exceptions/{exc_id}")
def update_exception_status(
    exc_id: int,
    body: ExceptionStatusUpdate,
    db: Session = Depends(get_db),
):
    """Mark a persisted exception as open, acknowledged, or resolved."""
    rec = db.get(ReconciliationException, exc_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Exception not found")
    rec.status = body.status
    db.commit()
    return {"id": rec.id, "status": rec.status}


@router.post("/ingest/csv")
async def ingest_csv_endpoint(
    files: list[UploadFile] = File(...),
    file_type: str | None = Form(default=None),
    db: Session = Depends(get_db),
):
    """Accept one or more CSV uploads, validate headers, and upsert idempotently."""
    if not files:
        raise HTTPException(status_code=422, detail="No files uploaded.")

    results = []
    for upload in files:
        content_type = (upload.content_type or "").lower()
        if content_type and content_type not in (
            "text/csv",
            "application/csv",
            "application/vnd.ms-excel",
            "application/octet-stream",
            "text/plain",
        ):
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported MIME type '{content_type}' for file '{upload.filename}'.",
            )
        raw_bytes = await upload.read()
        if not raw_bytes or not raw_bytes.strip():
            raise HTTPException(
                status_code=422,
                detail=f"Uploaded file '{upload.filename}' is empty (0 bytes).",
            )
        try:
            res = ingest_csv_bytes(
                db=db,
                filename=upload.filename,
                raw_bytes=raw_bytes,
                explicit_type=file_type if len(files) == 1 else None,
            )
            results.append(res)
        except LoaderValidationError as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {
        "status": "ok",
        "files_processed": len(results),
        "total_upserted": sum(r["upserted"] for r in results),
        "results": results,
    }


@router.post("/reconcile/run")
def run_reconcile_endpoint(db: Session = Depends(get_db)):
    """Execute full reconciliation, export output/exceptions.csv, and persist to DB."""
    try:
        summary = run_and_persist_reconciliation(
            db=db,
            data_dir=DEFAULT_DATA_DIR,
            output_csv=DEFAULT_OUTPUT_CSV,
        )
        return summary
    except Exception as exc:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "error_type": exc.__class__.__name__,
                "detail": str(exc),
            },
        )


@router.post("/alerts/digest")
def send_digest_endpoint():
    """Render and send the reconciliation exception digest email via Resend.

    Never crashes on missing API key or upstream failure; returns 200 with status.
    """
    settings = get_settings()
    _, exceptions, totals = compute_reconciliation_from_files(data_dir=DEFAULT_DATA_DIR)
    counts = dict(sorted(Counter(e.issue_type for e in exceptions).items()))
    to_email = (
        settings.resend_digest_to
        or settings.alert_recipient_email
        or settings.resend_from_email
    )
    html = render_digest_html(totals, counts, dashboard_url=settings.dashboard_url)
    text = render_digest_text(totals, counts, dashboard_url=settings.dashboard_url)

    result = send_resend_email(
        api_key=settings.resend_api_key,
        from_email=settings.resend_from_email,
        to_email=to_email,
        subject=f"Payment Reconciliation Digest ({len(exceptions)} exceptions)",
        html=html,
        text=text,
    )
    return {
        "status": "sent" if result.ok else "failed",
        "ok": result.ok,
        "to": to_email,
        "message_id": result.message_id,
        "error": result.error,
        "attempts": result.attempts,
        "total_exceptions": len(exceptions),
    }

"""Server-rendered Jinja2 + HTMX-compatible page routes."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.engine.normalizers import from_paise
from app.models import WebhookEvent
from app.services.reconcile_service import (
    DEFAULT_DATA_DIR,
    compute_reconciliation_from_files,
    get_latest_run_info,
    get_order_trace,
    get_webhook_health,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["pages"])


def _filter_exceptions(exceptions, issue_type: str | None, severity: str | None, q: str | None):
    out = exceptions
    if issue_type:
        out = [e for e in out if e.issue_type == issue_type]
    if severity:
        out = [e for e in out if e.severity == severity]
    if q:
        needle = q.strip().lower()
        out = [
            e
            for e in out
            if needle in e.order_id.lower()
            or needle in e.payment_id.lower()
            or needle in e.explanation.lower()
        ]
    return out


@router.get("/", response_class=HTMLResponse)
def dashboard_page(request: Request, db: Session = Depends(get_db)):
    ctx, exceptions, totals = compute_reconciliation_from_files(data_dir=DEFAULT_DATA_DIR)
    counts_by_type = sorted(Counter(e.issue_type for e in exceptions).items())
    counts_by_severity = Counter(e.severity for e in exceptions)
    run_id, last_run_at = get_latest_run_info(db)
    wh_health = get_webhook_health(db)
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "active_nav": "dashboard",
            "totals": totals,
            "total_exceptions": len(exceptions),
            "counts_by_type": counts_by_type,
            "counts_by_severity": counts_by_severity,
            "backfilled_count": len(ctx.backfilled_payment_ids),
            "last_run_id": run_id,
            "last_run_at": last_run_at,
            "wh_health": wh_health,
        },
    )


@router.get("/exceptions", response_class=HTMLResponse)
def exceptions_page(
    request: Request,
    issue_type: str = Query(default=""),
    severity: str = Query(default=""),
    q: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    db: Session = Depends(get_db),
):
    _, exceptions, _ = compute_reconciliation_from_files(data_dir=DEFAULT_DATA_DIR)
    all_types = sorted({e.issue_type for e in exceptions})
    filtered = _filter_exceptions(exceptions, issue_type or None, severity or None, q or None)
    total = len(filtered)
    start = (page - 1) * page_size
    page_items = filtered[start : start + page_size]
    run_id, last_run_at = get_latest_run_info(db)
    return templates.TemplateResponse(
        request=request,
        name="exceptions.html",
        context={
            "active_nav": "exceptions",
            "items": page_items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "all_types": all_types,
            "issue_type": issue_type,
            "severity": severity,
            "q": q,
            "from_paise": from_paise,
            "last_run_id": run_id,
            "last_run_at": last_run_at,
        },
    )


@router.get("/exceptions/partial", response_class=HTMLResponse)
def exceptions_partial(
    request: Request,
    issue_type: str = Query(default=""),
    severity: str = Query(default=""),
    q: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
):
    _, exceptions, _ = compute_reconciliation_from_files(data_dir=DEFAULT_DATA_DIR)
    filtered = _filter_exceptions(exceptions, issue_type or None, severity or None, q or None)
    total = len(filtered)
    start = (page - 1) * page_size
    page_items = filtered[start : start + page_size]
    return templates.TemplateResponse(
        request=request,
        name="_exceptions_rows.html",
        context={
            "items": page_items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "issue_type": issue_type,
            "severity": severity,
            "q": q,
            "from_paise": from_paise,
        },
    )


@router.get("/uploads", response_class=HTMLResponse)
def uploads_page(request: Request, db: Session = Depends(get_db)):
    run_id, last_run_at = get_latest_run_info(db)
    return templates.TemplateResponse(
        request=request,
        name="uploads.html",
        context={
            "active_nav": "uploads",
            "last_run_id": run_id,
            "last_run_at": last_run_at,
        },
    )


@router.get("/webhooks", response_class=HTMLResponse)
def webhooks_page(request: Request, db: Session = Depends(get_db)):
    events = db.scalars(
        select(WebhookEvent).order_by(WebhookEvent.received_at.desc()).limit(100)
    ).all()
    wh_health = get_webhook_health(db)
    run_id, last_run_at = get_latest_run_info(db)
    return templates.TemplateResponse(
        request=request,
        name="webhooks.html",
        context={
            "active_nav": "webhooks",
            "events": events,
            "wh_health": wh_health,
            "from_paise": from_paise,
            "last_run_id": run_id,
            "last_run_at": last_run_at,
        },
    )


@router.get("/orders/{order_id}", response_class=HTMLResponse)
def order_detail_page(order_id: str, request: Request, db: Session = Depends(get_db)):
    trace = get_order_trace(order_id=order_id, db=db, data_dir=DEFAULT_DATA_DIR)
    if trace is None:
        raise HTTPException(status_code=404, detail=f"Order '{order_id}' not found")
    run_id, last_run_at = get_latest_run_info(db)
    return templates.TemplateResponse(
        request=request,
        name="order_detail.html",
        context={
            "active_nav": "exceptions",
            "last_run_id": run_id,
            "last_run_at": last_run_at,
            **trace,
        },
    )

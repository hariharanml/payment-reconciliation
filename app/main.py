from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.engine.webhook import process_webhook_event
from app.routers import api, pages

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Deterministic payment reconciliation engine and dashboard.",
)

app.include_router(api.router)
app.include_router(pages.router)


@app.get("/health", tags=["system"])
def health_check(db: Session = Depends(get_db)):
    """Health check endpoint verifying API liveness and database connectivity."""
    try:
        db.execute(text("SELECT 1"))
        db_status = "ok"
    except SQLAlchemyError as exc:
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "version": settings.app_version,
                "environment": settings.environment,
                "database": "unavailable",
                "detail": str(exc.__class__.__name__),
            },
        )

    return {
        "status": "ok",
        "version": settings.app_version,
        "environment": settings.environment,
        "database": db_status,
    }


@app.post("/webhooks/payments", tags=["webhooks"])
async def receive_payment_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    """Receive and verify gateway webhook events (HMAC-SHA256 over raw body)."""
    raw_body = await request.body()
    event_id_header = request.headers.get("X-Event-Id")
    signature_header = request.headers.get("X-Signature")
    runtime_settings = get_settings()

    status_code, body = process_webhook_event(
        db=db,
        secret=runtime_settings.webhook_secret,
        raw_body=raw_body,
        event_id_header=event_id_header,
        signature_header=signature_header,
    )
    return JSONResponse(status_code=status_code, content=body)

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Deterministic payment reconciliation engine and dashboard.",
)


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

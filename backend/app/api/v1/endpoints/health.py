import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.languages import list_supported_languages_payload
from app.db.session import get_db
from app.schemas.chat import SupportedLanguageResponse
from app.schemas.health import DatabaseHealthResponse, HealthResponse

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["health"])
def health_check() -> HealthResponse:
    """Return service health status."""
    settings = get_settings()
    return HealthResponse(status="healthy", service=settings.app_name)


@router.get("/health/db", response_model=DatabaseHealthResponse, tags=["health"])
def database_health_check(db: Session = Depends(get_db)) -> DatabaseHealthResponse:
    """Verify database connectivity by executing SELECT 1."""
    settings = get_settings()
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.exception("Database health check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection failed.",
        ) from exc

    return DatabaseHealthResponse(
        status="healthy",
        service=settings.app_name,
        database="connected",
    )


@router.get("/languages", response_model=list[SupportedLanguageResponse], tags=["languages"])
def list_supported_languages() -> list[SupportedLanguageResponse]:
    """Return the centralized list of supported reading and companion languages."""
    return [
        SupportedLanguageResponse.model_validate(item)
        for item in list_supported_languages_payload()
    ]

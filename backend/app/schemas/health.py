from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Response schema for the API health check endpoint."""

    status: str
    service: str


class DatabaseHealthResponse(BaseModel):
    """Response schema for the database health check endpoint."""

    status: str
    service: str
    database: str

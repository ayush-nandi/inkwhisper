from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.core.config import get_settings
from app.db.session import get_db, get_engine, get_session_factory
from app.main import app

client = TestClient(app)


def test_health_check_returns_healthy_status() -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "InkWhisper API",
    }


def test_health_check_allows_local_frontend_origin() -> None:
    origin = "http://localhost:5173"
    response = client.get("/api/v1/health", headers={"Origin": origin})

    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == origin


def test_database_health_check_returns_connected() -> None:
    mock_session = MagicMock()

    def override_get_db():
        yield mock_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = client.get("/api/v1/health/db")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "InkWhisper API",
        "database": "connected",
    }
    mock_session.execute.assert_called_once()
    executed_statement = mock_session.execute.call_args.args[0]
    assert str(executed_statement) == "SELECT 1"


def test_database_health_check_returns_503_on_database_error() -> None:
    mock_session = MagicMock()
    mock_session.execute.side_effect = OperationalError(
        "SELECT 1",
        {},
        Exception("connection refused"),
    )

    def override_get_db():
        yield mock_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = client.get("/api/v1/health/db")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.json() == {"detail": "Database connection failed."}


def test_get_db_closes_session_after_use(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_session = MagicMock()
    mock_factory = MagicMock(return_value=mock_session)
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: mock_factory)

    generator = get_db()
    yielded = next(generator)
    assert yielded is mock_session
    mock_session.close.assert_not_called()

    with pytest.raises(StopIteration):
        next(generator)
    mock_session.close.assert_called_once()


def test_get_db_closes_session_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_session = MagicMock()
    mock_factory = MagicMock(return_value=mock_session)
    monkeypatch.setattr("app.db.session.get_session_factory", lambda: mock_factory)

    generator = get_db()
    next(generator)
    with pytest.raises(RuntimeError, match="boom"):
        generator.throw(RuntimeError("boom"))
    mock_session.close.assert_called_once()


def test_get_engine_raises_when_database_url_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    try:
        with pytest.MonkeyPatch.context() as ctx:
            ctx.setattr(
                "app.db.session.get_settings",
                lambda: get_settings().model_copy(update={"database_url": None}),
            )
            with pytest.raises(RuntimeError, match="DATABASE_URL is not configured"):
                get_engine()
    finally:
        get_settings.cache_clear()
        get_engine.cache_clear()
        get_session_factory.cache_clear()

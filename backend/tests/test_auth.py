import time
import uuid
from unittest.mock import MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import clear_jwks_cache
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app

TEST_SUPABASE_URL = "https://auth-test.supabase.co"
TEST_ISSUER = f"{TEST_SUPABASE_URL}/auth/v1"
TEST_HS_SECRET = "dummy-hs256-jwt-secret-never-log-this-value-123456"


def _make_hs256_token(
    *,
    sub: str | None = None,
    email: str = "reader@example.com",
    role: str = "authenticated",
    aud: str = "authenticated",
    iss: str = TEST_ISSUER,
    exp_offset: int = 3600,
    secret: str = TEST_HS_SECRET,
) -> str:
    payload: dict = {
        "aud": aud,
        "iss": iss,
        "exp": int(time.time()) + exp_offset,
        "email": email,
        "role": role,
    }
    if sub is not None:
        payload["sub"] = sub
    return jwt.encode(payload, secret, algorithm="HS256")


@pytest.fixture
def auth_client():
    clear_jwks_cache()
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    settings = Settings(
        _env_file=None,
        auth_required=True,
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
        supabase_jwt_audience="authenticated",
    )
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings

    client = TestClient(app)
    try:
        yield client, settings
    finally:
        clear_jwks_cache()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_health_remains_public_when_auth_required(auth_client) -> None:
    client, _ = auth_client
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"


def test_protected_routes_reject_missing_and_invalid_tokens(
    auth_client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _ = auth_client
    user_id = str(uuid.uuid4())
    expired = _make_hs256_token(sub=user_id, exp_offset=-60)
    wrong_aud = _make_hs256_token(sub=user_id, aud="wrong-audience")
    wrong_iss = _make_hs256_token(sub=user_id, iss="https://evil.example/auth/v1")
    bad_sig = _make_hs256_token(sub=user_id, secret="different-secret-value-0000000000")
    bad_sub = _make_hs256_token(sub="not-a-uuid")
    missing_sub = _make_hs256_token(sub=None)

    with caplog.at_level("INFO", logger="app.core.auth"):
        assert client.get("/api/v1/books").status_code == 401
        assert (
            client.get(
                "/api/v1/books",
                headers={"Authorization": "Basic abc123"},
            ).status_code
            == 401
        )
        for bad_token in (expired, wrong_aud, wrong_iss, bad_sig, bad_sub, missing_sub, "not.a.jwt"):
            resp = client.get(
                "/api/v1/books",
                headers={"Authorization": f"Bearer {bad_token}"},
            )
            assert resp.status_code == 401
            assert TEST_HS_SECRET not in resp.text
            assert bad_token not in resp.text

        # Chat endpoints also require auth.
        book_id = uuid.uuid4()
        assert client.get(f"/api/v1/books/{book_id}/chat/history").status_code == 401
        assert (
            client.post(
                f"/api/v1/books/{book_id}/chat",
                json={"question": "Hello"},
            ).status_code
            == 401
        )

    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert TEST_HS_SECRET not in logs
    assert expired not in logs
    assert bad_sig not in logs


def test_valid_hs256_token_allows_protected_routes(auth_client) -> None:
    client, _ = auth_client
    token = _make_hs256_token(sub=str(uuid.uuid4()))
    resp = client.get(
        "/api/v1/books",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert resp.json() == []


def test_valid_asymmetric_rs256_token_via_mocked_jwks(
    auth_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = auth_client
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()

    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "email": "asymmetric@example.com",
            "role": "authenticated",
            "aud": "authenticated",
            "iss": TEST_ISSUER,
            "exp": int(time.time()) + 3600,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "test-kid-1"},
    )

    mock_signing_key = MagicMock()
    mock_signing_key.key = public_key
    mock_jwks = MagicMock()
    mock_jwks.get_signing_key_from_jwt.return_value = mock_signing_key
    monkeypatch.setattr("app.core.auth._get_jwks_client", lambda _url: mock_jwks)

    resp = client.get(
        "/api/v1/books",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert resp.json() == []


def test_staged_rollout_allows_unauthenticated_when_auth_disabled(auth_client) -> None:
    client, _ = auth_client
    staged_settings = Settings(
        _env_file=None,
        auth_required=False,
        supabase_url=TEST_SUPABASE_URL,
        supabase_jwt_secret=TEST_HS_SECRET,
    )
    app.dependency_overrides[get_settings] = lambda: staged_settings
    resp = client.get("/api/v1/books")
    assert resp.status_code == 200
    assert resp.json() == []

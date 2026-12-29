import httpx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import models
from auth import create_access_token, get_db, hash_password
from database import Base
from llm_config import SUPPORTED_GROQ_MODELS, settings_for_organization
from main import app


engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
Base.metadata.create_all(engine)


def override_db():
    with Session(engine, autoflush=False) as db:
        yield db


app.dependency_overrides[get_db] = override_db
client = TestClient(app)
super_admin_id = 0


def setup_function():
    global super_admin_id
    app.dependency_overrides[get_db] = override_db
    with Session(engine) as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())
        organization = models.Organization(name="System Administration")
        db.add(organization)
        db.flush()
        super_admin = models.Admin(
            org_id=organization.id,
            email="admin@einterview.com",
            password_hash=hash_password("super-admin-password"),
            is_super_admin=True,
        )
        db.add(super_admin)
        db.commit()
        super_admin_id = super_admin.id


def token_headers(admin_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(str(admin_id), 'admin')}"}


def super_admin_headers() -> dict[str, str]:
    return token_headers(super_admin_id)


def create_tenant_admin(email: str, org_name: str):
    return client.post(
        "/admin/admins",
        headers=super_admin_headers(),
        json={
            "email": email,
            "organization_name": org_name,
            "password": "tenant-admin-password",
        },
    )


def test_super_admin_creates_isolated_tenant_and_tenant_sets_encrypted_llm_config(
    monkeypatch,
):
    monkeypatch.setenv("LLM_CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("LLM_MODE", "litellm")
    monkeypatch.setenv("LITELLM_URL", "https://llm.example/v1")

    captured_requests: list[tuple[str, dict]] = []

    def fake_get(url, **kwargs):
        captured_requests.append((url, kwargs))
        return httpx.Response(
            200,
            json={"data": [{"id": "provider/model-a"}, {"id": "openai/gpt-oss-20b"}]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("llm_config.httpx.get", fake_get)

    created = create_tenant_admin("first@example.com", "First Organization")
    assert created.status_code == 201
    tenant = created.json()
    assert tenant["organization_name"] == "First Organization"
    assert tenant["llm_model"] is None
    assert tenant["llm_api_key_configured"] is False

    login = client.post(
        "/auth/admin/login",
        json={"email": "first@example.com", "password": "tenant-admin-password"},
    )
    assert login.status_code == 200
    tenant_headers = {
        "Authorization": f"Bearer {login.json()['access_token']}",
        "Content-Type": "application/json",
    }

    supported_models = client.get("/admin/llm-settings/models", headers=tenant_headers)
    assert supported_models.status_code == 200
    assert supported_models.json() == list(SUPPORTED_GROQ_MODELS)

    response = client.put(
        "/admin/llm-settings",
        headers=tenant_headers,
        json={"model": "provider/model-a", "api_key": "secret-tenant-key"},
    )
    assert response.status_code == 200
    assert response.json() == {
        "model": "provider/model-a",
        "api_key_configured": True,
    }
    assert "secret-tenant-key" not in response.text
    assert captured_requests[0][0] == "https://llm.example/v1/models"
    assert (
        captured_requests[0][1]["headers"]["Authorization"]
        == "Bearer secret-tenant-key"
    )

    with Session(engine) as db:
        admin = db.get(models.Admin, tenant["id"])
        organization = db.get(models.Organization, tenant["organization_id"])
        assert organization.llm_api_key_encrypted != "secret-tenant-key"
        settings = settings_for_organization(db, admin.org_id)
        assert settings.model == "provider/model-a"
        assert settings.api_key == "secret-tenant-key"
        assert settings.endpoint == "https://llm.example/v1"

    settings_view = client.get("/admin/llm-settings", headers=tenant_headers)
    assert settings_view.status_code == 200
    assert "secret-tenant-key" not in settings_view.text


def test_llm_settings_rejects_invalid_key_and_unavailable_model_without_saving(
    monkeypatch,
):
    monkeypatch.setenv("LLM_CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("LLM_MODE", "litellm")
    monkeypatch.setenv("LITELLM_URL", "https://api.groq.com/openai/v1")

    tenant = create_tenant_admin("verify@example.com", "Verify Organization").json()
    login = client.post(
        "/auth/admin/login",
        json={"email": "verify@example.com", "password": "tenant-admin-password"},
    )
    tenant_headers = {
        "Authorization": f"Bearer {login.json()['access_token']}",
        "Content-Type": "application/json",
    }

    monkeypatch.setattr(
        "llm_config.httpx.get",
        lambda url, **kwargs: httpx.Response(401, request=httpx.Request("GET", url)),
    )
    bad_key = client.put(
        "/admin/llm-settings",
        headers=tenant_headers,
        json={"model": "openai/gpt-oss-20b", "api_key": "bad-groq-key"},
    )
    assert bad_key.status_code == 400
    assert "Invalid Groq API key" in bad_key.json()["detail"]

    with Session(engine) as db:
        org = db.get(models.Organization, tenant["organization_id"])
        assert org.llm_model is None
        assert org.llm_api_key_encrypted is None

    monkeypatch.setattr(
        "llm_config.httpx.get",
        lambda url, **kwargs: httpx.Response(
            200,
            json={"data": [{"id": "openai/gpt-oss-20b"}]},
            request=httpx.Request("GET", url),
        ),
    )
    unavailable_model = client.put(
        "/admin/llm-settings",
        headers=tenant_headers,
        json={"model": "openai/gpt-oss-120b", "api_key": "valid-groq-key"},
    )
    assert unavailable_model.status_code == 400
    assert "not available" in unavailable_model.json()["detail"]

    with Session(engine) as db:
        org = db.get(models.Organization, tenant["organization_id"])
        assert org.llm_model is None
        assert org.llm_api_key_encrypted is None


def test_tenant_admin_cannot_access_another_tenant_or_admin_management():
    first = create_tenant_admin("first@example.com", "First Organization").json()
    second = create_tenant_admin("second@example.com", "Second Organization").json()
    first_token = client.post(
        "/auth/admin/login",
        json={"email": "first@example.com", "password": "tenant-admin-password"},
    ).json()["access_token"]
    second_token = client.post(
        "/auth/admin/login",
        json={"email": "second@example.com", "password": "tenant-admin-password"},
    ).json()["access_token"]
    first_headers = {"Authorization": f"Bearer {first_token}"}
    second_headers = {"Authorization": f"Bearer {second_token}"}

    event = client.post(
        "/events",
        headers={**first_headers, "Content-Type": "application/json"},
        json={"name": "Private Event"},
    )
    assert event.status_code == 201
    event_id = event.json()["id"]
    assert client.get("/events", headers=second_headers).json() == []
    assert client.get(f"/events/{event_id}", headers=second_headers).status_code == 404
    assert client.get("/admin/admins", headers=first_headers).status_code == 403
    assert first["organization_id"] != second["organization_id"]


def test_super_admin_can_manage_admins_but_cannot_access_tenant_events():
    create_tenant_admin("first@example.com", "First Organization")

    admins = client.get("/admin/admins", headers=super_admin_headers())
    assert admins.status_code == 200
    assert [item["email"] for item in admins.json()] == ["first@example.com"]
    assert client.get("/events", headers=super_admin_headers()).status_code == 403


def test_organization_self_registration_requires_super_admin_approval():
    registered = client.post(
        "/auth/admin/register",
        json={
            "organization_name": "Pending Corp",
            "email": "pending@example.com",
            "password": "pending-admin-password",
        },
    )
    assert registered.status_code == 201
    pending_headers = {"Authorization": f"Bearer {registered.json()['access_token']}"}

    profile = client.get("/auth/admin/me", headers=pending_headers)
    assert profile.status_code == 200
    assert profile.json()["organization_name"] == "Pending Corp"
    assert profile.json()["organization_approval_status"] == "pending"

    blocked_events = client.get("/events", headers=pending_headers)
    assert blocked_events.status_code == 403
    assert "pending super admin approval" in blocked_events.json()["detail"].lower()

    blocked_llm = client.get("/admin/llm-settings", headers=pending_headers)
    assert blocked_llm.status_code == 403

    admins = client.get("/admin/admins", headers=super_admin_headers())
    assert admins.status_code == 200
    pending_record = admins.json()[0]
    assert pending_record["organization_name"] == "Pending Corp"
    assert pending_record["organization_approval_status"] == "pending"

    approved = client.post(
        f"/admin/organizations/{pending_record['organization_id']}/approve",
        headers=super_admin_headers(),
    )
    assert approved.status_code == 200
    assert approved.json()["organization_approval_status"] == "approved"

    assert client.get("/events", headers=pending_headers).status_code == 200
    assert client.get("/admin/llm-settings", headers=pending_headers).status_code == 200

    rejected = client.post(
        f"/admin/organizations/{pending_record['organization_id']}/reject",
        headers=super_admin_headers(),
    )
    assert rejected.status_code == 200
    assert rejected.json()["organization_approval_status"] == "rejected"
    assert client.get("/events", headers=pending_headers).status_code == 403

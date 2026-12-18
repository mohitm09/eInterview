from io import BytesIO

import pytest
from docx import Document
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from fastapi.testclient import TestClient

import models
from auth import get_db, hash_password
from database import Base
from main import app
from resume import extract_resume_text, mock_extract_skills


engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
Base.metadata.create_all(engine)


def override_db():
    with Session(engine) as db:
        yield db


app.dependency_overrides[get_db] = override_db
client = TestClient(app)
candidate_id = 0


@pytest.fixture(autouse=True)
def setup_function(tmp_path, monkeypatch):
    global candidate_id
    app.dependency_overrides[get_db] = override_db
    monkeypatch.setenv("LLM_MODE", "mock")
    monkeypatch.setenv("RESUME_STORAGE_DIR", str(tmp_path))

    with Session(engine) as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())

        organization = models.Organization(name="Resume Organization")
        db.add(organization)
        db.flush()

        admin = models.Admin(
            org_id=organization.id,
            email="admin@example.com",
            password_hash=hash_password("admin-password"),
        )
        db.add(admin)

        event = models.Event(org_id=organization.id, name="Resume Event")
        db.add(event)
        db.flush()

        candidate = models.Candidate(
            event_id=event.id,
            name="Test Candidate",
            email="candidate@example.com",
            interview_id="INT-RESUME",
            password_hash=hash_password("candidate-password"),
        )
        db.add(candidate)
        db.commit()
        candidate_id = candidate.id


def admin_headers():
    response = client.post(
        "/auth/admin/login",
        json={"email": "admin@example.com", "password": "admin-password"},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_docx_text_extraction():
    document = Document()
    document.add_paragraph("Experienced in Python, FastAPI, PostgreSQL, and Docker.")
    output = BytesIO()
    document.save(output)

    text = extract_resume_text("candidate.docx", output.getvalue())
    assert "Python" in text
    assert "FastAPI" in text
    assert "Docker" in text


def test_mock_structured_skill_extraction():
    extracted = mock_extract_skills(
        "Software engineer skilled in Python, FastAPI, PostgreSQL, Docker and React."
    )
    assert extracted.skills == ["Python", "React", "FastAPI", "PostgreSQL", "Docker"]


def test_resume_upload_updates_candidate():
    document = Document()
    document.add_paragraph("Developer with Python, React, Docker and PostgreSQL experience.")
    output = BytesIO()
    document.save(output)

    response = client.post(
        f"/candidates/{candidate_id}/resume",
        files={"resume": ("candidate.docx", output.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        headers=admin_headers(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "resume_processed"
    assert body["skills"] == ["Docker", "PostgreSQL", "Python", "React"]
    assert body["resume_path"].endswith(".docx")

    detail = client.get(f"/candidates/{candidate_id}", headers=admin_headers())
    assert detail.status_code == 200
    assert detail.json()["skills"] == body["skills"]


def test_resume_rejects_empty_and_unsupported_files():
    empty = client.post(
        f"/candidates/{candidate_id}/resume",
        files={"resume": ("empty.docx", b"", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        headers=admin_headers(),
    )
    assert empty.status_code == 400

    unsupported = client.post(
        f"/candidates/{candidate_id}/resume",
        files={"resume": ("candidate.txt", b"Python and React", "text/plain")},
        headers=admin_headers(),
    )
    assert unsupported.status_code == 400

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from fastapi.testclient import TestClient

import models
from auth import get_db, hash_password
from database import Base
from main import app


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


def setup_function():
    app.dependency_overrides[get_db] = override_db
    with Session(engine) as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())

        organization = models.Organization(name="Test Organization")
        db.add(organization)
        db.flush()

        admin = models.Admin(
            org_id=organization.id,
            email="admin@example.com",
            password_hash=hash_password("admin-password"),
        )
        db.add(admin)

        event = models.Event(org_id=organization.id, name="Test Event")
        db.add(event)
        db.flush()

        sub_event = models.SubEvent(
            event_id=event.id,
            title="Python Developer",
            job_description="Build Python APIs",
        )
        db.add(sub_event)
        db.flush()

        candidate = models.Candidate(
            org_id=organization.id,
            name="Test Candidate",
            email="candidate@example.com",
            password_hash=hash_password("candidate-password"),
        )
        db.add(candidate)
        db.flush()

        assignment = models.CandidateAssignment(
            candidate_id=candidate.id,
            event_id=event.id,
            sub_event_id=sub_event.id,
            interview_id="INT-100",
        )
        db.add(assignment)
        db.commit()


def test_admin_login_and_protected_route():
    response = client.post(
        "/auth/admin/login",
        json={"email": "admin@example.com", "password": "admin-password"},
    )
    assert response.status_code == 200
    token = response.json()["access_token"]

    me = client.get(
        "/auth/admin/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me.status_code == 200
    assert me.json()["role"] == "admin"


def test_bad_admin_password_is_rejected():
    response = client.post(
        "/auth/admin/login",
        json={"email": "admin@example.com", "password": "wrong"},
    )
    assert response.status_code == 401


def test_candidate_join_and_role_protection():
    with Session(engine) as db:
        assignment = db.scalar(
            select(models.CandidateAssignment).where(
                models.CandidateAssignment.interview_id == "INT-100"
            )
        )
        assignment.resume_score = 60.0
        assignment.status = "shortlisted"
        db.commit()

    response = client.post(
        "/auth/candidate/join",
        json={"interview_id": "INT-100", "password": "candidate-password"},
    )
    assert response.status_code == 200
    assert response.json()["candidate_name"] == "Test Candidate"
    token = response.json()["access_token"]

    me = client.get(
        "/auth/candidate/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me.status_code == 200
    assert me.json()["role"] == "candidate"

    denied = client.get(
        "/auth/admin/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert denied.status_code == 403

    with Session(engine) as db:
        assignment = db.scalar(
            select(models.CandidateAssignment).where(
                models.CandidateAssignment.interview_id == "INT-100"
            )
        )
        assignment.resume_score = 59.99
        assignment.status = "not_shortlisted"
        db.commit()

    revoked = client.get(
        "/auth/candidate/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert revoked.status_code == 403


def test_candidate_below_shortlist_threshold_cannot_join():
    with Session(engine) as db:
        assignment = db.scalar(
            select(models.CandidateAssignment).where(
                models.CandidateAssignment.interview_id == "INT-100"
            )
        )
        assignment.resume_score = 59.99
        assignment.status = "not_shortlisted"
        db.commit()

    response = client.post(
        "/auth/candidate/join",
        json={"interview_id": "INT-100", "password": "candidate-password"},
    )
    assert response.status_code == 403
    assert response.json()["detail"] == "Candidate is not shortlisted for an interview"


def test_candidate_without_resume_score_cannot_join():
    response = client.post(
        "/auth/candidate/join",
        json={"interview_id": "INT-100", "password": "candidate-password"},
    )
    assert response.status_code == 403
    assert response.json()["detail"] == (
        "Resume must be scored before interview access is allowed"
    )


def test_bad_candidate_join_is_rejected():
    response = client.post(
        "/auth/candidate/join",
        json={"interview_id": "INT-100", "password": "wrong"},
    )
    assert response.status_code == 401


def test_missing_or_invalid_token_is_rejected():
    missing = client.get("/auth/admin/me")
    assert missing.status_code == 401

    invalid = client.get(
        "/auth/admin/me",
        headers={"Authorization": "Bearer invalid.token.value"},
    )
    assert invalid.status_code == 401

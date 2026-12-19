import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from fastapi.testclient import TestClient

import models
from auth import get_db, hash_password
from database import Base
from main import app
from scoring import cosine_similarity, embed_text, resume_score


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
event_id = 0


@pytest.fixture(autouse=True)
def setup_scoring(tmp_path, monkeypatch):
    global candidate_id, event_id
    app.dependency_overrides[get_db] = override_db
    monkeypatch.setenv("LLM_MODE", "mock")
    monkeypatch.setenv("RESUME_STORAGE_DIR", str(tmp_path))

    with Session(engine) as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())

        organization = models.Organization(name="Scoring Organization")
        db.add(organization)
        db.flush()

        admin = models.Admin(
            org_id=organization.id,
            email="admin@example.com",
            password_hash=hash_password("admin-password"),
        )
        db.add(admin)

        event = models.Event(org_id=organization.id, name="Scoring Event")
        db.add(event)
        db.flush()

        python_role = models.SubEvent(
            event_id=event.id,
            title="Python Engineer",
            job_description="Python FastAPI PostgreSQL Docker",
            jd_embedding=embed_text("Python FastAPI PostgreSQL Docker"),
        )
        frontend_role = models.SubEvent(
            event_id=event.id,
            title="Frontend Engineer",
            job_description="JavaScript TypeScript React",
            jd_embedding=embed_text("JavaScript TypeScript React"),
        )
        db.add_all([python_role, frontend_role])
        db.flush()

        candidate = models.Candidate(
            org_id=organization.id,
            name="Scored Candidate",
            email="candidate@example.com",
            password_hash=hash_password("candidate-password"),
        )
        db.add(candidate)
        db.flush()
        assignment = models.CandidateAssignment(
            candidate_id=candidate.id,
            event_id=event.id,
            interview_id="INT-SCORE",
        )
        db.add(assignment)
        db.commit()
        candidate_id = assignment.id
        event_id = assignment.event_id


def admin_headers():
    response = client.post(
        "/auth/admin/login",
        json={"email": "admin@example.com", "password": "admin-password"},
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_embedding_is_normalized_and_stable():
    first = embed_text("Python FastAPI PostgreSQL")
    second = embed_text("Python FastAPI PostgreSQL")
    assert len(first) == 384
    assert cosine_similarity(first, second) > 0.999


def test_cosine_similarity_and_resume_score_are_bounded():
    first = embed_text("Python FastAPI")
    same = embed_text("Python FastAPI")
    unrelated = embed_text("React JavaScript")
    assert cosine_similarity(first, same) > cosine_similarity(first, unrelated)
    score = resume_score(["Python", "FastAPI"], "Python FastAPI backend")
    assert 0.0 <= score <= 100.0


def test_sub_event_mapping_and_ranking():
    with Session(engine) as db:
        candidate = db.get(models.CandidateAssignment, candidate_id)
        candidate.skills = ["Python", "FastAPI", "PostgreSQL", "Docker"]
        candidate.status = "resume_processed"
        candidate.sub_event_id = db.scalar(
            select(models.SubEvent).where(
                models.SubEvent.title == "Python Engineer"
            )
        ).id
        candidate.resume_score = resume_score(
            candidate.skills,
            "Python FastAPI PostgreSQL Docker",
        )
        db.commit()

    headers = admin_headers()
    ranking = client.get(
        f"/events/{event_id}/candidates/ranking",
        headers=headers,
    )
    assert ranking.status_code == 200
    assert ranking.json()[0]["name"] == "Scored Candidate"
    assert ranking.json()[0]["sub_event_title"] == "Python Engineer"
    assert ranking.json()[0]["resume_score"] >= 50.0

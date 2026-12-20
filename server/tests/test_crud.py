from sqlalchemy import create_engine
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
        db.commit()


def admin_headers():
    response = client.post(
        "/auth/admin/login",
        json={"email": "admin@example.com", "password": "admin-password"},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_event_crud():
    headers = admin_headers()

    created = client.post(
        "/events",
        json={"name": "Engineering Hiring"},
        headers=headers,
    )
    assert created.status_code == 201
    event_id = created.json()["id"]

    listing = client.get("/events", headers=headers)
    assert listing.status_code == 200
    assert listing.json()[0]["name"] == "Engineering Hiring"

    updated = client.put(
        f"/events/{event_id}",
        json={"name": "Engineering Hiring 2026"},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Engineering Hiring 2026"

    deleted = client.delete(f"/events/{event_id}", headers=headers)
    assert deleted.status_code == 204
    assert client.get(f"/events/{event_id}", headers=headers).status_code == 404


def test_sub_event_crud():
    headers = admin_headers()
    event = client.post("/events", json={"name": "Platform Event"}, headers=headers)
    event_id = event.json()["id"]

    created = client.post(
        f"/events/{event_id}/sub-events",
        json={
            "title": "Backend Engineer",
            "job_description": "Build and maintain APIs",
        },
        headers=headers,
    )
    assert created.status_code == 201
    sub_event_id = created.json()["id"]

    listing = client.get(f"/events/{event_id}/sub-events", headers=headers)
    assert listing.status_code == 200
    assert listing.json()[0]["title"] == "Backend Engineer"

    updated = client.put(
        f"/sub-events/{sub_event_id}",
        json={"locked": True},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["locked"] is True

    deleted = client.delete(f"/sub-events/{sub_event_id}", headers=headers)
    assert deleted.status_code == 204


def test_candidate_create_list_and_get():
    headers = admin_headers()
    event = client.post("/events", json={"name": "Hiring Event"}, headers=headers)
    event_id = event.json()["id"]
    sub_event = client.post(
        f"/events/{event_id}/sub-events",
        json={"title": "Python Engineer", "job_description": "Python APIs"},
        headers=headers,
    )
    sub_event_id = sub_event.json()["id"]

    created = client.post(
        f"/events/{event_id}/candidates",
        json={
            "sub_event_id": sub_event_id,
            "name": "Ada Lovelace",
            "email": "ada@example.com",
            "phone": "1234567890",
            "password": "candidate-password",
        },
        headers=headers,
    )
    assert created.status_code == 201
    candidate = created.json()
    assert candidate["email"] == "ada@example.com"
    assert candidate["interview_id"].startswith("INT-")
    assert candidate["candidate_id"]

    directory = client.get("/candidates", headers=headers)
    assert directory.status_code == 200
    assert directory.json()[0]["email"] == "ada@example.com"

    listing = client.get(f"/events/{event_id}/candidates", headers=headers)
    assert listing.status_code == 200
    assert listing.json()[0]["name"] == "Ada Lovelace"

    detail = client.get(f"/candidates/{candidate['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["status"] == "pending"

    updated = client.put(
        f"/candidates/{candidate['id']}",
        json={
            "name": "Ada Byron",
            "phone": "555-0100",
            "sub_event_id": None,
            "password": "new-candidate-password",
        },
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Ada Byron"
    assert updated.json()["sub_event_id"] is None
    assert "password" not in updated.json()

    invalid_password = client.put(
        f"/candidates/{candidate['id']}",
        json={"password": "short"},
        headers=headers,
    )
    assert invalid_password.status_code == 422

    joined = client.post(
        "/auth/candidate/join",
        json={
            "interview_id": candidate["interview_id"],
            "password": "new-candidate-password",
        },
    )
    assert joined.status_code == 403
    assert joined.json()["detail"] == (
        "Resume must be scored before interview access is allowed"
    )

    deleted = client.delete(f"/candidates/{candidate['id']}", headers=headers)
    assert deleted.status_code == 204
    assert (
        client.get(f"/candidates/{candidate['id']}", headers=headers).status_code == 404
    )
    assert (
        client.get("/candidates", headers=headers).json()[0]["email"]
        == "ada@example.com"
    )


def test_existing_candidate_can_be_assigned_to_multiple_events():
    headers = admin_headers()
    first_event = client.post("/events", json={"name": "First"}, headers=headers).json()
    second_event = client.post(
        "/events", json={"name": "Second"}, headers=headers
    ).json()
    third_event = client.post("/events", json={"name": "Third"}, headers=headers).json()
    sub_events = {}
    for event in (first_event, second_event, third_event):
        response = client.post(
            f"/events/{event['id']}/sub-events",
            json={
                "title": f"Role for {event['name']}",
                "job_description": "Build software",
            },
            headers=headers,
        )
        sub_events[event["id"]] = response.json()

    first_assignment = client.post(
        f"/events/{first_event['id']}/candidates",
        json={
            "sub_event_id": sub_events[first_event["id"]]["id"],
            "name": "Shared Candidate",
            "email": "shared@example.com",
            "password": "shared-candidate-password",
        },
        headers=headers,
    )
    assert first_assignment.status_code == 201
    profile_id = first_assignment.json()["candidate_id"]

    assignments = [first_assignment.json()]
    for event in (second_event, third_event):
        response = client.post(
            f"/events/{event['id']}/candidates",
            json=(
                {
                    "candidate_id": profile_id,
                    "auto_assign_sub_event": True,
                }
                if event == third_event
                else {
                    "candidate_id": profile_id,
                    "sub_event_id": sub_events[event["id"]]["id"],
                }
            ),
            headers=headers,
        )
        assert response.status_code == 201
        assignments.append(response.json())

    assert all(assignment["candidate_id"] == profile_id for assignment in assignments)
    assert len({assignment["id"] for assignment in assignments}) == 3
    assert len({assignment["interview_id"] for assignment in assignments}) == 3
    assert assignments[-1]["auto_assign_sub_event"] is True

    with Session(engine) as db:
        for assignment_data in assignments:
            assignment = db.get(
                models.CandidateAssignment,
                assignment_data["id"],
            )
            if assignment.sub_event_id is None:
                assignment.sub_event_id = sub_events[assignment.event_id]["id"]
            assignment.resume_score = 60.0
            assignment.status = "shortlisted"
        db.commit()

    duplicate_profile = client.post(
        f"/events/{third_event['id']}/candidates",
        json={
            "name": "Shared Candidate",
            "email": "SHARED@example.com",
            "password": "shared-candidate-password",
        },
        headers=headers,
    )
    assert duplicate_profile.status_code == 409
    assert "Select the existing candidate" in duplicate_profile.json()["detail"]

    for assignment in assignments:
        joined = client.post(
            "/auth/candidate/join",
            json={
                "interview_id": assignment["interview_id"],
                "password": "shared-candidate-password",
            },
        )
        assert joined.status_code == 200

    duplicate_assignment = client.post(
        f"/events/{first_event['id']}/candidates",
        json={"candidate_id": profile_id},
        headers=headers,
    )
    assert duplicate_assignment.status_code == 409
    for event in (first_event, second_event, third_event):
        listing = client.get(
            f"/events/{event['id']}/candidates",
            headers=headers,
        )
        assert listing.status_code == 200
        assert listing.json()[0]["candidate_id"] == profile_id


def test_candidate_directory_and_assignments_are_organization_scoped():
    headers = admin_headers()
    event = client.post("/events", json={"name": "First"}, headers=headers).json()
    created = client.post(
        f"/events/{event['id']}/candidates",
        json={
            "name": "Private Candidate",
            "email": "private@example.com",
            "password": "private-candidate-password",
        },
        headers=headers,
    )
    assert created.status_code == 201

    with Session(engine) as db:
        organization = models.Organization(name="Other Organization")
        db.add(organization)
        db.flush()
        other_admin = models.Admin(
            org_id=organization.id,
            email="other-admin@example.com",
            password_hash=hash_password("other-admin-password"),
        )
        other_event = models.Event(
            org_id=organization.id,
            name="Other Event",
        )
        db.add_all([other_admin, other_event])
        db.commit()
        other_event_id = other_event.id

    login = client.post(
        "/auth/admin/login",
        json={
            "email": "other-admin@example.com",
            "password": "other-admin-password",
        },
    )
    other_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    directory = client.get("/candidates", headers=other_headers)
    assert directory.status_code == 200
    assert directory.json() == []

    assignment = client.post(
        f"/events/{other_event_id}/candidates",
        json={"candidate_id": created.json()["candidate_id"]},
        headers=other_headers,
    )
    assert assignment.status_code == 404


def test_crud_routes_require_admin_token():
    no_token = client.get("/events")
    assert no_token.status_code == 401

    bad_token = client.get(
        "/events",
        headers={"Authorization": "Bearer invalid.token.value"},
    )
    assert bad_token.status_code == 401


def test_candidate_rejects_sub_event_from_another_event():
    headers = admin_headers()
    first_event = client.post("/events", json={"name": "First"}, headers=headers)
    second_event = client.post("/events", json={"name": "Second"}, headers=headers)
    first_id = first_event.json()["id"]
    second_id = second_event.json()["id"]
    sub_event = client.post(
        f"/events/{first_id}/sub-events",
        json={"title": "Role", "job_description": "Description"},
        headers=headers,
    )

    created = client.post(
        f"/events/{second_id}/candidates",
        json={
            "sub_event_id": sub_event.json()["id"],
            "name": "Candidate",
            "email": "candidate@example.com",
            "password": "password",
        },
        headers=headers,
    )
    assert created.status_code == 400

    candidate_event = client.post(
        f"/events/{second_id}/candidates",
        json={
            "name": "Candidate",
            "email": "candidate@example.com",
            "password": "password",
        },
        headers=headers,
    )
    candidate_id = candidate_event.json()["id"]
    updated = client.put(
        f"/candidates/{candidate_id}",
        json={"sub_event_id": sub_event.json()["id"]},
        headers=headers,
    )
    assert updated.status_code == 400

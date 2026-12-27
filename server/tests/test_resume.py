from io import BytesIO
import pytest
from docx import Document
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from fastapi.testclient import TestClient
import httpx

import models
from auth import get_db, hash_password
from database import Base
from main import app
from resume import extract_resume_text, extract_skills, mock_extract_skills
from scoring import resume_score, shortlist_status_for_score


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
    monkeypatch.setenv("SUPABASE_URL", "https://project.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role")
    monkeypatch.setenv("SUPABASE_RESUME_BUCKET", "eInterview")
    monkeypatch.setenv("SUPABASE_RESUME_PREFIX", "resumes")

    def fake_upload(object_name, content, *, content_type):
        return f"eInterview/resumes/{object_name}"

    def fake_signed_url(resume_path, expires_in=3600):
        return "https://project.supabase.co/storage/v1/object/sign/resumes/test.docx"

    monkeypatch.setattr("main.upload_resume", fake_upload)
    monkeypatch.setattr("main.delete_resume", lambda resume_path: None)
    monkeypatch.setattr("main.create_resume_signed_url", fake_signed_url)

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
            interview_id="INT-RESUME",
        )
        db.add(assignment)
        db.commit()
        candidate_id = assignment.id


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


def test_groq_skill_extraction_uses_strict_json_schema(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "litellm")
    monkeypatch.setenv("LITELLM_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setenv("LLM_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["request"] = kwargs
        request = httpx.Request("POST", url)
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [{"message": {"content": '{"skills":["Python","FastAPI"]}'}}]
            },
        )

    monkeypatch.setattr("resume.httpx.post", fake_post)
    extracted = extract_skills("Python and FastAPI experience")

    assert extracted.skills == ["Python", "FastAPI"]
    assert captured["url"] == "https://api.groq.com/openai/v1/chat/completions"
    response_format = captured["request"]["json"]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"]["required"] == ["skills"]
    assert captured["request"]["json"]["reasoning_effort"] == "low"
    assert captured["request"]["json"]["max_completion_tokens"] == 2048


def test_resume_upload_updates_candidate():
    document = Document()
    document.add_paragraph(
        "Developer with Python, React, Docker and PostgreSQL experience."
    )
    output = BytesIO()
    document.save(output)

    response = client.post(
        f"/candidates/{candidate_id}/resume",
        files={
            "resume": (
                "candidate.docx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=admin_headers(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "resume_processed"
    assert body["skills"] == ["Docker", "PostgreSQL", "Python", "React"]
    assert body["resume_path"].endswith(".docx")
    assert body["sub_event_id"] is None
    assert body["resume_score"] is None
    assert body["auto_assign_sub_event"] is False

    detail = client.get(f"/candidates/{candidate_id}", headers=admin_headers())
    assert detail.status_code == 200
    assert detail.json()["skills"] == body["skills"]

    download = client.get(
        f"/candidates/{candidate_id}/resume/download",
        headers=admin_headers(),
    )
    assert download.status_code == 200
    assert download.json()["expires_in"] == 3600
    assert "/storage/v1/" in download.json()["signed_url"]


def test_auto_assignment_selects_sub_event_with_highest_resume_score():
    resume_text = "Python, FastAPI, PostgreSQL and Docker experience."
    with Session(engine) as db:
        assignment = db.get(models.CandidateAssignment, candidate_id)
        assignment.auto_assign_sub_event = True
        roles = [
            models.SubEvent(
                event_id=assignment.event_id,
                title="Backend Engineer",
                job_description="Python FastAPI PostgreSQL Docker",
            ),
            models.SubEvent(
                event_id=assignment.event_id,
                title="Frontend Engineer",
                job_description="React JavaScript TypeScript CSS",
            ),
        ]
        db.add_all(roles)
        db.flush()
        expected_role = max(
            roles,
            key=lambda role: (
                resume_score(resume_text, f"{role.title} {role.job_description}"),
                -role.id,
            ),
        )
        expected_role_id = expected_role.id
        expected_role_jd = f"{expected_role.title} {expected_role.job_description}"
        expected_score = resume_score(resume_text, expected_role_jd)
        db.commit()

    document = Document()
    document.add_paragraph(resume_text)
    output = BytesIO()
    document.save(output)
    response = client.post(
        f"/candidates/{candidate_id}/resume",
        files={
            "resume": (
                "candidate.docx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=admin_headers(),
    )

    assert response.status_code == 200
    result = response.json()
    assert result["auto_assign_sub_event"] is True
    assert result["sub_event_id"] == expected_role_id
    assert result["resume_score"] == expected_score
    assert result["status"] == shortlist_status_for_score(expected_score)

    detail = client.get(f"/candidates/{candidate_id}", headers=admin_headers())
    assert detail.json()["sub_event_id"] == expected_role_id


def test_auto_assignment_uses_full_resume_even_without_extracted_skills():
    resume_text = "Quasar nebula starforge observability incident response."
    with Session(engine) as db:
        assignment = db.get(models.CandidateAssignment, candidate_id)
        assignment.auto_assign_sub_event = True
        roles = [
            models.SubEvent(
                event_id=assignment.event_id,
                title="Site Reliability Engineer",
                job_description="Quasar nebula starforge incident response",
            ),
            models.SubEvent(
                event_id=assignment.event_id,
                title="Frontend Engineer",
                job_description="React JavaScript accessibility CSS",
            ),
        ]
        db.add_all(roles)
        db.flush()
        expected_role = max(
            roles,
            key=lambda role: (
                resume_score(resume_text, f"{role.title} {role.job_description}"),
                -role.id,
            ),
        )
        expected_role_id = expected_role.id
        expected_score = resume_score(
            resume_text,
            f"{expected_role.title} {expected_role.job_description}",
        )
        db.commit()

    document = Document()
    document.add_paragraph(resume_text)
    output = BytesIO()
    document.save(output)
    response = client.post(
        f"/candidates/{candidate_id}/resume",
        files={
            "resume": (
                "candidate.docx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=admin_headers(),
    )

    assert response.status_code == 200
    result = response.json()
    assert result["skills"] == []
    assert result["sub_event_id"] == expected_role_id
    assert result["resume_score"] == expected_score


def test_manual_role_is_scored_without_auto_assignment():
    resume_text = "Python, FastAPI, PostgreSQL and Docker experience."
    with Session(engine) as db:
        assignment = db.get(models.CandidateAssignment, candidate_id)
        roles = [
            models.SubEvent(
                event_id=assignment.event_id,
                title="Frontend Engineer",
                job_description="React JavaScript TypeScript CSS",
            ),
            models.SubEvent(
                event_id=assignment.event_id,
                title="Backend Engineer",
                job_description="Python FastAPI PostgreSQL Docker",
            ),
        ]
        db.add_all(roles)
        db.flush()
        assignment.sub_event_id = roles[0].id
        expected_score = resume_score(
            resume_text,
            f"{roles[0].title} {roles[0].job_description}",
        )
        manual_role_id = roles[0].id
        db.commit()

    document = Document()
    document.add_paragraph(resume_text)
    output = BytesIO()
    document.save(output)
    response = client.post(
        f"/candidates/{candidate_id}/resume",
        files={
            "resume": (
                "candidate.docx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=admin_headers(),
    )

    assert response.status_code == 200
    assert response.json()["sub_event_id"] == manual_role_id
    assert response.json()["resume_score"] == expected_score
    assert response.json()["status"] == shortlist_status_for_score(expected_score)


def test_deleting_assignment_removes_resume_file_and_embedding(monkeypatch):
    document = Document()
    document.add_paragraph("Python FastAPI backend development.")
    output = BytesIO()
    document.save(output)
    upload = client.post(
        f"/candidates/{candidate_id}/resume",
        files={
            "resume": (
                "candidate.docx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=admin_headers(),
    )
    assert upload.status_code == 200
    resume_path = upload.json()["resume_path"]
    assert resume_path.startswith("eInterview/resumes/")
    deleted_resume_paths = []
    deleted_recording_paths = []
    monkeypatch.setattr("main.delete_resume", deleted_resume_paths.append)
    monkeypatch.setattr(
        "main.delete_interview_recording",
        deleted_recording_paths.append,
    )

    with Session(engine) as db:
        assignment = db.get(models.CandidateAssignment, candidate_id)
        profile_id = assignment.candidate_id
        assert assignment.resume_embedding is not None
        interview = models.Interview(candidate_assignment_id=assignment.id)
        db.add(interview)
        db.flush()
        recording_path = "eInterview/recordings/interviews/9/recording.webm"
        db.add(
            models.InterviewRecording(
                interview_id=interview.id,
                storage_path=recording_path,
                content_type="video/webm",
                file_size=10,
            )
        )
        db.commit()

    deleted = client.delete(
        f"/candidates/{candidate_id}",
        headers=admin_headers(),
    )

    assert deleted.status_code == 204
    assert deleted_resume_paths == [resume_path]
    assert deleted_recording_paths == [recording_path]
    with Session(engine) as db:
        assert db.get(models.CandidateAssignment, candidate_id) is None
        assert db.get(models.Candidate, profile_id) is not None


def test_assignment_is_retained_when_resume_delete_fails(monkeypatch):
    with Session(engine) as db:
        assignment = db.get(models.CandidateAssignment, candidate_id)
        assignment.resume_path = "eInterview/resumes/1/resume.pdf"
        db.commit()

    def fail_delete(resume_path):
        request = httpx.Request(
            "DELETE", "https://project.supabase.co/storage/v1/object"
        )
        response = httpx.Response(403, request=request)
        raise httpx.HTTPStatusError(
            "Storage deletion denied",
            request=request,
            response=response,
        )

    deleted_recording_paths = []
    monkeypatch.setattr("main.delete_resume", fail_delete)
    monkeypatch.setattr(
        "main.delete_interview_recording",
        deleted_recording_paths.append,
    )
    with Session(engine) as db:
        assignment = db.get(models.CandidateAssignment, candidate_id)
        interview = models.Interview(candidate_assignment_id=assignment.id)
        db.add(interview)
        db.flush()
        recording_path = "eInterview/recordings/interviews/9/recording.webm"
        db.add(
            models.InterviewRecording(
                interview_id=interview.id,
                storage_path=recording_path,
                content_type="video/webm",
                file_size=10,
            )
        )
        db.commit()

    deleted = client.delete(
        f"/candidates/{candidate_id}",
        headers=admin_headers(),
    )

    assert deleted.status_code == 502
    assert "resume (Supabase returned HTTP 403)" in deleted.json()["detail"]
    assert deleted_recording_paths == [recording_path]
    with Session(engine) as db:
        assert db.get(models.CandidateAssignment, candidate_id) is not None


def test_resume_rejects_empty_and_unsupported_files():
    empty = client.post(
        f"/candidates/{candidate_id}/resume",
        files={
            "resume": (
                "empty.docx",
                b"",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=admin_headers(),
    )
    assert empty.status_code == 400

    unsupported = client.post(
        f"/candidates/{candidate_id}/resume",
        files={"resume": ("candidate.txt", b"Python and React", "text/plain")},
        headers=admin_headers(),
    )
    assert unsupported.status_code == 400


def test_provider_error_is_returned_as_gateway_error(monkeypatch):
    def reject_extraction(_text, _llm_settings=None):
        request = httpx.Request(
            "POST", "https://api.groq.com/openai/v1/chat/completions"
        )
        response = httpx.Response(
            404,
            request=request,
            text='{"error":{"message":"model not found"}}',
        )
        raise httpx.HTTPStatusError("Not Found", request=request, response=response)

    monkeypatch.setattr("agents.extract_skills", reject_extraction)

    document = Document()
    document.add_paragraph("Python developer")
    output = BytesIO()
    document.save(output)
    response = client.post(
        f"/candidates/{candidate_id}/resume",
        files={
            "resume": (
                "candidate.docx",
                output.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=admin_headers(),
    )

    assert response.status_code == 502
    assert "model not found" in response.json()["detail"]

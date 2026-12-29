from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import models
from agents import AnswerScore, AnswerScoringResult
from auth import create_access_token, get_db, hash_password
from database import Base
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
candidate_assignment_id = 0
interview_id = ""
candidate_headers = {}
admin_id = 0


def setup_function():
    global admin_id, candidate_assignment_id, interview_id, candidate_headers
    app.dependency_overrides[get_db] = override_db
    with Session(engine) as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())

        organization = models.Organization(name="Interview Test Organization")
        db.add(organization)
        db.flush()
        admin = models.Admin(
            org_id=organization.id,
            email="interview-admin@example.com",
            password_hash=hash_password("admin-password"),
        )
        db.add(admin)
        db.flush()
        event = models.Event(org_id=organization.id, name="Interview Test Event")
        db.add(event)
        db.flush()
        sub_event = models.SubEvent(
            event_id=event.id,
            title="Backend Engineer",
            job_description="Build reliable APIs",
        )
        db.add(sub_event)
        db.flush()
        candidate = models.Candidate(
            org_id=organization.id,
            name="Test Candidate",
            email="interview-candidate@example.com",
            password_hash=hash_password("candidate-password"),
        )
        db.add(candidate)
        db.flush()
        assignment = models.CandidateAssignment(
            candidate_id=candidate.id,
            event_id=event.id,
            sub_event_id=sub_event.id,
            interview_id="INT-STATE",
            skills=["Python", "SQL", "APIs", "Testing", "Communication"],
            resume_score=75.0,
            status="shortlisted",
        )
        db.add(assignment)
        db.commit()
        admin_id = admin.id
        candidate_assignment_id = assignment.id
        interview_id = assignment.interview_id

    candidate_headers = {
        "Authorization": (
            f"Bearer {create_access_token(str(candidate_assignment_id), 'candidate')}"
        )
    }


def start_interview():
    response = client.post(
        f"/interviews/{interview_id}/start",
        headers=candidate_headers,
    )
    assert response.status_code == 200
    return response.json()


def submit_answer(question_id, text="I know."):
    timer_response = client.post(
        f"/interviews/{interview_id}/questions/{question_id}/start-timer",
        headers=candidate_headers,
    )
    assert timer_response.status_code == 200
    return client.post(
        f"/interviews/{interview_id}/answer",
        headers=candidate_headers,
        json={"question_id": question_id, "text": text},
    )


def admin_auth_headers():
    return {"Authorization": f"Bearer {create_access_token(str(admin_id), 'admin')}"}


def test_admin_past_interviews_support_event_and_sub_event_filters():
    start_interview()
    with Session(engine) as db:
        assignment = db.get(models.CandidateAssignment, candidate_assignment_id)
        event_id = assignment.event_id
        sub_event_id = assignment.sub_event_id

    filtered = client.get(
        "/admin/interviews",
        params={"event_id": event_id, "sub_event_id": sub_event_id},
        headers=admin_auth_headers(),
    )
    assert filtered.status_code == 200
    assert len(filtered.json()) == 1
    item = filtered.json()[0]
    assert item["candidate_name"] == "Test Candidate"
    assert item["assignment_id"] == candidate_assignment_id
    assert item["interview_identifier"] == interview_id


def test_interview_report_and_pdf_match_stored_answers():
    intro = start_interview()["question"]
    intro_answered = submit_answer(intro["id"], text="A complete introduction.")
    assert intro_answered.status_code == 200
    assert intro_answered.json()["score"] is None
    assert "not scored" in intro_answered.json()["justification"].lower()

    first_skill = client.get(
        f"/interviews/{interview_id}/next-question",
        headers=candidate_headers,
    ).json()
    answered = submit_answer(
        first_skill["id"],
        text="I use Python with clear examples, tests, and measured results.",
    )
    assert answered.status_code == 200
    assert 0 <= answered.json()["score"] <= 20

    report = client.get(
        f"/interviews/{interview_id}/report",
        headers=candidate_headers,
    )
    assert report.status_code == 200
    body = report.json()
    assert body["candidate_name"] == "Test Candidate"
    assert body["role_title"] == "Backend Engineer"
    assert body["resume_score"] == 75.0
    assert body["total_score"] == round(answered.json()["score"] / 5, 2)
    assert len(body["questions"]) == 2
    assert body["questions"][0]["score"] is None
    assert body["questions"][0]["max_score"] is None
    assert body["questions"][0]["answer_text"] == "A complete introduction."
    assert body["questions"][1]["score"] == answered.json()["score"]
    assert body["questions"][1]["max_score"] == 20.0
    assert body["questions"][1]["justification"]

    admin_report = client.get(
        f"/candidates/{candidate_assignment_id}/report",
        headers=admin_auth_headers(),
    )
    assert admin_report.status_code == 200
    assert admin_report.json()["candidate_name"] == "Test Candidate"

    pdf = client.get(
        f"/interviews/{interview_id}/report.pdf",
        headers=candidate_headers,
    )
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")


def test_question_timer_starts_only_after_explicit_request_and_is_idempotent():
    question = start_interview()["question"]
    assert question["deadline_at"] is None

    timer_url = f"/interviews/{interview_id}/questions/{question['id']}/start-timer"
    started = client.post(timer_url, headers=candidate_headers)
    started_again = client.post(timer_url, headers=candidate_headers)

    assert started.status_code == 200
    assert started_again.status_code == 200
    assert started.json()["deadline_at"] == started_again.json()["deadline_at"]
    assert started.json()["duration_seconds"] == 60


def test_answer_is_rejected_before_question_timer_starts():
    question = start_interview()["question"]

    response = client.post(
        f"/interviews/{interview_id}/answer",
        headers=candidate_headers,
        json={"question_id": question["id"], "text": "An answer."},
    )

    assert response.status_code == 409
    assert "timer has not started" in response.json()["detail"].lower()


def test_start_returns_intro_and_reuses_pending_question():
    started = start_interview()
    started_again = start_interview()
    next_question = client.get(
        f"/interviews/{interview_id}/next-question",
        headers=candidate_headers,
    )

    assert started["question"]["skill"] == "Introduction"
    assert (
        client.get(
            f"/candidates/{candidate_assignment_id}",
            headers=admin_auth_headers(),
        ).json()["interview_status"]
        == "interview_started"
    )
    assert started["question"]["difficulty"] == 0
    assert started["question"]["deadline_at"] is None
    assert started_again["question"]["id"] == started["question"]["id"]
    assert next_question.json()["id"] == started["question"]["id"]
    with Session(engine) as db:
        assert (
            len(
                db.scalars(
                    select(models.Question).where(
                        models.Question.interview_id == started["interview_id"]
                    )
                ).all()
            )
            == 1
        )


def test_candidate_recording_upload_is_saved_and_admin_can_view_it(monkeypatch):
    stored = {}

    def fake_upload(object_name, content, *, content_type):
        stored["object_name"] = object_name
        stored["content"] = content
        stored["content_type"] = content_type
        return f"eInterview/recordings/{object_name}"

    monkeypatch.setattr("main.upload_interview_recording", fake_upload)
    monkeypatch.setattr(
        "main.create_recording_signed_url",
        lambda path, expires_in=3600: "https://storage.example/recording",
    )
    started = start_interview()
    upload = client.post(
        f"/interviews/{interview_id}/recording",
        headers=candidate_headers,
        files={"recording_file": ("recording.webm", b"video-data", "video/webm")},
    )

    assert upload.status_code == 200
    assert upload.json() == {"file_size": 10, "content_type": "video/webm"}
    assert stored["object_name"] == (
        f"interviews/{started['interview_id']}/recording.webm"
    )
    assert stored["content"] == b"video-data"

    with Session(engine) as db:
        recording = db.scalar(
            select(models.InterviewRecording).where(
                models.InterviewRecording.interview_id == started["interview_id"]
            )
        )
        assert recording is not None
        assert recording.file_size == 10

    admin_view = client.get(
        f"/candidates/{candidate_assignment_id}/recording",
        headers=admin_auth_headers(),
    )
    assert admin_view.status_code == 200
    assert admin_view.json()["signed_url"] == "https://storage.example/recording"
    assert admin_view.json()["file_size"] == 10


def test_candidate_recording_upload_rejects_files_over_10_mib(monkeypatch):
    upload_called = False

    def fake_upload(*args, **kwargs):
        nonlocal upload_called
        upload_called = True
        return "eInterview/recordings/should-not-exist.webm"

    monkeypatch.setattr("main.upload_interview_recording", fake_upload)
    start_interview()
    response = client.post(
        f"/interviews/{interview_id}/recording",
        headers=candidate_headers,
        files={
            "recording_file": (
                "recording.webm",
                b"x" * (10 * 1024 * 1024 + 1),
                "video/webm",
            )
        },
    )

    assert response.status_code == 413
    assert upload_called is False


def test_admin_refresh_removes_interview_data_and_recording(monkeypatch):
    question = start_interview()["question"]
    assert submit_answer(question["id"]).status_code == 200
    candidate_detail = client.get(
        f"/candidates/{candidate_assignment_id}",
        headers=admin_auth_headers(),
    ).json()
    assert candidate_detail["interview_started"] is True
    assert candidate_detail["interview_status"] == "interview_started"
    with Session(engine) as db:
        interview = db.scalar(
            select(models.Interview).where(
                models.Interview.candidate_assignment_id == candidate_assignment_id
            )
        )
        interview_id_value = interview.id
        recording_path = (
            f"eInterview/recordings/interviews/{interview.id}/recording.webm"
        )
        db.add(
            models.InterviewRecording(
                interview_id=interview.id,
                storage_path=recording_path,
                content_type="video/webm",
                file_size=10,
            )
        )
        db.commit()
    deleted_recording_paths = []
    monkeypatch.setattr(
        "main.delete_interview_recording",
        deleted_recording_paths.append,
    )

    refreshed = client.post(
        f"/candidates/{candidate_assignment_id}/interview/refresh",
        headers=admin_auth_headers(),
    )

    assert refreshed.status_code == 204
    assert deleted_recording_paths == [recording_path]
    candidate_detail = client.get(
        f"/candidates/{candidate_assignment_id}",
        headers=admin_auth_headers(),
    ).json()
    assert candidate_detail["interview_started"] is False
    assert candidate_detail["interview_status"] == "not_started"
    with Session(engine) as db:
        assert db.get(models.Interview, interview_id_value) is None
        assert (
            db.scalar(
                select(models.Answer.id).where(
                    models.Answer.question_id == question["id"]
                )
            )
            is None
        )
        assert (
            db.scalar(
                select(models.Question.id).where(
                    models.Question.interview_id == interview_id_value
                )
            )
            is None
        )
        assert (
            db.scalar(
                select(models.LLMUsage.id).where(
                    models.LLMUsage.interview_id == interview_id_value
                )
            )
            is None
        )
        assert (
            db.scalar(
                select(models.InterviewRecording.id).where(
                    models.InterviewRecording.interview_id == interview_id_value
                )
            )
            is None
        )

    restarted = start_interview()
    assert restarted["question"]["skill"] == "Introduction"


def test_admin_refresh_retains_interview_when_recording_removal_fails(monkeypatch):
    question = start_interview()["question"]
    with Session(engine) as db:
        interview = db.scalar(
            select(models.Interview).where(
                models.Interview.candidate_assignment_id == candidate_assignment_id
            )
        )
        interview_id_value = interview.id
        db.add(
            models.InterviewRecording(
                interview_id=interview_id_value,
                storage_path="eInterview/recordings/interviews/9/recording.webm",
                content_type="video/webm",
                file_size=10,
            )
        )
        db.commit()

    def fail_delete(_path):
        request = httpx.Request("DELETE", "https://storage.example/object")
        response = httpx.Response(403, request=request)
        raise httpx.HTTPStatusError(
            "Storage deletion denied",
            request=request,
            response=response,
        )

    monkeypatch.setattr("main.delete_interview_recording", fail_delete)

    refreshed = client.post(
        f"/candidates/{candidate_assignment_id}/interview/refresh",
        headers=admin_auth_headers(),
    )

    assert refreshed.status_code == 502
    with Session(engine) as db:
        assert (
            db.scalar(
                select(models.Question.id).where(
                    models.Question.interview_id == interview_id_value
                )
            )
            is not None
        )
        assert db.get(models.Question, question["id"]) is not None


def test_interview_history_contains_saved_question_and_answer():
    question = start_interview()["question"]
    response = submit_answer(question["id"], text="I have relevant experience.")
    history = client.get(
        f"/interviews/{interview_id}/history",
        headers=candidate_headers,
    )

    assert response.status_code == 200
    assert history.status_code == 200
    assert history.json()[0]["question_id"] == question["id"]
    assert history.json()[0]["question_text"] == question["text"]
    assert history.json()[0]["answer_text"] == "I have relevant experience."


def test_mock_answer_scoring_logs_zero_provider_usage():
    intro = start_interview()["question"]
    assert submit_answer(intro["id"]).status_code == 200
    with Session(engine) as db:
        assert (
            db.scalar(
                select(models.LLMUsage).where(
                    models.LLMUsage.purpose == "answer_validation"
                )
            )
            is None
        )

    skill_question = client.get(
        f"/interviews/{interview_id}/next-question",
        headers=candidate_headers,
    ).json()
    response = submit_answer(skill_question["id"])
    assert response.status_code == 200

    with Session(engine) as db:
        usage = db.scalar(
            select(models.LLMUsage).where(
                models.LLMUsage.purpose == "answer_validation"
            )
        )
        assert usage is not None
        assert usage.input_tokens == 0
        assert usage.output_tokens == 0
        assert usage.embedding_tokens == 0
        assert usage.cost == 0


def test_provider_usage_is_persisted_without_estimating_missing_cost(monkeypatch):
    class StubScorer:
        def __init__(self, *_args, **_kwargs):
            pass

        def run(self, *args, **kwargs):
            return AnswerScoringResult(
                score=AnswerScore(
                    score=15.0,
                    justification="The answer is clear and relevant.",
                ),
                input_tokens=31,
                output_tokens=12,
                cost=None,
            )

    monkeypatch.setattr("main.AnswerScoringAgent", StubScorer)
    intro = start_interview()["question"]
    assert submit_answer(intro["id"], text="Hello.").status_code == 200
    skill_question = client.get(
        f"/interviews/{interview_id}/next-question",
        headers=candidate_headers,
    ).json()

    response = submit_answer(skill_question["id"], text="A candidate answer.")

    assert response.status_code == 200
    with Session(engine) as db:
        usage = db.scalar(
            select(models.LLMUsage).where(
                models.LLMUsage.purpose == "answer_validation"
            )
        )
        assert usage is not None
        assert usage.input_tokens == 31
        assert usage.output_tokens == 12
        assert usage.cost is None


def test_next_question_expires_old_question_using_server_time():
    intro = start_interview()["question"]
    with Session(engine) as db:
        question = db.get(models.Question, intro["id"])
        question.asked_at = datetime.now(timezone.utc) - timedelta(seconds=61)
        db.commit()

    next_question = client.get(
        f"/interviews/{interview_id}/next-question",
        headers=candidate_headers,
    )

    assert next_question.status_code == 200
    assert next_question.json()["skill"] == "Python"
    with Session(engine) as db:
        timed_out = db.scalar(
            select(models.Answer).where(models.Answer.question_id == intro["id"])
        )
        assert timed_out.score is None
        assert timed_out.time_taken == 60


def test_late_answer_is_rejected_and_saved_as_timeout():
    question_data = start_interview()["question"]
    with Session(engine) as db:
        question = db.get(models.Question, question_data["id"])
        question.asked_at = datetime.now(timezone.utc) - timedelta(seconds=61)
        db.commit()

    response = client.post(
        f"/interviews/{interview_id}/answer",
        headers=candidate_headers,
        json={"question_id": question_data["id"], "text": "I have an answer."},
    )

    assert response.status_code == 409
    assert "time expired" in response.json()["detail"].lower()
    with Session(engine) as db:
        timed_out = db.scalar(
            select(models.Answer).where(
                models.Answer.question_id == question_data["id"]
            )
        )
        assert timed_out.score is None
        assert timed_out.text == ""


def test_low_scores_do_not_skip_skill_difficulty_levels():
    question = start_interview()["question"]
    intro_answer = submit_answer(question["id"])
    assert intro_answer.status_code == 200

    questions_seen = []
    for expected_skill in ["Python", "SQL", "APIs", "Testing", "Communication"]:
        for expected_difficulty in (1, 2, 3, 4):
            response = client.get(
                f"/interviews/{interview_id}/next-question",
                headers=candidate_headers,
            )
            question = response.json()
            assert question["skill"] == expected_skill
            assert question["difficulty"] == expected_difficulty
            questions_seen.append(question["id"])
            scored = submit_answer(question["id"])
            assert scored.status_code == 200
            assert scored.json()["score"] < 40

    next_question = client.get(
        f"/interviews/{interview_id}/next-question",
        headers=candidate_headers,
    )
    assert next_question.status_code == 200
    assert next_question.json() is None

    with Session(engine) as db:
        interview = db.scalar(
            select(models.Interview).where(
                models.Interview.candidate_assignment_id == candidate_assignment_id
            )
        )
        assert interview.ended_at is not None
        assert interview.final_status == "completed"
        assert len(set(questions_seen)) == 20


def test_manual_finish_marks_unfinished_interview_incomplete():
    start_interview()
    finished = client.post(
        f"/interviews/{interview_id}/finish",
        headers=candidate_headers,
    )

    assert finished.status_code == 200
    assert finished.json()["final_status"] == "incomplete"
    candidate_detail = client.get(
        f"/candidates/{candidate_assignment_id}",
        headers=admin_auth_headers(),
    )
    assert candidate_detail.status_code == 200
    assert candidate_detail.json()["interview_status"] == "interview_completed"
    assert (
        client.get(
            f"/interviews/{interview_id}/next-question",
            headers=candidate_headers,
        ).json()
        is None
    )


def test_early_finish_divides_weighted_skill_scores_by_skill_count():
    intro = start_interview()["question"]
    intro_answered = submit_answer(intro["id"], text="My background and experience.")
    assert intro_answered.status_code == 200
    assert intro_answered.json()["score"] is None

    scores = []
    for index in range(4):
        next_response = client.get(
            f"/interviews/{interview_id}/next-question",
            headers=candidate_headers,
        )
        assert next_response.status_code == 200
        question = next_response.json()
        answered = submit_answer(
            question["id"],
            text=f"Answer {index + 1} with a clear example and test result.",
        )
        assert answered.status_code == 200
        scores.append(answered.json()["score"])

    finished = client.post(
        f"/interviews/{interview_id}/finish",
        headers=candidate_headers,
    )
    assert finished.status_code == 200
    assert finished.json()["final_status"] == "incomplete"

    report = client.get(
        f"/interviews/{interview_id}/report",
        headers=candidate_headers,
    )
    assert report.status_code == 200
    assert report.json()["total_score"] == round(sum(scores) / 5, 2)
    assert report.json()["questions"][0]["score"] is None
    assert [q["max_score"] for q in report.json()["questions"]] == [
        None,
        20.0,
        20.0,
        30.0,
        30.0,
    ]


def test_question_timer_duration_scales_with_difficulty():
    intro = start_interview()["question"]
    assert intro["duration_seconds"] == 60
    intro_timer = client.post(
        f"/interviews/{interview_id}/questions/{intro['id']}/start-timer",
        headers=candidate_headers,
    )
    assert intro_timer.status_code == 200
    assert intro_timer.json()["duration_seconds"] == 60
    assert submit_answer(intro["id"], text="Intro answer.").status_code == 200

    for expected_difficulty, expected_seconds in (
        (1, 60),
        (2, 60),
        (3, 90),
        (4, 120),
    ):
        question = client.get(
            f"/interviews/{interview_id}/next-question",
            headers=candidate_headers,
        ).json()
        assert question["difficulty"] == expected_difficulty
        assert question["duration_seconds"] == expected_seconds
        timer = client.post(
            f"/interviews/{interview_id}/questions/{question['id']}/start-timer",
            headers=candidate_headers,
        )
        assert timer.status_code == 200
        assert timer.json()["duration_seconds"] == expected_seconds
        assert (
            submit_answer(
                question["id"],
                text=f"Detailed answer for level {expected_difficulty}.",
            ).status_code
            == 200
        )

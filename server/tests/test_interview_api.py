from datetime import datetime, timedelta, timezone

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


def setup_function():
    global candidate_assignment_id, interview_id, candidate_headers
    app.dependency_overrides[get_db] = override_db
    with Session(engine) as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())

        organization = models.Organization(name="Interview Test Organization")
        db.add(organization)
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
    return client.post(
        f"/interviews/{interview_id}/answer",
        headers=candidate_headers,
        json={"question_id": question_id, "text": text},
    )


def test_start_returns_intro_and_reuses_pending_question():
    started = start_interview()
    started_again = start_interview()
    next_question = client.get(
        f"/interviews/{interview_id}/next-question",
        headers=candidate_headers,
    )

    assert started["question"]["skill"] == "Introduction"
    assert started["question"]["difficulty"] == 0
    assert started["question"]["deadline_at"]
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
    question = start_interview()["question"]
    response = submit_answer(question["id"])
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
        def run(self, *args, **kwargs):
            return AnswerScoringResult(
                score=AnswerScore(
                    score=75.0,
                    justification="The answer is clear and relevant.",
                ),
                input_tokens=31,
                output_tokens=12,
                cost=None,
            )

    monkeypatch.setattr("main.AnswerScoringAgent", StubScorer)
    question = start_interview()["question"]

    response = submit_answer(question["id"], text="A candidate answer.")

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
        assert timed_out.score == 0
        assert timed_out.time_taken == 60


def test_late_answer_is_rejected_and_saved_as_timeout():
    question_data = start_interview()["question"]
    with Session(engine) as db:
        question = db.get(models.Question, question_data["id"])
        question.asked_at = datetime.now(timezone.utc) - timedelta(seconds=61)
        db.commit()

    response = submit_answer(question_data["id"], text="I have an answer.")

    assert response.status_code == 409
    assert "time expired" in response.json()["detail"].lower()
    with Session(engine) as db:
        timed_out = db.scalar(
            select(models.Answer).where(
                models.Answer.question_id == question_data["id"]
            )
        )
        assert timed_out.score == 0
        assert timed_out.text == ""


def test_low_score_skips_skill_levels_and_finishes_after_last_skill():
    question = start_interview()["question"]
    intro_answer = submit_answer(question["id"])
    assert intro_answer.status_code == 200

    questions_seen = []
    for expected_skill in ["Python", "SQL", "APIs", "Testing", "Communication"]:
        response = client.get(
            f"/interviews/{interview_id}/next-question",
            headers=candidate_headers,
        )
        question = response.json()
        assert question["skill"] == expected_skill
        assert question["difficulty"] == 1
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
        assert len(set(questions_seen)) == 5


def test_manual_finish_marks_unfinished_interview_incomplete():
    start_interview()
    finished = client.post(
        f"/interviews/{interview_id}/finish",
        headers=candidate_headers,
    )

    assert finished.status_code == 200
    assert finished.json()["final_status"] == "incomplete"
    assert (
        client.get(
            f"/interviews/{interview_id}/next-question",
            headers=candidate_headers,
        ).json()
        is None
    )

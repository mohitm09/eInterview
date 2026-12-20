import json

import httpx
import pytest

from agents import (
    AnswerScoringAgent,
    CompletedQuestion,
    INTRODUCTION_SKILL,
    InterviewEngine,
    QuestionGenerator,
    mock_score_answer,
)
from scoring import cosine_similarity


def test_question_generator_returns_skill_and_difficulty():
    question = QuestionGenerator().generate_question("Python", 2)

    assert question.skill == "Python"
    assert question.difficulty == 2
    assert "working" in question.text
    assert len(question.embedding) == 384


def test_question_generator_deduplicates_embeddings():
    generator = QuestionGenerator()
    first = generator.generate_question("Python", 1)
    second = generator.generate_question(
        "Python",
        1,
        existing_texts=[first.text],
        existing_embeddings=[first.embedding],
    )

    assert first.text.casefold() != second.text.casefold()
    assert cosine_similarity(first.embedding, second.embedding) < 0.92


def test_interview_engine_has_fixed_5_skills_x_4_levels_shape():
    engine = InterviewEngine(["Python", "SQL", "APIs", "Testing", "Communication"])

    slots = engine.question_slots()

    assert len(slots) == 20
    assert slots[0] == ("Python", 1)
    assert slots[19] == ("Communication", 4)
    assert engine.generate_next(20) is None


def test_interview_engine_starts_with_intro_then_first_skill():
    engine = InterviewEngine(["Python", "SQL", "APIs", "Testing", "Communication"])

    assert engine.next_slot([]) == (INTRODUCTION_SKILL, 0)
    assert engine.next_slot([CompletedQuestion(INTRODUCTION_SKILL, 0, 35.0)]) == (
        "Python",
        1,
    )


def test_interview_engine_skips_remaining_levels_after_low_score():
    engine = InterviewEngine(["Python", "SQL", "APIs", "Testing", "Communication"])
    completed = [
        CompletedQuestion(INTRODUCTION_SKILL, 0, 80.0),
        CompletedQuestion("Python", 1, 39.99),
    ]

    assert engine.next_slot(completed) == ("SQL", 1)


def test_interview_engine_finishes_after_all_skills_complete_or_skipped():
    engine = InterviewEngine(["Python", "SQL", "APIs", "Testing", "Communication"])
    completed = [CompletedQuestion(INTRODUCTION_SKILL, 0, 80.0)]
    completed.extend(CompletedQuestion(skill, 1, 30.0) for skill in engine.skills[:-1])
    completed.extend(
        CompletedQuestion("Communication", difficulty, 80.0)
        for difficulty in (1, 2, 3, 4)
    )

    assert engine.next_slot(completed) is None


def test_interview_engine_can_generate_unique_questions_for_full_interview():
    engine = InterviewEngine(["Python", "SQL", "APIs", "Testing", "Communication"])
    questions = [
        engine.generate_for_slot(INTRODUCTION_SKILL, 0),
    ]

    for skill, difficulty in engine.question_slots():
        question = engine.generate_for_slot(
            skill,
            difficulty,
            existing_texts=[item.text for item in questions],
            existing_embeddings=[item.embedding for item in questions],
        )
        questions.append(question)

    assert len(questions) == 21
    assert len({question.text.casefold() for question in questions}) == 21


def test_mock_answer_scoring_is_structured_and_bounded():
    poor = mock_score_answer("I know it.", 1)
    strong = mock_score_answer(
        "I would use an example, test the result, explain the trade-off, "
        "and measure the outcome because each constraint affects the implementation.",
        2,
    )

    assert 0 <= poor.score <= 100
    assert poor.justification
    assert strong.score > poor.score
    assert 0 <= strong.score <= 100


def test_answer_scoring_retries_invalid_provider_json(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "litellm")
    monkeypatch.setenv("LITELLM_URL", "https://llm.example/v1")
    attempts = 0

    def fake_post(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        content = (
            "not json"
            if attempts == 1
            else json.dumps(
                {
                    "score": 82,
                    "justification": "The answer is relevant and well explained.",
                }
            )
        )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {
                    "prompt_tokens": 40,
                    "completion_tokens": 15,
                    "cost": 0.001,
                },
            },
            request=httpx.Request("POST", "https://llm.example/v1/chat/completions"),
        )

    monkeypatch.setattr("agents.httpx.post", fake_post)

    result = AnswerScoringAgent().run(
        "How would you explain an API trade-off?",
        "I would test the API and measure the result.",
        skill="APIs",
        difficulty=2,
    )

    assert attempts == 2
    assert result.score.score == 82
    assert result.input_tokens == 40
    assert result.output_tokens == 15


def test_answer_scoring_raises_after_repeated_invalid_output(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "litellm")
    monkeypatch.setenv("LITELLM_URL", "https://llm.example/v1")

    def fake_post(*args, **kwargs):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "not json"}}],
            },
            request=httpx.Request("POST", "https://llm.example/v1/chat/completions"),
        )

    monkeypatch.setattr("agents.httpx.post", fake_post)

    with pytest.raises(RuntimeError, match="invalid or unusable"):
        AnswerScoringAgent().run(
            "Explain testing.",
            "I would test it.",
            skill="Testing",
            difficulty=1,
        )

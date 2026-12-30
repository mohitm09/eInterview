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


def test_interview_engine_keeps_easy_to_difficult_order_after_low_score():
    engine = InterviewEngine(["Python", "SQL", "APIs", "Testing", "Communication"])
    completed = [CompletedQuestion(INTRODUCTION_SKILL, 0, 80.0)]

    for skill in engine.skills:
        for difficulty in (1, 2, 3, 4):
            assert engine.next_slot(completed) == (skill, difficulty)
            completed.append(CompletedQuestion(skill, difficulty, 0.0))
    assert engine.next_slot(completed) is None


def test_interview_engine_finishes_after_all_skill_difficulty_slots_complete():
    engine = InterviewEngine(["Python", "SQL", "APIs", "Testing", "Communication"])
    completed = [CompletedQuestion(INTRODUCTION_SKILL, 0, 80.0)]
    completed.extend(
        CompletedQuestion(skill, difficulty, 80.0)
        for skill, difficulty in engine.question_slots()
    )

    assert engine.next_slot(completed) is None


def test_question_generator_uses_llm_and_retries_duplicate_questions(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "litellm")
    monkeypatch.setenv("LITELLM_URL", "https://llm.example/v1")
    existing_question = "How would you debug a Python production incident?"
    responses = iter(
        [
            existing_question,
            "A release introduces intermittent Python timeouts; what evidence would you gather first?",
        ]
    )
    requests = []

    def fake_post(url, **kwargs):
        requests.append((url, kwargs))
        question = next(responses)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps({"question": question})}}
                ]
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr("agents.httpx.post", fake_post)
    generated = QuestionGenerator().generate_question(
        "Python",
        1,
        existing_texts=[existing_question],
    )

    assert generated.text == (
        "A release introduces intermittent Python timeouts; what evidence would you gather first?"
    )
    assert generated.skill == "Python"
    assert generated.difficulty == 1
    assert len(requests) == 2
    assert requests[0][1]["json"]["temperature"] > 0
    system_prompt = requests[0][1]["json"]["messages"][0]["content"].lower()
    user_prompt = requests[0][1]["json"]["messages"][1]["content"].lower()
    assert "theoretical" in user_prompt
    assert "conceptual" in user_prompt
    assert "situation" in user_prompt
    assert "never generate coding or calculation-based questions" in system_prompt
    assert "do not ask coding questions" in user_prompt
    assert "do not ask calculation-based questions" in user_prompt
    assert existing_question in requests[0][1]["json"]["messages"][1]["content"]
    assert existing_question in requests[1][1]["json"]["messages"][1]["content"]


def test_introduction_question_is_generated_by_llm(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "litellm")
    monkeypatch.setenv("LITELLM_URL", "https://llm.example/v1")
    captured_request = {}
    generated_text = (
        "Could you introduce yourself and describe your relevant experience?"
    )

    def fake_post(url, **kwargs):
        captured_request.update(kwargs)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps({"question": generated_text})}}
                ]
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr("agents.httpx.post", fake_post)
    generated = InterviewEngine().generate_for_slot(INTRODUCTION_SKILL, 0)

    assert generated.text == generated_text
    assert generated.skill == INTRODUCTION_SKILL
    assert generated.difficulty == 0
    prompt = captured_request["json"]["messages"][1]["content"]
    assert "introduce themselves" in prompt
    assert captured_request["json"]["response_format"]["json_schema"]["strict"]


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
    intro = mock_score_answer("Hello, I am an engineer.", 0)
    poor = mock_score_answer("I know it.", 1)
    strong_easy = mock_score_answer(
        "I would use an example, test the result, explain the trade-off, "
        "and measure the outcome because each constraint affects the implementation.",
        1,
    )
    strong_hard = mock_score_answer(
        "I would use an example, test the result, explain the trade-off, "
        "and measure the outcome because each constraint affects the implementation.",
        3,
    )

    assert intro.score == 0
    assert "not scored" in intro.justification.lower()
    assert 0 <= poor.score <= 20
    assert poor.justification
    assert strong_easy.score > poor.score
    assert 0 <= strong_easy.score <= 20
    assert 0 <= strong_hard.score <= 30


def test_answer_scoring_retries_invalid_provider_json(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "litellm")
    monkeypatch.setenv("LITELLM_URL", "https://llm.example/v1")
    attempts = 0
    captured_max = None

    def fake_post(*args, **kwargs):
        nonlocal attempts, captured_max
        attempts += 1
        captured_max = kwargs["json"]["response_format"]["json_schema"]["schema"][
            "properties"
        ]["score"]["maximum"]
        content = (
            "not json"
            if attempts == 1
            else json.dumps(
                {
                    "score": 16,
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
    assert captured_max == 20.0
    assert result.score.score == 16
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

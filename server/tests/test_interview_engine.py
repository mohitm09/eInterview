from agents import InterviewEngine, QuestionGenerator
from scoring import cosine_similarity


def test_question_generator_returns_skill_and_difficulty():
    question = QuestionGenerator().generate_question("Python", 2)

    assert question.skill == "Python"
    assert question.difficulty == 2
    assert "working-level" in question.text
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

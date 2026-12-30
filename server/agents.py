from dataclasses import dataclass
from collections.abc import Sequence
import json

import httpx
from pydantic import BaseModel, Field, ValidationError

from llm_config import LLMSettings, settings_from_environment
from models import SubEvent
from resume import ExtractedSkills, extract_skills
from scoring import cosine_similarity, embed_text, embedding_match_score


DEFAULT_INTERVIEW_SKILLS = [
    "Core role knowledge",
    "Problem solving",
    "Technical fundamentals",
    "Communication",
    "Teamwork",
]
INTRODUCTION_SKILL = "Introduction"
QUESTION_SCORE_WEIGHTS: dict[int, float] = {
    0: 0.0,
    1: 20.0,
    2: 20.0,
    3: 30.0,
    4: 30.0,
}
QUESTION_DIFFICULTY_DISPLAY: dict[int, str] = {
    0: "Introduction",
    1: "Easy",
    2: "Medium",
    3: "Hard",
    4: "Difficult",
}
QUESTION_DURATION_SECONDS: dict[int, int] = {
    0: 60,
    1: 60,
    2: 60,
    3: 90,
    4: 120,
}


def duration_seconds_for_difficulty(difficulty: int, skill: str | None = None) -> int:
    if skill == INTRODUCTION_SKILL or difficulty == 0:
        return 60
    return QUESTION_DURATION_SECONDS.get(difficulty, 60)


def max_score_for_difficulty(difficulty: int, skill: str | None = None) -> float:
    if skill == INTRODUCTION_SKILL or difficulty == 0:
        return 0.0
    return QUESTION_SCORE_WEIGHTS.get(difficulty, 0.0)


def is_introduction_question(skill: str, difficulty: int) -> bool:
    return skill == INTRODUCTION_SKILL or difficulty == 0


@dataclass(frozen=True)
class GeneratedQuestion:
    skill: str
    difficulty: int
    text: str
    embedding: list[float]


class GeneratedQuestionContent(BaseModel):
    question: str = Field(min_length=12, max_length=1000)


@dataclass(frozen=True)
class CompletedQuestion:
    skill: str
    difficulty: int
    score: float | None


@dataclass(frozen=True)
class RoleAssignment:
    sub_event: SubEvent | None
    score: float | None


@dataclass(frozen=True)
class ScoredRole:
    sub_event: SubEvent
    score: float


@dataclass(frozen=True)
class ResumeProcessingResult:
    skills: list[str]
    resume_embedding: list[float]
    role_assignment: RoleAssignment


class ResumeParsingAgent:
    def __init__(self, llm_settings: LLMSettings | None = None) -> None:
        self.llm_settings = llm_settings or settings_from_environment()

    def run(self, resume_text: str) -> ExtractedSkills:
        return extract_skills(resume_text, self.llm_settings)


class RoleAssigningAgent:
    def score_roles(
        self,
        resume_embedding: list[float],
        sub_events: Sequence[SubEvent],
    ) -> list[ScoredRole]:
        if not any(resume_embedding) or not sub_events:
            return []

        return [
            ScoredRole(
                sub_event=sub_event,
                score=embedding_match_score(
                    resume_embedding,
                    sub_event.jd_embedding
                    or embed_text(f"{sub_event.title} {sub_event.job_description}"),
                ),
            )
            for sub_event in sub_events
        ]

    def run(
        self,
        resume_embedding: list[float],
        sub_events: Sequence[SubEvent],
    ) -> RoleAssignment:
        scores = self.score_roles(resume_embedding, sub_events)
        if not scores:
            return RoleAssignment(sub_event=None, score=None)

        best_match = max(
            scores,
            key=lambda result: (result.score, -result.sub_event.id),
        )
        return RoleAssignment(
            sub_event=best_match.sub_event,
            score=best_match.score,
        )


class ResumeProcessingWorkflow:
    def __init__(self, llm_settings: LLMSettings | None = None) -> None:
        self.resume_parser = ResumeParsingAgent(llm_settings)
        self.role_assigner = RoleAssigningAgent()

    def run(
        self,
        resume_text: str,
        sub_events: Sequence[SubEvent],
        *,
        auto_assign_sub_event: bool,
        selected_sub_event_id: int | None,
    ) -> ResumeProcessingResult:
        parsed_resume = self.resume_parser.run(resume_text)
        resume_embedding = embed_text(resume_text)
        if auto_assign_sub_event:
            roles_to_score = sub_events
        elif selected_sub_event_id is not None:
            roles_to_score = [
                sub_event
                for sub_event in sub_events
                if sub_event.id == selected_sub_event_id
            ]
        else:
            roles_to_score = []

        role_assignment = self.role_assigner.run(
            resume_embedding,
            roles_to_score,
        )
        return ResumeProcessingResult(
            skills=parsed_resume.skills,
            resume_embedding=resume_embedding,
            role_assignment=role_assignment,
        )


class QuestionGenerator:
    """Generate interview questions from the configured LLM or local mock templates."""

    def __init__(self, llm_settings: LLMSettings | None = None) -> None:
        self.llm_settings = llm_settings or settings_from_environment()

    DIFFICULTY_LABELS = {
        0: "introductory",
        1: "fundamental",
        2: "working",
        3: "advanced",
        4: "expert",
    }
    MAX_GENERATION_ATTEMPTS = 3
    QUESTION_TEMPLATES = {
        1: (
            "At a {label} level, explain how you would use {skill} to solve a realistic "
            "problem. Identify assumptions, describe your process, and verify the outcome.",
            "Imagine an incident occurs while working with {skill}. What would you inspect "
            "first, and how would you test each hypothesis before changing the system?",
            "Your team must choose how to apply {skill} under an unfamiliar constraint. "
            "Compare viable approaches and explain the evidence behind your recommendation.",
            "A colleague asks you to review their use of {skill}. What concrete risks would "
            "you look for, and how would you suggest improving the approach?",
            "You receive a task involving {skill} with unclear requirements. How would you "
            "clarify scope, plan a safe first step, and evaluate success?",
        ),
        2: (
            "At a {label} level, describe how you would integrate {skill} into an existing "
            "service. Cover rollout steps, compatibility concerns, and verification.",
            "A feature using {skill} is behind schedule. How would you divide the work, "
            "manage dependencies, and deliver a reliable first version?",
            "An intermittent production issue involves {skill}. Explain how you would gather "
            "evidence, isolate the cause, and confirm the fix.",
            "You need to migrate a team workflow to {skill}. Which risks would you prioritize "
            "and how would you measure adoption and reliability?",
            "Review a proposed change involving {skill}. What tests and operational checks "
            "would you require before approving deployment?",
        ),
        3: (
            "At an {label} level, evaluate two architectures that use {skill} at scale. "
            "Compare their failure modes, bottlenecks, and operating costs.",
            "A system using {skill} misses its latency target under peak load. How would you "
            "profile it and decide which trade-offs to make?",
            "Design a gradual migration involving {skill} with no planned downtime. Explain "
            "the compatibility strategy and rollback signals.",
            "Your team sees recurring incidents around {skill}. How would you distinguish "
            "systemic causes from symptoms and prevent regressions?",
            "Assess whether a proposed {skill} design will remain maintainable as traffic "
            "and team size grow. What evidence would change your recommendation?",
        ),
        4: (
            "At an {label} level, design a resilient platform capability centered on {skill}. "
            "Explain its boundaries, recovery strategy, and success measures.",
            "A critical service using {skill} must meet strict availability and cost goals. "
            "Describe the architecture and the compromises you would accept.",
            "Plan a multi-stage transformation of a legacy system around {skill}. How would "
            "you govern risk, ownership, and measurable outcomes?",
            "A major failure exposes weaknesses in a system built with {skill}. Describe "
            "your response, long-term redesign, and prevention strategy.",
            "Set technical direction for several teams adopting {skill}. How would you define "
            "standards while allowing teams to adapt to their constraints?",
        ),
    }

    def generate_question(
        self,
        skill: str,
        difficulty: int,
        *,
        existing_texts: Sequence[str] = (),
        existing_embeddings: Sequence[list[float]] = (),
        duplicate_threshold: float = 0.92,
    ) -> GeneratedQuestion:
        is_introduction = skill == INTRODUCTION_SKILL and difficulty == 0
        if not is_introduction and difficulty not in range(1, 5):
            raise ValueError("Difficulty must be between 1 and 4")

        if self.llm_settings.mode != "mock":
            return self._generate_with_llm(
                skill,
                difficulty,
                existing_texts=existing_texts,
                existing_embeddings=existing_embeddings,
                duplicate_threshold=duplicate_threshold,
            )

        if is_introduction:
            candidate_text = (
                "Please introduce yourself and briefly describe your relevant "
                "experience for this role."
            )
            candidate_embedding = embed_text(candidate_text)
            if self._is_duplicate(
                candidate_text,
                candidate_embedding,
                existing_texts,
                existing_embeddings,
                duplicate_threshold,
            ):
                raise RuntimeError("Introduction question already exists")
            return GeneratedQuestion(
                skill=skill,
                difficulty=difficulty,
                text=candidate_text,
                embedding=candidate_embedding,
            )

        label = self.DIFFICULTY_LABELS[difficulty]
        for template in self.QUESTION_TEMPLATES[difficulty]:
            candidate_text = template.format(label=label, skill=skill.strip())
            candidate_embedding = embed_text(candidate_text)
            if not self._is_duplicate(
                candidate_text,
                candidate_embedding,
                existing_texts,
                existing_embeddings,
                duplicate_threshold,
            ):
                return GeneratedQuestion(
                    skill=skill.strip(),
                    difficulty=difficulty,
                    text=candidate_text.strip(),
                    embedding=candidate_embedding,
                )

        raise RuntimeError("Could not generate a unique question")

    def _generate_with_llm(
        self,
        skill: str,
        difficulty: int,
        *,
        existing_texts: Sequence[str],
        existing_embeddings: Sequence[list[float]],
        duplicate_threshold: float,
    ) -> GeneratedQuestion:
        endpoint = self.llm_settings.endpoint
        if not endpoint:
            raise RuntimeError("LITELLM_URL is required for LLM question generation")

        model = self.llm_settings.model
        if not model:
            raise RuntimeError("An LLM model must be configured")
        api_key = self.llm_settings.api_key
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        label = self.DIFFICULTY_LABELS[difficulty]
        answer_seconds = duration_seconds_for_difficulty(difficulty, skill)
        avoided_texts = list(existing_texts)
        avoided_embeddings = list(existing_embeddings)
        last_error: Exception | None = None
        for attempt in range(self.MAX_GENERATION_ATTEMPTS):
            prompt = (
                "Generate exactly one original interview question as JSON. "
                f"The candidate will answer it aloud in about {answer_seconds} seconds. "
                "The question MUST be theoretical, conceptual, or situation/scenario-based "
                "so it can be answered purely by speaking. "
                "Do NOT ask coding questions (no writing code, pseudocode, syntax, queries, "
                "regex, or debugging code snippets). "
                "Do NOT ask calculation-based questions (no math, arithmetic, formula "
                "evaluation, derivations, or numeric computation problems). "
                "Make it specific to the skill and difficulty, natural to speak, "
                "and distinct in scenario and wording from every question listed. "
                "Do not include an answer, introduction, numbering, or extra prose.\n"
                f"Skill: {skill}\n"
                f"Difficulty: {difficulty} ({label})\n"
                "Difficulty guide: 0 is a brief candidate introduction; 1 tests "
                "foundational understanding; 2 tests practical application; 3 tests "
                "complex analysis and trade-offs; 4 tests expert-level design and "
                "judgment.\n"
                + (
                    "For difficulty 0, ask the candidate to introduce themselves "
                    "and summarize experience relevant to the role.\n"
                    if difficulty == 0
                    else ""
                )
                + "Previously asked questions to avoid:\n"
                + json.dumps(avoided_texts, ensure_ascii=False)
            )
            if attempt:
                prompt += (
                    "\nYour previous response was invalid or too similar. Generate "
                    "a substantially different question."
                )

            try:
                response = httpx.post(
                    f"{endpoint.rstrip('/')}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You are an experienced interviewer. Create original, "
                                    "role-relevant interview questions that are strictly "
                                    "theoretical, conceptual, or situation-based and can be "
                                    "answered verbally. Never generate coding or "
                                    "calculation-based questions. Return only the "
                                    "requested JSON object."
                                ),
                            },
                            {"role": "user", "content": prompt},
                        ],
                        "temperature": 0.9,
                        "max_completion_tokens": 512,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "interview_question",
                                "strict": True,
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "question": {
                                            "type": "string",
                                            "minLength": 12,
                                            "maxLength": 1000,
                                        }
                                    },
                                    "required": ["question"],
                                    "additionalProperties": False,
                                },
                            },
                        },
                    },
                    timeout=60,
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise TypeError("Question provider returned non-text content")
                generated_content = GeneratedQuestionContent.model_validate_json(
                    content
                )
            except (
                httpx.HTTPError,
                KeyError,
                IndexError,
                TypeError,
                json.JSONDecodeError,
                ValidationError,
            ) as exc:
                last_error = exc
                if attempt + 1 == self.MAX_GENERATION_ATTEMPTS:
                    raise RuntimeError(
                        "Question generation provider returned invalid or unusable output"
                    ) from exc
                continue

            candidate_text = generated_content.question.strip()
            if not candidate_text:
                last_error = ValueError("Question provider returned an empty question")
                if attempt + 1 == self.MAX_GENERATION_ATTEMPTS:
                    raise RuntimeError(
                        "Question generation provider returned invalid or unusable output"
                    ) from last_error
                continue
            candidate_embedding = embed_text(candidate_text)
            if self._is_duplicate(
                candidate_text,
                candidate_embedding,
                avoided_texts,
                avoided_embeddings,
                duplicate_threshold,
            ):
                avoided_texts.append(candidate_text)
                avoided_embeddings.append(candidate_embedding)
                continue
            return GeneratedQuestion(
                skill=skill.strip(),
                difficulty=difficulty,
                text=candidate_text,
                embedding=candidate_embedding,
            )

        raise RuntimeError(
            "Question generation provider repeatedly returned duplicate questions"
        ) from last_error

    @staticmethod
    def _is_duplicate(
        text: str,
        embedding: list[float],
        existing_texts: Sequence[str],
        existing_embeddings: Sequence[list[float]],
        duplicate_threshold: float,
    ) -> bool:
        normalized_text = text.strip().casefold()
        if normalized_text in {item.strip().casefold() for item in existing_texts}:
            return True
        return any(
            cosine_similarity(embedding, existing_embedding) >= duplicate_threshold
            for existing_embedding in existing_embeddings
        )


class QuestionGeneratorAgent(QuestionGenerator):
    """Backward-compatible descriptive name for the question generator."""


@dataclass(frozen=True)
class InterviewPlan:
    skills: list[str]
    difficulty_levels: tuple[int, int, int, int] = (1, 2, 3, 4)


class InterviewEngine:
    """Interview progression with no web/API or database dependencies."""

    def __init__(
        self,
        skills: Sequence[str] | None = None,
        *,
        question_generator: QuestionGenerator | None = None,
        duplicate_threshold: float = 0.92,
    ) -> None:
        clean_skills = list(
            dict.fromkeys(skill.strip() for skill in (skills or []) if skill.strip())
        )
        if not clean_skills:
            clean_skills = list(DEFAULT_INTERVIEW_SKILLS)
        self.skills = clean_skills[:5]
        if len(self.skills) < 5:
            for skill in DEFAULT_INTERVIEW_SKILLS:
                if skill not in self.skills:
                    self.skills.append(skill)
                if len(self.skills) == 5:
                    break
        self.question_generator = question_generator or QuestionGenerator()
        self.duplicate_threshold = duplicate_threshold

    def question_slots(self) -> list[tuple[str, int]]:
        return [
            (skill, difficulty) for skill in self.skills for difficulty in (1, 2, 3, 4)
        ]

    def planned_question_count(self) -> int:
        return 1 + len(self.question_slots())

    def next_slot(
        self,
        completed_questions: Sequence[CompletedQuestion],
    ) -> tuple[str, int] | None:
        completed_slots = {
            (question.skill, question.difficulty) for question in completed_questions
        }
        if (INTRODUCTION_SKILL, 0) not in completed_slots:
            return INTRODUCTION_SKILL, 0

        for skill, difficulty in self.question_slots():
            if (skill, difficulty) not in completed_slots:
                return skill, difficulty
        return None

    def generate_for_slot(
        self,
        skill: str,
        difficulty: int,
        *,
        existing_texts: Sequence[str] = (),
        existing_embeddings: Sequence[list[float]] = (),
    ) -> GeneratedQuestion:
        if skill == INTRODUCTION_SKILL and difficulty == 0:
            return self.question_generator.generate_question(
                skill,
                difficulty,
                existing_texts=existing_texts,
                existing_embeddings=existing_embeddings,
                duplicate_threshold=self.duplicate_threshold,
            )

        return self.question_generator.generate_question(
            skill,
            difficulty,
            existing_texts=existing_texts,
            existing_embeddings=existing_embeddings,
            duplicate_threshold=self.duplicate_threshold,
        )

    def generate_next(
        self,
        question_count: int,
        *,
        existing_texts: Sequence[str] = (),
        existing_embeddings: Sequence[list[float]] = (),
    ) -> GeneratedQuestion | None:
        slots = self.question_slots()
        if question_count >= len(slots):
            return None
        skill, difficulty = slots[question_count]
        return self.question_generator.generate_question(
            skill,
            difficulty,
            existing_texts=existing_texts,
            existing_embeddings=existing_embeddings,
            duplicate_threshold=self.duplicate_threshold,
        )


class AnswerScore(BaseModel):
    score: float = Field(ge=0.0, le=100.0)
    justification: str = Field(min_length=1)


def mock_score_answer(answer: str, difficulty: int = 1) -> AnswerScore:
    max_score = max_score_for_difficulty(difficulty)
    if max_score <= 0:
        return AnswerScore(
            score=0.0,
            justification="Introduction question is not scored.",
        )

    text = answer.strip()
    if not text:
        return AnswerScore(
            score=0.0,
            justification="No answer was provided.",
        )

    word_count = len(text.split())
    quality_signals = sum(
        marker in text.casefold()
        for marker in ("example", "because", "trade-off", "tradeoff", "test", "result")
    )
    normalized = min(100.0, 20.0 + (word_count * 2.0) + (quality_signals * 8.0))
    normalized -= max(0, difficulty - 1) * 5.0
    normalized = max(0.0, min(100.0, normalized))
    score = round((normalized / 100.0) * max_score, 2)

    level_label = QUESTION_DIFFICULTY_DISPLAY.get(difficulty, f"Level {difficulty}")
    if normalized >= 80:
        justification = (
            f"Awarded {score:g}/{max_score:g} ({level_label}): the response is "
            "detailed and clearly explains reasoning, examples, or outcomes."
        )
    elif normalized >= 50:
        justification = (
            f"Awarded {score:g}/{max_score:g} ({level_label}): the response is "
            "relevant, but could include more concrete detail or supporting reasoning."
        )
    else:
        justification = (
            f"Awarded {score:g}/{max_score:g} ({level_label}): the response is "
            "brief and does not sufficiently address the question."
        )
    return AnswerScore(score=score, justification=justification)


@dataclass(frozen=True)
class AnswerScoringResult:
    score: AnswerScore
    input_tokens: int
    output_tokens: int
    cost: float | None


class AnswerScoringAgent:
    def __init__(self, llm_settings: LLMSettings | None = None) -> None:
        self.llm_settings = llm_settings or settings_from_environment()

    def run(
        self,
        question: str,
        answer: str,
        *,
        skill: str,
        difficulty: int,
    ) -> AnswerScoringResult:
        if is_introduction_question(skill, difficulty):
            return AnswerScoringResult(
                score=AnswerScore(
                    score=0.0,
                    justification="Introduction question is not scored.",
                ),
                input_tokens=0,
                output_tokens=0,
                cost=0.0,
            )

        max_score = max_score_for_difficulty(difficulty, skill)
        mode = self.llm_settings.mode
        if mode == "mock":
            return AnswerScoringResult(
                score=mock_score_answer(answer, difficulty),
                input_tokens=0,
                output_tokens=0,
                cost=0.0,
            )

        endpoint = self.llm_settings.endpoint
        model = self.llm_settings.model
        api_key = self.llm_settings.api_key
        if not endpoint:
            raise RuntimeError("LITELLM_URL is required when LLM_MODE is not mock")
        if not model:
            raise RuntimeError("An LLM model must be configured")

        level_label = QUESTION_DIFFICULTY_DISPLAY.get(difficulty, f"Level {difficulty}")
        prompt = (
            f"Score the candidate's answer from 0 to {max_score:g} "
            f"(this is a {level_label} question worth {max_score:g} points).\n"
            "Use this weighted rubric as a percentage of the maximum points:\n"
            "- 0%-39% of max: incorrect, off-topic, or missing\n"
            "- 40%-69% of max: partially correct, relevant, limited detail\n"
            "- 70%-84% of max: correct and reasonably detailed\n"
            "- 85%-100% of max: excellent, specific, and well justified\n"
            "Write a clear, proper justification (2-4 sentences) explaining what "
            "the candidate did well, what was missing or could be improved, and "
            f"why the awarded score out of {max_score:g} is fair.\n"
            f"Skill: {skill}\nDifficulty: {difficulty}/4 ({level_label})\n"
            f"Maximum points: {max_score:g}\n"
            f"Question: {question}\n"
            f"Candidate answer: {answer}"
        )
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        last_error: Exception | None = None
        for attempt in range(2):
            try:
                response = httpx.post(
                    f"{endpoint.rstrip('/')}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "Act as an interview answer evaluator. Score strictly "
                                    f"within 0 to {max_score:g} and provide a concrete, "
                                    "evidence-based justification. Return only the "
                                    "required JSON response."
                                ),
                            },
                            {"role": "user", "content": prompt},
                        ],
                        "temperature": 0,
                        "reasoning_effort": "low",
                        "max_completion_tokens": 1024,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "answer_score",
                                "strict": True,
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "score": {
                                            "type": "number",
                                            "minimum": 0,
                                            "maximum": max_score,
                                        },
                                        "justification": {"type": "string"},
                                    },
                                    "required": ["score", "justification"],
                                    "additionalProperties": False,
                                },
                            },
                        },
                    },
                    timeout=60,
                )
                response.raise_for_status()
                data = response.json()
                content = data["choices"][0]["message"]["content"]
                score = AnswerScore.model_validate_json(content)
                if score.score < 0 or score.score > max_score:
                    raise ValueError(f"Score {score.score} is outside 0..{max_score:g}")
                usage = data.get("usage") or {}
                reported_cost = usage.get("cost")
                return AnswerScoringResult(
                    score=AnswerScore(
                        score=round(score.score, 2),
                        justification=score.justification.strip(),
                    ),
                    input_tokens=int(usage.get("prompt_tokens", 0)),
                    output_tokens=int(usage.get("completion_tokens", 0)),
                    cost=float(reported_cost) if reported_cost is not None else None,
                )
            except (
                httpx.HTTPError,
                KeyError,
                ValueError,
                json.JSONDecodeError,
                ValidationError,
            ) as exc:
                last_error = exc
                if attempt == 0:
                    continue
                raise RuntimeError(
                    "Answer scoring provider returned invalid or unusable output"
                ) from last_error

        raise RuntimeError("Answer scoring failed") from last_error

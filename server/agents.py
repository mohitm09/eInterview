from dataclasses import dataclass
from collections.abc import Sequence
import json
import os

import httpx
from pydantic import BaseModel, Field, ValidationError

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
LOW_SCORE_THRESHOLD = 40.0


@dataclass(frozen=True)
class GeneratedQuestion:
    skill: str
    difficulty: int
    text: str
    embedding: list[float]


@dataclass(frozen=True)
class CompletedQuestion:
    skill: str
    difficulty: int
    score: float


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
    def run(self, resume_text: str) -> ExtractedSkills:
        return extract_skills(resume_text)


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
    def __init__(self) -> None:
        self.resume_parser = ResumeParsingAgent()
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
    """Generate deterministic, mockable interview questions for a skill/level."""

    DIFFICULTY_LABELS = {
        1: "fundamental",
        2: "working",
        3: "advanced",
        4: "expert",
    }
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
        if difficulty not in self.DIFFICULTY_LABELS:
            raise ValueError("Difficulty must be between 1 and 4")

        label = self.DIFFICULTY_LABELS[difficulty]
        normalized_existing = {text.strip().casefold() for text in existing_texts}
        for template in self.QUESTION_TEMPLATES[difficulty]:
            candidate_text = template.format(label=label, skill=skill.strip())
            candidate_embedding = embed_text(candidate_text)
            duplicate = any(
                cosine_similarity(candidate_embedding, existing_embedding)
                >= duplicate_threshold
                for existing_embedding in existing_embeddings
            )
            if (
                not duplicate
                and candidate_text.strip().casefold() not in normalized_existing
            ):
                return GeneratedQuestion(
                    skill=skill.strip(),
                    difficulty=difficulty,
                    text=candidate_text.strip(),
                    embedding=candidate_embedding,
                )

        raise RuntimeError("Could not generate a unique question")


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

    def next_slot(
        self,
        completed_questions: Sequence[CompletedQuestion],
    ) -> tuple[str, int] | None:
        completed = {
            (question.skill, question.difficulty): question.score
            for question in completed_questions
        }
        if (INTRODUCTION_SKILL, 0) not in completed:
            return INTRODUCTION_SKILL, 0

        for skill in self.skills:
            for difficulty in (1, 2, 3, 4):
                score = completed.get((skill, difficulty))
                if score is None:
                    return skill, difficulty
                if score < LOW_SCORE_THRESHOLD:
                    break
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
            text = (
                "Please introduce yourself and briefly describe your relevant "
                "experience for this role."
            )
            if text.casefold() in {item.strip().casefold() for item in existing_texts}:
                raise RuntimeError("Introduction question already exists")
            return GeneratedQuestion(
                skill=skill,
                difficulty=difficulty,
                text=text,
                embedding=embed_text(text),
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
    score = min(100.0, 20.0 + (word_count * 2.0) + (quality_signals * 8.0))
    score -= max(0, difficulty - 1) * 5.0
    score = max(0.0, min(100.0, round(score, 2)))

    if score >= 80:
        justification = "The response is detailed and explains reasoning or outcomes."
    elif score >= 50:
        justification = (
            "The response is relevant but could be more specific or better supported."
        )
    else:
        justification = (
            "The response is brief and does not sufficiently address the question."
        )
    return AnswerScore(score=score, justification=justification)


@dataclass(frozen=True)
class AnswerScoringResult:
    score: AnswerScore
    input_tokens: int
    output_tokens: int
    cost: float | None


class AnswerScoringAgent:
    def run(
        self,
        question: str,
        answer: str,
        *,
        skill: str,
        difficulty: int,
    ) -> AnswerScoringResult:
        mode = os.getenv("LLM_MODE", "mock").lower()
        if mode == "mock":
            return AnswerScoringResult(
                score=mock_score_answer(answer, difficulty),
                input_tokens=0,
                output_tokens=0,
                cost=0.0,
            )

        endpoint = os.getenv("LITELLM_URL")
        model = os.getenv("LLM_MODEL", "openai/gpt-4o-mini")
        api_key = os.getenv("LLM_API_KEY")
        if not endpoint:
            raise RuntimeError("LITELLM_URL is required when LLM_MODE is not mock")

        prompt = (
            "Score the candidate's answer from 0 to 100 using this rubric:\n"
            "- 0-39: incorrect or missing\n"
            "- 40-69: partially correct, relevant, limited detail\n"
            "- 70-84: correct and reasonably detailed\n"
            "- 85-100: excellent, specific, and well justified\n"
            f"Skill: {skill}\nDifficulty: {difficulty}/4\n"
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
                                    "Act as an interview answer evaluator. Return only "
                                    "the required JSON response."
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
                                            "maximum": 100,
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
                usage = data.get("usage") or {}
                reported_cost = usage.get("cost")
                return AnswerScoringResult(
                    score=score,
                    input_tokens=int(usage.get("prompt_tokens", 0)),
                    output_tokens=int(usage.get("completion_tokens", 0)),
                    cost=float(reported_cost) if reported_cost is not None else None,
                )
            except (
                httpx.HTTPError,
                KeyError,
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

from dataclasses import dataclass
from collections.abc import Sequence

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


@dataclass(frozen=True)
class GeneratedQuestion:
    skill: str
    difficulty: int
    text: str
    embedding: list[float]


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
        base_text = (
            f"Describe a {label}-level scenario involving {skill.strip()}. "
            f"What decisions would you make and how would you explain their trade-offs?"
        )

        candidate_text = base_text
        attempt = 1
        while True:
            candidate_embedding = embed_text(candidate_text)
            duplicate = any(
                cosine_similarity(candidate_embedding, existing_embedding)
                >= duplicate_threshold
                for existing_embedding in existing_embeddings
            )
            if not duplicate:
                break
            attempt += 1
            candidate_text = (
                f"{base_text} Approach {attempt}: include a concrete example, "
                "the constraints, and a measurable outcome."
            )
            if attempt > 10:
                raise RuntimeError("Could not generate a unique question")

        normalized_text = candidate_text.strip()
        if normalized_text.casefold() in {
            text.strip().casefold() for text in existing_texts
        }:
            normalized_text = (
                f"{normalized_text} Provide a distinct, scenario-specific example "
                f"(variant {attempt})."
            )

        return GeneratedQuestion(
            skill=skill.strip(),
            difficulty=difficulty,
            text=normalized_text,
            embedding=embed_text(normalized_text),
        )


class QuestionGeneratorAgent(QuestionGenerator):
    """Backward-compatible descriptive name for the question generator."""


@dataclass(frozen=True)
class InterviewPlan:
    skills: list[str]
    difficulty_levels: tuple[int, int, int, int] = (1, 2, 3, 4)


class InterviewEngine:
    """Interview state and question selection with no web/API dependencies."""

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

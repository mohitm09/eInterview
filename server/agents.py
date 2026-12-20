from dataclasses import dataclass
from collections.abc import Sequence

from models import SubEvent
from resume import ExtractedSkills, extract_skills
from scoring import embed_text, embedding_match_score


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

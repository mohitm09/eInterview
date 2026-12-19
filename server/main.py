from datetime import datetime
import os
from pathlib import Path
from secrets import token_hex
from fastapi import Depends, FastAPI, File, HTTPException, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
import httpx
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from auth import (
    AdminLoginRequest,
    CandidateJoinRequest,
    Principal,
    TokenResponse,
    create_access_token,
    get_db,
    hash_password,
    require_principal,
    verify_password,
)
from models import Admin, Candidate, CandidateAssignment, Event, SubEvent
from resume import extract_resume_text, extract_skills
from scoring import cosine_similarity, embed_text, resume_score
from sqlalchemy.orm import Session

app = FastAPI(title="AI Interview Portal", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/admin/login", response_model=TokenResponse)
def admin_login(payload: AdminLoginRequest, db: Session = Depends(get_db)):
    admin = db.scalar(select(Admin).where(Admin.email == payload.email))
    if admin is None or not verify_password(payload.password, admin.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    return TokenResponse(
        access_token=create_access_token(str(admin.id), "admin")
    )


@app.post("/auth/candidate/join", response_model=TokenResponse)
def candidate_join(payload: CandidateJoinRequest, db: Session = Depends(get_db)):
    assignment = db.scalar(
        select(CandidateAssignment).where(
            CandidateAssignment.interview_id == payload.interview_id
        )
    )
    candidate = db.get(Candidate, assignment.candidate_id) if assignment else None
    if candidate is None or not verify_password(payload.password, candidate.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid interview ID or password",
        )
    return TokenResponse(
        access_token=create_access_token(str(assignment.id), "candidate")
    )


def require_admin(principal: Principal = Depends(require_principal)) -> Principal:
    if principal.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return principal


def require_candidate(principal: Principal = Depends(require_principal)) -> Principal:
    if principal.role != "candidate":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Candidate access required",
        )
    return principal


@app.get("/auth/admin/me")
def admin_me(principal: Principal = Depends(require_admin)):
    return {"id": principal.subject, "role": principal.role}


@app.get("/auth/candidate/me")
def candidate_me(principal: Principal = Depends(require_candidate)):
    return {"id": principal.subject, "role": principal.role}


class EventCreate(BaseModel):
    name: str
    start_at: datetime | None = None
    end_at: datetime | None = None


class EventUpdate(BaseModel):
    name: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None


class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    start_at: datetime | None = None
    end_at: datetime | None = None


class SubEventCreate(BaseModel):
    title: str
    job_description: str
    start_at: datetime | None = None
    end_at: datetime | None = None
    locked: bool = False


class SubEventUpdate(BaseModel):
    title: str | None = None
    job_description: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    locked: bool | None = None


class SubEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    title: str
    job_description: str
    start_at: datetime | None = None
    end_at: datetime | None = None
    locked: bool


class CandidateCreate(BaseModel):
    candidate_id: int | None = None
    sub_event_id: int | None = None
    name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    password: str | None = None
    interview_id: str | None = None


class CandidateUpdate(BaseModel):
    sub_event_id: int | None = None
    name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    password: str | None = Field(default=None, min_length=12)


class CandidateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    candidate_id: int
    event_id: int
    sub_event_id: int | None = None
    name: str
    email: str
    phone: str | None = None
    interview_id: str
    resume_path: str | None = None
    skills: list[str]
    resume_score: float | None = None
    status: str


class CandidateDirectoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    phone: str | None = None


class ResumeUploadResponse(BaseModel):
    candidate_id: int
    assignment_id: int
    skills: list[str]
    resume_path: str
    status: str


class RankedCandidateResponse(CandidateResponse):
    sub_event_title: str | None = None


def get_admin(db: Session, principal: Principal) -> Admin:
    admin = db.scalar(select(Admin).where(Admin.id == int(principal.subject)))
    if admin is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Admin not found")
    return admin


def get_org_event(db: Session, event_id: int, admin: Admin) -> Event:
    event = db.scalar(
        select(Event).where(Event.id == event_id, Event.org_id == admin.org_id)
    )
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    return event


def get_org_candidate(db: Session, candidate_id: int, admin: Admin) -> Candidate:
    candidate = db.scalar(
        select(Candidate).where(
            Candidate.id == candidate_id,
            Candidate.org_id == admin.org_id,
        )
    )
    if candidate is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Candidate not found")
    return candidate


def get_org_candidate_assignment(
    db: Session,
    assignment_id: int,
    admin: Admin,
) -> CandidateAssignment:
    assignment = db.get(CandidateAssignment, assignment_id)
    if assignment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Candidate assignment not found",
        )
    get_org_event(db, assignment.event_id, admin)
    return assignment


def candidate_assignment_response(
    assignment: CandidateAssignment,
    candidate: Candidate,
) -> CandidateResponse:
    return CandidateResponse(
        id=assignment.id,
        candidate_id=candidate.id,
        event_id=assignment.event_id,
        sub_event_id=assignment.sub_event_id,
        name=candidate.name,
        email=candidate.email,
        phone=candidate.phone,
        interview_id=assignment.interview_id,
        resume_path=assignment.resume_path,
        skills=assignment.skills,
        resume_score=assignment.resume_score,
        status=assignment.status,
    )


@app.get("/events", response_model=list[EventResponse])
def list_events(
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    events = db.scalars(select(Event).where(Event.org_id == admin.org_id)).all()
    return events


@app.post("/events", response_model=EventResponse, status_code=status.HTTP_201_CREATED)
def create_event(
    payload: EventCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    event = Event(org_id=admin.org_id, **payload.model_dump())
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


@app.get("/events/{event_id}", response_model=EventResponse)
def get_event(
    event_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    return get_org_event(db, event_id, admin)


@app.put("/events/{event_id}", response_model=EventResponse)
def update_event(
    event_id: int,
    payload: EventUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    event = get_org_event(db, event_id, admin)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(event, field, value)
    db.commit()
    db.refresh(event)
    return event


@app.delete("/events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_event(
    event_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    event = get_org_event(db, event_id, admin)
    db.delete(event)
    db.commit()


@app.get("/events/{event_id}/sub-events", response_model=list[SubEventResponse])
def list_sub_events(
    event_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    get_org_event(db, event_id, admin)
    sub_events = db.scalars(
        select(SubEvent).where(SubEvent.event_id == event_id)
    ).all()
    return sub_events


@app.post(
    "/events/{event_id}/sub-events",
    response_model=SubEventResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_sub_event(
    event_id: int,
    payload: SubEventCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    get_org_event(db, event_id, admin)
    sub_event = SubEvent(
        event_id=event_id,
        jd_embedding=embed_text(
            f"{payload.title} {payload.job_description}"
        ),
        **payload.model_dump(),
    )
    db.add(sub_event)
    db.commit()
    db.refresh(sub_event)
    return sub_event


def get_org_sub_event(db: Session, sub_event_id: int, admin: Admin) -> SubEvent:
    sub_event = db.get(SubEvent, sub_event_id)
    if sub_event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sub-event not found")
    get_org_event(db, sub_event.event_id, admin)
    return sub_event


@app.put("/sub-events/{sub_event_id}", response_model=SubEventResponse)
def update_sub_event(
    sub_event_id: int,
    payload: SubEventUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    sub_event = get_org_sub_event(db, sub_event_id, admin)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(sub_event, field, value)
    sub_event.jd_embedding = embed_text(
        f"{sub_event.title} {sub_event.job_description}"
    )
    db.commit()
    db.refresh(sub_event)
    return sub_event


@app.delete("/sub-events/{sub_event_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_sub_event(
    sub_event_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    sub_event = get_org_sub_event(db, sub_event_id, admin)
    db.delete(sub_event)
    db.commit()


@app.post(
    "/events/{event_id}/candidates",
    response_model=CandidateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_candidate(
    event_id: int,
    payload: CandidateCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    get_org_event(db, event_id, admin)

    if payload.candidate_id is not None:
        candidate = get_org_candidate(db, payload.candidate_id, admin)
    else:
        if not payload.name or payload.email is None or not payload.password:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Name, email, and password are required for a new candidate",
            )
        email = str(payload.email).casefold()
        if db.scalar(
            select(Candidate).where(
                Candidate.org_id == admin.org_id,
                Candidate.email == email,
            )
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A candidate with this email already exists. Select the existing candidate.",
            )
        candidate = Candidate(
            org_id=admin.org_id,
            name=payload.name,
            email=email,
            phone=payload.phone,
            password_hash=hash_password(payload.password),
        )
        db.add(candidate)
        db.flush()

    if payload.sub_event_id is not None:
        sub_event = get_org_sub_event(db, payload.sub_event_id, admin)
        if sub_event.event_id != event_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Sub-event does not belong to this event",
            )

    if db.scalar(
        select(CandidateAssignment).where(
            CandidateAssignment.event_id == event_id,
            CandidateAssignment.candidate_id == candidate.id,
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Candidate is already assigned to this event",
        )

    interview_id = payload.interview_id or f"INT-{token_hex(5).upper()}"
    assignment = CandidateAssignment(
        candidate_id=candidate.id,
        event_id=event_id,
        sub_event_id=payload.sub_event_id,
        interview_id=interview_id,
    )
    db.add(assignment)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Candidate assignment or interview ID already exists",
        ) from exc
    db.refresh(assignment)
    return candidate_assignment_response(assignment, candidate)


@app.get("/candidates", response_model=list[CandidateDirectoryResponse])
def list_candidate_directory(
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    return db.scalars(
        select(Candidate)
        .where(Candidate.org_id == admin.org_id)
        .order_by(Candidate.name, Candidate.email)
    ).all()


@app.get("/events/{event_id}/candidates", response_model=list[CandidateResponse])
def list_candidates(
    event_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    get_org_event(db, event_id, admin)
    assignments = db.execute(
        select(CandidateAssignment, Candidate)
        .join(Candidate, Candidate.id == CandidateAssignment.candidate_id)
        .where(CandidateAssignment.event_id == event_id)
    ).all()
    return [
        candidate_assignment_response(assignment, candidate)
        for assignment, candidate in assignments
    ]


@app.get("/events/{event_id}/candidates/ranking", response_model=list[RankedCandidateResponse])
def rank_candidates(
    event_id: int,
    sub_event_id: int | None = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    get_org_event(db, event_id, admin)

    statement = (
        select(CandidateAssignment, Candidate)
        .join(Candidate, Candidate.id == CandidateAssignment.candidate_id)
        .where(CandidateAssignment.event_id == event_id)
    )
    if sub_event_id is not None:
        sub_event = get_org_sub_event(db, sub_event_id, admin)
        if sub_event.event_id != event_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Sub-event does not belong to this event",
            )
        statement = statement.where(
            CandidateAssignment.sub_event_id == sub_event_id
        )

    candidates = db.execute(statement).all()
    ranked = []
    for assignment, candidate in candidates:
        sub_event_title = None
        if assignment.sub_event_id is not None:
            sub_event = db.get(SubEvent, assignment.sub_event_id)
            sub_event_title = sub_event.title if sub_event is not None else None
        ranked.append(
            RankedCandidateResponse(
                **candidate_assignment_response(assignment, candidate).model_dump(),
                sub_event_title=sub_event_title,
            )
        )
    return sorted(
        ranked,
        key=lambda candidate: (
            candidate.resume_score is not None,
            candidate.resume_score or 0.0,
            candidate.name.lower(),
        ),
        reverse=True,
    )


@app.get("/candidates/{assignment_id}", response_model=CandidateResponse)
def get_candidate(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    candidate = get_org_candidate(db, assignment.candidate_id, admin)
    return candidate_assignment_response(assignment, candidate)


@app.put("/candidates/{assignment_id}", response_model=CandidateResponse)
def update_candidate(
    assignment_id: int,
    payload: CandidateUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    candidate = get_org_candidate(db, assignment.candidate_id, admin)

    changes = payload.model_dump(exclude_unset=True)
    if not changes.get("name", candidate.name) or not changes.get(
        "email", candidate.email
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Candidate name and email cannot be empty",
        )
    sub_event_id = changes.pop("sub_event_id", assignment.sub_event_id)
    if sub_event_id is not None:
        sub_event = get_org_sub_event(db, sub_event_id, admin)
        if sub_event.event_id != assignment.event_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Sub-event does not belong to this event",
            )

    password = changes.pop("password", None)
    if password is not None:
        candidate.password_hash = hash_password(password)
    if "email" in changes and changes["email"] is not None:
        changes["email"] = str(changes["email"]).casefold()
        duplicate = db.scalar(
            select(Candidate).where(
                Candidate.org_id == admin.org_id,
                Candidate.email == changes["email"],
                Candidate.id != candidate.id,
            )
        )
        if duplicate:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A candidate with this email already exists",
            )
    for field, value in changes.items():
        setattr(candidate, field, value)
    assignment.sub_event_id = sub_event_id

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A candidate with this email already exists",
        ) from exc
    db.refresh(candidate)
    db.refresh(assignment)
    return candidate_assignment_response(assignment, candidate)


@app.delete("/candidates/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_candidate(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    db.delete(assignment)
    db.commit()


@app.post("/candidates/{assignment_id}/resume", response_model=ResumeUploadResponse)
async def upload_candidate_resume(
    assignment_id: int,
    resume: UploadFile = File(...),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    candidate = get_org_candidate(db, assignment.candidate_id, admin)

    if resume.filename is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Resume filename is required")

    content = await resume.read()
    if len(content) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Resume file is empty")
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Resume exceeds 10 MB")

    try:
        text = extract_resume_text(resume.filename, content)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        extracted = extract_skills(text)
    except httpx.HTTPStatusError as exc:
        provider_detail = exc.response.text[:500] or "No response details"
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                f"Skill extraction provider returned HTTP "
                f"{exc.response.status_code}: {provider_detail}"
            ),
        ) from exc

    storage_root = Path(os.getenv("RESUME_STORAGE_DIR", "storage/resumes"))
    storage_root.mkdir(parents=True, exist_ok=True)
    suffix = Path(resume.filename).suffix.lower()
    stored_name = f"{assignment.id}_{token_hex(8)}{suffix}"
    stored_path = storage_root / stored_name
    stored_path.write_bytes(content)

    assignment.resume_path = str(stored_path).replace("\\", "/")
    assignment.skills = sorted(set(extracted.skills), key=str.casefold)
    assignment.status = "resume_processed"

    sub_events = db.scalars(
        select(SubEvent).where(SubEvent.event_id == assignment.event_id)
    ).all()
    skill_embedding = embed_text(" ".join(assignment.skills))
    best_sub_event = None
    best_score = -1.0
    for sub_event in sub_events:
        jd_embedding = sub_event.jd_embedding or embed_text(
            f"{sub_event.title} {sub_event.job_description}"
        )
        score = cosine_similarity(skill_embedding, list(jd_embedding))
        if score > best_score:
            best_sub_event = sub_event
            best_score = score
    if best_sub_event is not None:
        assignment.sub_event_id = best_sub_event.id
        assignment.resume_score = resume_score(
            assignment.skills,
            f"{best_sub_event.title} {best_sub_event.job_description}",
        )
    db.commit()
    db.refresh(assignment)

    return ResumeUploadResponse(
        candidate_id=candidate.id,
        assignment_id=assignment.id,
        skills=assignment.skills,
        resume_path=assignment.resume_path,
        status=assignment.status,
    )

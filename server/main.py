from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
from pathlib import Path
from secrets import token_hex
import mimetypes
from fastapi import Depends, FastAPI, File, HTTPException, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import httpx
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer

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
from models import (
    Admin,
    Answer,
    Candidate,
    CandidateAssignment,
    Event,
    Interview,
    InterviewRecording,
    LLMUsage,
    Organization,
    Question,
    SubEvent,
)
from llm_config import (
    LLMConfigurationError,
    LLMCredentialValidationError,
    LLMSettings,
    SUPPORTED_GROQ_MODELS,
    decrypt_api_key,
    encrypt_api_key,
    settings_for_organization,
    validate_llm_credentials,
)
from resume import extract_resume_text
from scoring import embed_text, shortlist_status_for_score
from sqlalchemy.orm import Session

from agents import (
    AnswerScoringAgent,
    CompletedQuestion,
    INTRODUCTION_SKILL,
    InterviewEngine,
    QUESTION_DIFFICULTY_DISPLAY,
    QuestionGenerator,
    ResumeProcessingWorkflow,
    RoleAssigningAgent,
    duration_seconds_for_difficulty,
    is_introduction_question,
    max_score_for_difficulty,
)
from storage import (
    create_recording_signed_url,
    create_resume_signed_url,
    delete_interview_recording,
    delete_resume,
    upload_interview_recording,
    upload_resume,
)

app = FastAPI(title="AI Interview Portal", version="0.1.0")
INTERVIEW_QUESTION_SECONDS = 60
MAX_INTERVIEW_RECORDING_BYTES = 10 * 1024 * 1024
SUPER_ADMIN_EMAIL = "admin@einterview.com"


class CandidateJoinResponse(TokenResponse):
    candidate_name: str


class AdminProfileResponse(BaseModel):
    id: int
    email: str
    role: str
    is_super_admin: bool
    organization_name: str
    organization_approval_status: str = "approved"
    llm_model: str | None = None
    llm_api_key_configured: bool


class OrganizationRegisterRequest(BaseModel):
    organization_name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    password: str = Field(min_length=12)


class TenantAdminCreateRequest(BaseModel):
    email: EmailStr
    organization_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=12)


class TenantAdminResponse(BaseModel):
    id: int
    email: str
    organization_id: int
    organization_name: str
    organization_approval_status: str = "approved"
    llm_model: str | None = None
    llm_api_key_configured: bool


class OrganizationLLMSettingsUpdate(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, min_length=1)


class OrganizationLLMSettingsResponse(BaseModel):
    model: str | None = None
    api_key_configured: bool


class SupportedLLMModelResponse(BaseModel):
    id: str
    label: str


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv(
            "CORS_ALLOWED_ORIGINS",
            "http://localhost:5173,http://localhost",
        ).split(",")
        if origin.strip()
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/auth/admin/login", response_model=TokenResponse)
def admin_login(payload: AdminLoginRequest, db: Session = Depends(get_db)):
    admin = db.scalar(
        select(Admin).where(func.lower(Admin.email) == str(payload.email).lower())
    )
    if admin is None or not verify_password(payload.password, admin.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    return TokenResponse(access_token=create_access_token(str(admin.id), "admin"))


@app.post(
    "/auth/admin/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_organization(
    payload: OrganizationRegisterRequest,
    db: Session = Depends(get_db),
):
    email = str(payload.email).strip().lower()
    if email == SUPER_ADMIN_EMAIL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The super admin email is reserved",
        )
    organization_name = payload.organization_name.strip()
    if not organization_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Organization name cannot be blank",
        )
    if db.scalar(select(Admin.id).where(func.lower(Admin.email) == email)) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An admin with this email already exists",
        )

    organization = Organization(name=organization_name, approval_status="pending")
    db.add(organization)
    db.flush()
    admin = Admin(
        org_id=organization.id,
        email=email,
        password_hash=hash_password(payload.password),
        is_super_admin=False,
    )
    db.add(admin)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An admin with this email already exists",
        ) from exc
    db.refresh(admin)
    return TokenResponse(access_token=create_access_token(str(admin.id), "admin"))


@app.post("/auth/candidate/join", response_model=CandidateJoinResponse)
def candidate_join(payload: CandidateJoinRequest, db: Session = Depends(get_db)):
    assignment = db.scalar(
        select(CandidateAssignment).where(
            CandidateAssignment.interview_id == payload.interview_id
        )
    )
    if assignment is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid interview ID or password",
        )
    candidate = db.get(Candidate, assignment.candidate_id)
    if candidate is None or not verify_password(
        payload.password, candidate.password_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid interview ID or password",
        )
    if (
        assignment.status != "shortlisted"
        or assignment.sub_event_id is None
        or shortlist_status_for_score(assignment.resume_score) != "shortlisted"
    ):
        detail = (
            "Resume must be scored before interview access is allowed"
            if assignment.resume_score is None
            else "Candidate is not shortlisted for an interview"
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
    return CandidateJoinResponse(
        access_token=create_access_token(str(assignment.id), "candidate"),
        candidate_name=candidate.name,
    )


def require_admin(
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
) -> Principal:
    if principal.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    admin = db.get(Admin, int(principal.subject))
    if admin is None or admin.is_super_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant admin access required",
        )
    organization = db.get(Organization, admin.org_id)
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Admin organization not found",
        )
    if organization.approval_status == "pending":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your organization is pending super admin approval",
        )
    if organization.approval_status != "approved":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your organization registration was rejected by the super admin",
        )
    return principal


def require_super_admin(
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
) -> Principal:
    if principal.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super admin access required",
        )
    admin = db.get(Admin, int(principal.subject))
    if (
        admin is None
        or not admin.is_super_admin
        or admin.email.lower() != SUPER_ADMIN_EMAIL
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super admin access required",
        )
    return principal


def principal_admin(principal: Principal, db: Session) -> Admin:
    if principal.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    admin = db.get(Admin, int(principal.subject))
    if admin is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin account not found",
        )
    return admin


def require_candidate(
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
) -> Principal:
    if principal.role != "candidate":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Candidate access required",
        )
    assignment = db.get(CandidateAssignment, int(principal.subject))
    if assignment is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Candidate assignment not found",
        )
    if (
        assignment.status != "shortlisted"
        or assignment.sub_event_id is None
        or shortlist_status_for_score(assignment.resume_score) != "shortlisted"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Candidate is not shortlisted for an interview",
        )
    return principal


@app.get("/auth/candidate/me")
def candidate_me(principal: Principal = Depends(require_candidate)):
    return {"id": principal.subject, "role": principal.role}


@app.get("/auth/admin/me", response_model=AdminProfileResponse)
def admin_me(
    principal: Principal = Depends(require_principal),
    db: Session = Depends(get_db),
):
    admin = principal_admin(principal, db)
    organization = db.get(Organization, admin.org_id)
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Admin organization not found",
        )
    return AdminProfileResponse(
        id=admin.id,
        email=admin.email,
        role="super_admin" if admin.is_super_admin else "admin",
        is_super_admin=admin.is_super_admin,
        organization_name=organization.name,
        organization_approval_status=organization.approval_status,
        llm_model=organization.llm_model,
        llm_api_key_configured=bool(organization.llm_api_key_encrypted),
    )


def tenant_organization_for_principal(
    principal: Principal,
    db: Session,
) -> Organization:
    admin = principal_admin(principal, db)
    if admin.is_super_admin or admin.email.lower() == SUPER_ADMIN_EMAIL:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super admin does not have tenant settings",
        )
    organization = db.get(Organization, admin.org_id)
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Admin organization not found",
        )
    if organization.approval_status == "pending":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your organization is pending super admin approval",
        )
    if organization.approval_status != "approved":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your organization registration was rejected by the super admin",
        )
    return organization


def llm_settings_for_assignment(
    db: Session,
    assignment: CandidateAssignment,
) -> LLMSettings:
    event = db.get(Event, assignment.event_id)
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Interview event not found",
        )
    return settings_for_organization(db, event.org_id)


@app.get("/admin/admins", response_model=list[TenantAdminResponse])
def list_tenant_admins(
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_super_admin),
):
    records = db.execute(
        select(Admin, Organization)
        .join(Organization, Organization.id == Admin.org_id)
        .where(Admin.is_super_admin.is_(False))
        .order_by(func.lower(Admin.email))
    ).all()
    return [
        TenantAdminResponse(
            id=admin.id,
            email=admin.email,
            organization_id=organization.id,
            organization_name=organization.name,
            organization_approval_status=organization.approval_status,
            llm_model=organization.llm_model,
            llm_api_key_configured=bool(organization.llm_api_key_encrypted),
        )
        for admin, organization in records
    ]


def _set_organization_approval_status(
    org_id: int,
    approval_status: str,
    db: Session,
) -> TenantAdminResponse:
    organization = db.get(Organization, org_id)
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )
    admin = db.scalar(
        select(Admin).where(
            Admin.org_id == organization.id,
            Admin.is_super_admin.is_(False),
        )
    )
    if admin is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant admin not found for organization",
        )
    organization.approval_status = approval_status
    db.commit()
    db.refresh(organization)
    return TenantAdminResponse(
        id=admin.id,
        email=admin.email,
        organization_id=organization.id,
        organization_name=organization.name,
        organization_approval_status=organization.approval_status,
        llm_model=organization.llm_model,
        llm_api_key_configured=bool(organization.llm_api_key_encrypted),
    )


@app.post(
    "/admin/organizations/{org_id}/approve",
    response_model=TenantAdminResponse,
)
def approve_organization(
    org_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_super_admin),
):
    return _set_organization_approval_status(org_id, "approved", db)


@app.post(
    "/admin/organizations/{org_id}/reject",
    response_model=TenantAdminResponse,
)
def reject_organization(
    org_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_super_admin),
):
    return _set_organization_approval_status(org_id, "rejected", db)


@app.post(
    "/admin/admins",
    response_model=TenantAdminResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_tenant_admin(
    payload: TenantAdminCreateRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_super_admin),
):
    email = str(payload.email).strip().lower()
    if email == SUPER_ADMIN_EMAIL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The super admin email is reserved",
        )
    organization_name = payload.organization_name.strip()
    if not organization_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Organization name cannot be blank",
        )
    if db.scalar(select(Admin.id).where(func.lower(Admin.email) == email)) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An admin with this email already exists",
        )

    organization = Organization(name=organization_name)
    db.add(organization)
    db.flush()
    admin = Admin(
        org_id=organization.id,
        email=email,
        password_hash=hash_password(payload.password),
        is_super_admin=False,
    )
    db.add(admin)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An admin with this email already exists",
        ) from exc
    db.refresh(admin)
    db.refresh(organization)
    return TenantAdminResponse(
        id=admin.id,
        email=admin.email,
        organization_id=organization.id,
        organization_name=organization.name,
        organization_approval_status=organization.approval_status,
        llm_model=organization.llm_model,
        llm_api_key_configured=False,
    )


@app.get(
    "/admin/llm-settings/models",
    response_model=list[SupportedLLMModelResponse],
)
def get_supported_llm_models(
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    tenant_organization_for_principal(principal, db)
    return [SupportedLLMModelResponse(**model) for model in SUPPORTED_GROQ_MODELS]


@app.get(
    "/admin/llm-settings",
    response_model=OrganizationLLMSettingsResponse,
)
def get_organization_llm_settings(
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    organization = tenant_organization_for_principal(principal, db)
    return OrganizationLLMSettingsResponse(
        model=organization.llm_model,
        api_key_configured=bool(organization.llm_api_key_encrypted),
    )


@app.put(
    "/admin/llm-settings",
    response_model=OrganizationLLMSettingsResponse,
)
def update_organization_llm_settings(
    payload: OrganizationLLMSettingsUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    organization = tenant_organization_for_principal(principal, db)
    model = payload.model.strip()
    if not model:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Model cannot be blank",
        )
    api_key = payload.api_key.strip() if payload.api_key is not None else ""
    encrypted_api_key: str | None = None
    if api_key:
        try:
            encrypted_api_key = encrypt_api_key(api_key)
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc
        effective_api_key = api_key
    elif organization.llm_api_key_encrypted:
        try:
            effective_api_key = decrypt_api_key(organization.llm_api_key_encrypted)
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A Groq API key is required for initial LLM setup",
        )

    try:
        validate_llm_credentials(model=model, api_key=effective_api_key)
    except LLMCredentialValidationError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    if encrypted_api_key is not None:
        organization.llm_api_key_encrypted = encrypted_api_key
    organization.llm_model = model
    db.commit()
    return OrganizationLLMSettingsResponse(
        model=organization.llm_model,
        api_key_configured=bool(organization.llm_api_key_encrypted),
    )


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
    auto_assign_sub_event: bool = False
    name: str | None = None
    email: EmailStr | None = None
    phone: str | None = None
    password: str | None = None
    interview_id: str | None = None


class CandidateUpdate(BaseModel):
    sub_event_id: int | None = None
    auto_assign_sub_event: bool | None = None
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
    auto_assign_sub_event: bool = False
    name: str
    email: str
    phone: str | None = None
    interview_id: str
    resume_path: str | None = None
    skills: list[str]
    resume_score: float | None = None
    status: str
    recording_available: bool = False
    interview_started: bool = False
    interview_status: str = "not_started"


class CandidateDirectoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    phone: str | None = None


class CandidateRoleScoreResponse(BaseModel):
    sub_event_id: int
    sub_event_title: str
    job_description: str
    resume_score: float
    is_assigned: bool


class ResumeUploadResponse(BaseModel):
    candidate_id: int
    assignment_id: int
    sub_event_id: int | None = None
    resume_score: float | None = None
    auto_assign_sub_event: bool
    skills: list[str]
    resume_path: str
    status: str


class RankedCandidateResponse(CandidateResponse):
    sub_event_title: str | None = None


class InterviewQuestionResponse(BaseModel):
    id: int
    skill: str
    difficulty: int
    text: str
    deadline_at: datetime | None = None
    duration_seconds: int = INTERVIEW_QUESTION_SECONDS


class QuestionTimerResponse(BaseModel):
    deadline_at: datetime
    duration_seconds: int


class InterviewStartResponse(BaseModel):
    interview_id: int
    started_at: datetime
    question_count: int
    question: InterviewQuestionResponse | None = None
    final_status: str | None = None


class InterviewAnswerRequest(BaseModel):
    question_id: int
    text: str = Field(min_length=1)


class InterviewAnswerResponse(BaseModel):
    answer_id: int
    question_id: int
    score: float | None = None
    justification: str
    time_taken: int | None = None


class InterviewFinishResponse(BaseModel):
    interview_id: int
    ended_at: datetime
    final_status: str


class InterviewHistoryItem(BaseModel):
    question_id: int
    skill: str
    difficulty: int
    question_text: str
    answer_text: str | None = None
    score: float | None = None
    max_score: float | None = None
    duration_seconds: int = INTERVIEW_QUESTION_SECONDS
    justification: str | None = None
    time_taken: int | None = None


class InterviewReportItem(BaseModel):
    question_id: int
    skill: str
    difficulty: int
    question_text: str
    answer_text: str | None = None
    score: float | None = None
    max_score: float | None = None
    duration_seconds: int = INTERVIEW_QUESTION_SECONDS
    justification: str | None = None
    time_taken: int | None = None


class InterviewReportResponse(BaseModel):
    interview_id: int
    interview_identifier: str
    candidate_name: str
    candidate_email: str
    role_title: str | None = None
    resume_score: float | None = None
    total_score: float | None = None
    final_status: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    questions: list[InterviewReportItem]


class ResumeDownloadResponse(BaseModel):
    signed_url: str
    expires_in: int


class InterviewRecordingUploadResponse(BaseModel):
    file_size: int
    content_type: str


class InterviewRecordingDownloadResponse(BaseModel):
    signed_url: str
    expires_in: int
    file_size: int
    content_type: str


class PastInterviewResponse(BaseModel):
    interview_id: int
    interview_identifier: str
    assignment_id: int
    candidate_name: str
    candidate_email: str
    event_id: int
    event_name: str
    sub_event_id: int | None = None
    sub_event_title: str | None = None
    resume_score: float | None = None
    total_score: float | None = None
    final_status: str
    started_at: datetime | None = None
    ended_at: datetime | None = None


def get_admin(db: Session, principal: Principal) -> Admin:
    admin = db.scalar(select(Admin).where(Admin.id == int(principal.subject)))
    if admin is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Admin not found"
        )
    return admin


def get_org_event(db: Session, event_id: int, admin: Admin) -> Event:
    event = db.scalar(
        select(Event).where(Event.id == event_id, Event.org_id == admin.org_id)
    )
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )
    return event


def get_org_candidate(db: Session, candidate_id: int, admin: Admin) -> Candidate:
    candidate = db.scalar(
        select(Candidate).where(
            Candidate.id == candidate_id,
            Candidate.org_id == admin.org_id,
        )
    )
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Candidate not found"
        )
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
    db: Session,
) -> CandidateResponse:
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    recording_available = (
        db.scalar(
            select(InterviewRecording.id).where(
                InterviewRecording.interview_id == interview.id
            )
        )
        is not None
        if interview is not None
        else False
    )
    interview_status = (
        "not_started"
        if interview is None or interview.started_at is None
        else "interview_completed"
        if interview.ended_at is not None
        else "interview_started"
    )
    return CandidateResponse(
        id=assignment.id,
        candidate_id=candidate.id,
        event_id=assignment.event_id,
        sub_event_id=assignment.sub_event_id,
        auto_assign_sub_event=assignment.auto_assign_sub_event,
        name=candidate.name,
        email=candidate.email,
        phone=candidate.phone,
        interview_id=assignment.interview_id,
        resume_path=assignment.resume_path,
        skills=assignment.skills,
        resume_score=assignment.resume_score,
        status=assignment.status,
        recording_available=recording_available,
        interview_started=interview is not None and interview.started_at is not None,
        interview_status=interview_status,
    )


def set_assignment_resume_score(
    assignment: CandidateAssignment,
    score: float | None,
) -> None:
    assignment.resume_score = score
    status_from_score = shortlist_status_for_score(score)
    if status_from_score is not None:
        assignment.status = status_from_score
    elif assignment.resume_path:
        assignment.status = "resume_processed"
    else:
        assignment.status = "pending"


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
    recording_paths = db.scalars(
        select(InterviewRecording.storage_path)
        .join(Interview, Interview.id == InterviewRecording.interview_id)
        .join(
            CandidateAssignment,
            CandidateAssignment.id == Interview.candidate_assignment_id,
        )
        .where(CandidateAssignment.event_id == event.id)
    ).all()
    for recording_path in recording_paths:
        try:
            delete_interview_recording(recording_path)
        except (httpx.HTTPError, RuntimeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Event was retained, but an interview recording could not be removed",
            ) from exc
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
    sub_events = db.scalars(select(SubEvent).where(SubEvent.event_id == event_id)).all()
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
        jd_embedding=embed_text(f"{payload.title} {payload.job_description}"),
        **payload.model_dump(),
    )
    db.add(sub_event)
    db.commit()
    db.refresh(sub_event)
    return sub_event


def get_org_sub_event(db: Session, sub_event_id: int, admin: Admin) -> SubEvent:
    sub_event = db.get(SubEvent, sub_event_id)
    if sub_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Sub-event not found"
        )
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
    assignments = db.scalars(
        select(CandidateAssignment).where(
            CandidateAssignment.sub_event_id == sub_event_id
        )
    ).all()
    for assignment in assignments:
        assignment.sub_event_id = None
        set_assignment_resume_score(assignment, None)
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

    if payload.auto_assign_sub_event and payload.sub_event_id is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Choose either automatic assignment or a specific sub-event",
        )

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
        auto_assign_sub_event=payload.auto_assign_sub_event,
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
    return candidate_assignment_response(assignment, candidate, db)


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
        candidate_assignment_response(assignment, candidate, db)
        for assignment, candidate in assignments
    ]


@app.get(
    "/events/{event_id}/candidates/{assignment_id}/role-scores",
    response_model=list[CandidateRoleScoreResponse],
)
def list_candidate_role_scores(
    event_id: int,
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    get_org_event(db, event_id, admin)
    assignment = db.get(CandidateAssignment, assignment_id)
    if assignment is None or assignment.event_id != event_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Candidate assignment not found",
        )
    if assignment.resume_embedding is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Upload or re-upload the resume to calculate JD scores",
        )

    sub_events = db.scalars(
        select(SubEvent).where(SubEvent.event_id == event_id).order_by(SubEvent.id)
    ).all()
    scored_roles = RoleAssigningAgent().score_roles(
        assignment.resume_embedding,
        sub_events,
    )
    scored_roles.sort(
        key=lambda result: (
            -result.score,
            result.sub_event.title.casefold(),
            result.sub_event.id,
        )
    )
    return [
        CandidateRoleScoreResponse(
            sub_event_id=result.sub_event.id,
            sub_event_title=result.sub_event.title,
            job_description=result.sub_event.job_description,
            resume_score=result.score,
            is_assigned=result.sub_event.id == assignment.sub_event_id,
        )
        for result in scored_roles
    ]


@app.get(
    "/events/{event_id}/candidates/ranking",
    response_model=list[RankedCandidateResponse],
)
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
        statement = statement.where(CandidateAssignment.sub_event_id == sub_event_id)

    candidates = db.execute(statement).all()
    ranked = []
    for assignment, candidate in candidates:
        sub_event_title = None
        if assignment.sub_event_id is not None:
            sub_event = db.get(SubEvent, assignment.sub_event_id)
            sub_event_title = sub_event.title if sub_event is not None else None
        ranked.append(
            RankedCandidateResponse(
                **candidate_assignment_response(
                    assignment,
                    candidate,
                    db,
                ).model_dump(),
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


@app.get(
    "/admin/interviews",
    response_model=list[PastInterviewResponse],
)
def list_admin_interviews(
    event_id: int | None = None,
    sub_event_id: int | None = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    statement = (
        select(
            Interview,
            CandidateAssignment,
            Candidate,
            Event,
            SubEvent,
        )
        .join(
            CandidateAssignment,
            CandidateAssignment.id == Interview.candidate_assignment_id,
        )
        .join(Candidate, Candidate.id == CandidateAssignment.candidate_id)
        .join(Event, Event.id == CandidateAssignment.event_id)
        .outerjoin(SubEvent, SubEvent.id == CandidateAssignment.sub_event_id)
        .where(
            Candidate.org_id == admin.org_id,
            Interview.started_at.is_not(None),
        )
    )
    if event_id is not None:
        get_org_event(db, event_id, admin)
        statement = statement.where(CandidateAssignment.event_id == event_id)
    if sub_event_id is not None:
        sub_event = get_org_sub_event(db, sub_event_id, admin)
        if event_id is not None and sub_event.event_id != event_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Sub-event does not belong to this event",
            )
        statement = statement.where(CandidateAssignment.sub_event_id == sub_event_id)

    records = db.execute(statement.order_by(Interview.started_at.desc())).all()
    return [
        PastInterviewResponse(
            interview_id=interview.id,
            interview_identifier=assignment.interview_id,
            assignment_id=assignment.id,
            candidate_name=candidate.name,
            candidate_email=candidate.email,
            event_id=event.id,
            event_name=event.name,
            sub_event_id=assignment.sub_event_id,
            sub_event_title=sub_event.title if sub_event is not None else None,
            resume_score=assignment.resume_score,
            total_score=interview.total_score,
            final_status=interview.final_status or "incomplete",
            started_at=interview.started_at,
            ended_at=interview.ended_at,
        )
        for interview, assignment, candidate, event, sub_event in records
    ]


@app.get("/candidates/{assignment_id}", response_model=CandidateResponse)
def get_candidate(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    candidate = get_org_candidate(db, assignment.candidate_id, admin)
    return candidate_assignment_response(assignment, candidate, db)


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
    assignment_settings_changed = (
        "auto_assign_sub_event" in changes or "sub_event_id" in changes
    )
    if not changes.get("name", candidate.name) or not changes.get(
        "email", candidate.email
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Candidate name and email cannot be empty",
        )
    auto_assign_sub_event = changes.pop(
        "auto_assign_sub_event",
        assignment.auto_assign_sub_event,
    )
    if auto_assign_sub_event is None:
        auto_assign_sub_event = assignment.auto_assign_sub_event
    if auto_assign_sub_event:
        requested_sub_event_id = changes.pop("sub_event_id", None)
        if requested_sub_event_id is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Choose either automatic assignment or a specific sub-event",
            )
        sub_event_id = (
            assignment.sub_event_id if assignment.auto_assign_sub_event else None
        )
    else:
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
    assignment.auto_assign_sub_event = auto_assign_sub_event
    if assignment_settings_changed and assignment.resume_path:
        if assignment.resume_embedding is None:
            set_assignment_resume_score(assignment, None)
        else:
            sub_events = db.scalars(
                select(SubEvent)
                .where(SubEvent.event_id == assignment.event_id)
                .order_by(SubEvent.id)
            ).all()
            roles_to_score = (
                sub_events
                if assignment.auto_assign_sub_event
                else [role for role in sub_events if role.id == assignment.sub_event_id]
            )
            role_assignment = RoleAssigningAgent().run(
                assignment.resume_embedding,
                roles_to_score,
            )
            set_assignment_resume_score(assignment, role_assignment.score)
            if assignment.auto_assign_sub_event:
                assignment.sub_event_id = (
                    role_assignment.sub_event.id
                    if role_assignment.sub_event is not None
                    else None
                )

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
    return candidate_assignment_response(assignment, candidate, db)


@app.delete("/candidates/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_candidate(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    resume_path = assignment.resume_path
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    recording = (
        db.scalar(
            select(InterviewRecording).where(
                InterviewRecording.interview_id == interview.id
            )
        )
        if interview is not None
        else None
    )
    storage_cleanup_failures = []
    storage_objects = [
        ("resume", resume_path, delete_resume),
        (
            "interview recording",
            recording.storage_path if recording is not None else None,
            delete_interview_recording,
        ),
    ]
    for label, storage_path, delete_object in storage_objects:
        if storage_path is None:
            continue
        try:
            delete_object(storage_path)
        except (httpx.HTTPError, RuntimeError) as exc:
            reason = (
                f"Supabase returned HTTP {exc.response.status_code}"
                if isinstance(exc, httpx.HTTPStatusError)
                else str(exc)
            )
            storage_cleanup_failures.append(f"{label} ({reason})")
    if storage_cleanup_failures:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Assignment was retained, but storage cleanup failed for: "
                + ", ".join(storage_cleanup_failures)
            ),
        )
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
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Resume filename is required",
        )

    content = await resume.read()
    if len(content) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Resume file is empty"
        )
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Resume exceeds 10 MB"
        )

    try:
        text = extract_resume_text(resume.filename, content)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    sub_events = db.scalars(
        select(SubEvent)
        .where(SubEvent.event_id == assignment.event_id)
        .order_by(SubEvent.id)
    ).all()
    try:
        llm_settings = llm_settings_for_assignment(db, assignment)
        result = ResumeProcessingWorkflow(llm_settings).run(
            text,
            sub_events,
            auto_assign_sub_event=assignment.auto_assign_sub_event,
            selected_sub_event_id=assignment.sub_event_id,
        )
    except LLMConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except httpx.HTTPStatusError as exc:
        provider_detail = exc.response.text[:500] or "No response details"
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                f"Skill extraction provider returned HTTP "
                f"{exc.response.status_code}: {provider_detail}"
            ),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    suffix = Path(resume.filename).suffix.lower()
    object_name = f"{assignment.id}/{token_hex(8)}{suffix}"
    content_type = (
        mimetypes.guess_type(resume.filename)[0]
        or resume.content_type
        or "application/octet-stream"
    )
    try:
        assignment.resume_path = upload_resume(
            object_name,
            content,
            content_type=content_type,
        )
    except (httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Resume could not be stored in Supabase: {exc}",
        ) from exc
    assignment.skills = sorted(set(result.skills), key=str.casefold)
    assignment.resume_embedding = result.resume_embedding
    role_assignment = result.role_assignment
    set_assignment_resume_score(assignment, role_assignment.score)
    if assignment.auto_assign_sub_event:
        assignment.sub_event_id = (
            role_assignment.sub_event.id
            if role_assignment.sub_event is not None
            else None
        )
    db.commit()
    db.refresh(assignment)

    return ResumeUploadResponse(
        candidate_id=candidate.id,
        assignment_id=assignment.id,
        sub_event_id=assignment.sub_event_id,
        resume_score=assignment.resume_score,
        auto_assign_sub_event=assignment.auto_assign_sub_event,
        skills=assignment.skills,
        resume_path=assignment.resume_path,
        status=assignment.status,
    )


@app.get(
    "/candidates/{assignment_id}/resume/download",
    response_model=ResumeDownloadResponse,
)
def download_candidate_resume(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    if not assignment.resume_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Candidate resume not found",
        )
    try:
        signed_url = create_resume_signed_url(
            assignment.resume_path,
            expires_in=3600,
        )
    except (httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Signed resume URL could not be created: {exc}",
        ) from exc
    return ResumeDownloadResponse(signed_url=signed_url, expires_in=3600)


@app.get(
    "/candidates/{assignment_id}/recording",
    response_model=InterviewRecordingDownloadResponse,
)
def download_candidate_interview_recording(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    recording = (
        db.scalar(
            select(InterviewRecording).where(
                InterviewRecording.interview_id == interview.id
            )
        )
        if interview is not None
        else None
    )
    if recording is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Interview recording not found",
        )
    try:
        signed_url = create_recording_signed_url(
            recording.storage_path,
            expires_in=3600,
        )
    except (httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Signed interview recording URL could not be created: {exc}",
        ) from exc
    return InterviewRecordingDownloadResponse(
        signed_url=signed_url,
        expires_in=3600,
        file_size=recording.file_size,
        content_type=recording.content_type,
    )


@app.post(
    "/candidates/{assignment_id}/interview/refresh",
    status_code=status.HTTP_204_NO_CONTENT,
)
def refresh_candidate_interview(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        return None

    recording = db.scalar(
        select(InterviewRecording).where(
            InterviewRecording.interview_id == interview.id
        )
    )
    if recording is not None:
        try:
            delete_interview_recording(recording.storage_path)
        except (httpx.HTTPError, RuntimeError) as exc:
            reason = (
                f"Supabase returned HTTP {exc.response.status_code}"
                if isinstance(exc, httpx.HTTPStatusError)
                else str(exc)
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Interview was retained, but its recording could not be removed: {reason}",
            ) from exc

    question_ids = db.scalars(
        select(Question.id).where(Question.interview_id == interview.id)
    ).all()
    if question_ids:
        db.execute(delete(Answer).where(Answer.question_id.in_(question_ids)))
    db.execute(delete(Question).where(Question.interview_id == interview.id))
    db.execute(delete(LLMUsage).where(LLMUsage.interview_id == interview.id))
    if recording is not None:
        db.delete(recording)
    db.delete(interview)
    db.commit()


def resolve_candidate_interview_assignment(
    identifier: str,
    principal: Principal,
    db: Session,
) -> CandidateAssignment:
    assignment = db.get(CandidateAssignment, int(principal.subject))
    if assignment is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Candidate assignment not found",
        )

    matches_subject = identifier == assignment.interview_id or identifier == str(
        assignment.id
    )
    if not matches_subject:
        interview = db.get(Interview, int(identifier)) if identifier.isdigit() else None
        matches_subject = (
            interview is not None and interview.candidate_assignment_id == assignment.id
        )
    if not matches_subject:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Interview not found for this candidate",
        )
    return assignment


def interview_skills(assignment: CandidateAssignment) -> list[str]:
    if assignment.skills:
        return list(dict.fromkeys(assignment.skills))[:5]
    return [
        "Core role knowledge",
        "Problem solving",
        "Technical fundamentals",
        "Communication",
        "Teamwork",
    ]


def existing_question_data(
    db: Session,
    interview: Interview,
) -> tuple[list[str], list[list[float]]]:
    questions = db.scalars(
        select(Question)
        .where(Question.interview_id == interview.id)
        .order_by(Question.id)
    ).all()
    texts = [question.text for question in questions]
    embeddings = [
        question.embedding for question in questions if question.embedding is not None
    ]
    return texts, embeddings


def completed_interview_questions(
    db: Session,
    interview: Interview,
) -> list[CompletedQuestion]:
    records = db.execute(
        select(Question.skill, Question.difficulty, Answer.score)
        .join(Answer, Answer.question_id == Question.id)
        .where(Question.interview_id == interview.id)
        .order_by(Question.id)
    ).all()
    return [
        CompletedQuestion(skill=skill, difficulty=difficulty, score=score)
        for skill, difficulty, score in records
    ]


def current_unanswered_question(
    db: Session,
    interview: Interview,
) -> Question | None:
    questions = db.scalars(
        select(Question)
        .where(Question.interview_id == interview.id)
        .order_by(Question.id)
    ).all()
    for question in questions:
        answer = db.scalar(select(Answer.id).where(Answer.question_id == question.id))
        if answer is None:
            return question
    return None


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def activate_question_timer(db: Session, question: Question) -> datetime:
    asked_at = question.asked_at
    if asked_at is None:
        question.asked_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(question)
        asked_at = question.asked_at
    if asked_at is None:
        raise RuntimeError("Question timer could not be initialized")
    duration = duration_seconds_for_difficulty(question.difficulty, question.skill)
    return as_utc(asked_at) + timedelta(seconds=duration)


def question_deadline(question: Question) -> datetime | None:
    if question.asked_at is None:
        return None
    duration = duration_seconds_for_difficulty(question.difficulty, question.skill)
    return as_utc(question.asked_at) + timedelta(seconds=duration)


def interview_question_response(question: Question) -> InterviewQuestionResponse:
    return InterviewQuestionResponse(
        id=question.id,
        skill=question.skill,
        difficulty=question.difficulty,
        text=question.text,
        deadline_at=question_deadline(question),
        duration_seconds=duration_seconds_for_difficulty(
            question.difficulty, question.skill
        ),
    )


def update_interview_total_score(
    db: Session,
    interview: Interview,
    skill_count: int,
) -> None:
    scores = db.scalars(
        select(Answer.score)
        .join(Question, Question.id == Answer.question_id)
        .where(
            Question.interview_id == interview.id,
            Question.difficulty > 0,
            Question.skill != INTRODUCTION_SKILL,
            Answer.score.is_not(None),
        )
    ).all()
    valid_scores = [score for score in scores if score is not None]
    if valid_scores and skill_count > 0:
        interview.total_score = round(sum(valid_scores) / skill_count, 2)


def record_timed_out_answer(
    db: Session,
    interview: Interview,
    assignment: CandidateAssignment,
    question: Question,
) -> None:
    if (
        db.scalar(select(Answer.id).where(Answer.question_id == question.id))
        is not None
    ):
        return
    is_intro = is_introduction_question(question.skill, question.difficulty)
    db.add(
        Answer(
            question_id=question.id,
            text="",
            score=None if is_intro else 0.0,
            justification=(
                "Introduction question is not scored (time expired)."
                if is_intro
                else "Time expired before an answer was submitted."
            ),
            time_taken=duration_seconds_for_difficulty(
                question.difficulty, question.skill
            ),
        )
    )
    db.flush()
    engine = InterviewEngine(interview_skills(assignment))
    update_interview_total_score(db, interview, len(engine.skills))
    if engine.next_slot(completed_interview_questions(db, interview)) is None:
        interview.ended_at = datetime.now(timezone.utc)
        interview.final_status = "completed"
    db.commit()


def create_next_interview_question(
    db: Session,
    interview: Interview,
    assignment: CandidateAssignment,
) -> Question | None:
    pending_question = current_unanswered_question(db, interview)
    if pending_question is not None:
        return pending_question

    try:
        texts, embeddings = existing_question_data(db, interview)
        engine = InterviewEngine(interview_skills(assignment))
        slot = engine.next_slot(completed_interview_questions(db, interview))
        if slot is None:
            if interview.ended_at is None:
                interview.ended_at = datetime.now()
                interview.final_status = "completed"
            db.commit()
            return None

        engine.question_generator = QuestionGenerator(
            llm_settings_for_assignment(db, assignment)
        )
        generated = engine.generate_for_slot(
            slot[0],
            slot[1],
            existing_texts=texts,
            existing_embeddings=embeddings,
        )
    except LLMConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Interview question could not be generated: {exc}",
        ) from exc

    question = Question(
        interview_id=interview.id,
        skill=generated.skill,
        difficulty=generated.difficulty,
        text=generated.text,
        embedding=generated.embedding,
    )
    db.add(question)
    db.commit()
    db.refresh(question)
    return question


def get_active_interview_question(
    db: Session,
    interview: Interview,
    assignment: CandidateAssignment,
) -> Question | None:
    if interview.ended_at is not None:
        return None

    question = create_next_interview_question(db, interview, assignment)
    if question is None:
        return None
    deadline = question_deadline(question)
    if deadline is None or datetime.now(timezone.utc) < deadline:
        return question

    record_timed_out_answer(db, interview, assignment, question)
    if interview.ended_at is not None:
        return None
    return create_next_interview_question(db, interview, assignment)


@app.post(
    "/interviews/{interview_identifier}/start",
    response_model=InterviewStartResponse,
)
def start_interview(
    interview_identifier: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        interview = Interview(
            candidate_assignment_id=assignment.id,
            started_at=datetime.now(),
        )
        db.add(interview)
        db.commit()
        db.refresh(interview)
    elif interview.started_at is None:
        interview.started_at = datetime.now()
        db.commit()
        db.refresh(interview)

    question = None
    if interview.ended_at is None:
        question = get_active_interview_question(db, interview, assignment)
    question_count = len(
        db.scalars(select(Question).where(Question.interview_id == interview.id)).all()
    )

    return InterviewStartResponse(
        interview_id=interview.id,
        started_at=interview.started_at or datetime.now(),
        question_count=question_count,
        final_status=interview.final_status,
        question=(
            interview_question_response(question) if question is not None else None
        ),
    )


@app.get(
    "/interviews/{interview_identifier}/next-question",
    response_model=InterviewQuestionResponse | None,
)
def next_interview_question(
    interview_identifier: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview has not been started",
        )
    if interview.ended_at is not None:
        return None

    question = get_active_interview_question(db, interview, assignment)
    if question is None:
        return None
    return interview_question_response(question)


@app.post(
    "/interviews/{interview_identifier}/questions/{question_id}/start-timer",
    response_model=QuestionTimerResponse,
)
def start_question_timer(
    interview_identifier: str,
    question_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None or interview.ended_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview is not active",
        )

    question = db.get(Question, question_id)
    if question is None or question.interview_id != interview.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found for this interview",
        )
    pending_question = current_unanswered_question(db, interview)
    if pending_question is None or pending_question.id != question.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Timer can only be started for the current unanswered question",
        )

    deadline = question_deadline(question)
    if deadline is not None and datetime.now(timezone.utc) >= deadline:
        record_timed_out_answer(db, interview, assignment, question)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Question time expired; request the next question",
        )
    deadline = activate_question_timer(db, question)
    return QuestionTimerResponse(
        deadline_at=deadline,
        duration_seconds=duration_seconds_for_difficulty(
            question.difficulty, question.skill
        ),
    )


@app.post(
    "/interviews/{interview_identifier}/recording",
    response_model=InterviewRecordingUploadResponse,
)
async def upload_interview_recording_file(
    interview_identifier: str,
    recording_file: UploadFile = File(...),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None or interview.started_at is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview has not been started",
        )

    content_type = (recording_file.content_type or "").split(";", maxsplit=1)[0]
    if content_type not in {"video/webm", "video/mp4"}:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Interview recording must be a WebM or MP4 video",
        )

    content = await recording_file.read(MAX_INTERVIEW_RECORDING_BYTES + 1)
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Interview recording is empty",
        )
    if len(content) > MAX_INTERVIEW_RECORDING_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Interview recording exceeds 10 MiB",
        )

    extension = "webm" if content_type == "video/webm" else "mp4"
    object_name = f"interviews/{interview.id}/recording.{extension}"
    try:
        storage_path = upload_interview_recording(
            object_name,
            content,
            content_type=content_type,
        )
    except (httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Interview recording could not be stored in Supabase: {exc}",
        ) from exc

    stored_recording = db.scalar(
        select(InterviewRecording).where(
            InterviewRecording.interview_id == interview.id
        )
    )
    if stored_recording is None:
        stored_recording = InterviewRecording(interview_id=interview.id)
        db.add(stored_recording)
    stored_recording.storage_path = storage_path
    stored_recording.content_type = content_type
    stored_recording.file_size = len(content)
    db.commit()
    return InterviewRecordingUploadResponse(
        file_size=len(content),
        content_type=content_type,
    )


@app.get(
    "/interviews/{interview_identifier}/history",
    response_model=list[InterviewHistoryItem],
)
def interview_history(
    interview_identifier: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        return []

    records = db.execute(
        select(Question, Answer)
        .outerjoin(Answer, Answer.question_id == Question.id)
        .where(Question.interview_id == interview.id)
        .order_by(Question.id)
    ).all()
    return [
        InterviewHistoryItem(
            question_id=question.id,
            skill=question.skill,
            difficulty=question.difficulty,
            question_text=question.text,
            answer_text=answer.text if answer is not None else None,
            score=answer.score if answer is not None else None,
            max_score=(
                None
                if is_introduction_question(question.skill, question.difficulty)
                else max_score_for_difficulty(question.difficulty, question.skill)
            ),
            duration_seconds=duration_seconds_for_difficulty(
                question.difficulty, question.skill
            ),
            justification=answer.justification if answer is not None else None,
            time_taken=answer.time_taken if answer is not None else None,
        )
        for question, answer in records
    ]


@app.post(
    "/interviews/{interview_identifier}/answer",
    response_model=InterviewAnswerResponse,
)
def submit_interview_answer(
    interview_identifier: str,
    payload: InterviewAnswerRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview has not been started",
        )
    if interview.ended_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview has already ended",
        )

    question = db.get(Question, payload.question_id)
    if question is None or question.interview_id != interview.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found for this interview",
        )
    if db.scalar(select(Answer).where(Answer.question_id == question.id)) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Question has already been answered",
        )
    pending_question = current_unanswered_question(db, interview)
    if pending_question is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="There is no unanswered question",
        )
    if pending_question.id != question.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Answer the current question before submitting another",
        )

    deadline = question_deadline(question)
    if deadline is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Question timer has not started yet",
        )
    received_at = datetime.now(timezone.utc)
    if received_at >= deadline:
        record_timed_out_answer(db, interview, assignment, question)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Question time expired; request the next question",
        )
    duration = duration_seconds_for_difficulty(question.difficulty, question.skill)
    time_taken = min(
        duration,
        max(
            0,
            int(
                (received_at - (deadline - timedelta(seconds=duration))).total_seconds()
            ),
        ),
    )

    if is_introduction_question(question.skill, question.difficulty):
        answer = Answer(
            question_id=question.id,
            text=payload.text.strip(),
            score=None,
            justification="Introduction question is not scored.",
            time_taken=time_taken,
        )
        db.add(answer)
    else:
        try:
            result = AnswerScoringAgent(
                llm_settings_for_assignment(db, assignment)
            ).run(
                question.text,
                payload.text,
                skill=question.skill,
                difficulty=question.difficulty,
            )
        except LLMConfigurationError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc),
            ) from exc
        except httpx.HTTPStatusError as exc:
            provider_detail = exc.response.text[:500] or "No response details"
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    f"Answer scoring provider returned HTTP "
                    f"{exc.response.status_code}: {provider_detail}"
                ),
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=str(exc),
            ) from exc

        answer = Answer(
            question_id=question.id,
            text=payload.text.strip(),
            score=result.score.score,
            justification=result.score.justification,
            time_taken=time_taken,
        )
        db.add(answer)
        db.add(
            LLMUsage(
                interview_id=interview.id,
                purpose="answer_validation",
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                embedding_tokens=0,
                cost=result.cost,
            )
        )
    db.flush()
    engine = InterviewEngine(interview_skills(assignment))
    update_interview_total_score(db, interview, len(engine.skills))
    if engine.next_slot(completed_interview_questions(db, interview)) is None:
        interview.ended_at = datetime.now()
        interview.final_status = "completed"

    db.commit()
    db.refresh(answer)
    return InterviewAnswerResponse(
        answer_id=answer.id,
        question_id=answer.question_id,
        score=answer.score,
        justification=answer.justification or "",
        time_taken=answer.time_taken,
    )


@app.post(
    "/interviews/{interview_identifier}/finish",
    response_model=InterviewFinishResponse,
)
def finish_interview(
    interview_identifier: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Interview has not been started",
        )
    if interview.ended_at is None:
        engine = InterviewEngine(interview_skills(assignment))
        update_interview_total_score(db, interview, len(engine.skills))
        is_complete = (
            current_unanswered_question(db, interview) is None
            and engine.next_slot(completed_interview_questions(db, interview)) is None
        )
        interview.ended_at = datetime.now()
        interview.final_status = "completed" if is_complete else "incomplete"
        db.commit()
        db.refresh(interview)

    return InterviewFinishResponse(
        interview_id=interview.id,
        ended_at=interview.ended_at or datetime.now(),
        final_status=interview.final_status or "incomplete",
    )


def build_interview_report(
    db: Session,
    assignment: CandidateAssignment,
    interview: Interview,
) -> InterviewReportResponse:
    candidate = db.get(Candidate, assignment.candidate_id)
    sub_event = (
        db.get(SubEvent, assignment.sub_event_id)
        if assignment.sub_event_id is not None
        else None
    )
    records = db.execute(
        select(Question, Answer)
        .outerjoin(Answer, Answer.question_id == Question.id)
        .where(Question.interview_id == interview.id)
        .order_by(Question.id)
    ).all()
    questions = [
        InterviewReportItem(
            question_id=question.id,
            skill=question.skill,
            difficulty=question.difficulty,
            question_text=question.text,
            answer_text=answer.text if answer is not None else None,
            score=answer.score if answer is not None else None,
            max_score=(
                None
                if is_introduction_question(question.skill, question.difficulty)
                else max_score_for_difficulty(question.difficulty, question.skill)
            ),
            duration_seconds=duration_seconds_for_difficulty(
                question.difficulty, question.skill
            ),
            justification=answer.justification if answer is not None else None,
            time_taken=answer.time_taken if answer is not None else None,
        )
        for question, answer in records
    ]
    return InterviewReportResponse(
        interview_id=interview.id,
        interview_identifier=assignment.interview_id,
        candidate_name=candidate.name if candidate is not None else "Unknown candidate",
        candidate_email=candidate.email if candidate is not None else "",
        role_title=sub_event.title if sub_event is not None else None,
        resume_score=assignment.resume_score,
        total_score=interview.total_score,
        final_status=interview.final_status or "incomplete",
        started_at=interview.started_at,
        ended_at=interview.ended_at,
        questions=questions,
    )


def build_interview_report_pdf(report: InterviewReportResponse) -> BytesIO:
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=54,
        leftMargin=54,
        topMargin=54,
        bottomMargin=54,
        title=f"Interview Report - {report.candidate_name}",
    )
    styles = getSampleStyleSheet()
    story = [
        Paragraph("AI Interview Report Card", styles["Title"]),
        Spacer(1, 0.15 * inch),
        Paragraph(f"<b>Candidate:</b> {report.candidate_name}", styles["Normal"]),
        Paragraph(f"<b>Email:</b> {report.candidate_email}", styles["Normal"]),
        Paragraph(
            f"<b>Role:</b> {report.role_title or 'Not assigned'}", styles["Normal"]
        ),
        Paragraph(
            f"<b>Interview ID:</b> {report.interview_identifier}", styles["Normal"]
        ),
        Paragraph(f"<b>Status:</b> {report.final_status}", styles["Normal"]),
        Paragraph(
            f"<b>Resume score:</b> {report.resume_score:.1f}%"
            if report.resume_score is not None
            else "<b>Resume score:</b> Not scored",
            styles["Normal"],
        ),
        Paragraph(
            f"<b>Interview score:</b> {report.total_score:.1f} / 100"
            if report.total_score is not None
            else "<b>Interview score:</b> Not scored",
            styles["Normal"],
        ),
        Spacer(1, 0.25 * inch),
        Paragraph("Questions and answers", styles["Heading2"]),
    ]
    for index, item in enumerate(report.questions, start=1):
        difficulty_label = QUESTION_DIFFICULTY_DISPLAY.get(
            item.difficulty, f"Level {item.difficulty}"
        )
        story.append(
            Paragraph(f"{index}. {item.skill} - {difficulty_label}", styles["Heading3"])
        )
        story.append(
            Paragraph(f"<b>Question:</b> {item.question_text}", styles["Normal"])
        )
        story.append(
            Paragraph(
                f"<b>Answer:</b> {item.answer_text or 'No answer submitted'}",
                styles["Normal"],
            )
        )
        if item.max_score is None:
            score_text = "Not scored (Introduction)"
        elif item.score is not None:
            score_text = f"{item.score:.1f} / {item.max_score:g}"
        else:
            score_text = "Not scored"
        story.append(Paragraph(f"<b>Score:</b> {score_text}", styles["Normal"]))
        justification_text = item.justification or (
            "Introduction question is not scored."
            if item.max_score is None
            else "Not available"
        )
        story.append(
            Paragraph(
                f"<b>Justification:</b> {justification_text}",
                styles["Normal"],
            )
        )
        story.append(Spacer(1, 0.12 * inch))
    document.build(story)
    buffer.seek(0)
    return buffer


@app.get(
    "/interviews/{interview_identifier}/report",
    response_model=InterviewReportResponse,
)
def candidate_interview_report(
    interview_identifier: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        raise HTTPException(status_code=404, detail="Interview not found")
    return build_interview_report(db, assignment, interview)


@app.get(
    "/candidates/{assignment_id}/report",
    response_model=InterviewReportResponse,
)
def admin_interview_report(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        raise HTTPException(status_code=404, detail="Interview not found")
    return build_interview_report(db, assignment, interview)


@app.get("/interviews/{interview_identifier}/report.pdf")
def candidate_interview_report_pdf(
    interview_identifier: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_candidate),
):
    assignment = resolve_candidate_interview_assignment(
        interview_identifier,
        principal,
        db,
    )
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        raise HTTPException(status_code=404, detail="Interview not found")
    report = build_interview_report(db, assignment, interview)
    buffer = build_interview_report_pdf(report)
    return StreamingResponse(
        buffer,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="interview-report-{assignment.interview_id}.pdf"'
            )
        },
    )


@app.get("/candidates/{assignment_id}/report.pdf")
def admin_interview_report_pdf(
    assignment_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_admin),
):
    admin = get_admin(db, principal)
    assignment = get_org_candidate_assignment(db, assignment_id, admin)
    interview = db.scalar(
        select(Interview).where(Interview.candidate_assignment_id == assignment.id)
    )
    if interview is None:
        raise HTTPException(status_code=404, detail="Interview not found")
    report = build_interview_report(db, assignment, interview)
    buffer = build_interview_report_pdf(report)
    return StreamingResponse(
        buffer,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="interview-report-{assignment.interview_id}.pdf"'
            )
        },
    )

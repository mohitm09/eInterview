from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from auth import (
    AdminLoginRequest,
    CandidateJoinRequest,
    Principal,
    TokenResponse,
    create_access_token,
    get_db,
    require_principal,
    verify_password,
)
from models import Admin, Candidate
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
    candidate = db.scalar(
        select(Candidate).where(Candidate.interview_id == payload.interview_id)
    )
    if candidate is None or not verify_password(
        payload.password, candidate.password_hash
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid interview ID or password",
        )
    return TokenResponse(
        access_token=create_access_token(str(candidate.id), "candidate")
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

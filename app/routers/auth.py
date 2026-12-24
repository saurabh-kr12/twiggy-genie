from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_bearer_token, get_current_user
from app.models import User
from app.schemas import (
    AuthResponse,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    ProfileUpdateRequest,
    SignupRequest,
    UserProfile,
)
from app.services.auth import (
    AuthError,
    create_eval_user_and_token,
    login_user,
    logout_token,
    signup_user,
    update_user_profile,
)

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(req: SignupRequest, db: Session = Depends(get_db)) -> AuthResponse:
    try:
        user, token = signup_user(db, req)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    return AuthResponse(token=token, user=UserProfile.model_validate(user))


@router.post("/auth/login", response_model=AuthResponse)
def login(req: LoginRequest, db: Session = Depends(get_db)) -> AuthResponse:
    try:
        user, token = login_user(db, req.email, req.password)
    except AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    return AuthResponse(token=token, user=UserProfile.model_validate(user))


@router.post("/auth/logout")
def logout(
    raw_token: str = Depends(get_bearer_token),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    logout_token(db, raw_token)
    return {"status": "logged_out"}


@router.get("/profile", response_model=UserProfile)
def read_profile(user: User = Depends(get_current_user)) -> UserProfile:
    return UserProfile.model_validate(user)


@router.patch("/profile", response_model=UserProfile)
def patch_profile(
    req: ProfileUpdateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    updated = update_user_profile(db, user, req)
    return UserProfile.model_validate(updated)


@router.post("/eval/token", response_model=EvalTokenResponse, status_code=status.HTTP_201_CREATED)
def eval_token(req: EvalTokenRequest, db: Session = Depends(get_db)) -> EvalTokenResponse:
    """Required contract: creates a fresh user with the given profile and returns its bearer token."""
    _user, token = create_eval_user_and_token(db, req)
    return EvalTokenResponse(token=token)
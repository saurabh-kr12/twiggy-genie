"""Authentication, opaque hashed bearer tokens, profiles, and /api/eval/token."""
import hashlib
import secrets
import uuid
from datetime import datetime, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuthToken, User
from app.schemas import EvalTokenRequest, ProfileUpdateRequest, SignupRequest
from app.services.eta import default_location_for_city

# Argon2id with RFC 9106 recommended defaults.
_ph = PasswordHasher()


class AuthError(Exception):
    """Domain error mapped cleanly to HTTP 401/409 in routers."""

    def __init__(self, message: str, status_code: int = 401) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def hash_token(raw_token: str) -> str:
    """SHA-256 hex digest; only hashes are stored in Postgres."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def issue_token(db: Session, user_id: str) -> str:
    """Create a cryptographically random opaque bearer token for a user."""
    raw_token = f"twg_{secrets.token_urlsafe(32)}"
    db.add(AuthToken(user_id=user_id, token_hash=hash_token(raw_token)))
    db.commit()
    return raw_token


def signup_user(db: Session, req: SignupRequest) -> tuple[User, str]:
    existing = db.scalar(select(User).where(User.email == req.email))
    if existing is not None:
        raise AuthError("an account with this email already exists", status_code=409)

    lat, lng = (
        (req.lat, req.lng)
        if req.lat is not None and req.lng is not None
        else default_location_for_city(req.city)
    )
    user = User(
        email=req.email,
        password_hash=hash_password(req.password),
        address=req.address.strip(),
        city=req.city,
        lat=lat,
        lng=lng,
        diet=req.diet,
        allergens=req.allergens,
        budget=req.budget,
        is_eval=False,
    )
    db.add(user)
    db.flush()  # Populate user.id before creating the FK token row.
    raw_token = issue_token(db, user.id)
    db.refresh(user)
    return user, raw_token


def login_user(db: Session, email: str, password: str) -> tuple[User, str]:
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(user.password_hash, password):
        raise AuthError("invalid email or password", status_code=401)
    raw_token = issue_token(db, user.id)
    return user, raw_token


def logout_token(db: Session, raw_token: str) -> None:
    token_row = db.scalar(
        select(AuthToken).where(
            AuthToken.token_hash == hash_token(raw_token),
            AuthToken.revoked_at.is_(None),
        )
    )
    if token_row is not None:
        token_row.revoked_at = datetime.now(timezone.utc)
        db.commit()


def create_eval_user_and_token(db: Session, req: EvalTokenRequest) -> tuple[User, str]:
    """Create a fresh passwordless user for automated MCP tests / evals."""
    lat, lng = (
        (req.lat, req.lng)
        if req.lat is not None and req.lng is not None
        else default_location_for_city(req.city)
    )
    user = User(
        email=f"eval-{uuid.uuid4().hex[:12]}@eval.twiggy.local",
        password_hash=None,
        address=(req.address.strip() if req.address else f"Central {req.city}"),
        city=req.city,
        lat=lat,
        lng=lng,
        diet=req.diet,
        allergens=req.allergens,
        budget=req.budget,
        is_eval=True,
    )
    db.add(user)
    db.flush()
    raw_token = issue_token(db, user.id)
    db.refresh(user)
    return user, raw_token


def get_user_by_token(db: Session, raw_token: str) -> User | None:
    """Resolve an active (non-revoked) bearer token to its owner."""
    if not raw_token:
        return None
    stmt = (
        select(User)
        .join(AuthToken, AuthToken.user_id == User.id)
        .where(
            AuthToken.token_hash == hash_token(raw_token),
            AuthToken.revoked_at.is_(None),
        )
    )
    return db.scalar(stmt)


def update_user_profile(db: Session, user: User, req: ProfileUpdateRequest) -> User:
    if req.address is not None:
        user.address = req.address.strip()
    if req.city is not None:
        user.city = req.city
        # If city changes without explicit coords, move delivery point to the new city centre.
        if req.lat is None and req.lng is None:
            user.lat, user.lng = default_location_for_city(req.city)
    if req.lat is not None and req.lng is not None:
        user.lat = req.lat
        user.lng = req.lng
    if req.diet is not None:
        user.diet = req.diet
    if req.allergens is not None:
        user.allergens = req.allergens
    if req.budget is not None:
        user.budget = req.budget

    db.commit()
    db.refresh(user)
    return user
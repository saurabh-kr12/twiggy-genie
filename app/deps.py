"""FastAPI auth dependencies shared across REST routes."""
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.services.auth import get_user_by_token

_bearer = HTTPBearer(auto_error=False)


def get_bearer_token(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> str:
    if creds is None or creds.scheme.lower() != "bearer" or not creds.credentials:
        raise HTTPException(status_code=401, detail="missing or invalid bearer token")
    return creds.credentials


def get_current_user(
    raw_token: str = Depends(get_bearer_token),
    db: Session = Depends(get_db),
) -> User:
    user = get_user_by_token(db, raw_token)
    if user is None:
        raise HTTPException(status_code=401, detail="invalid or revoked bearer token")
    return user
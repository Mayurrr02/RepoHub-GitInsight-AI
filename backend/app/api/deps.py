from datetime import datetime, timezone
import hashlib
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.security import decode_token
from app.db.session import get_db
from app.models import ApiKey, User

bearer = HTTPBearer()


def _to_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer), db: Session = Depends(get_db)) -> User:
    token = credentials.credentials
    if token.startswith("rh_live_"):
        key_hash = hashlib.sha256(token.encode()).hexdigest()
        api_key = db.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash))
        if not api_key:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
        now = datetime.now(timezone.utc)
        if api_key.expires_at and _to_utc(api_key.expires_at) <= now:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="API key expired")
        api_key.last_used_at = now
        db.commit()
        user = db.get(User, api_key.user_id)
    else:
        user = db.get(User, decode_token(token, "access"))

    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return user

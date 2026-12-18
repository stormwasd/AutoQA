import hashlib
import hmac
import secrets
from datetime import timedelta

from fastapi import Cookie, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import LoginSession, User, now, transaction
from .schemas import Credentials
from .settings import settings

COOKIE = "autoqa_session"


def password_hash(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return f"{salt}:{digest.hex()}"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def sign_in(data: Credentials, response: Response, db: Session) -> User:
    user = db.scalar(select(User).where(User.username == data.username))
    salt = user.password_hash.split(":")[0] if user else "0" * 32
    check = password_hash(data.password, salt)
    if not user or not hmac.compare_digest(user.password_hash, check):
        raise HTTPException(401, "用户名或密码错误")
    token = secrets.token_urlsafe(32)
    age = timedelta(hours=settings().session_hours)
    db.add(LoginSession(token_hash=token_hash(token), user_id=user.id, expires_at=now() + age))
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(age.total_seconds()),
        httponly=True,
        samesite="strict",
        secure=settings().session_secure,
    )
    return user


def current_user(autoqa_session: str | None = Cookie(default=None)) -> User:
    if autoqa_session and len(autoqa_session) <= 128:
        with transaction() as db:
            session = db.get(LoginSession, token_hash(autoqa_session))
            if session and session.expires_at > now():
                user = db.get(User, session.user_id)
                if user:
                    return user
    raise HTTPException(401, "请登录")


def authenticated(user: User = Depends(current_user)) -> dict:
    return {"id": user.id, "username": user.username, "is_admin": user.is_admin}


import os
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, EmailStr, Field, field_validator
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..database import SessionLocal, User

router = APIRouter(
    prefix="/api/auth",
    tags=["Authentication"]
)

password_hash = PasswordHash.recommended()


class RegisterInput(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8)

    @field_validator('full_name', mode='before')
    @classmethod
    def trim_name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator('password')
    @classmethod
    def nonblank_password(cls, value):
        if not value.strip():
            raise ValueError("Mật khẩu không được chỉ gồm khoảng trắng")
        return value


class LoginInput(BaseModel):
    email: EmailStr
    password: str


def create_access_token(user_id):
    secret = os.getenv("JWT_SECRET_KEY", "")

    if not secret:
        raise HTTPException(503, "Dịch vụ đăng nhập chưa khả dụng")

    payload = {
        "sub": str(user_id),
        "exp": datetime.now(timezone.utc)
        + timedelta(hours=2)
    }

    return jwt.encode(payload, secret, algorithm="HS256")


@router.post("/register", status_code=201)
def register(data: RegisterInput):
    email = str(data.email).lower()

    with SessionLocal() as db:
        existing = db.scalar(
            select(User).where(User.email == email)
        )

        if existing:
            raise HTTPException(
                status_code=409,
                detail="Email đã được đăng ký"
            )

        user = User(
            full_name=data.full_name.strip(),
            email=email,
            password_hash=password_hash.hash(data.password)
        )

        db.add(user)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if getattr(exc.orig, 'args', ())[:1] == (1062,):
                raise HTTPException(409, "Email đã được đăng ký") from None
            raise
        db.refresh(user)

        return {
            "message": "Đăng ký thành công",
            "user": {
                "id": user.id,
                "full_name": user.full_name,
                "email": user.email
            }
        }


@router.post("/login")
def login(data: LoginInput):
    email = str(data.email).lower()

    with SessionLocal() as db:
        user = db.scalar(
            select(User).where(User.email == email)
        )

        if not user or not password_hash.verify(
            data.password, user.password_hash
        ):
            raise HTTPException(
                status_code=401,
                detail="Email hoặc mật khẩu không chính xác"
            )

        token = create_access_token(user.id)

        return {
            "access_token": token,
            "token_type": "bearer",
            "user": {
                "id": user.id,
                "full_name": user.full_name,
                "email": user.email
            }
        }

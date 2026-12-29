"""Owner sign-in endpoints."""

import asyncio

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core import auth

router = APIRouter(prefix="/auth", tags=["Owner Sign-in"])


class LoginRequest(BaseModel):
    password: str = Field(..., max_length=512)


@router.get("/status", summary="Whether sign-in is needed and valid")
async def auth_status(request: Request):
    required = auth.is_auth_required()
    header = request.headers.get("Authorization", "")
    signed_in = header.startswith("Bearer ") and auth.read_token(header[7:]) == auth.SESSION_SCOPE
    return {
        "auth_required": required,
        "authenticated": signed_in or not required,
        "problem": auth.configuration_problem(),
    }


@router.post("/login", summary="Sign in as the owner")
async def login(data: LoginRequest):
    problem = auth.configuration_problem()
    if problem:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=problem)
    if auth.is_auth_required() and not auth.verify_password(data.password):
        await asyncio.sleep(1)  # slows password guessing
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong password.")
    return {
        "token": auth.create_token(auth.SESSION_SCOPE, auth.SESSION_TTL_SECONDS),
        "media_token": auth.create_token(auth.MEDIA_SCOPE, auth.SESSION_TTL_SECONDS),
        "expires_in": auth.SESSION_TTL_SECONDS,
    }

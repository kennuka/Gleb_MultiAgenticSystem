"""Registration and login."""

from __future__ import annotations

from fastapi import APIRouter, status

from app.api.deps import CurrentUser, SessionDep, SettingsDep
from app.core.security import create_access_token, hash_password, verify_password
from app.db.users import EmailTakenError, UserRepository
from app.exceptions import ConflictError, UnauthorizedError
from app.schemas.auth import LoginRequest, RegisterRequest, TokenResponse, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Регистрация: возвращает access-токен",
    responses={409: {"description": "Email уже зарегистрирован"}},
)
async def register(
    body: RegisterRequest, session: SessionDep, settings: SettingsDep
) -> TokenResponse:
    try:
        user = await UserRepository(session).create(
            email=body.email,
            password_hash=hash_password(body.password),
            display_name=body.display_name,
        )
    except EmailTakenError as exc:
        raise ConflictError("email_taken", "Этот email уже зарегистрирован") from exc
    token, ttl = create_access_token(user.id, settings)
    return TokenResponse(access_token=token, expires_in=ttl)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Вход по email и паролю",
    responses={401: {"description": "Неверный email или пароль"}},
)
async def login(body: LoginRequest, session: SessionDep, settings: SettingsDep) -> TokenResponse:
    user = await UserRepository(session).get_by_email(body.email)
    if user is None or not verify_password(user.password_hash, body.password):
        raise UnauthorizedError("Неверный email или пароль")
    token, ttl = create_access_token(user.id, settings)
    return TokenResponse(access_token=token, expires_in=ttl)


@router.get("/me", response_model=UserOut, summary="Текущий пользователь")
async def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)

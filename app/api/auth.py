from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, status

from app.api.deps import CurrentUser, Db
from app.core.config import settings
from app.core.rate_limit import LoginFailureLimit, RedisClient, rate_limit
from app.core.security import create_access_token
from app.schemas.text import SafeText
from app.schemas.user import RegistrationInfo, Token, UserCreate, UserRead
from app.services import auth as auth_service

router = APIRouter(prefix="/auth", tags=["auth"])

failure_limit = LoginFailureLimit()


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(
            rate_limit("register", "AUTH_RATE_LIMIT", per_user=False, local_fallback=True)
        )
    ],
)
def register(data: UserCreate, db: Db):
    try:
        # First, so that without the code, nobody can find out which emails are registered.
        auth_service.check_invite_code(data.invite_code)
        return auth_service.create_user(db, data.email, data.password)
    except auth_service.WrongInviteCodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Invalid invite code"
        ) from exc
    except auth_service.EmailAlreadyRegisteredError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        ) from exc


@router.get("/registration", response_model=RegistrationInfo)
def registration_info():
    """What the web app needs to know before someone registers."""
    return RegistrationInfo(
        invite_code_required=bool(settings.REGISTRATION_INVITE_CODE)
    )


class LoginForm:
    """Like FastAPI's OAuth2PasswordRequestForm, which accepts text that we can't store."""

    def __init__(
        self,
        # OAuth2 calls it "username"; here it holds the email.
        username: Annotated[SafeText, Form()],
        password: Annotated[SafeText, Form(json_schema_extra={"format": "password"})],
        grant_type: Annotated[str | None, Form(pattern="^password$")] = None,
    ) -> None:
        self.email = username
        self.password = password


@router.post(
    "/login",
    response_model=Token,
    dependencies=[
        Depends(
            rate_limit("login", "AUTH_RATE_LIMIT", per_user=False, local_fallback=True)
        )
    ],
)
def login(form: Annotated[LoginForm, Depends()], db: Db, redis: RedisClient):
    email = auth_service.normalize_email(form.email)
    failure_limit.check(redis, email)
    user = auth_service.authenticate_user(db, email, form.password)
    if user is None:
        failure_limit.count_failure(redis, email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    failure_limit.reset(redis, email)
    return Token(access_token=create_access_token(user.id))


@router.get("/me", response_model=UserRead)
def me(user: CurrentUser):
    return user

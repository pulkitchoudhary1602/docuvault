import hmac

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_password, verify_password
from app.models import User

# Checked when the email is unknown, so that login takes equally long either way
# and response times don't reveal which emails are registered.
DUMMY_PASSWORD_HASH = hash_password("dummy-password")


class EmailAlreadyRegisteredError(Exception):
    """A user with this email already exists."""


class WrongInviteCodeError(Exception):
    """The invite code is wrong or missing."""


def check_invite_code(code: str | None) -> None:
    expected = settings.REGISTRATION_INVITE_CODE
    if not expected:
        return
    # compare_digest always takes equally long, so the time doesn't reveal parts of the code.
    if not hmac.compare_digest((code or "").strip().encode(), expected.encode()):
        raise WrongInviteCodeError


def normalize_email(email: str) -> str:
    return email.strip().lower()


def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == normalize_email(email)))


def create_user(db: Session, email: str, password: str) -> User:
    if get_user_by_email(db, email) is not None:
        raise EmailAlreadyRegisteredError

    user = User(email=normalize_email(email), password_hash=hash_password(password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        # Another request registered the same email after the check above.
        db.rollback()
        raise EmailAlreadyRegisteredError from exc
    db.refresh(user)
    return user


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    """Return the user if the email and password match, otherwise None."""
    user = get_user_by_email(db, email)
    if user is None:
        verify_password(password, DUMMY_PASSWORD_HASH)
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user

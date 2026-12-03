"""Sign-in through a Telegram Mini App (ADR 0007).

The client forwards the launch data Telegram signed with the bot token; nothing in
it is trusted until the signature and its age are checked.
"""

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.user import User

# A clock skew allowance for auth_date coming from Telegram's servers.
FUTURE_SKEW = timedelta(minutes=1)


@dataclass(frozen=True)
class TelegramIdentity:
    id: int
    name: str
    username: str | None


def _data_check_string(fields: dict[str, str]) -> str:
    return "\n".join(f"{key}={fields[key]}" for key in sorted(fields))


def sign_init_data(fields: dict[str, str], bot_token: str) -> str:
    """The `hash` Telegram puts into init data; also used by tests to build it."""
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    return hmac.new(secret, _data_check_string(fields).encode(), hashlib.sha256).hexdigest()


def verify_init_data(
    init_data: str, bot_token: str, max_age: timedelta, now: datetime
) -> TelegramIdentity | None:
    """The Telegram user of genuine, fresh init data; None for anything else."""
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return None
    fields = dict(pairs)
    if len(fields) != len(pairs):
        return None  # a repeated field could be read differently than it was signed
    received = fields.pop("hash", "")
    # Every other field, `signature` included, is part of the signed string.
    if not received or not hmac.compare_digest(sign_init_data(fields, bot_token), received):
        return None
    try:
        signed_at = datetime.fromtimestamp(int(fields["auth_date"]), UTC)
        user = json.loads(fields["user"])
        user_id = user["id"]
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    if not (now - max_age <= signed_at <= now + FUTURE_SKEW):
        return None
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
        return None
    parts = [user.get("first_name"), user.get("last_name")]
    name = " ".join(part.strip() for part in parts if isinstance(part, str) and part.strip())
    username = user.get("username")
    return TelegramIdentity(
        id=user_id,
        name=(name or "Пользователь Telegram")[:100],
        username=username[:32] if isinstance(username, str) and username else None,
    )


def sign_in_with_telegram(
    db: Session, init_data: str, bot_token: str, max_age_seconds: int
) -> User:
    if not bot_token:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Telegram login is not configured")
    identity = verify_init_data(
        init_data, bot_token, timedelta(seconds=max_age_seconds), datetime.now(UTC)
    )
    if identity is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid Telegram init data")
    user = db.scalar(select(User).where(User.telegram_user_id == identity.id))
    if user is None:
        user = User(telegram_user_id=identity.id, name=identity.name)
        db.add(user)
    # Telegram is the source of the name and username of its accounts.
    user.name = identity.name
    user.telegram_username = identity.username
    try:
        db.commit()
    except IntegrityError:
        # The same person opened the app twice at once; the other request created them.
        db.rollback()
        user = db.scalar(select(User).where(User.telegram_user_id == identity.id))
        if user is None:
            raise
    db.refresh(user)
    return user

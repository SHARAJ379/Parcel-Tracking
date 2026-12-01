"""User accounts: Supabase Auth for passwords, our own signed cookie for the session.

Supabase Auth stores and checks the password. After it says "yes", the app
sets a signed httpOnly cookie holding the user's id and email, the same way
the admin session works. Supabase tokens are never stored or sent to the
browser. The user's Supabase id (auth.users.id) is their owner_id.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone

from supabase import create_client
from supabase_auth.errors import AuthApiError

logger = logging.getLogger(__name__)

USER_COOKIE = "parcel_user_session"
FORM_CSRF_COOKIE = "parcel_form_csrf"
USER_SESSION_SECONDS = 24 * 60 * 60  # sign in again after 24 hours
FORM_CSRF_SECONDS = 60 * 60
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 72  # the password hash used by Supabase ignores the rest
EMAIL_MAX_LENGTH = 254
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class AccountUser:
    id: str  # Supabase auth.users.id, used as owner_id
    email: str


class AccountError(Exception):
    """A sign-up or sign-in problem. `code` says which one."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------- Input checks ----------


def normalise_email(value: str) -> str:
    return value.strip().lower()


def email_problem(email: str) -> str | None:
    if len(email) > EMAIL_MAX_LENGTH or not EMAIL_PATTERN.match(email):
        return "Enter a valid email address."
    return None


def password_problem(password: str) -> str | None:
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        return (
            f"Use a password of {PASSWORD_MIN_LENGTH} to "
            f"{PASSWORD_MAX_LENGTH} characters."
        )
    return None


# ---------- Supabase Auth ----------


def _auth_client():
    """A new client for each call, thrown away afterwards.

    supabase-py remembers the signed-in user inside the client. Using the
    shared database client would make it send that user's token instead of
    the service key, so auth calls get their own.
    """
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not key:
        raise AccountError("unavailable")
    return create_client(url, key)


def _translate(exc: Exception) -> AccountError:
    """Turn a Supabase error into one of our few codes (never shown raw)."""
    if isinstance(exc, AuthApiError):
        message = (exc.message or "").lower()
        if exc.status == 429:
            return AccountError("rate_limited")
        if exc.code in ("user_already_exists", "email_exists") or "already registered" in message:
            return AccountError("email_taken")
        if exc.code == "weak_password":
            return AccountError("weak_password")
        if exc.code == "email_not_confirmed":
            return AccountError("email_not_confirmed")
        if exc.code == "invalid_credentials" or exc.status in (400, 401, 422):
            return AccountError("invalid_credentials")
    # Network problems and anything unexpected. Only the type is logged.
    logger.error("Supabase Auth call failed: %s", type(exc).__name__)
    return AccountError("unavailable")


def create_account(email: str, password: str) -> tuple[AccountUser, bool]:
    """Sign up. Returns the user and whether they are signed in straight away.

    With "Confirm email" turned off in Supabase (the demo setting) the second
    value is True. With it on, Supabase sends a link first and it is False.
    """
    try:
        response = _auth_client().auth.sign_up({"email": email, "password": password})
    except AccountError:
        raise
    except Exception as exc:  # mapped to a safe code
        raise _translate(exc) from None
    if response.user is None:
        raise AccountError("unavailable")
    user = AccountUser(id=str(response.user.id), email=normalise_email(email))
    return user, response.session is not None


def check_password(email: str, password: str) -> AccountUser:
    try:
        response = _auth_client().auth.sign_in_with_password(
            {"email": email, "password": password}
        )
    except AccountError:
        raise
    except Exception as exc:
        raise _translate(exc) from None
    if response.user is None:
        raise AccountError("invalid_credentials")
    return AccountUser(id=str(response.user.id), email=normalise_email(email))


# ---------- Signed cookies ----------
# A cookie is base64(JSON) + "." + HMAC-SHA256 of that text. Changing any
# character breaks the signature. "exp" is inside the signed JSON.


def _sign(payload: dict, secret: str) -> str:
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).decode("ascii")
    signature = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def _verify(value: str | None, secret: str) -> dict | None:
    if not value or "." not in value:
        return None
    body, supplied = value.rsplit(".", 1)
    expected = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("ascii")):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(body.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    expires_at = payload.get("exp") if isinstance(payload, dict) else None
    if not isinstance(expires_at, int) or expires_at <= datetime.now(timezone.utc).timestamp():
        return None
    return payload


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def encode_user_session(user: AccountUser, secret: str) -> str:
    """The cookie value for a signed-in user. It carries its own CSRF token."""
    return _sign(
        {
            "kind": "user",  # an admin cookie has no "kind" and is refused here
            "uid": user.id,
            "email": user.email,
            "csrf": secrets.token_urlsafe(32),
            "exp": _now() + USER_SESSION_SECONDS,
        },
        secret,
    )


def decode_user_session(value: str | None, secret: str) -> dict | None:
    payload = _verify(value, secret)
    if (
        payload is None
        or payload.get("kind") != "user"
        or not payload.get("uid")
        or not payload.get("email")
        or not payload.get("csrf")
    ):
        return None
    return payload


# ---------- CSRF for the sign-in and sign-up forms ----------
# Nobody has a session yet, so the page sets a random token in a cookie and
# puts a keyed hash of it in the form. A forged request from another site
# cannot read the cookie, so it cannot compute the matching form value.


def new_form_token() -> str:
    return secrets.token_urlsafe(32)


def form_field_for(cookie_token: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), cookie_token.encode("utf-8"), hashlib.sha256).hexdigest()


def form_token_valid(cookie_token: str | None, submitted: str, secret: str) -> bool:
    if not cookie_token or not submitted:
        return False
    return hmac.compare_digest(
        submitted.encode("utf-8"), form_field_for(cookie_token, secret).encode("ascii")
    )


# ---------- Profiles: each user's forwarding tag ----------
# profiles.forward_tag is random and unique. It is the "+tag" part of the
# user's forwarding address. It identifies the user; it is not a password,
# because the sender must also match the registered email (see app.py).


def new_forward_tag() -> str:
    return secrets.token_hex(8)  # 16 hex characters, 64 bits


def get_or_create_profile(db, user_id: str, email: str) -> dict | None:
    """The user's profile row, created on first use. None if the profiles
    table cannot be used (for example the migration has not been run)."""
    columns = "user_id,email,forward_tag"
    try:
        rows = db.table("profiles").select(columns).eq("user_id", user_id).limit(1).execute().data
        if rows:
            return rows[0]
        try:
            db.table("profiles").insert(
                {"user_id": user_id, "email": email, "forward_tag": new_forward_tag()}
            ).execute()
        except Exception:
            # Two requests may race to create it; the loser just reads it.
            logger.warning("Profile insert failed; reading it back.")
        rows = db.table("profiles").select(columns).eq("user_id", user_id).limit(1).execute().data
        return rows[0] if rows else None
    except Exception as exc:
        logger.error("Could not read or create a profile: %s", type(exc).__name__)
        return None


def find_profile_by_email(db, email: str) -> dict | None:
    """The user registered with this email. Emails are stored in lower case
    and are unique, so at most one row matches."""
    rows = (
        db.table("profiles")
        .select("user_id,email,forward_tag")
        .eq("email", normalise_email(email))
        .limit(1)
        .execute()
        .data
    )
    return rows[0] if rows else None


def find_profile_by_tag(db, tag: str) -> dict | None:
    rows = (
        db.table("profiles")
        .select("user_id,email,forward_tag")
        .eq("forward_tag", tag.lower())
        .limit(1)
        .execute()
        .data
    )
    return rows[0] if rows else None

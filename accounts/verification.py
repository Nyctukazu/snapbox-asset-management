from datetime import timedelta
import re
import secrets

from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from integrity.models import ActivityLog

from .models import User, VerificationToken
from .rate_limit import (
    ADMIN_CODE_MAX_SENDS,
    ADMIN_CODE_WINDOW_SECONDS,
    PWD_RESET_EMAIL_MAX_ATTEMPTS,
    PWD_RESET_EMAIL_WINDOW_SECONDS,
    SIGNUP_EMAIL_MAX_SENDS,
    SIGNUP_EMAIL_WINDOW_SECONDS,
    VERIFICATION_RESEND_COOLDOWN_SECONDS,
    check_email_send_budget,
    consume_email_send_budget,
)
from .telemetry import collect_request_telemetry

TOKEN_TTL = timedelta(minutes=10)
TOKEN_MAX_ATTEMPTS = 5
TOKEN_MAX_RESENDS = 3
TOKEN_RESEND_COOLDOWN = timedelta(seconds=VERIFICATION_RESEND_COOLDOWN_SECONDS)

_ACTION_BUDGETS = {
    VerificationToken.ACTION_SIGNUP: (
        "signup:email",
        SIGNUP_EMAIL_MAX_SENDS,
        SIGNUP_EMAIL_WINDOW_SECONDS,
    ),
    VerificationToken.ACTION_PASSWORD_RESET: (
        "pwd_reset:email",
        PWD_RESET_EMAIL_MAX_ATTEMPTS,
        PWD_RESET_EMAIL_WINDOW_SECONDS,
    ),
    VerificationToken.ACTION_ADMIN_MODE: (
        "admin_code:email",
        ADMIN_CODE_MAX_SENDS,
        ADMIN_CODE_WINDOW_SECONDS,
    ),
}


class VerificationThrottleError(Exception):
    """Raised before issuing/sending an OTP when cooldown, resend cap, or budget is hit."""

    def __init__(self, reason: str, message: str = ""):
        self.reason = reason
        super().__init__(message or reason)


def _budget_for_action(action: str):
    return _ACTION_BUDGETS.get(
        action,
        (f"verify:{action}", SIGNUP_EMAIL_MAX_SENDS, SIGNUP_EMAIL_WINDOW_SECONDS),
    )


def issue_verification_token(
    *,
    user: User,
    action: str,
    request=None,
    ttl: timedelta = TOKEN_TTL,
    max_attempts: int = TOKEN_MAX_ATTEMPTS,
    max_resends: int = TOKEN_MAX_RESENDS,
    cooldown: timedelta = TOKEN_RESEND_COOLDOWN,
    enforce_cooldown: bool = True,
) -> tuple[VerificationToken, str]:
    """Create a hashed, single-use, scoped OTP token while enforcing SES budgets."""
    scope, max_per_email, window_seconds = _budget_for_action(action)
    ok, reason = check_email_send_budget(
        scope,
        user.email,
        max_per_email=max_per_email,
        email_window_seconds=window_seconds,
    )
    if not ok:
        raise VerificationThrottleError(
            reason,
            "Too many verification emails requested. Please try again later.",
        )

    now = timezone.now()
    window_start = now - timedelta(seconds=window_seconds)
    recent_qs = VerificationToken.objects.filter(
        user=user,
        action=action,
        created_at__gte=window_start,
    ).order_by("-created_at")

    latest = recent_qs.first()
    if enforce_cooldown and latest is not None:
        if (now - latest.last_sent_at) < cooldown:
            raise VerificationThrottleError(
                "cooldown",
                "Please wait a minute before requesting another code.",
            )

    if recent_qs.count() >= (max_resends + 1):
        raise VerificationThrottleError(
            "resend_cap",
            "Maximum verification code resends reached. Please try again later.",
        )

    resend_count = (latest.resend_count + 1) if latest is not None else 0
    raw_code = f"{secrets.randbelow(1_000_000):06d}"
    token_hash = make_password(raw_code)
    metadata = collect_request_telemetry(request)

    with transaction.atomic():
        VerificationToken.objects.filter(
            user=user,
            action=action,
            used_at__isnull=True,
            invalidated_at__isnull=True,
        ).update(invalidated_at=now)
        token = VerificationToken.objects.create(
            user=user,
            action=action,
            token_hash=token_hash,
            expires_at=now + ttl,
            attempt_count=0,
            max_attempts=max_attempts,
            resend_count=resend_count,
            max_resends=max_resends,
            last_sent_at=now,
            request_metadata=metadata,
        )
        consume_email_send_budget(
            scope,
            user.email,
            max_per_email=max_per_email,
            email_window_seconds=window_seconds,
        )
    return token, raw_code


def verify_verification_token(
    *,
    user: User,
    action: str,
    raw_code: str,
    token_id: int | None = None,
) -> tuple[bool, str, VerificationToken | None]:
    """Validate and consume a scoped OTP token atomically (single-use)."""
    now = timezone.now()
    with transaction.atomic():
        qs = VerificationToken.objects.select_for_update().filter(
            user=user,
            action=action,
        )
        if token_id is not None:
            token = qs.filter(pk=token_id).first()
        else:
            token = qs.order_by("-created_at", "-pk").first()

        if token is None:
            return False, "not_found", None

        if token.used_at is not None:
            return False, "reused", token

        if token.invalidated_at is not None:
            return False, "invalidated", token

        if token.is_expired(now):
            token.invalidated_at = now
            token.save(update_fields=["invalidated_at"])
            return False, "expired", token

        if token.attempt_count >= token.max_attempts:
            token.invalidated_at = now
            token.save(update_fields=["invalidated_at"])
            return False, "attempts_exceeded", token

        cleaned = (raw_code or "").strip()
        if not re.fullmatch(r"\d{6}", cleaned) or not check_password(
            cleaned, token.token_hash
        ):
            token.attempt_count += 1
            update_fields = ["attempt_count"]
            if token.attempt_count >= token.max_attempts:
                token.invalidated_at = now
                update_fields.append("invalidated_at")
                token.save(update_fields=update_fields)
                return False, "attempts_exceeded", token
            token.save(update_fields=update_fields)
            return False, "invalid_code", token

        token.used_at = now
        token.save(update_fields=["used_at"])
        return True, "verified", token


def cleanup_expired_unverified_registrations(
    *,
    max_age_hours: int = 24,
    dry_run: bool = False,
) -> dict:
    """Remove or anonymize expired unverified registrations and stale OTP tokens."""
    now = timezone.now()
    cutoff = now - timedelta(hours=max_age_hours)

    active_signup_user_ids = VerificationToken.objects.filter(
        action=VerificationToken.ACTION_SIGNUP,
        used_at__isnull=True,
        invalidated_at__isnull=True,
        expires_at__gt=now,
    ).values_list("user_id", flat=True)

    candidates = User.objects.filter(
        account_status=User.STATUS_PENDING,
        email_verified=False,
        is_active=False,
        last_login__isnull=True,
        created_at__lt=cutoff,
    ).exclude(pk__in=active_signup_user_ids)

    stale_tokens_qs = VerificationToken.objects.filter(
        Q(expires_at__lt=cutoff)
        | Q(used_at__lt=cutoff)
        | Q(invalidated_at__lt=cutoff)
    )

    if dry_run:
        to_anonymize = 0
        to_delete = 0
        for candidate in candidates.iterator():
            if ActivityLog.objects.filter(user=candidate).exists():
                to_anonymize += 1
            else:
                to_delete += 1
        return {
            "deleted": to_delete,
            "anonymized": to_anonymize,
            "tokens_purged": stale_tokens_qs.count(),
        }

    deleted = 0
    anonymized = 0
    for candidate in list(candidates):
        with transaction.atomic():
            if ActivityLog.objects.filter(user=candidate).exists():
                candidate.anonymize()
                anonymized += 1
            else:
                candidate.delete()
                deleted += 1

    tokens_purged, _ = stale_tokens_qs.delete()
    return {
        "deleted": deleted,
        "anonymized": anonymized,
        "tokens_purged": tokens_purged,
    }

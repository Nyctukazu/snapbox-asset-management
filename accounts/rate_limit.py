import hashlib

from django.conf import settings
from django.core.cache import cache

LOGIN_MAX_ATTEMPTS = 5
LOGIN_IP_MAX_ATTEMPTS = 20
LOGIN_LOCKOUT_SECONDS = 15 * 60

REGISTER_MAX_ATTEMPTS = 5
REGISTER_WINDOW_SECONDS = 60 * 60

SIGNUP_EMAIL_MAX_SENDS = 3
SIGNUP_EMAIL_WINDOW_SECONDS = 60 * 60
SIGNUP_BURST_THRESHOLD = 5
SIGNUP_BURST_WINDOW_SECONDS = 10 * 60

PWD_RESET_IP_MAX_ATTEMPTS = 5
PWD_RESET_IP_WINDOW_SECONDS = 60 * 60
PWD_RESET_EMAIL_MAX_ATTEMPTS = 3
PWD_RESET_EMAIL_WINDOW_SECONDS = 15 * 60

ADMIN_CODE_MAX_SENDS = 5
ADMIN_CODE_WINDOW_SECONDS = 15 * 60

VERIFICATION_RESEND_COOLDOWN_SECONDS = 60


def get_client_ip(request):
    if getattr(settings, "SECURE_PROXY_SSL_HEADER", None):
        forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded_for:
            first_ip = forwarded_for.split(",")[0].strip()
            if first_ip:
                return first_ip
    return request.META.get("REMOTE_ADDR") or "unknown"


def _cache_key(scope, identifier):
    digest = hashlib.sha256(str(identifier).encode("utf-8")).hexdigest()
    return f"accounts:rl:{scope}:{digest}"


def is_rate_limited(scope, identifier, *, max_attempts):
    key = _cache_key(scope, identifier)
    return cache.get(key, 0) >= max_attempts


def record_attempt(scope, identifier, *, window_seconds, max_attempts=None):
    key = _cache_key(scope, identifier)
    if cache.add(key, 1, timeout=window_seconds):
        count = 1
    else:
        try:
            count = cache.incr(key)
        except ValueError:
            cache.set(key, 1, timeout=window_seconds)
            count = 1
    if max_attempts is not None and count >= max_attempts:
        cache.set(key, count, timeout=window_seconds)
    return count


def reset_attempts(scope, identifier):
    cache.delete(_cache_key(scope, identifier))


def record_burst_telemetry(scope, identifier, *, window_seconds, threshold):
    """Track shared-network/device bursts strictly for telemetry (never hard-blocks)."""
    count = record_attempt(scope, identifier, window_seconds=window_seconds)
    return count, count >= threshold


def check_email_send_budget(
    scope,
    email,
    *,
    max_per_email,
    email_window_seconds,
):
    """Check per-email and global SES window budgets without blocking by IP/device."""
    normalized = (email or "").strip().lower()
    if normalized and is_rate_limited(scope, normalized, max_attempts=max_per_email):
        return False, "email_rate_limit"
    global_max = int(getattr(settings, "EMAIL_GLOBAL_WINDOW_MAX", 200))
    if global_max > 0 and is_rate_limited("email:global", "ses", max_attempts=global_max):
        return False, "global_rate_limit"
    return True, "ok"


def consume_email_send_budget(
    scope,
    email,
    *,
    max_per_email,
    email_window_seconds,
):
    """Increment per-email and global SES window counters when dispatching mail."""
    normalized = (email or "").strip().lower()
    if normalized:
        record_attempt(
            scope,
            normalized,
            window_seconds=email_window_seconds,
            max_attempts=max_per_email,
        )
    global_window = int(getattr(settings, "EMAIL_GLOBAL_WINDOW_SECONDS", 900))
    global_max = int(getattr(settings, "EMAIL_GLOBAL_WINDOW_MAX", 200))
    if global_max > 0 and global_window > 0:
        record_attempt(
            "email:global",
            "ses",
            window_seconds=global_window,
            max_attempts=global_max,
        )

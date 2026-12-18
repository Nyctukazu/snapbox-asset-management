import hashlib

from django.conf import settings
from django.core.cache import cache

LOGIN_MAX_ATTEMPTS = 5
LOGIN_IP_MAX_ATTEMPTS = 20
LOGIN_LOCKOUT_SECONDS = 15 * 60
REGISTER_MAX_ATTEMPTS = 5
REGISTER_WINDOW_SECONDS = 60 * 60
PWD_RESET_IP_MAX_ATTEMPTS = 5
PWD_RESET_IP_WINDOW_SECONDS = 60 * 60
PWD_RESET_EMAIL_MAX_ATTEMPTS = 3
PWD_RESET_EMAIL_WINDOW_SECONDS = 15 * 60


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

from dataclasses import dataclass
import json
import logging
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings

from .rate_limit import get_client_ip

logger = logging.getLogger(__name__)

HONEYPOT_FIELD = "website"
TURNSTILE_RESPONSE_FIELD = "cf-turnstile-response"


@dataclass(frozen=True)
class BotCheckResult:
    ok: bool
    reason: str
    provider: str


def verify_turnstile_token(token: str, *, remote_ip: str | None = None) -> bool:
    """Verify a Cloudflare Turnstile token server-side; fail closed on error."""
    secret = (getattr(settings, "TURNSTILE_SECRET_KEY", "") or "").strip()
    verify_url = (
        getattr(
            settings,
            "TURNSTILE_VERIFY_URL",
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        )
        or ""
    ).strip()
    if not secret or not token or not verify_url:
        return False

    form_data = {"secret": secret, "response": token}
    if remote_ip and remote_ip != "unknown":
        form_data["remoteip"] = remote_ip

    req = Request(
        verify_url,
        data=urlencode(form_data).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (OSError, URLError, ValueError, TypeError):
        logger.warning("Turnstile verification request failed; failing closed.")
        return False

    return bool(isinstance(payload, dict) and payload.get("success") is True)


def verify_bot_challenge(request) -> BotCheckResult:
    """Run honeypot and optional Turnstile/custom bot challenge before email sends."""
    if (request.POST.get(HONEYPOT_FIELD) or "").strip():
        return BotCheckResult(ok=False, reason="honeypot", provider="honeypot")

    custom_verifier = getattr(settings, "BOT_CHALLENGE_VERIFIER", None)
    if callable(custom_verifier):
        result = custom_verifier(request)
        if isinstance(result, BotCheckResult):
            return result
        if result:
            return BotCheckResult(ok=True, reason="ok", provider="custom")
        return BotCheckResult(ok=False, reason="challenge_failed", provider="custom")

    secret = (getattr(settings, "TURNSTILE_SECRET_KEY", "") or "").strip()
    if secret:
        token = (request.POST.get(TURNSTILE_RESPONSE_FIELD) or "").strip()
        if not verify_turnstile_token(token, remote_ip=get_client_ip(request)):
            return BotCheckResult(
                ok=False, reason="turnstile_failed", provider="turnstile"
            )
        return BotCheckResult(ok=True, reason="ok", provider="turnstile")

    return BotCheckResult(ok=True, reason="ok", provider="none")

import logging
import re
import secrets
from smtplib import SMTPException

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.views import LoginView
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from django.views.generic import CreateView

from .admin_mode import (
    ADMIN_CODE_ATTEMPTS,
    ADMIN_CODE_EXPIRES,
    ADMIN_CODE_HASH,
    ADMIN_CODE_LAST_SENT,
    ADMIN_CODE_MAX_ATTEMPTS,
    ADMIN_CODE_RESEND_DELAY,
    ADMIN_CODE_TTL,
    ADMIN_MODE_EXPIRES,
    ADMIN_MODE_TTL,
    ADMIN_PASSWORD_ATTEMPTS,
    ADMIN_PASSWORD_MAX_ATTEMPTS,
    ADMIN_VERIFICATION_TTL,
    ADMIN_VERIFIED_EXPIRES,
)
from .forms import EmailLoginForm, RegisterForm

logger = logging.getLogger(__name__)


class SnapBoxLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailLoginForm
    redirect_authenticated_user = True
    # No get_success_url override: LOGIN_REDIRECT_URL in settings ("core:home")
    # handles the default and ?next= keeps working.

class SnapBoxRegisterView(CreateView):
    template_name = "accounts/register.html"
    form_class = RegisterForm
    success_url = reverse_lazy("accounts:login")


def _admin_error(request, stage, error, status=200):
    return render(
        request,
        "accounts/admin_mode.html",
        {"stage": stage, "error": error},
        status=status,
    )


def _admin_eligible(request):
    if not request.user.can_enter_admin_mode:
        raise PermissionDenied("Your account is not permitted to enter Admin Mode.")


def _clear_admin_auth(request):
    for key in (
        ADMIN_CODE_HASH,
        ADMIN_CODE_EXPIRES,
        ADMIN_CODE_ATTEMPTS,
        ADMIN_VERIFIED_EXPIRES,
        ADMIN_PASSWORD_ATTEMPTS,
        ADMIN_MODE_EXPIRES,
    ):
        request.session.pop(key, None)


@login_required
@require_http_methods(["GET", "POST"])
def admin_enter(request):
    _admin_eligible(request)
    if request.method == "GET":
        return render(request, "accounts/admin_mode.html", {"stage": "send"})

    last_sent = request.session.get(ADMIN_CODE_LAST_SENT, 0)
    if timezone.now().timestamp() < last_sent + ADMIN_CODE_RESEND_DELAY.total_seconds():
        if (
            ADMIN_CODE_HASH in request.session
            and timezone.now().timestamp()
            < request.session.get(ADMIN_CODE_EXPIRES, 0)
        ):
            return redirect("accounts:admin_verify")
        return _admin_error(
            request,
            "send",
            "Please wait a minute before requesting another code.",
            status=429,
        )

    code = f"{secrets.randbelow(1_000_000):06d}"
    try:
        send_mail(
            "Your SnapBox Admin Mode verification code",
            f"Your verification code is {code}. It expires in 10 minutes.",
            settings.DEFAULT_FROM_EMAIL,
            [request.user.email],
            fail_silently=False,
        )
    except (OSError, SMTPException):
        logger.exception("Could not send Admin Mode verification email")
        return _admin_error(
            request,
            "send",
            "We could not send your verification email. Please try again later.",
            status=503,
        )

    now = timezone.now()
    request.session[ADMIN_CODE_HASH] = make_password(code)
    request.session[ADMIN_CODE_EXPIRES] = (now + ADMIN_CODE_TTL).timestamp()
    request.session[ADMIN_CODE_ATTEMPTS] = 0
    request.session[ADMIN_CODE_LAST_SENT] = now.timestamp()
    request.session.pop(ADMIN_VERIFIED_EXPIRES, None)
    request.session.pop(ADMIN_PASSWORD_ATTEMPTS, None)
    request.session.pop(ADMIN_MODE_EXPIRES, None)
    return redirect("accounts:admin_verify")


@login_required
@require_http_methods(["GET", "POST"])
def admin_verify(request):
    _admin_eligible(request)
    if ADMIN_CODE_HASH not in request.session:
        return redirect("accounts:admin_enter")

    expires = request.session.get(ADMIN_CODE_EXPIRES, 0)
    if timezone.now().timestamp() >= expires:
        for key in (ADMIN_CODE_HASH, ADMIN_CODE_EXPIRES, ADMIN_CODE_ATTEMPTS):
            request.session.pop(key, None)
        return _admin_error(request, "send", "Your verification code expired. Request a new one.")

    if request.method == "GET":
        return render(request, "accounts/admin_mode.html", {"stage": "verify"})

    code = request.POST.get("code", "").strip()
    attempts = request.session.get(ADMIN_CODE_ATTEMPTS, 0)
    if attempts >= ADMIN_CODE_MAX_ATTEMPTS:
        request.session.pop(ADMIN_CODE_HASH, None)
        request.session.pop(ADMIN_CODE_EXPIRES, None)
        request.session.pop(ADMIN_CODE_ATTEMPTS, None)
        return _admin_error(request, "send", "Too many attempts. Request a new verification code.")

    if not re.fullmatch(r"\d{6}", code) or not check_password(
        code, request.session[ADMIN_CODE_HASH]
    ):
        request.session[ADMIN_CODE_ATTEMPTS] = attempts + 1
        if attempts + 1 >= ADMIN_CODE_MAX_ATTEMPTS:
            for key in (ADMIN_CODE_HASH, ADMIN_CODE_EXPIRES, ADMIN_CODE_ATTEMPTS):
                request.session.pop(key, None)
            return _admin_error(
                request,
                "send",
                "Too many attempts. Request a new verification code.",
            )
        return _admin_error(
            request,
            "verify",
            "That code is incorrect. Check your email and try again.",
        )

    request.session.pop(ADMIN_CODE_HASH, None)
    request.session.pop(ADMIN_CODE_EXPIRES, None)
    request.session.pop(ADMIN_CODE_ATTEMPTS, None)
    request.session[ADMIN_VERIFIED_EXPIRES] = (
        timezone.now() + ADMIN_VERIFICATION_TTL
    ).timestamp()
    request.session[ADMIN_PASSWORD_ATTEMPTS] = 0
    return redirect("accounts:admin_password")


@login_required
@require_http_methods(["GET", "POST"])
def admin_password(request):
    _admin_eligible(request)
    verified_until = request.session.get(ADMIN_VERIFIED_EXPIRES, 0)
    if timezone.now().timestamp() >= verified_until:
        request.session.pop(ADMIN_VERIFIED_EXPIRES, None)
        return redirect("accounts:admin_enter")

    if request.method == "GET":
        return render(request, "accounts/admin_mode.html", {"stage": "password"})

    attempts = request.session.get(ADMIN_PASSWORD_ATTEMPTS, 0)
    if attempts >= ADMIN_PASSWORD_MAX_ATTEMPTS:
        request.session.pop(ADMIN_VERIFIED_EXPIRES, None)
        request.session.pop(ADMIN_PASSWORD_ATTEMPTS, None)
        return _admin_error(request, "send", "Too many attempts. Restart Admin Mode verification.")

    if not request.user.check_password(request.POST.get("password", "")):
        request.session[ADMIN_PASSWORD_ATTEMPTS] = attempts + 1
        if attempts + 1 >= ADMIN_PASSWORD_MAX_ATTEMPTS:
            request.session.pop(ADMIN_VERIFIED_EXPIRES, None)
            request.session.pop(ADMIN_PASSWORD_ATTEMPTS, None)
            return _admin_error(
                request,
                "send",
                "Too many attempts. Restart Admin Mode verification.",
            )
        return _admin_error(request, "password", "The password is incorrect.")

    request.session.pop(ADMIN_VERIFIED_EXPIRES, None)
    request.session.pop(ADMIN_PASSWORD_ATTEMPTS, None)
    request.session[ADMIN_MODE_EXPIRES] = (
        timezone.now() + ADMIN_MODE_TTL
    ).timestamp()
    return redirect("core:admin_dashboard")


@login_required
@require_http_methods(["POST"])
def admin_exit(request):
    _clear_admin_auth(request)
    return redirect("core:home")

from django.shortcuts import redirect
from django.views.decorators.http import require_POST


@require_POST
def accept_terms(request):
    if request.POST.get("action") == "accept":
        request.session["terms_accepted"] = True
        if request.user.is_authenticated:
            # Optional: save on user/profile model if you add a field later
            pass
        return redirect("accounts:register")  # Or another named route from your URLs
    return redirect("accounts:terms")
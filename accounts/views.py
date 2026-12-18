import logging
import re
import secrets
from smtplib import SMTPException

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.contrib import messages
from django.contrib.auth.views import LoginView
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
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
    ADMIN_LAST_ACTIVITY,
    ADMIN_MODE_EXPIRES,
    ADMIN_MODE_TTL,
    ADMIN_PASSWORD_ATTEMPTS,
    ADMIN_PASSWORD_MAX_ATTEMPTS,
    ADMIN_PASSWORD_VERIFIED_EXPIRES,
    ADMIN_PASSWORD_VERIFICATION_TTL,
    ADMIN_TRUSTED_BROWSER_COOKIE,
    ADMIN_TRUSTED_BROWSER_SALT,
    ADMIN_TRUSTED_BROWSER_TTL,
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

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(
            self.request,
            "Your account request was submitted. An administrator must approve it before you can sign in.",
        )
        return response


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


def _clear_admin_challenge(request):
    for key in (
        ADMIN_CODE_HASH,
        ADMIN_CODE_EXPIRES,
        ADMIN_CODE_ATTEMPTS,
        ADMIN_PASSWORD_VERIFIED_EXPIRES,
        ADMIN_PASSWORD_ATTEMPTS,
    ):
        request.session.pop(key, None)


def _clear_admin_auth(request):
    _clear_admin_challenge(request)
    for key in (
        ADMIN_MODE_EXPIRES,
        ADMIN_LAST_ACTIVITY,
    ):
        request.session.pop(key, None)


def _trusted_browser_is_valid(request):
    cookie = request.COOKIES.get(ADMIN_TRUSTED_BROWSER_COOKIE)
    if not cookie:
        return False

    try:
        trust = signing.loads(
            cookie,
            salt=ADMIN_TRUSTED_BROWSER_SALT,
            max_age=int(ADMIN_TRUSTED_BROWSER_TTL.total_seconds()),
        )
    except signing.BadSignature:
        return False

    expected_password_version = salted_hmac(
        ADMIN_TRUSTED_BROWSER_SALT,
        request.user.password,
    ).hexdigest()
    if not isinstance(trust, dict) or trust.get("user_id") != str(request.user.pk):
        return False
    password_version = trust.get("password_version")
    return isinstance(password_version, str) and constant_time_compare(
        password_version,
        expected_password_version,
    )


def _unlock_admin_mode(request):
    now = timezone.now().timestamp()
    request.session[ADMIN_LAST_ACTIVITY] = now
    request.session[ADMIN_MODE_EXPIRES] = (
        now + ADMIN_MODE_TTL.total_seconds()
    )
    _clear_admin_challenge(request)


@login_required
@require_http_methods(["GET", "POST"])
def admin_enter(request):
    _admin_eligible(request)
    if request.method == "GET":
        return render(request, "accounts/admin_mode.html", {"stage": "password"})

    attempts = request.session.get(ADMIN_PASSWORD_ATTEMPTS, 0)
    if attempts >= ADMIN_PASSWORD_MAX_ATTEMPTS:
        request.session.pop(ADMIN_PASSWORD_ATTEMPTS, None)
        return _admin_error(
            request,
            "password",
            "Too many attempts. Restart Admin Mode verification.",
        )

    if not request.user.check_password(request.POST.get("password", "")):
        attempts += 1
        if attempts >= ADMIN_PASSWORD_MAX_ATTEMPTS:
            request.session.pop(ADMIN_PASSWORD_ATTEMPTS, None)
            return _admin_error(
                request,
                "password",
                "Too many attempts. Restart Admin Mode verification.",
            )
        request.session[ADMIN_PASSWORD_ATTEMPTS] = attempts
        return _admin_error(request, "password", "The password is incorrect.")

    request.session.pop(ADMIN_PASSWORD_ATTEMPTS, None)
    if _trusted_browser_is_valid(request):
        _unlock_admin_mode(request)
        return redirect("core:admin_dashboard")

    now = timezone.now()
    last_sent = request.session.get(ADMIN_CODE_LAST_SENT, 0)
    if now.timestamp() < last_sent + ADMIN_CODE_RESEND_DELAY.total_seconds():
        if (
            ADMIN_CODE_HASH in request.session
            and now.timestamp() < request.session.get(ADMIN_CODE_EXPIRES, 0)
        ):
            request.session[ADMIN_PASSWORD_VERIFIED_EXPIRES] = (
                now + ADMIN_PASSWORD_VERIFICATION_TTL
            ).timestamp()
            return redirect("accounts:admin_verify")
        return _admin_error(
            request,
            "password",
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
            "password",
            "We could not send your verification email. Please try again later.",
            status=503,
        )

    request.session[ADMIN_CODE_HASH] = make_password(code)
    request.session[ADMIN_CODE_EXPIRES] = (now + ADMIN_CODE_TTL).timestamp()
    request.session[ADMIN_CODE_ATTEMPTS] = 0
    request.session[ADMIN_CODE_LAST_SENT] = now.timestamp()
    request.session[ADMIN_PASSWORD_VERIFIED_EXPIRES] = (
        now + ADMIN_PASSWORD_VERIFICATION_TTL
    ).timestamp()
    return redirect("accounts:admin_verify")


@login_required
@require_http_methods(["GET", "POST"])
def admin_verify(request):
    _admin_eligible(request)
    password_verified_until = request.session.get(
        ADMIN_PASSWORD_VERIFIED_EXPIRES, 0
    )
    if (
        ADMIN_CODE_HASH not in request.session
        or timezone.now().timestamp() >= password_verified_until
    ):
        _clear_admin_challenge(request)
        return redirect("accounts:admin_enter")

    expires = request.session.get(ADMIN_CODE_EXPIRES, 0)
    if timezone.now().timestamp() >= expires:
        _clear_admin_challenge(request)
        return _admin_error(
            request,
            "password",
            "Your verification code expired. Enter your password to request a new one.",
        )

    if request.method == "GET":
        return render(request, "accounts/admin_mode.html", {"stage": "verify"})

    code = request.POST.get("code", "").strip()
    attempts = request.session.get(ADMIN_CODE_ATTEMPTS, 0)
    if attempts >= ADMIN_CODE_MAX_ATTEMPTS:
        _clear_admin_challenge(request)
        return _admin_error(
            request,
            "password",
            "Too many attempts. Enter your password to restart verification.",
        )

    if not re.fullmatch(r"\d{6}", code) or not check_password(
        code, request.session[ADMIN_CODE_HASH]
    ):
        request.session[ADMIN_CODE_ATTEMPTS] = attempts + 1
        if attempts + 1 >= ADMIN_CODE_MAX_ATTEMPTS:
            _clear_admin_challenge(request)
            return _admin_error(
                request,
                "password",
                "Too many attempts. Enter your password to restart verification.",
            )
        return _admin_error(
            request,
            "verify",
            "That code is incorrect. Check your email and try again.",
        )

    should_trust_browser = request.POST.get("trust_browser") == "on"
    _unlock_admin_mode(request)
    response = redirect("core:admin_dashboard")
    if should_trust_browser:
        trust_cookie = signing.dumps(
            {
                "user_id": str(request.user.pk),
                "password_version": salted_hmac(
                    ADMIN_TRUSTED_BROWSER_SALT,
                    request.user.password,
                ).hexdigest(),
            },
            salt=ADMIN_TRUSTED_BROWSER_SALT,
        )
        response.set_cookie(
            ADMIN_TRUSTED_BROWSER_COOKIE,
            trust_cookie,
            max_age=int(ADMIN_TRUSTED_BROWSER_TTL.total_seconds()),
            path="/",
            secure=not settings.DEBUG,
            httponly=True,
            samesite="Lax",
        )
    return response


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


@login_required
@require_POST
def profile_update(request):
    user = request.user
    full_name = request.POST.get("full_name", "").strip()
    if full_name:
        parts = full_name.split(None, 1)
        first_name = parts[0][:50]
        last_name = (parts[1] if len(parts) > 1 else user.last_name or parts[0])[:50]
    else:
        first_name = request.POST.get("first_name", "").strip()[:50]
        last_name = request.POST.get("last_name", "").strip()[:50]

    if first_name and last_name:
        user.first_name = first_name
        user.last_name = last_name
        user.save(update_fields=["first_name", "last_name"])
        messages.success(request, "Profile updated.")
    else:
        messages.error(request, "Please provide both first and last name.")

    referer = request.META.get("HTTP_REFERER", "")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(referer)
    return redirect(reverse("core:home"))
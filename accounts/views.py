import hashlib
import logging
import mimetypes
import re
import secrets
import uuid
from pathlib import Path
from smtplib import SMTPException

from PIL import Image, UnidentifiedImageError

from django.conf import settings
from django.contrib.auth import logout, update_session_auth_hash
from django.contrib.auth.decorators import login_not_required, login_required
from django.contrib.auth.hashers import check_password, make_password
from django.contrib import messages
from django.contrib.auth.views import LoginView, LogoutView
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.forms.utils import ErrorDict
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods, require_safe
from django.views.generic import CreateView

from core.shell import SHELL_DESKTOP, SHELL_PREF_COOKIE, is_native_mobile_device
from integrity.services import log_activity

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
    ADMIN_PASSWORD_IP_MAX_ATTEMPTS,
    ADMIN_PASSWORD_LOCKOUT_TTL,
    ADMIN_PASSWORD_MAX_ATTEMPTS,
    ADMIN_PASSWORD_VERIFIED_EXPIRES,
    ADMIN_PASSWORD_VERIFICATION_TTL,
    ADMIN_TRUSTED_BROWSER_COOKIE,
    ADMIN_TRUSTED_BROWSER_SALT,
    ADMIN_TRUSTED_BROWSER_TTL,
    end_admin_session,
    get_active_admin_session,
    start_admin_session,
)
from .bot_protection import verify_bot_challenge
from .forms import (
    EmailLoginForm,
    ProfileUpdateForm,
    RegisterForm,
    SnapBoxPasswordChangeForm,
    SnapBoxSetPasswordForm,
)
from .models import AdminSession, Role, User, UserSession, VerificationToken
from .signals import track_user_session
from .telemetry import collect_request_telemetry
from .validators import is_password_policy_compliant
from .verification import (
    TOKEN_MAX_ATTEMPTS,
    TOKEN_RESEND_COOLDOWN,
    TOKEN_TTL,
    VerificationThrottleError,
    issue_verification_token,
    verify_verification_token,
)
from .rate_limit import (
    LOGIN_IP_MAX_ATTEMPTS,
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_ATTEMPTS,
    PWD_RESET_EMAIL_MAX_ATTEMPTS,
    PWD_RESET_EMAIL_WINDOW_SECONDS,
    SIGNUP_BURST_THRESHOLD,
    SIGNUP_BURST_WINDOW_SECONDS,
    SIGNUP_EMAIL_MAX_SENDS,
    SIGNUP_EMAIL_WINDOW_SECONDS,
    check_email_send_budget,
    get_client_ip,
    is_rate_limited,
    record_attempt,
    record_burst_telemetry,
    reset_attempts,
)

SIGNUP_VERIFY_TOKEN_ID = "signup_verify_token_id"
SIGNUP_VERIFY_USER_ID = "signup_verify_user_id"
SIGNUP_VERIFY_EMAIL = "signup_verify_email"
ADMIN_CODE_TOKEN_ID = "admin_code_token_id"
PWD_RESET_TOKEN_ID = "pwd_reset_token_id"
GENERIC_SIGNUP_MESSAGE = (
    "If this email is eligible, we sent a 6-digit verification code. "
    "Enter it below to verify your email."
)

logger = logging.getLogger(__name__)


def _admin_acting_role(user):
    if not getattr(user, "is_account_active", False):
        return None
    roles = user._role_cache()
    for role in roles:
        if role.name == Role.SUPER_ADMIN:
            return role
    for role in roles:
        if role.is_admin:
            return role
    return None


def _ip_hash(ip):
    return hashlib.sha256((ip or "unknown").encode("utf-8")).hexdigest()[:16]


def _record_legacy_password_flag_if_needed(request, user, raw_password, *, source):
    """Flag legacy non-compliant passwords without blocking login.

    Must be called inside transaction.atomic().
    """
    if not raw_password or is_password_policy_compliant(raw_password, user=user):
        return False
    if not user.password_rotation_required:
        user.password_rotation_required = True
        user.save(update_fields=["password_rotation_required"])
    log_activity(
        action="auth.legacy_password_detected",
        entity="account",
        entity_id=user.pk,
        user=user,
        role=_admin_acting_role(user) if source == "admin_mode" else None,
        details={"source": source},
    )
    messages.warning(
        request,
        "Your password does not meet our current security policy. Please update it in Security settings.",
    )
    return True


def _unbound_form_with_error(form_cls, message, **kwargs):
    form = form_cls(**kwargs)
    form._errors = ErrorDict({"__all__": form.error_class([message])})
    return form


class SnapBoxLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailLoginForm
    redirect_authenticated_user = True
    # No get_success_url override: LOGIN_REDIRECT_URL in settings ("core:home")
    # handles the default and ?next= keeps working.

    def post(self, request, *args, **kwargs):
        ip = get_client_ip(request)
        email = request.POST.get("username", "").strip().lower()
        if is_rate_limited("login:ip", ip, max_attempts=LOGIN_IP_MAX_ATTEMPTS) or (
            email and is_rate_limited("login:email", email, max_attempts=LOGIN_MAX_ATTEMPTS)
        ):
            target = User.objects.filter(email=email).first() if email else None
            if target is not None:
                with transaction.atomic():
                    log_activity(
                        action="auth.login_lockout",
                        entity="account",
                        entity_id=target.pk,
                        user=target,
                        role=None,
                        details={
                            **collect_request_telemetry(request),
                            "reason": "rate_limited",
                        },
                    )
            form = _unbound_form_with_error(
                self.get_form_class(),
                "Too many failed login attempts. Please wait 15 minutes before trying again.",
                request=request,
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        if "username" in form.errors or "password" in form.errors:
            return super().form_invalid(form)
        ip = get_client_ip(self.request)
        email = self.request.POST.get("username", "").strip().lower()
        ip_count = record_attempt(
            "login:ip",
            ip,
            window_seconds=LOGIN_LOCKOUT_SECONDS,
            max_attempts=LOGIN_IP_MAX_ATTEMPTS,
        )
        email_count = (
            record_attempt(
                "login:email",
                email,
                window_seconds=LOGIN_LOCKOUT_SECONDS,
                max_attempts=LOGIN_MAX_ATTEMPTS,
            )
            if email
            else 0
        )
        locked_out = (
            ip_count >= LOGIN_IP_MAX_ATTEMPTS or email_count >= LOGIN_MAX_ATTEMPTS
        )
        target = User.objects.filter(email=email).first() if email else None
        if target is None:
            reason = "invalid_credentials"
        elif target.account_status == User.STATUS_BANNED:
            reason = "banned"
        elif target.account_status == User.STATUS_PENDING:
            reason = "pending"
        elif not target.is_active or target.account_status == User.STATUS_INACTIVE:
            reason = "inactive"
        else:
            reason = "invalid_credentials"

        if target is not None:
            with transaction.atomic():
                log_activity(
                    action="auth.login_failed",
                    entity="account",
                    entity_id=target.pk,
                    user=target,
                    role=None,
                    details={
                        **collect_request_telemetry(self.request),
                        "reason": reason,
                    },
                )
                if locked_out:
                    log_activity(
                        action="auth.login_lockout",
                        entity="account",
                        entity_id=target.pk,
                        user=target,
                        role=None,
                        details={
                            **collect_request_telemetry(self.request),
                            "reason": reason,
                        },
                    )

        if locked_out:
            if form.errors:
                form.errors.pop("__all__", None)
            form.add_error(
                None,
                "Too many failed login attempts. Please wait 15 minutes before trying again.",
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().form_invalid(form)

    def get_success_url(self):
        user = getattr(self.request, "user", None)
        if user is not None and getattr(user, "account_status", None) == User.STATUS_PENDING:
            return reverse("accounts:pending_approval")
        return super().get_success_url()

    def form_valid(self, form):
        user = form.get_user()
        raw_password = form.cleaned_data.get("password", "")
        if getattr(user, "email", None):
            reset_attempts("login:email", user.email.strip().lower())
        with transaction.atomic():
            response = super().form_valid(form)
            flagged = _record_legacy_password_flag_if_needed(
                self.request,
                user,
                raw_password,
                source="login",
            )
            log_activity(
                action="auth.login",
                entity="account",
                entity_id=user.pk,
                user=user,
                role=None,
                details={
                    **collect_request_telemetry(self.request),
                    "legacy_password_flagged": flagged,
                    "pending": user.account_status == User.STATUS_PENDING,
                },
            )
        return response


@login_required
@require_http_methods(["GET"])
def pending_approval_view(request):
    user = request.user
    if user.account_status != User.STATUS_PENDING:
        if user.is_account_active:
            return redirect("core:home")
        logout(request)
        return redirect("accounts:login")
    if not user.email_verified:
        request.session.pop(SIGNUP_VERIFY_TOKEN_ID, None)
        request.session[SIGNUP_VERIFY_USER_ID] = user.pk
        request.session[SIGNUP_VERIFY_EMAIL] = user.email
    return render(request, "accounts/pending_approval.html")


class SnapBoxLogoutView(LogoutView):
    def post(self, request, *args, **kwargs):
        user = request.user
        with transaction.atomic():
            response = super().post(request, *args, **kwargs)
            if user.is_authenticated:
                log_activity(
                    action="auth.logout",
                    entity="account",
                    entity_id=user.pk,
                    user=user,
                    role=None,
                    details={},
                )
        response.delete_cookie(SHELL_PREF_COOKIE, samesite="Lax")
        return response


@method_decorator(login_not_required, name="dispatch")
class SnapBoxRegisterView(CreateView):
    template_name = "accounts/register.html"
    form_class = RegisterForm
    success_url = reverse_lazy("accounts:signup_verify")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["turnstile_site_key"] = getattr(settings, "TURNSTILE_SITE_KEY", "")
        return ctx

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if self.request.method == "POST":
            if "terms_present" in self.request.POST:
                if "terms" not in self.request.POST:
                    self.request.session.pop("terms_accepted", None)
            elif (
                "terms" not in self.request.POST
                and self.request.session.get("terms_accepted")
            ):
                data = self.request.POST.copy()
                data["terms"] = "on"
                kwargs["data"] = data
        return kwargs

    def post(self, request, *args, **kwargs):
        ip = get_client_ip(request)
        # Soft burst telemetry only — never hard-block shared networks (CGNAT/Wi-Fi).
        burst_count, is_burst = record_burst_telemetry(
            "signup:ip",
            ip,
            window_seconds=SIGNUP_BURST_WINDOW_SECONDS,
            threshold=SIGNUP_BURST_THRESHOLD,
        )
        request._signup_burst_info = (burst_count, is_burst)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        request = self.request
        email = form.cleaned_data["email"]
        telemetry = collect_request_telemetry(request)
        burst_count, is_burst = getattr(request, "_signup_burst_info", (1, False))

        bot_check = verify_bot_challenge(request)
        if not bot_check.ok:
            if bot_check.reason == "honeypot":
                make_password(form.cleaned_data["password1"])
                request.session.pop("terms_accepted", None)
                request.session[SIGNUP_VERIFY_USER_ID] = None
                request.session[SIGNUP_VERIFY_TOKEN_ID] = None
                request.session[SIGNUP_VERIFY_EMAIL] = email
                messages.success(request, GENERIC_SIGNUP_MESSAGE)
                return redirect(self.success_url)
            self.object = None
            form.add_error(
                None,
                "Please complete the verification challenge and try again.",
            )
            return self.render_to_response(self.get_context_data(form=form), status=400)

        budget_ok, budget_reason = check_email_send_budget(
            "signup:email",
            email,
            max_per_email=SIGNUP_EMAIL_MAX_SENDS,
            email_window_seconds=SIGNUP_EMAIL_WINDOW_SECONDS,
        )
        existing = User.objects.filter(email=email).first()
        if not budget_ok:
            if existing is not None:
                with transaction.atomic():
                    log_activity(
                        action="auth.signup_rate_limited",
                        entity="account",
                        entity_id=existing.pk,
                        user=existing,
                        role=None,
                        details={**telemetry, "reason": budget_reason},
                    )
            self.object = None
            form.add_error(
                None,
                "Too many verification requests for this email. Please wait before trying again.",
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)

        token_id = None
        user_id = None
        if existing is None:
            try:
                with transaction.atomic():
                    user = form.save()
                    token, raw_code = issue_verification_token(
                        user=user,
                        action=VerificationToken.ACTION_SIGNUP,
                        request=request,
                        enforce_cooldown=False,
                    )
                    log_activity(
                        action="auth.signup_requested",
                        entity="account",
                        entity_id=user.pk,
                        user=user,
                        role=None,
                        details={**telemetry, "burst_count": burst_count},
                    )
                    if is_burst:
                        log_activity(
                            action="auth.signup_burst",
                            entity="account",
                            entity_id=user.pk,
                            user=user,
                            role=None,
                            details={**telemetry, "burst_count": burst_count},
                        )
                self.object = user
            except IntegrityError:
                existing = User.objects.filter(email=email).first()
                self.object = None
            else:
                try:
                    send_mail(
                        "Verify your SnapBox email",
                        f"Your SnapBox verification code is {raw_code}. It expires in 10 minutes.",
                        settings.DEFAULT_FROM_EMAIL,
                        [user.email],
                        fail_silently=False,
                    )
                except (OSError, SMTPException):
                    logger.exception("Could not send signup verification email")
                    form.add_error(
                        None,
                        "We could not send your verification email. Please try again later.",
                    )
                    return self.render_to_response(
                        self.get_context_data(form=form), status=503
                    )
                user_id = user.pk
                token_id = token.pk

        if existing is not None:
            self.object = None
            if (
                existing.account_status == User.STATUS_PENDING
                and not existing.email_verified
            ):
                try:
                    with transaction.atomic():
                        token, raw_code = issue_verification_token(
                            user=existing,
                            action=VerificationToken.ACTION_SIGNUP,
                            request=request,
                            enforce_cooldown=True,
                        )
                        log_activity(
                            action="auth.signup_requested",
                            entity="account",
                            entity_id=existing.pk,
                            user=existing,
                            role=None,
                            details={
                                **telemetry,
                                "burst_count": burst_count,
                                "reissued": True,
                            },
                        )
                        if is_burst:
                            log_activity(
                                action="auth.signup_burst",
                                entity="account",
                                entity_id=existing.pk,
                                user=existing,
                                role=None,
                                details={**telemetry, "burst_count": burst_count},
                            )
                except VerificationThrottleError:
                    # Do not send email or enumerate status on duplicate/throttled resend.
                    make_password(form.cleaned_data["password1"])
                else:
                    try:
                        send_mail(
                            "Verify your SnapBox email",
                            f"Your SnapBox verification code is {raw_code}. It expires in 10 minutes.",
                            settings.DEFAULT_FROM_EMAIL,
                            [existing.email],
                            fail_silently=False,
                        )
                    except (OSError, SMTPException):
                        logger.exception("Could not send signup verification email")
                    user_id = existing.pk
                    token_id = token.pk
            else:
                make_password(form.cleaned_data["password1"])
                if is_burst:
                    with transaction.atomic():
                        log_activity(
                            action="auth.signup_burst",
                            entity="account",
                            entity_id=existing.pk,
                            user=existing,
                            role=None,
                            details={**telemetry, "burst_count": burst_count},
                        )

        request.session.pop("terms_accepted", None)
        request.session[SIGNUP_VERIFY_USER_ID] = user_id
        request.session[SIGNUP_VERIFY_TOKEN_ID] = token_id
        request.session[SIGNUP_VERIFY_EMAIL] = email
        messages.success(request, GENERIC_SIGNUP_MESSAGE)
        return redirect(self.success_url)


def _clear_signup_verify_session(request):
    for key in (
        SIGNUP_VERIFY_USER_ID,
        SIGNUP_VERIFY_TOKEN_ID,
        SIGNUP_VERIFY_EMAIL,
    ):
        request.session.pop(key, None)


@login_not_required
@require_http_methods(["GET", "POST"])
def signup_verify(request):
    context = {
        "turnstile_site_key": getattr(settings, "TURNSTILE_SITE_KEY", ""),
        "email": request.session.get(SIGNUP_VERIFY_EMAIL, ""),
    }
    if request.method == "GET":
        return render(request, "accounts/signup_verify.html", context)

    code = request.POST.get("code", "").strip()
    if not code:
        code = "".join(request.POST.get(f"digit{i}", "").strip() for i in range(1, 7))

    user_id = request.session.get(SIGNUP_VERIFY_USER_ID)
    token_id = request.session.get(SIGNUP_VERIFY_TOKEN_ID)
    user = (
        User.objects.filter(
            pk=user_id,
            account_status=User.STATUS_PENDING,
            email_verified=False,
        ).first()
        if user_id
        else None
    )
    if user is None:
        return render(
            request,
            "accounts/signup_verify.html",
            {**context, "error": "That verification code is invalid or expired."},
        )

    ok, reason, _token = verify_verification_token(
        user=user,
        action=VerificationToken.ACTION_SIGNUP,
        raw_code=code,
        token_id=token_id,
    )
    if not ok:
        with transaction.atomic():
            log_activity(
                action="auth.verification_failed",
                entity="account",
                entity_id=user.pk,
                user=user,
                role=None,
                details={
                    **collect_request_telemetry(request),
                    "action": VerificationToken.ACTION_SIGNUP,
                    "reason": reason,
                },
            )
        if reason == "attempts_exceeded":
            err = "Too many incorrect attempts. Please request a new code."
        elif reason == "expired":
            err = "Your verification code has expired. Please request a new code."
        else:
            err = "That verification code is invalid or expired."
        return render(
            request,
            "accounts/signup_verify.html",
            {**context, "error": err},
        )

    with transaction.atomic():
        user.email_verified = True
        user.email_verified_at = timezone.now()
        user.save(update_fields=["email_verified", "email_verified_at"])
        log_activity(
            action="auth.signup_verified",
            entity="account",
            entity_id=user.pk,
            user=user,
            role=None,
            details=collect_request_telemetry(request),
        )
    _clear_signup_verify_session(request)
    messages.success(
        request,
        "Email verified. Your account request is now awaiting administrator approval. You will receive an email once it is accepted or rejected.",
    )
    if request.user.is_authenticated:
        return redirect("accounts:pending_approval")
    return redirect("accounts:login")


@login_not_required
@require_POST
def signup_verify_resend(request):
    context = {
        "turnstile_site_key": getattr(settings, "TURNSTILE_SITE_KEY", ""),
        "email": request.session.get(SIGNUP_VERIFY_EMAIL, ""),
    }
    bot_check = verify_bot_challenge(request)
    if not bot_check.ok:
        if bot_check.reason == "honeypot":
            messages.success(request, GENERIC_SIGNUP_MESSAGE)
            return redirect("accounts:signup_verify")
        return render(
            request,
            "accounts/signup_verify.html",
            {
                **context,
                "error": "Please complete the verification challenge and try again.",
            },
            status=400,
        )

    user_id = request.session.get(SIGNUP_VERIFY_USER_ID)
    user = (
        User.objects.filter(
            pk=user_id,
            account_status=User.STATUS_PENDING,
            email_verified=False,
        ).first()
        if user_id
        else None
    )
    if user is None:
        messages.success(request, GENERIC_SIGNUP_MESSAGE)
        return redirect("accounts:signup_verify")

    try:
        token, raw_code = issue_verification_token(
            user=user,
            action=VerificationToken.ACTION_SIGNUP,
            request=request,
            enforce_cooldown=True,
        )
    except VerificationThrottleError as exc:
        return render(
            request,
            "accounts/signup_verify.html",
            {**context, "error": str(exc)},
            status=429,
        )

    try:
        send_mail(
            "Verify your SnapBox email",
            f"Your SnapBox verification code is {raw_code}. It expires in 10 minutes.",
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
            fail_silently=False,
        )
    except (OSError, SMTPException):
        logger.exception("Could not resend signup verification email")
        return render(
            request,
            "accounts/signup_verify.html",
            {
                **context,
                "error": "We could not send your verification email. Please try again later.",
            },
            status=503,
        )

    request.session[SIGNUP_VERIFY_TOKEN_ID] = token.pk
    messages.success(request, GENERIC_SIGNUP_MESSAGE)
    return redirect("accounts:signup_verify")


def _admin_error(request, stage, error, status=200):
    return render(
        request,
        "accounts/admin_mode.html",
        {"stage": stage, "error": error},
        status=status,
    )


def _admin_eligible(request):
    if not request.user.is_account_active:
        raise PermissionDenied("Your account is not permitted to enter Admin Mode.")
    if not request.user.can_enter_admin_mode:
        raise PermissionDenied("Your account is not permitted to enter Admin Mode.")


def _clear_admin_challenge(request):
    for key in (
        ADMIN_CODE_HASH,
        ADMIN_CODE_EXPIRES,
        ADMIN_CODE_ATTEMPTS,
        ADMIN_CODE_TOKEN_ID,
        ADMIN_PASSWORD_VERIFIED_EXPIRES,
        ADMIN_PASSWORD_ATTEMPTS,
    ):
        request.session.pop(key, None)


def _clear_admin_auth(request):
    _clear_admin_challenge(request)
    end_admin_session(request)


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


def _unlock_admin_mode(request, *, trusted_device=False):
    with transaction.atomic():
        start_admin_session(request, request.user)
        _clear_admin_challenge(request)
        log_activity(
            action="admin_mode.enter",
            entity="account",
            entity_id=request.user.pk,
            user=request.user,
            role=_admin_acting_role(request.user),
            details=collect_request_telemetry(
                request, trusted_device=trusted_device
            ),
        )


@login_required
@require_http_methods(["GET", "POST"])
def admin_enter(request):
    _admin_eligible(request)
    if request.method == "GET":
        return render(request, "accounts/admin_mode.html", {"stage": "password"})

    ip = get_client_ip(request)
    user_key = str(request.user.pk)
    if is_rate_limited(
        "admin_pwd:user", user_key, max_attempts=ADMIN_PASSWORD_MAX_ATTEMPTS
    ) or is_rate_limited(
        "admin_pwd:ip", ip, max_attempts=ADMIN_PASSWORD_IP_MAX_ATTEMPTS
    ):
        with transaction.atomic():
            log_activity(
                action="admin_mode.lockout",
                entity="account",
                entity_id=request.user.pk,
                user=request.user,
                role=_admin_acting_role(request.user),
                details={
                    **collect_request_telemetry(request),
                    "reason": "rate_limited",
                },
            )
        return _admin_error(
            request,
            "password",
            "Too many failed password attempts. Please wait 15 minutes before trying again.",
            status=429,
        )

    raw_password = request.POST.get("password", "")
    if not request.user.check_password(raw_password):
        window_seconds = int(ADMIN_PASSWORD_LOCKOUT_TTL.total_seconds())
        user_count = record_attempt(
            "admin_pwd:user",
            user_key,
            window_seconds=window_seconds,
            max_attempts=ADMIN_PASSWORD_MAX_ATTEMPTS,
        )
        ip_count = record_attempt(
            "admin_pwd:ip",
            ip,
            window_seconds=window_seconds,
            max_attempts=ADMIN_PASSWORD_IP_MAX_ATTEMPTS,
        )
        locked_out = (
            user_count >= ADMIN_PASSWORD_MAX_ATTEMPTS
            or ip_count >= ADMIN_PASSWORD_IP_MAX_ATTEMPTS
        )
        with transaction.atomic():
            log_activity(
                action="admin_mode.auth_failed",
                entity="account",
                entity_id=request.user.pk,
                user=request.user,
                role=_admin_acting_role(request.user),
                details=collect_request_telemetry(request),
            )
            if locked_out:
                log_activity(
                    action="admin_mode.lockout",
                    entity="account",
                    entity_id=request.user.pk,
                    user=request.user,
                    role=_admin_acting_role(request.user),
                    details=collect_request_telemetry(request),
                )
        if locked_out:
            return _admin_error(
                request,
                "password",
                "Too many failed password attempts. Please wait 15 minutes before trying again.",
                status=429,
            )
        return _admin_error(request, "password", "The password is incorrect.")

    reset_attempts("admin_pwd:user", user_key)
    request.session.pop(ADMIN_PASSWORD_ATTEMPTS, None)
    with transaction.atomic():
        _record_legacy_password_flag_if_needed(
            request,
            request.user,
            raw_password,
            source="admin_mode",
        )
    if _trusted_browser_is_valid(request):
        _unlock_admin_mode(request, trusted_device=True)
        return redirect("core:admin_dashboard")

    now = timezone.now()
    existing_token_id = request.session.get(ADMIN_CODE_TOKEN_ID)
    if existing_token_id:
        existing_token = VerificationToken.objects.filter(
            pk=existing_token_id,
            user=request.user,
            action=VerificationToken.ACTION_ADMIN_MODE,
        ).first()
        if (
            existing_token is not None
            and existing_token.is_active(now)
            and (now - existing_token.last_sent_at) < TOKEN_RESEND_COOLDOWN
        ):
            request.session[ADMIN_PASSWORD_VERIFIED_EXPIRES] = (
                now + ADMIN_PASSWORD_VERIFICATION_TTL
            ).timestamp()
            return redirect("accounts:admin_verify")

    try:
        token, code = issue_verification_token(
            user=request.user,
            action=VerificationToken.ACTION_ADMIN_MODE,
            request=request,
            ttl=ADMIN_CODE_TTL,
            max_attempts=ADMIN_CODE_MAX_ATTEMPTS,
            cooldown=ADMIN_CODE_RESEND_DELAY,
            enforce_cooldown=True,
        )
    except VerificationThrottleError as exc:
        return _admin_error(request, "password", str(exc), status=429)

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

    request.session[ADMIN_CODE_TOKEN_ID] = token.pk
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
    token_id = request.session.get(ADMIN_CODE_TOKEN_ID)
    if (
        not token_id
        or timezone.now().timestamp() >= password_verified_until
    ):
        _clear_admin_challenge(request)
        return redirect("accounts:admin_enter")

    token = VerificationToken.objects.filter(
        pk=token_id,
        user=request.user,
        action=VerificationToken.ACTION_ADMIN_MODE,
    ).first()
    if token is None or token.used_at is not None or token.invalidated_at is not None:
        _clear_admin_challenge(request)
        return redirect("accounts:admin_enter")

    if token.is_expired():
        token.invalidated_at = timezone.now()
        token.save(update_fields=["invalidated_at"])
        _clear_admin_challenge(request)
        return _admin_error(
            request,
            "password",
            "Your verification code expired. Enter your password to request a new one.",
        )

    if request.method == "GET":
        return render(request, "accounts/admin_mode.html", {"stage": "verify"})

    code = request.POST.get("code", "").strip()
    ok, reason, _ = verify_verification_token(
        user=request.user,
        action=VerificationToken.ACTION_ADMIN_MODE,
        raw_code=code,
        token_id=token_id,
    )
    if not ok:
        with transaction.atomic():
            log_activity(
                action="auth.verification_failed",
                entity="account",
                entity_id=request.user.pk,
                user=request.user,
                role=_admin_acting_role(request.user),
                details={
                    **collect_request_telemetry(request),
                    "action": VerificationToken.ACTION_ADMIN_MODE,
                    "reason": reason,
                },
            )
        if reason == "attempts_exceeded":
            _clear_admin_challenge(request)
            return _admin_error(
                request,
                "password",
                "Too many attempts. Enter your password to restart verification.",
            )
        if reason == "expired":
            _clear_admin_challenge(request)
            return _admin_error(
                request,
                "password",
                "Your verification code expired. Enter your password to request a new one.",
            )
        return _admin_error(
            request,
            "verify",
            "That code is incorrect. Check your email and try again.",
        )

    should_trust_browser = request.POST.get("trust_browser") == "on"
    _unlock_admin_mode(request, trusted_device=False)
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
    had_admin_session = (
        ADMIN_MODE_EXPIRES in request.session
        or ADMIN_LAST_ACTIVITY in request.session
        or get_active_admin_session(request, hydrate_from_session=False) is not None
    )
    with transaction.atomic():
        if had_admin_session:
            log_activity(
                action="admin_mode.exit",
                entity="account",
                entity_id=request.user.pk,
                user=request.user,
                role=_admin_acting_role(request.user),
                details={},
            )
        _clear_admin_auth(request)
    response = redirect("core:home")
    if (
        request.COOKIES.get(SHELL_PREF_COOKIE) == SHELL_DESKTOP
        and is_native_mobile_device(request)
    ):
        response.delete_cookie(SHELL_PREF_COOKIE, samesite="Lax")
    return response


@login_required
@require_http_methods(["GET"])
def admin_session_status(request):
    """Return authoritative backend AdminSession countdown without resetting expires_at."""
    admin_session = get_active_admin_session(request)
    if admin_session is None:
        resp = JsonResponse(
            {
                "active": False,
                "remaining_seconds": 0,
                "formatted": "00:00",
                "redirect_url": reverse("accounts:admin_enter"),
            }
        )
        resp["Cache-Control"] = "no-store"
        return resp

    now_dt = timezone.now()
    resp = JsonResponse(
        {
            "active": True,
            "remaining_seconds": admin_session.remaining_seconds(now_dt),
            "formatted": admin_session.format_remaining(now_dt),
            "expires_at": timezone.localtime(admin_session.expires_at).isoformat(),
            "server_now": timezone.localtime(now_dt).isoformat(),
        }
    )
    resp["Cache-Control"] = "no-store"
    return resp


@login_not_required
@require_POST
def accept_terms(request):
    if request.POST.get("action") == "accept":
        request.session["terms_accepted"] = True
        return redirect("accounts:register")
    request.session.pop("terms_accepted", None)
    return redirect("accounts:register")


PWD_RESET_CODE_HASH = "pwd_reset_code_hash"
PWD_RESET_CODE_EXPIRES = "pwd_reset_code_expires"
PWD_RESET_CODE_ATTEMPTS = "pwd_reset_code_attempts"
PWD_RESET_USER_ID = "pwd_reset_user_id"
PWD_RESET_VERIFIED_USER_ID = "pwd_reset_verified_user_id"
PWD_RESET_VERIFIED_EXPIRES = "pwd_reset_verified_expires"
PWD_RESET_TTL_SECONDS = 10 * 60
PWD_RESET_MAX_ATTEMPTS = 5


def _clear_pwd_reset_session(request):
    for key in (
        PWD_RESET_CODE_HASH,
        PWD_RESET_CODE_EXPIRES,
        PWD_RESET_CODE_ATTEMPTS,
        PWD_RESET_TOKEN_ID,
        PWD_RESET_USER_ID,
        PWD_RESET_VERIFIED_USER_ID,
        PWD_RESET_VERIFIED_EXPIRES,
    ):
        request.session.pop(key, None)


@login_not_required
@require_http_methods(["GET", "POST"])
def password_reset_request(request):
    turnstile_site_key = getattr(settings, "TURNSTILE_SITE_KEY", "")
    if request.method == "GET":
        return render(
            request,
            "accounts/password_reset_request.html",
            {"turnstile_site_key": turnstile_site_key},
        )

    email = request.POST.get("email", "").strip().lower()
    bot_check = verify_bot_challenge(request)
    if not bot_check.ok:
        if bot_check.reason == "honeypot":
            request.session[PWD_RESET_USER_ID] = None
            request.session[PWD_RESET_TOKEN_ID] = None
            request.session[PWD_RESET_CODE_EXPIRES] = (
                timezone.now().timestamp() + PWD_RESET_TTL_SECONDS
            )
            return redirect("accounts:verify")
        return render(
            request,
            "accounts/password_reset_request.html",
            {
                "error": "Please complete the verification challenge and try again.",
                "email": email,
                "turnstile_site_key": turnstile_site_key,
            },
            status=400,
        )

    if not email:
        return render(
            request,
            "accounts/password_reset_request.html",
            {
                "error": "Enter your email address.",
                "email": email,
                "turnstile_site_key": turnstile_site_key,
            },
        )

    # Soft burst telemetry only — never hard-block shared networks (CGNAT/Wi-Fi).
    record_burst_telemetry(
        "pwd_reset:ip",
        get_client_ip(request),
        window_seconds=PWD_RESET_EMAIL_WINDOW_SECONDS,
        threshold=SIGNUP_BURST_THRESHOLD,
    )
    budget_ok, _budget_reason = check_email_send_budget(
        "pwd_reset:email",
        email,
        max_per_email=PWD_RESET_EMAIL_MAX_ATTEMPTS,
        email_window_seconds=PWD_RESET_EMAIL_WINDOW_SECONDS,
    )
    if not budget_ok:
        return render(
            request,
            "accounts/password_reset_request.html",
            {
                "error": "Too many password reset requests. Please try again later.",
                "email": email,
                "turnstile_site_key": turnstile_site_key,
            },
            status=429,
        )

    user = User.objects.filter(
        email=email, is_active=True, account_status=User.STATUS_ACTIVE
    ).first()
    if user is not None:
        try:
            token, code = issue_verification_token(
                user=user,
                action=VerificationToken.ACTION_PASSWORD_RESET,
                request=request,
                ttl=TOKEN_TTL,
                max_attempts=PWD_RESET_MAX_ATTEMPTS,
                enforce_cooldown=True,
            )
        except VerificationThrottleError as exc:
            return render(
                request,
                "accounts/password_reset_request.html",
                {
                    "error": str(exc),
                    "email": email,
                    "turnstile_site_key": turnstile_site_key,
                },
                status=429,
            )
        try:
            send_mail(
                "Your SnapBox password reset code",
                f"Your password reset verification code is {code}. It expires in 10 minutes.",
                settings.DEFAULT_FROM_EMAIL,
                [user.email],
                fail_silently=False,
            )
        except (OSError, SMTPException):
            logger.exception("Could not send password reset verification email")
            return render(
                request,
                "accounts/password_reset_request.html",
                {
                    "error": "We could not send your verification email. Please try again later.",
                    "email": email,
                    "turnstile_site_key": turnstile_site_key,
                },
                status=503,
            )
        request.session[PWD_RESET_USER_ID] = user.pk
        request.session[PWD_RESET_TOKEN_ID] = token.pk
    else:
        request.session[PWD_RESET_USER_ID] = None
        request.session[PWD_RESET_TOKEN_ID] = None

    request.session[PWD_RESET_CODE_EXPIRES] = (
        timezone.now().timestamp() + PWD_RESET_TTL_SECONDS
    )
    request.session.pop(PWD_RESET_VERIFIED_USER_ID, None)
    request.session.pop(PWD_RESET_VERIFIED_EXPIRES, None)
    return redirect("accounts:verify")


@login_not_required
@require_http_methods(["GET", "POST"])
def password_reset_verify(request):
    if timezone.now().timestamp() >= request.session.get(PWD_RESET_CODE_EXPIRES, 0):
        _clear_pwd_reset_session(request)
        return redirect("accounts:password_reset")

    if request.method == "GET":
        return render(request, "accounts/verify_code.html")

    code = request.POST.get("code", "").strip()
    if not code:
        code = "".join(request.POST.get(f"digit{i}", "").strip() for i in range(1, 7))

    user_id = request.session.get(PWD_RESET_USER_ID)
    token_id = request.session.get(PWD_RESET_TOKEN_ID)
    user = (
        User.objects.filter(
            pk=user_id, is_active=True, account_status=User.STATUS_ACTIVE
        ).first()
        if user_id
        else None
    )
    if user is None or not token_id:
        return render(
            request,
            "accounts/verify_code.html",
            {"error": "That verification code is incorrect. Please try again."},
        )

    ok, reason, _ = verify_verification_token(
        user=user,
        action=VerificationToken.ACTION_PASSWORD_RESET,
        raw_code=code,
        token_id=token_id,
    )
    if not ok:
        with transaction.atomic():
            log_activity(
                action="auth.verification_failed",
                entity="account",
                entity_id=user.pk,
                user=user,
                role=None,
                details={
                    **collect_request_telemetry(request),
                    "action": VerificationToken.ACTION_PASSWORD_RESET,
                    "reason": reason,
                },
            )
        if reason == "attempts_exceeded":
            _clear_pwd_reset_session(request)
            return render(
                request,
                "accounts/password_reset_request.html",
                {
                    "error": "Too many incorrect attempts. Request a new code.",
                    "turnstile_site_key": getattr(settings, "TURNSTILE_SITE_KEY", ""),
                },
            )
        if reason == "expired":
            _clear_pwd_reset_session(request)
            return render(
                request,
                "accounts/password_reset_request.html",
                {
                    "error": "Your verification code expired. Request a new code.",
                    "turnstile_site_key": getattr(settings, "TURNSTILE_SITE_KEY", ""),
                },
            )
        return render(
            request,
            "accounts/verify_code.html",
            {"error": "That verification code is incorrect. Please try again."},
        )

    request.session[PWD_RESET_VERIFIED_USER_ID] = user_id
    request.session[PWD_RESET_VERIFIED_EXPIRES] = (
        timezone.now().timestamp() + PWD_RESET_TTL_SECONDS
    )
    for key in (
        PWD_RESET_CODE_HASH,
        PWD_RESET_CODE_EXPIRES,
        PWD_RESET_CODE_ATTEMPTS,
        PWD_RESET_TOKEN_ID,
        PWD_RESET_USER_ID,
    ):
        request.session.pop(key, None)
    return redirect("accounts:password_reset_confirm")


@login_not_required
@require_http_methods(["GET", "POST"])
def password_reset_confirm(request):
    user_id = request.session.get(PWD_RESET_VERIFIED_USER_ID)
    expires = request.session.get(PWD_RESET_VERIFIED_EXPIRES, 0)
    if not user_id or timezone.now().timestamp() >= expires:
        _clear_pwd_reset_session(request)
        return redirect("accounts:password_reset")

    user = User.objects.filter(
        pk=user_id, is_active=True, account_status=User.STATUS_ACTIVE
    ).first()
    if user is None:
        _clear_pwd_reset_session(request)
        return redirect("accounts:password_reset")

    if request.method == "GET":
        return render(
            request,
            "accounts/reset_password.html",
            {"form": SnapBoxSetPasswordForm(user)},
        )

    form = SnapBoxSetPasswordForm(user, request.POST)
    if not form.is_valid():
        error_messages = []
        for field_errors in form.errors.values():
            error_messages.extend(field_errors)
        return render(
            request,
            "accounts/reset_password.html",
            {"form": form, "error": " ".join(error_messages)},
        )

    with transaction.atomic():
        form.save()
        UserSession.objects.filter(user=user).delete()
        end_admin_session(user=user)
        log_activity(
            action="auth.password_reset",
            entity="account",
            entity_id=user.pk,
            user=user,
            role=None,
            details={},
        )
    _clear_pwd_reset_session(request)
    return redirect("accounts:success")


@login_not_required
@require_http_methods(["GET"])
def password_reset_success(request):
    return render(
        request,
        "accounts/success.html",
        {
            "title": "Password Updated",
            "message": "Your password has been reset. You can now log in with your new password.",
        },
    )


MAX_AVATAR_BYTES = 5 * 1024 * 1024
ALLOWED_AVATAR_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_AVATAR_FORMATS = {"JPEG", "PNG", "WEBP"}


def _validate_uploaded_photo(uploaded_file):
    if getattr(uploaded_file, "size", 0) > MAX_AVATAR_BYTES:
        raise ValidationError("Photo must be 5 MB or smaller.")
    ext = Path(getattr(uploaded_file, "name", "") or "").suffix.lower()
    if ext not in ALLOWED_AVATAR_EXTENSIONS:
        raise ValidationError("Upload a JPG, PNG, or WebP image.")
    try:
        uploaded_file.seek(0)
        with Image.open(uploaded_file) as img:
            img_format = (img.format or "").upper()
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError):
        raise ValidationError("Upload a valid JPG, PNG, or WebP image.")
    finally:
        try:
            uploaded_file.seek(0)
        except (OSError, ValueError):
            pass
    if img_format not in ALLOWED_AVATAR_FORMATS:
        raise ValidationError("Upload a valid JPG, PNG, or WebP image.")
    return uploaded_file


def _delete_stored_file_safe(storage, name):
    if storage and name and storage.exists(name):
        storage.delete(name)


def _apply_avatar_update(user, request):
    """Validate and apply avatar upload/removal on user. Returns (changed, error_msg)."""
    uploaded_avatar = request.FILES.get("avatar") or request.FILES.get("photo")
    remove_avatar = (
        request.POST.get("remove_avatar") == "1"
        or request.POST.get("remove_photo") == "1"
    )
    if uploaded_avatar:
        try:
            _validate_uploaded_photo(uploaded_avatar)
        except ValidationError as exc:
            return False, exc.messages[0], None, None
        old_name = user.avatar.name if user.avatar else ""
        old_storage = user.avatar.storage if old_name else None
        user.avatar = uploaded_avatar
        return True, "", old_name, old_storage
    if remove_avatar and user.avatar:
        old_name = user.avatar.name
        old_storage = user.avatar.storage
        user.avatar = ""
        return True, "", old_name, old_storage
    return False, "", None, None


@login_required
@require_safe
def user_avatar(request, user_id):
    target = get_object_or_404(User, pk=user_id)
    if not target.avatar or not target.avatar.storage.exists(target.avatar.name):
        raise Http404("Avatar not found")
    guessed, _ = mimetypes.guess_type(target.avatar.name)
    content_type = (
        guessed if guessed and guessed.startswith("image/") else "application/octet-stream"
    )
    response = FileResponse(target.avatar.open("rb"), content_type=content_type)
    response["Cache-Control"] = "private, max-age=300"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = "inline"
    return response


@login_required
@require_http_methods(["GET", "POST"])
def profile_view(request):
    if request.method == "POST":
        form = ProfileUpdateForm(request.POST, instance=request.user)
        if form.is_valid():
            avatar_changed, avatar_error, old_name, old_storage = _apply_avatar_update(
                request.user, request
            )
            if avatar_error:
                messages.error(request, avatar_error)
                return redirect("core:menu")
            with transaction.atomic():
                form.save()
                fields = list(form.changed_data)
                if avatar_changed:
                    fields.append("avatar")
                    if old_name and old_name != (request.user.avatar.name or ""):
                        transaction.on_commit(
                            lambda name=old_name, storage=old_storage: _delete_stored_file_safe(
                                storage, name
                            )
                        )
                log_activity(
                    action="account.profile.update",
                    entity="account",
                    entity_id=request.user.pk,
                    user=request.user,
                    role=None,
                    details={"fields": fields} if fields else {},
                )
            messages.success(request, "Profile updated.")
        else:
            for field_errors in form.errors.values():
                for err in field_errors:
                    messages.error(request, err)
    return redirect("core:menu")


@login_required
@require_http_methods(["GET", "POST"])
def security_view(request):
    form = SnapBoxPasswordChangeForm(request.user)
    if request.method == "POST":
        action = request.POST.get("action", "change_password")
        if action == "revoke_sessions":
            with transaction.atomic():
                request.user.session_version = uuid.uuid4()
                request.user.save(update_fields=["session_version"])
                UserSession.objects.filter(user=request.user).exclude(
                    session_version=request.user.session_version
                ).delete()
                current_sk = getattr(request.session, "session_key", None)
                other_admin_qs = AdminSession.objects.filter(
                    user=request.user, is_active=True
                )
                if current_sk:
                    other_admin_qs = other_admin_qs.exclude(session_key=current_sk)
                    AdminSession.objects.filter(
                        user=request.user,
                        session_key=current_sk,
                        is_active=True,
                        ended_at__isnull=True,
                    ).update(session_version=request.user.session_version)
                other_admin_qs.update(is_active=False, ended_at=timezone.now())
                update_session_auth_hash(request, request.user)
                track_user_session(request, request.user)
                log_activity(
                    action="account.sessions.revoke",
                    entity="account",
                    entity_id=request.user.pk,
                    user=request.user,
                    role=None,
                    details={},
                )
            messages.success(request, "All other sessions have been signed out.")
            return redirect("accounts:security")

        form = SnapBoxPasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            with transaction.atomic():
                user = form.save()
                UserSession.objects.filter(user=user).exclude(
                    session_version=user.session_version
                ).delete()
                end_admin_session(request, user=user)
                update_session_auth_hash(request, user)
                track_user_session(request, user)
                log_activity(
                    action="auth.password_change",
                    entity="account",
                    entity_id=user.pk,
                    user=user,
                    role=None,
                    details={},
                )
            messages.success(request, "Your password has been changed.")
            return redirect("accounts:security")

    return render(request, "accounts/security.html", {"form": form, "active_nav": "menu"})


@login_required
@require_POST
def profile_update(request):
    user = request.user
    has_name_field = (
        "full_name" in request.POST
        or "first_name" in request.POST
        or "last_name" in request.POST
    )
    full_name = request.POST.get("full_name", "").strip()
    if full_name:
        parts = full_name.split(None, 1)
        first_name = parts[0][:50]
        last_name = (parts[1] if len(parts) > 1 else user.last_name or parts[0])[:50]
    elif has_name_field:
        first_name = request.POST.get("first_name", "").strip()[:50]
        last_name = request.POST.get("last_name", "").strip()[:50]
    else:
        first_name = user.first_name
        last_name = user.last_name

    referer = request.META.get("HTTP_REFERER", "")
    redirect_target = (
        referer
        if referer
        and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
        else reverse("core:home")
    )

    if not (first_name and last_name):
        messages.error(request, "Please provide both first and last name.")
        return redirect(redirect_target)

    avatar_changed, avatar_error, old_name, old_storage = _apply_avatar_update(user, request)
    if avatar_error:
        messages.error(request, avatar_error)
        return redirect(redirect_target)

    update_fields = ["first_name", "last_name"]
    if avatar_changed:
        update_fields.append("avatar")

    with transaction.atomic():
        user.first_name = first_name
        user.last_name = last_name
        user.save(update_fields=update_fields)
        if avatar_changed and old_name and old_name != (user.avatar.name or ""):
            transaction.on_commit(
                lambda name=old_name, storage=old_storage: _delete_stored_file_safe(
                    storage, name
                )
            )
        log_activity(
            action="account.profile.update",
            entity="account",
            entity_id=user.pk,
            user=user,
            role=_admin_acting_role(user),
            details={"fields": update_fields},
        )
    messages.success(request, "Profile updated.")
    return redirect(redirect_target)

import hashlib
import logging
import re
import secrets
import uuid
from smtplib import SMTPException

from django.conf import settings
from django.contrib.auth import password_validation, update_session_auth_hash
from django.contrib.auth.decorators import login_not_required, login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.hashers import check_password, make_password
from django.contrib import messages
from django.contrib.auth.views import LoginView, LogoutView
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.forms.utils import ErrorDict
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.http import require_POST, require_http_methods
from django.views.generic import CreateView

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
from .forms import EmailLoginForm, ProfileUpdateForm, RegisterForm
from .models import Role, User, UserSession
from .signals import track_user_session
from .rate_limit import (
    LOGIN_IP_MAX_ATTEMPTS,
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_ATTEMPTS,
    PWD_RESET_EMAIL_MAX_ATTEMPTS,
    PWD_RESET_EMAIL_WINDOW_SECONDS,
    PWD_RESET_IP_MAX_ATTEMPTS,
    PWD_RESET_IP_WINDOW_SECONDS,
    REGISTER_MAX_ATTEMPTS,
    REGISTER_WINDOW_SECONDS,
    get_client_ip,
    is_rate_limited,
    record_attempt,
    reset_attempts,
)

logger = logging.getLogger(__name__)


def _admin_acting_role(user):
    roles = user._role_cache()
    for role in roles:
        if role.name == Role.SUPER_ADMIN:
            return role
    for role in roles:
        if role.is_admin:
            return role
    return None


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
            form = _unbound_form_with_error(
                self.get_form_class(),
                "Too many failed login attempts. Please wait 15 minutes before trying again.",
                request=request,
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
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
        if ip_count >= LOGIN_IP_MAX_ATTEMPTS or email_count >= LOGIN_MAX_ATTEMPTS:
            if form.errors:
                form.errors.pop("__all__", None)
            form.add_error(
                None,
                "Too many failed login attempts. Please wait 15 minutes before trying again.",
            )
            if email:
                target = User.objects.filter(email=email).first()
                if target is not None:
                    log_activity(
                        action="auth.login_failed",
                        entity="account",
                        entity_id=target.pk,
                        user=target,
                        role=None,
                        details={"ip_hash": hashlib.sha256(ip.encode("utf-8")).hexdigest()[:16]},
                    )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        if email:
            target = User.objects.filter(email=email).first()
            if target is not None:
                log_activity(
                    action="auth.login_failed",
                    entity="account",
                    entity_id=target.pk,
                    user=target,
                    role=None,
                    details={"ip_hash": hashlib.sha256(ip.encode("utf-8")).hexdigest()[:16]},
                )
        return super().form_invalid(form)

    def form_valid(self, form):
        user = form.get_user()
        if getattr(user, "email", None):
            reset_attempts("login:email", user.email.strip().lower())
        response = super().form_valid(form)
        log_activity(
            action="auth.login",
            entity="account",
            entity_id=user.pk,
            user=user,
            role=None,
            details={},
        )
        return response


class SnapBoxLogoutView(LogoutView):
    def post(self, request, *args, **kwargs):
        user = request.user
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
        return response


@method_decorator(login_not_required, name="dispatch")
class SnapBoxRegisterView(CreateView):
    template_name = "accounts/register.html"
    form_class = RegisterForm
    success_url = reverse_lazy("accounts:login")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if (
            self.request.method == "POST"
            and "terms" not in self.request.POST
            and self.request.session.get("terms_accepted")
        ):
            data = self.request.POST.copy()
            data["terms"] = "on"
            kwargs["data"] = data
        return kwargs

    def post(self, request, *args, **kwargs):
        ip = get_client_ip(request)
        if is_rate_limited("register:ip", ip, max_attempts=REGISTER_MAX_ATTEMPTS):
            self.object = None
            form = _unbound_form_with_error(
                self.get_form_class(),
                "Too many registration attempts. Please try again later.",
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        record_attempt(
            "register:ip",
            ip,
            window_seconds=REGISTER_WINDOW_SECONDS,
            max_attempts=REGISTER_MAX_ATTEMPTS,
        )
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        email = form.cleaned_data["email"]
        if User.objects.filter(email=email).exists():
            make_password(form.cleaned_data["password1"])
            self.object = None
        else:
            try:
                with transaction.atomic():
                    self.object = form.save()
            except IntegrityError:
                self.object = None
        self.request.session.pop("terms_accepted", None)
        messages.success(
            self.request,
            "Your account request was submitted. An administrator must approve it before you can sign in.",
        )
        return redirect(self.success_url)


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


def _unlock_admin_mode(request):
    start_admin_session(request, request.user)
    _clear_admin_challenge(request)
    log_activity(
        action="admin_mode.enter",
        entity="account",
        entity_id=request.user.pk,
        user=request.user,
        role=_admin_acting_role(request.user),
        details={},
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
        return _admin_error(
            request,
            "password",
            "Too many failed password attempts. Please wait 15 minutes before trying again.",
            status=429,
        )

    if not request.user.check_password(request.POST.get("password", "")):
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
        if (
            user_count >= ADMIN_PASSWORD_MAX_ATTEMPTS
            or ip_count >= ADMIN_PASSWORD_IP_MAX_ATTEMPTS
        ):
            return _admin_error(
                request,
                "password",
                "Too many failed password attempts. Please wait 15 minutes before trying again.",
                status=429,
            )
        return _admin_error(request, "password", "The password is incorrect.")

    reset_attempts("admin_pwd:user", user_key)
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
    if (
        ADMIN_MODE_EXPIRES in request.session
        or ADMIN_LAST_ACTIVITY in request.session
        or get_active_admin_session(request, hydrate_from_session=False) is not None
    ):
        log_activity(
            action="admin_mode.exit",
            entity="account",
            entity_id=request.user.pk,
            user=request.user,
            role=_admin_acting_role(request.user),
            details={},
        )
    _clear_admin_auth(request)
    return redirect("core:home")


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
    return redirect("accounts:terms")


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
        PWD_RESET_USER_ID,
        PWD_RESET_VERIFIED_USER_ID,
        PWD_RESET_VERIFIED_EXPIRES,
    ):
        request.session.pop(key, None)


@login_not_required
@require_http_methods(["GET", "POST"])
def password_reset_request(request):
    if request.method == "GET":
        return render(request, "accounts/password_reset_request.html")

    ip = get_client_ip(request)
    email = request.POST.get("email", "").strip().lower()
    if is_rate_limited("pwd_reset:ip", ip, max_attempts=PWD_RESET_IP_MAX_ATTEMPTS) or (
        email and is_rate_limited("pwd_reset:email", email, max_attempts=PWD_RESET_EMAIL_MAX_ATTEMPTS)
    ):
        return render(
            request,
            "accounts/password_reset_request.html",
            {"error": "Too many password reset requests. Please try again later.", "email": email},
            status=429,
        )

    if not email:
        return render(
            request,
            "accounts/password_reset_request.html",
            {"error": "Enter your email address.", "email": email},
        )

    record_attempt(
        "pwd_reset:ip",
        ip,
        window_seconds=PWD_RESET_IP_WINDOW_SECONDS,
        max_attempts=PWD_RESET_IP_MAX_ATTEMPTS,
    )
    record_attempt(
        "pwd_reset:email",
        email,
        window_seconds=PWD_RESET_EMAIL_WINDOW_SECONDS,
        max_attempts=PWD_RESET_EMAIL_MAX_ATTEMPTS,
    )

    user = User.objects.filter(
        email=email, is_active=True, account_status=User.STATUS_ACTIVE
    ).first()
    code = f"{secrets.randbelow(1_000_000):06d}"
    if user is not None:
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
                {"error": "We could not send your verification email. Please try again later.", "email": email},
                status=503,
            )
        request.session[PWD_RESET_USER_ID] = user.pk
    else:
        request.session[PWD_RESET_USER_ID] = None

    request.session[PWD_RESET_CODE_HASH] = make_password(code)
    request.session[PWD_RESET_CODE_EXPIRES] = timezone.now().timestamp() + PWD_RESET_TTL_SECONDS
    request.session[PWD_RESET_CODE_ATTEMPTS] = 0
    request.session.pop(PWD_RESET_VERIFIED_USER_ID, None)
    request.session.pop(PWD_RESET_VERIFIED_EXPIRES, None)
    return redirect("accounts:verify")


@login_not_required
@require_http_methods(["GET", "POST"])
def password_reset_verify(request):
    if (
        PWD_RESET_CODE_HASH not in request.session
        or timezone.now().timestamp() >= request.session.get(PWD_RESET_CODE_EXPIRES, 0)
    ):
        _clear_pwd_reset_session(request)
        return redirect("accounts:password_reset")

    if request.method == "GET":
        return render(request, "accounts/verify_code.html")

    code = request.POST.get("code", "").strip()
    if not code:
        code = "".join(request.POST.get(f"digit{i}", "").strip() for i in range(1, 7))

    attempts = request.session.get(PWD_RESET_CODE_ATTEMPTS, 0)
    if attempts >= PWD_RESET_MAX_ATTEMPTS:
        _clear_pwd_reset_session(request)
        return render(
            request,
            "accounts/password_reset_request.html",
            {"error": "Too many incorrect attempts. Request a new code."},
        )

    user_id = request.session.get(PWD_RESET_USER_ID)
    if (
        not re.fullmatch(r"\d{6}", code)
        or not check_password(code, request.session[PWD_RESET_CODE_HASH])
        or user_id is None
    ):
        request.session[PWD_RESET_CODE_ATTEMPTS] = attempts + 1
        if attempts + 1 >= PWD_RESET_MAX_ATTEMPTS:
            _clear_pwd_reset_session(request)
            return render(
                request,
                "accounts/password_reset_request.html",
                {"error": "Too many incorrect attempts. Request a new code."},
            )
        return render(
            request,
            "accounts/verify_code.html",
            {"error": "That verification code is incorrect. Please try again."},
        )

    request.session[PWD_RESET_VERIFIED_USER_ID] = user_id
    request.session[PWD_RESET_VERIFIED_EXPIRES] = timezone.now().timestamp() + PWD_RESET_TTL_SECONDS
    for key in (PWD_RESET_CODE_HASH, PWD_RESET_CODE_EXPIRES, PWD_RESET_CODE_ATTEMPTS, PWD_RESET_USER_ID):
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
        return render(request, "accounts/reset_password.html")

    p1 = request.POST.get("new_password1", "")
    p2 = request.POST.get("new_password2", "")
    if not p1 or p1 != p2:
        return render(
            request,
            "accounts/reset_password.html",
            {"error": "Passwords must match and cannot be empty."},
        )
    try:
        password_validation.validate_password(p1, user)
    except ValidationError as exc:
        return render(
            request,
            "accounts/reset_password.html",
            {"error": " ".join(exc.messages)},
        )

    with transaction.atomic():
        user.set_password(p1)
        user.session_version = uuid.uuid4()
        user.save(update_fields=["password", "session_version"])
        UserSession.objects.filter(user=user).delete()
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


@login_required
@require_http_methods(["GET", "POST"])
def profile_view(request):
    if request.method == "POST":
        form = ProfileUpdateForm(request.POST, instance=request.user)
        if form.is_valid():
            with transaction.atomic():
                form.save()
                log_activity(
                    action="account.profile.update",
                    entity="account",
                    entity_id=request.user.pk,
                    user=request.user,
                    role=None,
                    details={},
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
    form = PasswordChangeForm(request.user)
    if request.method == "POST":
        action = request.POST.get("action", "change_password")
        if action == "revoke_sessions":
            with transaction.atomic():
                request.user.session_version = uuid.uuid4()
                request.user.save(update_fields=["session_version"])
                UserSession.objects.filter(user=request.user).exclude(
                    session_version=request.user.session_version
                ).delete()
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

        form = PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            with transaction.atomic():
                user = form.save()
                user.session_version = uuid.uuid4()
                user.save(update_fields=["session_version"])
                UserSession.objects.filter(user=user).exclude(
                    session_version=user.session_version
                ).delete()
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
    full_name = request.POST.get("full_name", "").strip()
    if full_name:
        parts = full_name.split(None, 1)
        first_name = parts[0][:50]
        last_name = (parts[1] if len(parts) > 1 else user.last_name or parts[0])[:50]
    else:
        first_name = request.POST.get("first_name", "").strip()[:50]
        last_name = request.POST.get("last_name", "").strip()[:50]

    if first_name and last_name:
        with transaction.atomic():
            user.first_name = first_name
            user.last_name = last_name
            user.save(update_fields=["first_name", "last_name"])
            log_activity(
                action="account.profile.update",
                entity="account",
                entity_id=user.pk,
                user=user,
                role=_admin_acting_role(user),
                details={"fields": ["first_name", "last_name"]},
            )
        messages.success(request, "Profile updated.")
    else:
        messages.error(request, "Please provide both first and last name.")

    referer = request.META.get("HTTP_REFERER", "")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(referer)
    return redirect(reverse("core:home"))

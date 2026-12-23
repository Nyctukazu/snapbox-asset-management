from functools import wraps
import hashlib

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.forms.utils import ErrorDict
from django.template.response import TemplateResponse

from accounts.decorators import admin_mode_required
from accounts.forms import SnapBoxDjangoAdminLoginForm
from accounts.models import User
from accounts.rate_limit import (
    LOGIN_IP_MAX_ATTEMPTS,
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_ATTEMPTS,
    get_client_ip,
    is_rate_limited,
    record_attempt,
    reset_attempts,
)
from accounts.validators import is_password_policy_compliant
from integrity.services import log_activity


class ReadOnlyAdminMixin:
    """Prevent Django Admin mutations that would bypass OCC and ActivityLog."""

    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


def _ip_hash(ip):
    return hashlib.sha256((ip or "unknown").encode("utf-8")).hexdigest()[:16]


def _superadmin_admin_mode_required(view):
    @admin_mode_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        # Enforce account status before role evaluation.
        if not request.user.is_account_active:
            raise PermissionDenied("Your account is not active.")
        if not request.user.is_superadmin:
            raise PermissionDenied("Super Admin access is required.")
        return view(request, *args, **kwargs)

    return wrapped


def _wrap_admin_login(login_view):
    @wraps(login_view)
    def wrapped(request, extra_context=None):
        if request.method == "POST":
            ip = get_client_ip(request)
            email = request.POST.get("username", "").strip().lower()
            if is_rate_limited("login:ip", ip, max_attempts=LOGIN_IP_MAX_ATTEMPTS) or (
                email and is_rate_limited("login:email", email, max_attempts=LOGIN_MAX_ATTEMPTS)
            ):
                target = User.objects.filter(email=email).first() if email else None
                if target is not None:
                    with transaction.atomic():
                        log_activity(
                            action="auth.admin_login_lockout",
                            entity="account",
                            entity_id=target.pk,
                            user=target,
                            role=None,
                            details={"ip_hash": _ip_hash(ip), "reason": "rate_limited"},
                        )
                form = SnapBoxDjangoAdminLoginForm(request)
                form._errors = ErrorDict(
                    {
                        "__all__": form.error_class(
                            [
                                "Too many sign-in attempts. Please wait a few minutes and try again."
                            ]
                        )
                    }
                )
                context = {
                    **admin.site.each_context(request),
                    "title": "Log in",
                    "app_path": request.get_full_path(),
                    "form": form,
                    **(extra_context or {}),
                }
                return TemplateResponse(
                    request,
                    admin.site.login_template or "admin/login.html",
                    context,
                    status=429,
                )

            raw_password = request.POST.get("password", "")
            response = login_view(request, extra_context=extra_context)
            target = User.objects.filter(email=email).first() if email else None
            if response.status_code in (301, 302):
                authed = target if target is not None else request.user
                if email:
                    reset_attempts("login:email", email)
                with transaction.atomic():
                    flagged = False
                    if (
                        getattr(authed, "pk", None)
                        and raw_password
                        and not is_password_policy_compliant(raw_password, user=authed)
                    ):
                        flagged = True
                        if not authed.password_rotation_required:
                            authed.password_rotation_required = True
                            authed.save(update_fields=["password_rotation_required"])
                        log_activity(
                            action="auth.legacy_password_detected",
                            entity="account",
                            entity_id=authed.pk,
                            user=authed,
                            role=None,
                            details={"source": "django_admin_login"},
                        )
                        messages.warning(
                            request,
                            "Your password does not meet our current security policy. Please update it in Security settings.",
                        )
                    if getattr(authed, "pk", None):
                        log_activity(
                            action="auth.admin_login",
                            entity="account",
                            entity_id=authed.pk,
                            user=authed,
                            role=None,
                            details={
                                "ip_hash": _ip_hash(ip),
                                "legacy_password_flagged": flagged,
                            },
                        )
                return response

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
            if target is not None:
                with transaction.atomic():
                    log_activity(
                        action="auth.admin_login_failed",
                        entity="account",
                        entity_id=target.pk,
                        user=target,
                        role=None,
                        details={"ip_hash": _ip_hash(ip)},
                    )
                    if locked_out:
                        log_activity(
                            action="auth.admin_login_lockout",
                            entity="account",
                            entity_id=target.pk,
                            user=target,
                            role=None,
                            details={"ip_hash": _ip_hash(ip)},
                        )
            if locked_out:
                response.status_code = 429
            return response

        return login_view(request, extra_context=extra_context)

    return _superadmin_admin_mode_required(wrapped)


def protect_admin_site(site=admin.site):
    """Require verified Admin Mode + Super Admin for every Django Admin route."""
    if getattr(site, "_snapbox_protected", False):
        return site

    original_admin_view = site.admin_view

    def guarded_admin_view(view, cacheable=False):
        return _superadmin_admin_mode_required(
            original_admin_view(view, cacheable=cacheable)
        )

    site.admin_view = guarded_admin_view
    site.login_form = SnapBoxDjangoAdminLoginForm
    site.login = _wrap_admin_login(site.login)
    site._snapbox_protected = True
    return site

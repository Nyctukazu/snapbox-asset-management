import hashlib
import uuid

from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import escape

from integrity.services import log_activity

from .admin_mode import end_admin_session
from .forms import (
    AdminUserChangeForm,
    AdminUserCreationForm,
    SnapBoxAdminPasswordChangeForm,
)
from .models import Role, User, UserSession
from .telemetry import collect_request_telemetry


def _acting_admin_role(user):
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


@admin.register(User)
class SnapBoxUserAdmin(BaseUserAdmin):
    form = AdminUserChangeForm
    add_form = AdminUserCreationForm
    change_password_form = SnapBoxAdminPasswordChangeForm

    list_display = (
        "email",
        "first_name",
        "last_name",
        "account_status",
        "email_verified",
        "is_active",
        "password_rotation_required",
    )
    list_filter = (
        "account_status",
        "email_verified",
        "is_active",
        "is_viewer_only",
        "password_rotation_required",
    )
    search_fields = ("email", "first_name", "last_name")
    ordering = ("email",)
    filter_horizontal = ()
    readonly_fields = ("last_login", "created_at", "session_version")

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name")}),
        (
            "Account status",
            {
                "fields": (
                    "account_status",
                    "email_verified",
                    "email_verified_at",
                    "is_active",
                    "is_viewer_only",
                    "password_rotation_required",
                    "ban_reason",
                )
            },
        ),
        ("Metadata", {"fields": ("last_login", "created_at", "session_version")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "first_name",
                    "last_name",
                    "account_status",
                    "is_active",
                    "is_viewer_only",
                    "password1",
                    "password2",
                ),
            },
        ),
    )

    def save_model(self, request, obj, form, change):
        with transaction.atomic():
            if not change:
                super().save_model(request, obj, form, change)
                log_activity(
                    action="auth.admin_password_set",
                    entity="account",
                    entity_id=obj.pk,
                    user=request.user,
                    role=_acting_admin_role(request.user),
                    details={"source": "django_admin", **collect_request_telemetry(request)},
                )
                return

            prev = User.objects.filter(pk=obj.pk).first()
            if obj.account_status == User.STATUS_BANNED:
                obj.is_active = False
                obj.session_version = uuid.uuid4()
                super().save_model(request, obj, form, change)
                UserSession.objects.filter(user=obj).delete()
                end_admin_session(user=obj)
                if prev is None or prev.account_status != User.STATUS_BANNED:
                    reason_hash = hashlib.sha256(
                        (obj.ban_reason or "").encode("utf-8")
                    ).hexdigest()[:16]
                    log_activity(
                        action="account.ban",
                        entity="account",
                        entity_id=obj.pk,
                        user=request.user,
                        role=_acting_admin_role(request.user),
                        details={
                            "source": "django_admin",
                            "reason_hash": reason_hash,
                            **collect_request_telemetry(request),
                        },
                    )
            elif obj.account_status in (User.STATUS_INACTIVE, User.STATUS_PENDING):
                obj.is_active = False
                obj.session_version = uuid.uuid4()
                super().save_model(request, obj, form, change)
                UserSession.objects.filter(user=obj).delete()
                end_admin_session(user=obj)
            else:
                super().save_model(request, obj, form, change)

    def user_change_password(self, request, id, form_url=""):
        user = self.get_object(request, unquote(id))
        if not self.has_change_permission(request, user):
            raise PermissionDenied
        if user is None:
            raise Http404(f"User object with primary key {escape(id)} does not exist.")

        if request.method == "POST":
            form = self.change_password_form(user, request.POST)
            if form.is_valid():
                with transaction.atomic():
                    form.save()
                    UserSession.objects.filter(user=user).delete()
                    end_admin_session(
                        request if request.user.pk == user.pk else None,
                        user=user,
                    )
                    log_activity(
                        action="auth.admin_password_reset",
                        entity="account",
                        entity_id=user.pk,
                        user=request.user,
                        role=_acting_admin_role(request.user),
                        details={"source": "django_admin", **collect_request_telemetry(request)},
                    )
                if request.user.pk == user.pk:
                    update_session_auth_hash(request, user)
                change_message = self.construct_change_message(request, form, None)
                self.log_change(request, user, change_message)
                messages.success(request, "Password changed successfully.")
                return HttpResponseRedirect(
                    reverse(
                        f"{self.admin_site.name}:{user._meta.app_label}_{user._meta.model_name}_change",
                        args=(user.pk,),
                    )
                )
        else:
            form = self.change_password_form(user)

        fieldsets = [(None, {"fields": list(form.base_fields)})]
        admin_form = admin.helpers.AdminForm(form, fieldsets, {})
        context = {
            "title": f"Change password: {escape(user.get_username())}",
            "adminForm": admin_form,
            "form_url": form_url,
            "form": form,
            "is_popup": (admin.options.IS_POPUP_VAR in request.POST or admin.options.IS_POPUP_VAR in request.GET),
            "is_popup_var": admin.options.IS_POPUP_VAR,
            "add": True,
            "change": False,
            "has_delete_permission": False,
            "has_change_permission": True,
            "has_absolute_url": False,
            "opts": self.opts,
            "original": user,
            "save_as": False,
            "show_save": True,
            **self.admin_site.each_context(request),
        }
        request.current_app = self.admin_site.name
        return TemplateResponse(
            request,
            self.change_user_password_template
            or "admin/auth/user/change_password.html",
            context,
        )

from datetime import timedelta
import hashlib
import logging
from smtplib import SMTPException
import uuid

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import CharField, Exists, OuterRef, Q, Subquery, Value
from django.db.models.functions import Concat, Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from integrity.models import ActivityLog
from integrity.services import log_activity

from .admin_mode import end_admin_session
from .decorators import admin_mode_required
from .forms import SnapBoxSetPasswordForm
from .models import Role, User, UserSession
from .telemetry import collect_request_telemetry

logger = logging.getLogger(__name__)

STATUS_FILTERS = (
    ("all", "All"),
    (User.STATUS_ACTIVE, "Active"),
    (User.STATUS_INACTIVE, "Inactive"),
    (User.STATUS_PENDING, "Pending"),
    (User.STATUS_BANNED, "Banned"),
)
SORT_OPTIONS = (
    ("name_asc", "Name A–Z"),
    ("name_desc", "Name Z–A"),
    ("recent", "Recently added"),
    ("oldest", "Oldest first"),
)
ONLINE_WINDOW = timedelta(minutes=5)
USER_ROLE_NAMES = (Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER)
ADMIN_ROLE_NAMES = (Role.ROLE_ADMIN, Role.USER_ADMIN, Role.SUPER_ADMIN)
ROLE_GROUPS = (
    ("user", "User roles", (
        (Role.INVENTORY_MANAGER, "Register and edit assets"),
        (Role.ASSIGNMENT_OFFICER, "Check assets out and in"),
    )),
    ("admin", "Admin roles", (
        (Role.ROLE_ADMIN, "Manage user roles"),
        (Role.USER_ADMIN, "Manage user accounts"),
        (Role.SUPER_ADMIN, "Admin mode only"),
    )),
)
MANAGED_ROLE_NAMES = tuple(
    name for _, _, roles in ROLE_GROUPS for name, _ in roles
)
ACCOUNT_ADMIN_ROLES = (Role.SUPER_ADMIN, Role.USER_ADMIN)
ROLE_ADMIN_ROLES = (Role.SUPER_ADMIN, Role.ROLE_ADMIN)


def _can_manage_accounts(user):
    return user.is_superadmin or user.has_role(Role.USER_ADMIN)


def _can_manage_roles(user):
    return user.is_superadmin or user.has_role(Role.ROLE_ADMIN)


def _can_view_user_control(user):
    return _can_manage_accounts(user) or _can_manage_roles(user)


def _target_is_superadmin(account):
    """Inspect role cache directly so banned/inactive Super Admins stay protected."""
    return any(r.name == Role.SUPER_ADMIN for r in account._role_cache())


def _has_admin_role(account):
    return _target_is_superadmin(account) or any(r.is_admin for r in account._role_cache())


def _can_act_on_account(actor, target):
    if not _can_manage_accounts(actor):
        return False
    if target.pk == actor.pk:
        return False
    if _has_admin_role(target) and not actor.is_superadmin:
        return False
    return True


def _can_edit_target_roles(actor, target):
    if not _can_manage_roles(actor):
        return False
    if target.pk == actor.pk:
        return False
    if target.is_viewer_only or target.account_status == User.STATUS_PENDING:
        return False
    if _target_is_superadmin(target) and not actor.is_superadmin:
        return False
    return True


def _acting_role(user, allowed_roles):
    if user.is_superadmin:
        return Role.objects.get(name=Role.SUPER_ADMIN)
    return user.roles.get(name__in=allowed_roles)


def _log_account_action(request, account, action, details, allowed_roles):
    enriched = {**collect_request_telemetry(request), **(details or {})}
    log_activity(
        user=request.user,
        role=_acting_role(request.user, allowed_roles),
        action=action,
        entity="account",
        entity_id=account.pk,
        details=enriched,
    )


def _online_sessions_subquery(now):
    return UserSession.objects.filter(
        user=OuterRef("pk"),
        session_version=OuterRef("session_version"),
        expires_at__gt=now,
        last_seen_at__gte=now - ONLINE_WINDOW,
    )


def _latest_seen_subquery():
    return (
        UserSession.objects.filter(
            user=OuterRef("pk"),
            session_version=OuterRef("session_version"),
        )
        .order_by("-last_seen_at")
        .values("last_seen_at")[:1]
    )


def _attach_presence(account, *, is_online, latest_seen_at=None):
    online = bool(
        is_online
        and account.account_status == User.STATUS_ACTIVE
        and account.is_active
    )
    if account.account_status == User.STATUS_PENDING:
        display_status, display_label = User.STATUS_PENDING, "Pending"
    elif account.account_status == User.STATUS_BANNED:
        display_status, display_label = User.STATUS_BANNED, "Banned"
    elif online:
        display_status, display_label = User.STATUS_ACTIVE, "Active"
    else:
        display_status, display_label = User.STATUS_INACTIVE, "Inactive"

    candidates = [ts for ts in (latest_seen_at, account.last_login) if ts is not None]
    account.is_online = online
    account.display_status = display_status
    account.display_status_label = display_label
    account.last_seen_at = max(candidates) if candidates else None
    return account


def _user_list(request):
    query = request.GET.get("q", "").strip()[:100]
    status = request.GET.get("status", "all")
    if status not in dict(STATUS_FILTERS):
        status = "all"
    sort = request.GET.get("sort", "name_asc")
    if sort not in dict(SORT_OPTIONS):
        sort = "name_asc"

    now = timezone.now()
    online_subquery = _online_sessions_subquery(now)
    latest_seen_subquery = _latest_seen_subquery()

    base_users = User.objects.annotate(
        is_online=Exists(online_subquery),
        latest_seen_at=Subquery(latest_seen_subquery),
    )
    status_counts = {
        User.STATUS_PENDING: base_users.filter(
            account_status=User.STATUS_PENDING, email_verified=True
        ).count(),
        User.STATUS_BANNED: base_users.filter(account_status=User.STATUS_BANNED).count(),
        User.STATUS_ACTIVE: base_users.filter(
            account_status=User.STATUS_ACTIVE,
            is_active=True,
            is_online=True,
        ).count(),
        User.STATUS_INACTIVE: base_users.filter(
            Q(account_status=User.STATUS_INACTIVE)
            | Q(account_status=User.STATUS_ACTIVE, is_active=False)
            | Q(account_status=User.STATUS_ACTIVE, is_online=False)
        ).count(),
    }
    total_count = sum(status_counts.values())

    users = User.objects.prefetch_related("roles").annotate(
        _full_name=Concat(
            "first_name",
            Value(" "),
            "last_name",
            output_field=CharField(),
        ),
        is_online=Exists(online_subquery),
        latest_seen_at=Subquery(latest_seen_subquery),
    )
    if query:
        users = users.filter(
            Q(_full_name__icontains=query) | Q(email__icontains=query)
        )

    if sort == "name_asc":
        users = users.order_by(Lower("_full_name"), "pk")
    elif sort == "name_desc":
        users = users.order_by(Lower("_full_name").desc(), "pk")
    elif sort == "recent":
        users = users.order_by("-created_at", "pk")
    else:
        users = users.order_by("created_at", "pk")

    pending_users = []
    if status in ("all", User.STATUS_PENDING):
        pending_users = list(
            users.filter(account_status=User.STATUS_PENDING, email_verified=True)
        )
        for account in pending_users:
            account.request_age = _request_age(account.created_at, now)
            _attach_presence(
                account,
                is_online=account.is_online,
                latest_seen_at=account.latest_seen_at,
            )

    if status == "all":
        accounts = users.exclude(account_status=User.STATUS_PENDING)
    elif status == User.STATUS_PENDING:
        accounts = users.none()
    elif status == User.STATUS_ACTIVE:
        accounts = users.filter(
            account_status=User.STATUS_ACTIVE,
            is_active=True,
            is_online=True,
        )
    elif status == User.STATUS_INACTIVE:
        accounts = users.filter(
            Q(account_status=User.STATUS_INACTIVE)
            | Q(account_status=User.STATUS_ACTIVE, is_active=False)
            | Q(account_status=User.STATUS_ACTIVE, is_online=False)
        )
    else:
        accounts = users.filter(account_status=status)

    account_count = accounts.count()
    try:
        display_limit = int(request.GET.get("limit", 4))
    except (TypeError, ValueError):
        display_limit = 4
    MAX_USER_LIST_LIMIT = 500
    display_limit = min(MAX_USER_LIST_LIMIT, max(4, display_limit))
    account_users = list(accounts[:display_limit])
    for account in account_users:
        _attach_presence(
            account,
            is_online=account.is_online,
            latest_seen_at=account.latest_seen_at,
        )

    return {
        "active_nav": "admin_users",
        "query": query,
        "status": status,
        "sort": sort,
        "sort_options": [
            {"key": key, "label": label}
            for key, label in SORT_OPTIONS
        ],
        "status_filters": [
            {
                "key": key,
                "label": label,
                "count": total_count if key == "all" else status_counts.get(key, 0),
            }
            for key, label in STATUS_FILTERS
        ],
        "status_counts": status_counts,
        "pending_total_count": status_counts.get(User.STATUS_PENDING, 0),
        "sort_label": dict(SORT_OPTIONS)[sort],
        "pending_users": pending_users,
        "pending_count": len(pending_users),
        "account_users": account_users,
        "account_count": account_count,
        "shown_count": len(account_users),
        "next_limit": min(display_limit + 4, account_count, MAX_USER_LIST_LIMIT),
        "has_more": account_count > display_limit and display_limit < MAX_USER_LIST_LIMIT,
        "can_manage_accounts": _can_manage_accounts(request.user),
    }


@admin_mode_required
@require_http_methods(["GET"])
def admin_users(request):
    if not _can_view_user_control(request.user):
        raise PermissionDenied("You do not have permission to view user control.")
    return render(request, "accounts/admin_users.html", _user_list(request))


def _active_session_count(user):
    return UserSession.objects.filter(
        user=user,
        session_version=user.session_version,
        expires_at__gt=timezone.now(),
    ).count()


def _format_activity(action):
    labels = {
        "account.approve": "Account approved",
        "account.reject": "Account request rejected",
        "account.ban": "Account banned",
        "account.activate": "Account reactivated",
        "account.roles.update": "Roles updated",
        "account.sessions.revoke": "Sessions signed out",
        "auth.admin_password_reset": "Password reset by admin",
        "auth.admin_password_set": "Account created by admin",
        "auth.password_change": "Password changed",
        "auth.password_reset": "Password reset",
        "auth.login_lockout": "Login locked out",
        "admin_mode.lockout": "Admin mode locked out",
        "auth.legacy_password_detected": "Legacy password flagged for rotation",
        "auth.signup_requested": "Sign-up verification requested",
        "auth.signup_verified": "Sign-up email verified",
        "auth.signup_burst": "Sign-up burst detected",
        "auth.verification_failed": "Verification failed",
    }
    return labels.get(action, action.replace(".", " ").replace("_", " ").capitalize())


def _request_age(created_at, now=None):
    elapsed = (now or timezone.now()) - created_at
    if elapsed.days < 1:
        return "today"
    if elapsed.days == 1:
        return "1 day ago"
    return f"{elapsed.days} days ago"


def _role_options(request, account):
    assigned = set(account.roles.all())
    can_edit_target = _can_edit_target_roles(request.user, account)
    available_roles = {
        role.name: role
        for role in Role.objects.filter(name__in=MANAGED_ROLE_NAMES)
    }
    options = []
    for group_key, group_name, roles in ROLE_GROUPS:
        group_can_save = can_edit_target and (
            group_key == "user" or request.user.is_superadmin
        )
        group_options = []
        for role_name, description in roles:
            role = available_roles.get(role_name)
            if role is None:
                continue
            group_options.append(
                {
                    "role": role,
                    "description": description,
                    "checked": role in assigned,
                    "can_toggle": group_can_save,
                }
            )
        if group_can_save:
            footnote = "Choose roles and save to apply changes."
        elif group_key == "admin" and can_edit_target and not request.user.is_superadmin:
            footnote = "Only a Super Admin can change admin roles."
        elif account.pk == request.user.pk:
            footnote = "You cannot change your own account roles here."
        elif not _can_manage_roles(request.user):
            footnote = "You need the Role Admin or Super Admin role to change these roles."
        else:
            footnote = "These roles cannot be changed for this account."
        options.append(
            {
                "key": group_key,
                "name": group_name,
                "roles": group_options,
                "can_save": group_can_save,
                "footnote": footnote,
            }
        )
    return options


def _save_roles(request, account):
    if not _can_manage_roles(request.user):
        raise PermissionDenied("You do not have permission to manage roles.")
    if account.pk == request.user.pk:
        messages.error(request, "You cannot change your own account roles here.")
        return
    if _target_is_superadmin(account) and not request.user.is_superadmin:
        raise PermissionDenied("Only a Super Admin can modify a Super Admin's roles.")
    if account.account_status == User.STATUS_PENDING:
        messages.error(request, "Approve a pending account before assigning roles.")
        return
    if account.is_viewer_only:
        messages.error(request, "Viewer-only accounts cannot be assigned roles.")
        return

    role_group = (request.POST.get("role_group") or "").strip()
    if role_group not in ("", "user", "admin"):
        messages.error(request, "Invalid role group. No changes were saved.")
        return

    if not request.user.is_superadmin:
        if role_group == "admin":
            raise PermissionDenied("Only a Super Admin can manage admin roles.")
        editable_role_names = USER_ROLE_NAMES
    elif role_group == "user":
        editable_role_names = USER_ROLE_NAMES
    elif role_group == "admin":
        editable_role_names = ADMIN_ROLE_NAMES
    else:
        editable_role_names = MANAGED_ROLE_NAMES

    try:
        submitted_ids = [int(role_id) for role_id in request.POST.getlist("role_ids")]
    except ValueError:
        messages.error(request, "The selected roles are invalid. No changes were saved.")
        return
    selected_roles = list(
        Role.objects.filter(pk__in=submitted_ids, name__in=MANAGED_ROLE_NAMES)
    )
    if len({role.pk for role in selected_roles}) != len(set(submitted_ids)):
        messages.error(request, "The selected roles are invalid. No changes were saved.")
        return

    if not request.user.is_superadmin and any(
        role.name in ADMIN_ROLE_NAMES for role in selected_roles
    ):
        raise PermissionDenied(
            "Role Admins can only assign Inventory Manager and Assignment Officer roles."
        )
    if role_group in ("user", "admin") and any(
        role.name not in editable_role_names for role in selected_roles
    ):
        messages.error(
            request,
            "The selected roles do not match this role group. No changes were saved.",
        )
        return

    current_roles = list(
        account.roles.filter(name__in=MANAGED_ROLE_NAMES)
    )
    preserved_roles = {
        role.pk: role
        for role in current_roles
        if role.name not in editable_role_names
    }
    updated_scope_roles = {role.pk: role for role in selected_roles}
    desired_roles = {**preserved_roles, **updated_scope_roles}

    if any(role.name == Role.SUPER_ADMIN for role in desired_roles.values()):
        desired_roles = {
            role_id: role
            for role_id, role in desired_roles.items()
            if role.name not in (Role.USER_ADMIN, Role.ROLE_ADMIN)
        }

    current_by_id = {role.pk: role for role in current_roles}
    if set(current_by_id) == set(desired_roles):
        messages.info(request, "No changes to save.")
        return

    removed = [
        role for role_id, role in current_by_id.items()
        if role_id not in desired_roles
    ]
    added = [
        role for role_id, role in desired_roles.items()
        if role_id not in current_by_id
    ]
    with transaction.atomic():
        if removed:
            account.roles.remove(*removed)
        if added:
            account.roles.add(*added)
        account.session_version = uuid.uuid4()
        account.save(update_fields=["session_version"])
        UserSession.objects.filter(user=account).exclude(
            session_version=account.session_version
        ).delete()
        end_admin_session(user=account)
        _log_account_action(
            request,
            account,
            "account.roles.update",
            {
                "added": [role.name for role in added],
                "removed": [role.name for role in removed],
            },
            ROLE_ADMIN_ROLES,
        )
    messages.success(request, "Role changes saved. The user's sessions will be signed out.")


def _send_account_decision_email(request, account, *, approved: bool) -> bool:
    if approved:
        login_url = request.build_absolute_uri(reverse("accounts:login"))
        subject = "Your SnapBox account has been approved"
        body = (
            f"Hello {account.full_name or account.email},\n\n"
            f"Your SnapBox account ({account.email}) has been approved by an administrator.\n"
            f"You can now sign in here: {login_url}\n\n"
            "Your account starts with Viewer access until an administrator assigns additional roles."
        )
    else:
        subject = "Update on your SnapBox account request"
        body = (
            f"Hello {account.full_name or account.email},\n\n"
            f"Your SnapBox account request ({account.email}) was rejected by an administrator.\n"
            "If you believe this is a mistake, please contact your administrator."
        )
    try:
        send_mail(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            [account.email],
            fail_silently=False,
        )
        return True
    except (OSError, SMTPException):
        logger.warning(
            "Failed to send account decision email (approved=%s) for user #%s",
            approved,
            account.pk,
        )
        return False


def _handle_account_action(request, account):
    action = request.POST.get("action", "")
    if action == "save_roles":
        _save_roles(request, account)
        return redirect("accounts:admin_user_detail", user_id=account.pk)

    if action in ("approve", "reject", "ban", "activate", "force_sign_out", "set_password"):
        if not _can_manage_accounts(request.user):
            raise PermissionDenied("You do not have permission to manage accounts.")
        if account.pk == request.user.pk:
            messages.error(request, "You cannot perform this action on your own account.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        if _has_admin_role(account) and not request.user.is_superadmin:
            raise PermissionDenied(
                "Only a Super Admin can perform account actions on administrator accounts."
            )

    if action == "approve":
        if account.account_status != User.STATUS_PENDING:
            messages.error(request, "Only pending accounts can be approved.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        if not account.email_verified:
            messages.error(request, "This user must verify their email before approval.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        with transaction.atomic():
            account.account_status = User.STATUS_ACTIVE
            account.is_active = True
            account.session_version = uuid.uuid4()
            account.save(update_fields=["account_status", "is_active", "session_version"])
            _log_account_action(
                request,
                account,
                "account.approve",
                {},
                ACCOUNT_ADMIN_ROLES,
            )
        _send_account_decision_email(request, account, approved=True)
        messages.success(request, "Account approved. The user can now sign in.")
        return redirect("accounts:admin_users")

    if action == "reject":
        if account.account_status != User.STATUS_PENDING:
            messages.error(request, "Only pending account requests can be rejected.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        with transaction.atomic():
            account.account_status = User.STATUS_INACTIVE
            account.is_active = False
            account.session_version = uuid.uuid4()
            account.save(update_fields=["account_status", "is_active", "session_version"])
            UserSession.objects.filter(user=account).delete()
            end_admin_session(user=account)
            _log_account_action(
                request,
                account,
                "account.reject",
                {},
                ACCOUNT_ADMIN_ROLES,
            )
        _send_account_decision_email(request, account, approved=False)
        messages.success(request, "Account request rejected.")
        return redirect("accounts:admin_users")

    if action == "ban":
        if account.account_status == User.STATUS_PENDING:
            messages.error(request, "Approve a pending account before banning it.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        reason = request.POST.get("reason", "").strip()[:500]
        if not reason:
            messages.error(request, "Enter a reason before banning this account.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        if account.account_status == User.STATUS_BANNED:
            messages.info(request, "This account is already banned.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        with transaction.atomic():
            account.account_status = User.STATUS_BANNED
            account.is_active = False
            account.ban_reason = reason
            account.session_version = uuid.uuid4()
            account.save(update_fields=["account_status", "is_active", "ban_reason", "session_version"])
            UserSession.objects.filter(user=account).delete()
            end_admin_session(user=account)
            _log_account_action(
                request,
                account,
                "account.ban",
                {"reason_hash": hashlib.sha256(reason.encode("utf-8")).hexdigest()[:16]},
                ACCOUNT_ADMIN_ROLES,
            )
        messages.success(request, "Account banned and its sessions invalidated.")
        return redirect("accounts:admin_user_detail", user_id=account.pk)

    if action == "activate":
        if account.account_status not in (User.STATUS_INACTIVE, User.STATUS_BANNED):
            messages.error(request, "Only inactive or banned accounts can be reactivated.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        with transaction.atomic():
            account.account_status = User.STATUS_ACTIVE
            account.is_active = True
            account.ban_reason = ""
            account.session_version = uuid.uuid4()
            account.save(update_fields=["account_status", "is_active", "ban_reason", "session_version"])
            _log_account_action(
                request,
                account,
                "account.activate",
                {},
                ACCOUNT_ADMIN_ROLES,
            )
        messages.success(request, "Account reactivated.")
        return redirect("accounts:admin_user_detail", user_id=account.pk)

    if action == "force_sign_out":
        with transaction.atomic():
            account.session_version = uuid.uuid4()
            account.save(update_fields=["session_version"])
            UserSession.objects.filter(user=account).delete()
            end_admin_session(user=account)
            _log_account_action(
                request,
                account,
                "account.sessions.revoke",
                {},
                ACCOUNT_ADMIN_ROLES,
            )
        messages.success(request, "The user's sessions will be signed out.")
        return redirect("accounts:admin_user_detail", user_id=account.pk)

    if action == "set_password":
        if account.account_status == User.STATUS_PENDING:
            messages.error(request, "Approve a pending account before resetting its password.")
            return redirect("accounts:admin_user_detail", user_id=account.pk)
        password_form = SnapBoxSetPasswordForm(account, request.POST)
        if not password_form.is_valid():
            return _render_user_detail(request, account, password_form=password_form)
        with transaction.atomic():
            password_form.save()
            UserSession.objects.filter(user=account).delete()
            end_admin_session(user=account)
            _log_account_action(
                request,
                account,
                "auth.admin_password_reset",
                {},
                ACCOUNT_ADMIN_ROLES,
            )
        messages.success(request, "Password reset. The user's sessions have been signed out.")
        return redirect("accounts:admin_user_detail", user_id=account.pk)

    messages.error(request, "Unknown account action.")
    return redirect("accounts:admin_user_detail", user_id=account.pk)


def _render_user_detail(request, account, *, password_form=None):
    is_self = account.pk == request.user.pk
    is_pending = account.account_status == User.STATUS_PENDING
    if is_pending:
        account.request_age = _request_age(account.created_at)

    now = timezone.now()
    user_sessions = UserSession.objects.filter(
        user=account,
        session_version=account.session_version,
    )
    is_online = user_sessions.filter(
        expires_at__gt=now,
        last_seen_at__gte=now - ONLINE_WINDOW,
    ).exists()
    latest_seen_at = (
        user_sessions.order_by("-last_seen_at")
        .values_list("last_seen_at", flat=True)
        .first()
    )
    _attach_presence(account, is_online=is_online, latest_seen_at=latest_seen_at)
    recent_logs = (
        ActivityLog.objects.filter(
            Q(user=account) | Q(entity="account", entity_id=account.pk)
        )
        .order_by("-logged_at")[:3]
    )
    recent_activity = [
        {"label": _format_activity(log.action), "logged_at": log.logged_at}
        for log in recent_logs
    ]
    can_edit_roles = _can_edit_target_roles(request.user, account) and not is_pending
    target_is_protected_admin = _has_admin_role(account) and not request.user.is_superadmin
    if can_edit_roles:
        roles_footnote = "Choose roles and save to apply changes."
    elif is_self:
        roles_footnote = "You cannot change your own account roles here."
    elif account.is_viewer_only:
        roles_footnote = "Viewer-only accounts cannot be assigned operational or admin roles."
    elif target_is_protected_admin:
        roles_footnote = "Only a Super Admin can change an admin account's roles."
    else:
        roles_footnote = "You need the Role Admin or Super Admin role to change these roles."
    context = {
        "active_nav": "admin_users",
        "account": account,
        "is_self": is_self,
        "is_pending": is_pending,
        "role_groups": _role_options(request, account) if not is_pending else [],
        "can_manage_accounts": _can_manage_accounts(request.user),
        "can_manage_roles": _can_manage_roles(request.user),
        "can_edit_roles": can_edit_roles,
        "can_act_on_account": _can_act_on_account(request.user, account),
        "target_is_protected_admin": target_is_protected_admin,
        "roles_footnote": roles_footnote,
        "active_session_count": _active_session_count(account),
        "recent_activity": recent_activity,
        "activity_href": reverse("integrity:admin_system_activity"),
        "password_form": password_form if password_form is not None else SnapBoxSetPasswordForm(account),
        "password_form_open": password_form is not None,
    }
    return render(request, "accounts/admin_user_detail.html", context)


@admin_mode_required
@require_http_methods(["GET", "POST"])
def admin_user_detail(request, user_id):
    if not _can_view_user_control(request.user):
        raise PermissionDenied("You do not have permission to view user control.")
    account = get_object_or_404(
        User.objects.prefetch_related("roles"),
        pk=user_id,
    )

    if request.method == "POST":
        return _handle_account_action(request, account)

    return _render_user_detail(request, account)

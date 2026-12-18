import hashlib
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import CharField, Count, Q, Value
from django.db.models.functions import Concat, Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from integrity.models import ActivityLog
from integrity.services import log_activity

from .decorators import admin_mode_required
from .models import Role, User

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
ROLE_GROUPS = (
    ("User roles", (
        (Role.INVENTORY_MANAGER, "Register and edit assets"),
        (Role.ASSIGNMENT_OFFICER, "Check assets out and in"),
    )),
    ("Admin roles", (
        (Role.ROLE_ADMIN, "Manage user roles"),
        (Role.USER_ADMIN, "Manage user accounts"),
        (Role.SUPER_ADMIN, "Admin mode only"),
    )),
)
MANAGED_ROLE_NAMES = tuple(
    name for _, roles in ROLE_GROUPS for name, _ in roles
)
ACCOUNT_ADMIN_ROLES = (Role.SUPER_ADMIN, Role.USER_ADMIN)
ROLE_ADMIN_ROLES = (Role.SUPER_ADMIN, Role.ROLE_ADMIN)


def _can_manage_accounts(user):
    return user.is_superadmin or user.has_role(Role.USER_ADMIN)


def _can_manage_roles(user):
    return user.is_superadmin or user.has_role(Role.ROLE_ADMIN)


def _can_view_user_control(user):
    return _can_manage_accounts(user) or _can_manage_roles(user)


def _has_admin_role(account):
    return account.is_superadmin or any(r.is_admin for r in account._role_cache())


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
    if target.is_superadmin and not actor.is_superadmin:
        return False
    return True


def _acting_role(user, allowed_roles):
    if user.is_superadmin:
        return Role.objects.get(name=Role.SUPER_ADMIN)
    return user.roles.get(name__in=allowed_roles)


def _log_account_action(request, account, action, details, allowed_roles):
    log_activity(
        user=request.user,
        role=_acting_role(request.user, allowed_roles),
        action=action,
        entity="account",
        entity_id=account.pk,
        details=details,
    )


def _user_list(request):
    query = request.GET.get("q", "").strip()[:100]
    status = request.GET.get("status", "all")
    if status not in dict(STATUS_FILTERS):
        status = "all"
    sort = request.GET.get("sort", "name_asc")
    if sort not in dict(SORT_OPTIONS):
        sort = "name_asc"

    users = User.objects.prefetch_related("roles").annotate(
        _full_name=Concat(
            "first_name",
            Value(" "),
            "last_name",
            output_field=CharField(),
        )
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

    status_counts = {
        row["account_status"]: row["total"]
        for row in User.objects.values("account_status").annotate(total=Count("pk"))
    }
    total_count = sum(status_counts.values())

    pending_users = []
    if status in ("all", User.STATUS_PENDING):
        pending_users = list(users.filter(account_status=User.STATUS_PENDING))
        now = timezone.now()
        for account in pending_users:
            account.request_age = _request_age(account.created_at, now)

    if status == "all":
        accounts = users.exclude(account_status=User.STATUS_PENDING)
    elif status == User.STATUS_PENDING:
        accounts = users.none()
    else:
        accounts = users.filter(account_status=status)

    account_count = accounts.count()
    try:
        display_limit = int(request.GET.get("limit", 4))
    except (TypeError, ValueError):
        display_limit = 4
    display_limit = min(100, max(4, display_limit))
    account_users = list(accounts[:display_limit])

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
        "next_limit": min(display_limit + 4, account_count),
        "has_more": account_count > display_limit,
        "can_manage_accounts": _can_manage_accounts(request.user),
    }


@admin_mode_required
@require_http_methods(["GET"])
def admin_users(request):
    if not _can_view_user_control(request.user):
        raise PermissionDenied("You do not have permission to view user control.")
    return render(request, "accounts/admin_users.html", _user_list(request))


def _active_session_count(user):
    if settings.SESSION_ENGINE not in {
        "django.contrib.sessions.backends.db",
        "django.contrib.sessions.backends.cached_db",
    }:
        return None

    valid_hashes = {user.get_session_auth_hash()}
    valid_hashes.update(user.get_session_auth_fallback_hash())
    sessions = Session.objects.filter(expire_date__gt=timezone.now()).only(
        "session_data"
    )
    count = 0
    for session in sessions.iterator():
        data = session.get_decoded()
        if (
            data.get("_auth_user_id") == str(user.pk)
            and data.get("_auth_user_hash") in valid_hashes
        ):
            count += 1
    return count


def _format_activity(action):
    labels = {
        "account.approve": "Account approved",
        "account.reject": "Account request rejected",
        "account.ban": "Account banned",
        "account.activate": "Account reactivated",
        "account.roles.update": "Roles updated",
        "account.sessions.revoke": "Sessions signed out",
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
    for group_name, roles in ROLE_GROUPS:
        group_options = []
        for role_name, description in roles:
            role = available_roles.get(role_name)
            if role is None:
                continue
            can_toggle = can_edit_target
            if role_name == Role.SUPER_ADMIN and not request.user.is_superadmin:
                can_toggle = False
            group_options.append(
                {
                    "role": role,
                    "description": description,
                    "checked": role in assigned,
                    "can_toggle": can_toggle,
                }
            )
        options.append({"name": group_name, "roles": group_options})
    return options


def _save_roles(request, account):
    if not _can_manage_roles(request.user):
        raise PermissionDenied("You do not have permission to manage roles.")
    if account.pk == request.user.pk:
        messages.error(request, "You cannot change your own account roles here.")
        return
    if account.is_superadmin and not request.user.is_superadmin:
        raise PermissionDenied("Only a Super Admin can modify a Super Admin's roles.")
    if account.account_status == User.STATUS_PENDING:
        messages.error(request, "Approve a pending account before assigning roles.")
        return
    if account.is_viewer_only:
        messages.error(request, "Viewer-only accounts cannot be assigned roles.")
        return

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

    current_roles = list(
        account.roles.filter(name__in=MANAGED_ROLE_NAMES)
    )
    if not request.user.is_superadmin and any(
        role.name == Role.SUPER_ADMIN and role not in current_roles
        for role in selected_roles
    ):
        raise PermissionDenied("Only a Super Admin can assign the Super Admin role.")
    desired_roles = {role.pk: role for role in selected_roles}
    if not request.user.is_superadmin:
        current_super_admin = next(
            (role for role in current_roles if role.name == Role.SUPER_ADMIN),
            None,
        )
        if current_super_admin:
            desired_roles[current_super_admin.pk] = current_super_admin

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


def _handle_account_action(request, account):
    action = request.POST.get("action", "")
    if action == "save_roles":
        _save_roles(request, account)
        return redirect("accounts:admin_user_detail", user_id=account.pk)

    if action in ("approve", "reject", "ban", "activate", "force_sign_out"):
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
            _log_account_action(
                request,
                account,
                "account.reject",
                {},
                ACCOUNT_ADMIN_ROLES,
            )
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
            _log_account_action(
                request,
                account,
                "account.sessions.revoke",
                {},
                ACCOUNT_ADMIN_ROLES,
            )
        messages.success(request, "The user's sessions will be signed out.")
        return redirect("accounts:admin_user_detail", user_id=account.pk)

    messages.error(request, "Unknown account action.")
    return redirect("accounts:admin_user_detail", user_id=account.pk)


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

    is_self = account.pk == request.user.pk
    is_pending = account.account_status == User.STATUS_PENDING
    if is_pending:
        account.request_age = _request_age(account.created_at)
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
    context = {
        "active_nav": "admin_users",
        "account": account,
        "is_self": is_self,
        "is_pending": is_pending,
        "role_groups": _role_options(request, account) if not is_pending else [],
        "can_manage_accounts": _can_manage_accounts(request.user),
        "can_manage_roles": _can_manage_roles(request.user),
        "can_edit_roles": _can_edit_target_roles(request.user, account) and not is_pending,
        "can_act_on_account": _can_act_on_account(request.user, account),
        "target_is_protected_admin": _has_admin_role(account) and not request.user.is_superadmin,
        "active_session_count": _active_session_count(account),
        "recent_activity": recent_activity,
        "activity_href": reverse("integrity:activity"),
    }
    return render(request, "accounts/admin_user_detail.html", context)

from datetime import timedelta
import re
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import HASH_SESSION_KEY
from django.contrib import admin as django_admin
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from assets.models import Asset, Category
from custody.models import Assignment, Holder
from integrity.models import ActivityLog, IdempotencyKey
from operations.models import LabelBatch, QRLabel, RepairLog

from .admin_mode import (
    ADMIN_LAST_ACTIVITY,
    ADMIN_MODE_EXPIRES,
    ADMIN_MODE_TTL,
    ADMIN_TRUSTED_BROWSER_COOKIE,
)
from .forms import RegisterForm
from .models import AdminSession, Role, User, UserRole, UserSession


@override_settings(
    MAILERS={
        "default": {
            "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        }
    }
)
class AdminModeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            email="admin@example.com",
            password="test-password",
            first_name="Test",
            last_name="Admin",
        )
        admin_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN,
            defaults={"is_admin": True},
        )
        self.user.roles.add(admin_role)
        self.client.force_login(self.user)

    def _email_code(self):
        return re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()

    def _trust_current_browser(self):
        response = self.client.post(
            reverse("accounts:admin_enter"),
            {"password": "test-password"},
        )
        self.assertRedirects(response, reverse("accounts:admin_verify"))
        self.assertEqual(len(mail.outbox), 1)

        response = self.client.get(reverse("accounts:admin_verify"))
        self.assertContains(response, "Trust this browser for 7 days")

        response = self.client.post(
            reverse("accounts:admin_verify"),
            {"code": self._email_code(), "trust_browser": "on"},
        )
        self.assertRedirects(response, reverse("core:admin_dashboard"))
        return response

    def test_password_then_email_code_opens_admin_dashboard(self):
        response = self.client.get(reverse("accounts:admin_enter"))
        self.assertContains(response, "Confirm your password")

        response = self.client.post(
            reverse("accounts:admin_enter"),
            {"password": "test-password"},
        )
        self.assertRedirects(response, reverse("accounts:admin_verify"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn(ADMIN_LAST_ACTIVITY, self.client.session)

        response = self.client.post(
            reverse("accounts:admin_verify"),
            {"code": self._email_code()},
        )
        self.assertRedirects(response, reverse("core:admin_dashboard"))

        response = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Admin Dashboard")
        self.assertContains(response, 'aria-label="Admin navigation"')
        self.assertNotContains(response, 'class="bottom-nav"')
        self.assertIn(ADMIN_LAST_ACTIVITY, self.client.session)
        self.assertNotIn(ADMIN_TRUSTED_BROWSER_COOKIE, response.cookies)

    def test_admin_verification_initializes_legacy_null_session_version(self):
        self.user.session_version = None
        self.user.save(update_fields=["session_version"])
        session = self.client.session
        session[HASH_SESSION_KEY] = self.user._get_session_auth_hash()
        session.save()

        response = self.client.post(
            reverse("accounts:admin_enter"),
            {"password": "test-password"},
        )
        self.assertRedirects(response, reverse("accounts:admin_verify"))

        response = self.client.post(
            reverse("accounts:admin_verify"),
            {"code": self._email_code()},
        )
        self.assertRedirects(response, reverse("core:admin_dashboard"))

        self.user.refresh_from_db()
        tracked_session = UserSession.objects.get(
            session_key=self.client.session.session_key
        )
        self.assertIsNotNone(self.user.session_version)
        self.assertEqual(tracked_session.session_version, self.user.session_version)
        self.assertEqual(
            self.client.get(reverse("core:admin_dashboard")).status_code,
            200,
        )

    def test_invalid_password_does_not_send_email_code(self):
        response = self.client.post(
            reverse("accounts:admin_enter"),
            {"password": "wrong-password"},
        )

        self.assertContains(response, "The password is incorrect.")
        self.assertEqual(mail.outbox, [])

    def test_verification_can_trust_browser_and_password_unlocks_without_email(self):
        response = self._trust_current_browser()
        cookie = response.cookies[ADMIN_TRUSTED_BROWSER_COOKIE]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["secure"], not settings.DEBUG)
        self.assertEqual(int(cookie["max-age"]), 7 * 24 * 60 * 60)

        trusted_value = self.client.cookies[ADMIN_TRUSTED_BROWSER_COOKIE].value
        self.client.post(reverse("accounts:admin_exit"))
        self.assertEqual(
            self.client.cookies[ADMIN_TRUSTED_BROWSER_COOKIE].value,
            trusted_value,
        )

        response = self.client.post(
            reverse("accounts:admin_enter"),
            {"password": "test-password"},
        )

        self.assertRedirects(response, reverse("core:admin_dashboard"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(ADMIN_LAST_ACTIVITY, self.client.session)

    def test_password_change_invalidates_trusted_browser_cookie(self):
        self._trust_current_browser()
        self.user.set_password("new-password")
        self.user.save()
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("accounts:admin_enter"),
            {"password": "new-password"},
        )

        self.assertRedirects(response, reverse("accounts:admin_verify"))
        self.assertEqual(len(mail.outbox), 2)

    def test_admin_activity_slides_timeout_and_inactivity_locks_without_clearing_trust(self):
        self._trust_current_browser()
        trust_cookie = self.client.cookies[ADMIN_TRUSTED_BROWSER_COOKIE].value
        self.client.get(reverse("core:admin_dashboard"))

        admin_session = AdminSession.objects.get(user=self.user, is_active=True)
        initial_expires_at = admin_session.expires_at
        self.assertAlmostEqual(
            (admin_session.expires_at - admin_session.started_at).total_seconds(),
            ADMIN_MODE_TTL.total_seconds(),
            delta=2,
        )

        # Navigating between admin pages updates last_activity_at without resetting expires_at
        for target_url in (
            reverse("accounts:admin_users"),
            reverse("integrity:admin_system_activity"),
            reverse("core:admin_dashboard"),
        ):
            resp = self.client.get(target_url)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'data-status-url="/accounts/admin/session-status/"')
            self.assertContains(resp, "admin_session.js")

        admin_session.refresh_from_db()
        self.assertEqual(admin_session.expires_at, initial_expires_at)

        # Once backend expires_at passes, admin pages lock and deactivate AdminSession
        expired_time = timezone.now() - timedelta(seconds=1)
        admin_session.expires_at = expired_time
        admin_session.save(update_fields=["expires_at"])

        response = self.client.get(reverse("core:admin_dashboard"))
        self.assertRedirects(response, reverse("accounts:admin_enter"))
        admin_session.refresh_from_db()
        self.assertFalse(admin_session.is_active)
        self.assertIsNotNone(admin_session.ended_at)
        self.assertNotIn(ADMIN_LAST_ACTIVITY, self.client.session)
        self.assertNotIn(ADMIN_MODE_EXPIRES, self.client.session)
        self.assertEqual(
            self.client.cookies[ADMIN_TRUSTED_BROWSER_COOKIE].value,
            trust_cookie,
        )

    def test_admin_session_status_endpoint_tracks_backend_timer_and_expiry(self):
        self._trust_current_browser()
        admin_session = AdminSession.objects.get(user=self.user, is_active=True)
        initial_expires = admin_session.expires_at

        status_url = reverse("accounts:admin_session_status")
        resp = self.client.get(status_url)
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["active"])
        self.assertGreater(payload["remaining_seconds"], 0)
        self.assertRegex(payload["formatted"], r"^\d{2}:\d{2}$")

        # Polling status must not reset or extend expires_at
        admin_session.refresh_from_db()
        self.assertEqual(admin_session.expires_at, initial_expires)

        # Expired backend AdminSession reports active=False and redirect_url
        admin_session.expires_at = timezone.now() - timedelta(seconds=5)
        admin_session.save(update_fields=["expires_at"])
        expired_resp = self.client.get(status_url)
        self.assertEqual(expired_resp.status_code, 200)
        expired_payload = expired_resp.json()
        self.assertFalse(expired_payload["active"])
        self.assertEqual(expired_payload["remaining_seconds"], 0)
        self.assertEqual(expired_payload["redirect_url"], reverse("accounts:admin_enter"))

    def test_admin_dashboard_requires_verified_admin_mode(self):
        response = self.client.get(reverse("core:admin_dashboard"))

        self.assertRedirects(response, reverse("accounts:admin_enter"))

    def test_non_admin_cannot_start_admin_mode(self):
        self.user.roles.clear()

        response = self.client.get(reverse("accounts:admin_enter"))

        self.assertEqual(response.status_code, 403)

    def test_verification_code_attempts_are_limited(self):
        self.client.post(
            reverse("accounts:admin_enter"),
            {"password": "test-password"},
        )
        actual_code = self._email_code()

        wrong_code = "000000" if actual_code != "000000" else "000001"

        for _ in range(5):
            response = self.client.post(
                reverse("accounts:admin_verify"), {"code": wrong_code}
            )

        self.assertContains(response, "Too many attempts")
        self.assertRedirects(
            self.client.post(
                reverse("accounts:admin_verify"),
                {"code": actual_code},
            ),
            reverse("accounts:admin_enter"),
        )


class LogoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="user@example.com",
            password="test-password",
            first_name="Test",
            last_name="User",
        )
        self.client.force_login(self.user)

    def test_post_logs_out_and_redirects_to_login(self):
        response = self.client.post(reverse("accounts:logout"))

        self.assertRedirects(response, reverse("accounts:login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_logout_rejects_get_requests(self):
        response = self.client.get(reverse("accounts:logout"))

        self.assertEqual(response.status_code, 405)
        self.assertIn("_auth_user_id", self.client.session)


class UserControlTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="user-admin@example.com",
            password="test-password",
            first_name="User",
            last_name="Admin",
        )
        self.admin_role, _ = Role.objects.get_or_create(
            name=Role.USER_ADMIN,
            defaults={"is_admin": True},
        )
        self.admin_role.is_admin = True
        self.admin_role.save(update_fields=["is_admin"])
        self.admin.roles.add(self.admin_role)
        self.client.force_login(self.admin)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (
            timezone.now() + ADMIN_MODE_TTL
        ).timestamp()
        session.save()

    def _create_user(self, email, first_name, status=User.STATUS_ACTIVE):
        return User.objects.create_user(
            email=email,
            password="test-password",
            first_name=first_name,
            last_name="Example",
            account_status=status,
            is_active=status == User.STATUS_ACTIVE,
        )

    def test_user_list_filters_by_status_search_and_sort(self):
        now = timezone.now()
        match = self._create_user("ana@example.com", "Ana")
        UserSession.objects.create(
            user=match,
            session_key="online-session-ana",
            session_version=match.session_version,
            expires_at=now + timedelta(hours=1),
            last_seen_at=now,
        )
        offline = self._create_user("ana.offline@example.com", "Ana Offline")
        stale_session = UserSession.objects.create(
            user=offline,
            session_key="stale-session-ana",
            session_version=offline.session_version,
            expires_at=now + timedelta(hours=1),
        )
        UserSession.objects.filter(pk=stale_session.pk).update(
            last_seen_at=now - timedelta(minutes=10)
        )
        pending = self._create_user(
            "ana.pending@example.com",
            "Ana",
            status=User.STATUS_PENDING,
        )

        response = self.client.get(
            reverse("accounts:admin_users"),
            {"status": "active", "q": "ana", "sort": "recent"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["account_users"], [match])
        self.assertEqual(response.context["sort_label"], "Recently added")
        self.assertContains(response, "Online now")
        self.assertNotContains(response, pending.email)
        self.assertNotContains(response, offline.email)

        inactive_resp = self.client.get(
            reverse("accounts:admin_users"),
            {"status": "inactive", "q": "ana"},
        )
        self.assertEqual(inactive_resp.status_code, 200)
        self.assertEqual(inactive_resp.context["account_users"], [offline])
        self.assertContains(inactive_resp, "Inactive")
        # Offline account remains permitted to sign in DB-wise
        offline.refresh_from_db()
        self.assertTrue(offline.is_active)
        self.assertEqual(offline.account_status, User.STATUS_ACTIVE)

    def test_presence_middleware_marks_logged_in_user_active_and_offline_inactive(self):
        staff = self._create_user("staff-live@example.com", "Staff Live")
        staff_client = Client()
        staff_client.force_login(staff)
        # Visiting any authenticated route refreshes UserSession.last_seen_at via middleware
        staff_client.get(reverse("core:home"))

        resp = self.client.get(reverse("accounts:admin_users"), {"status": "active", "q": "staff-live"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["account_users"], [staff])

        # Detail view reflects Active + Online now without showing "Reactivate account"
        detail_resp = self.client.get(reverse("accounts:admin_user_detail", args=[staff.pk]))
        self.assertContains(detail_resp, "Online now")
        self.assertNotContains(detail_resp, "Reactivate account")

        # Logging out clears the live session, shifting the account back to Inactive
        staff_client.post(reverse("accounts:logout"))
        inactive_resp = self.client.get(
            reverse("accounts:admin_users"), {"status": "inactive", "q": "staff-live"}
        )
        self.assertEqual(inactive_resp.context["account_users"], [staff])

    def test_load_more_limit_reaches_last_partial_batch(self):
        for index in range(6):
            self._create_user(f"batch{index}@example.com", f"Batch{index}")

        response = self.client.get(
            reverse("accounts:admin_users"),
            {"q": "batch"},
        )
        self.assertEqual(response.context["shown_count"], 4)
        self.assertTrue(response.context["has_more"])
        self.assertEqual(response.context["next_limit"], 6)

        response = self.client.get(
            reverse("accounts:admin_users"),
            {"q": "batch", "limit": 6},
        )
        self.assertEqual(response.context["shown_count"], 6)
        self.assertFalse(response.context["has_more"])

    def test_active_account_detail_renders_roles_and_account_sections(self):
        account = self._create_user("detail@example.com", "Detail")

        response = self.client.get(
            reverse("accounts:admin_user_detail", args=[account.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Account actions")
        self.assertContains(response, "Recent activity")
        self.assertContains(response, "Inventory Manager")

    def test_pending_account_detail_renders_approval_controls(self):
        pending = self._create_user(
            "pending-detail@example.com",
            "Pending",
            status=User.STATUS_PENDING,
        )

        response = self.client.get(
            reverse("accounts:admin_user_detail", args=[pending.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Account request")
        self.assertContains(response, "Approve")
        self.assertContains(response, "Reject")

    @patch("accounts.admin_views.log_activity")
    def test_pending_account_can_be_approved(self, log_activity):
        pending = self._create_user(
            "pending@example.com",
            "Pending",
            status=User.STATUS_PENDING,
        )

        response = self.client.post(
            reverse("accounts:admin_user_detail", args=[pending.pk]),
            {"action": "approve"},
        )

        pending.refresh_from_db()
        self.assertRedirects(response, reverse("accounts:admin_users"))
        self.assertEqual(pending.account_status, User.STATUS_ACTIVE)
        self.assertTrue(pending.is_active)
        log_activity.assert_called_once()

    @patch("accounts.admin_views.log_activity")
    def test_pending_account_can_be_rejected(self, log_activity):
        pending = self._create_user(
            "reject@example.com",
            "Reject",
            status=User.STATUS_PENDING,
        )

        response = self.client.post(
            reverse("accounts:admin_user_detail", args=[pending.pk]),
            {"action": "reject"},
        )

        pending.refresh_from_db()
        self.assertRedirects(response, reverse("accounts:admin_users"))
        self.assertEqual(pending.account_status, User.STATUS_INACTIVE)
        self.assertFalse(pending.is_active)
        log_activity.assert_called_once()

    def test_registration_creates_a_pending_inactive_account(self):
        form = RegisterForm(
            data={
                "email": "new@example.com",
                "first_name": "New",
                "last_name": "User",
                "password1": "Strong!Password842",
                "password2": "Strong!Password842",
                "terms": "on",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        account = form.save()

        self.assertEqual(account.account_status, User.STATUS_PENDING)
        self.assertFalse(account.is_active)

    @patch("accounts.admin_views.log_activity")
    def test_role_changes_revoke_the_target_users_sessions(self, log_activity):
        role_admin, _ = Role.objects.get_or_create(
            name=Role.ROLE_ADMIN,
            defaults={"is_admin": True},
        )
        role_admin.is_admin = True
        role_admin.save(update_fields=["is_admin"])
        self.admin.roles.add(role_admin)
        self.client.force_login(self.admin)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (
            timezone.now() + ADMIN_MODE_TTL
        ).timestamp()
        session.save()

        target = self._create_user("target@example.com", "Target")
        previous_version = target.session_version
        inventory_role, _ = Role.objects.get_or_create(
            name=Role.INVENTORY_MANAGER,
        )

        response = self.client.post(
            reverse("accounts:admin_user_detail", args=[target.pk]),
            {"action": "save_roles", "role_ids": [str(inventory_role.pk)]},
        )

        target.refresh_from_db()
        self.assertRedirects(
            response,
            reverse("accounts:admin_user_detail", args=[target.pk]),
        )
        self.assertTrue(target.roles.filter(pk=inventory_role.pk).exists())
        self.assertNotEqual(target.session_version, previous_version)
        log_activity.assert_called_once()

    @patch("accounts.admin_views.log_activity")
    def test_invalid_role_ids_do_not_change_roles(self, log_activity):
        role_admin, _ = Role.objects.get_or_create(
            name=Role.ROLE_ADMIN,
            defaults={"is_admin": True},
        )
        role_admin.is_admin = True
        role_admin.save(update_fields=["is_admin"])
        self.admin.roles.add(role_admin)
        self.client.force_login(self.admin)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (
            timezone.now() + ADMIN_MODE_TTL
        ).timestamp()
        session.save()
        target = self._create_user("target@example.com", "Target")

        response = self.client.post(
            reverse("accounts:admin_user_detail", args=[target.pk]),
            {"action": "save_roles", "role_ids": ["invalid"]},
        )

        self.assertRedirects(
            response,
            reverse("accounts:admin_user_detail", args=[target.pk]),
        )
        self.assertFalse(target.roles.exists())
        log_activity.assert_not_called()

    @patch("accounts.admin_views.log_activity")
    def test_user_admin_cannot_act_on_super_admin_or_other_admin(self, log_activity):
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN,
            defaults={"is_admin": True},
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        role_admin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_ADMIN,
            defaults={"is_admin": True},
        )
        role_admin_role.is_admin = True
        role_admin_role.save(update_fields=["is_admin"])

        super_user = self._create_user("super@example.com", "Super")
        super_user.roles.add(super_role)
        other_admin = self._create_user("roleadmin@example.com", "RoleAdmin")
        other_admin.roles.add(role_admin_role)

        for target in (super_user, other_admin):
            for payload in (
                {"action": "ban", "reason": "Unauthorized"},
                {"action": "force_sign_out"},
            ):
                response = self.client.post(
                    reverse("accounts:admin_user_detail", args=[target.pk]),
                    payload,
                )
                self.assertEqual(response.status_code, 403)
                target.refresh_from_db()
                self.assertEqual(target.account_status, User.STATUS_ACTIVE)
                self.assertTrue(target.is_active)
        log_activity.assert_not_called()

        # Super Admin CAN act on other admin accounts
        self.client.force_login(super_user)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (
            timezone.now() + ADMIN_MODE_TTL
        ).timestamp()
        session.save()
        ok_resp = self.client.post(
            reverse("accounts:admin_user_detail", args=[other_admin.pk]),
            {"action": "force_sign_out"},
        )
        self.assertRedirects(
            ok_resp,
            reverse("accounts:admin_user_detail", args=[other_admin.pk]),
        )
        log_activity.assert_called_once()

    @patch("accounts.admin_views.log_activity")
    def test_role_admin_cannot_edit_super_admin_or_grant_super_admin(self, log_activity):
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN,
            defaults={"is_admin": True},
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        role_admin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_ADMIN,
            defaults={"is_admin": True},
        )
        role_admin_role.is_admin = True
        role_admin_role.save(update_fields=["is_admin"])

        self.admin.roles.add(role_admin_role)
        self.client.force_login(self.admin)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (
            timezone.now() + ADMIN_MODE_TTL
        ).timestamp()
        session.save()

        super_user = self._create_user("super2@example.com", "Super")
        super_user.roles.add(super_role)
        regular_user = self._create_user("regular@example.com", "Regular")

        resp_super = self.client.post(
            reverse("accounts:admin_user_detail", args=[super_user.pk]),
            {"action": "save_roles", "role_ids": []},
        )
        self.assertEqual(resp_super.status_code, 403)
        self.assertTrue(super_user.roles.filter(pk=super_role.pk).exists())

        resp_escalate = self.client.post(
            reverse("accounts:admin_user_detail", args=[regular_user.pk]),
            {"action": "save_roles", "role_ids": [str(super_role.pk)]},
        )
        self.assertEqual(resp_escalate.status_code, 403)
        self.assertFalse(regular_user.roles.exists())
        log_activity.assert_not_called()


class DjangoAdminProtectionTests(TestCase):
    def setUp(self):
        self.super_user = User.objects.create_user(
            email="django-super@example.com",
            password="test-password",
            first_name="Django",
            last_name="Super",
        )
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN,
            defaults={"is_admin": True},
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        self.super_user.roles.add(super_role)

        self.user_admin = User.objects.create_user(
            email="django-uadmin@example.com",
            password="test-password",
            first_name="User",
            last_name="Admin",
        )
        uadmin_role, _ = Role.objects.get_or_create(
            name=Role.USER_ADMIN,
            defaults={"is_admin": True},
        )
        uadmin_role.is_admin = True
        uadmin_role.save(update_fields=["is_admin"])
        self.user_admin.roles.add(uadmin_role)

    def test_django_admin_and_login_require_admin_mode_and_super_admin(self):
        if not settings.DJANGO_ADMIN_URL:
            self.skipTest("DJANGO_ADMIN_URL is disabled.")
        admin_index = f"/{settings.DJANGO_ADMIN_URL}"
        admin_login = f"/{settings.DJANGO_ADMIN_URL}login/"

        # Unauthenticated redirects to SnapBox login
        resp = self.client.get(admin_index)
        self.assertRedirects(resp, f"{reverse('accounts:login')}?next={admin_index}")
        resp_login = self.client.get(admin_login)
        self.assertRedirects(resp_login, f"{reverse('accounts:login')}?next={admin_login}")

        # Super Admin without Admin Mode redirects to admin_enter
        self.client.force_login(self.super_user)
        resp = self.client.get(admin_index)
        self.assertRedirects(resp, reverse("accounts:admin_enter"))
        resp_login = self.client.get(admin_login)
        self.assertRedirects(resp_login, reverse("accounts:admin_enter"))

        # User Admin WITH Admin Mode gets 403
        self.client.force_login(self.user_admin)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()
        resp = self.client.get(admin_index)
        self.assertEqual(resp.status_code, 403)

        # Super Admin WITH Admin Mode gets 200
        self.client.force_login(self.super_user)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()
        resp = self.client.get(admin_index)
        self.assertEqual(resp.status_code, 200)

    def test_domain_model_admins_are_read_only(self):
        req = RequestFactory().get("/")
        req.user = self.super_user
        for model in (Asset, Category, Holder, Assignment, LabelBatch, QRLabel, RepairLog):
            model_admin = django_admin.site._registry[model]
            self.assertFalse(model_admin.has_add_permission(req))
            self.assertFalse(model_admin.has_change_permission(req))
            self.assertFalse(model_admin.has_delete_permission(req))


class RateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            email="ratelimit@example.com",
            password="CorrectPassword!123",
            first_name="Rate",
            last_name="Limit",
        )
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN,
            defaults={"is_admin": True},
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        self.user.roles.add(super_role)

    def test_login_locks_out_after_five_failed_attempts(self):
        login_url = reverse("accounts:login")
        for idx in range(4):
            resp = self.client.post(
                login_url,
                {"username": "ratelimit@example.com", "password": f"wrong-{idx}"},
            )
            self.assertEqual(resp.status_code, 200)

        fifth = self.client.post(
            login_url,
            {"username": "ratelimit@example.com", "password": "wrong-4"},
        )
        self.assertEqual(fifth.status_code, 429)
        self.assertContains(fifth, "Too many failed login attempts", status_code=429)

        # Even valid password is blocked during lockout
        sixth = self.client.post(
            login_url,
            {"username": "ratelimit@example.com", "password": "CorrectPassword!123"},
        )
        self.assertEqual(sixth.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_registration_rate_limits_by_ip(self):
        register_url = reverse("accounts:register")
        for idx in range(5):
            resp = self.client.post(
                register_url,
                {"email": f"bad-{idx}", "first_name": "A", "last_name": "B"},
            )
            self.assertEqual(resp.status_code, 200)

        sixth = self.client.post(
            register_url,
            {
                "email": "fresh@example.com",
                "first_name": "Fresh",
                "last_name": "User",
                "password1": "Strong!Password842",
                "password2": "Strong!Password842",
            },
        )
        self.assertEqual(sixth.status_code, 429)
        self.assertFalse(User.objects.filter(email="fresh@example.com").exists())

    def test_admin_mode_password_lockout_persists_across_sessions(self):
        self.client.force_login(self.user)
        enter_url = reverse("accounts:admin_enter")
        for idx in range(4):
            resp = self.client.post(enter_url, {"password": f"wrong-{idx}"})
            self.assertEqual(resp.status_code, 200)

        fifth = self.client.post(enter_url, {"password": "wrong-4"})
        self.assertEqual(fifth.status_code, 429)
        self.assertContains(fifth, "Too many failed password attempts", status_code=429)

        # A brand-new session for the same user is still locked out
        fresh_client = Client()
        fresh_client.force_login(self.user)
        sixth = fresh_client.post(enter_url, {"password": "CorrectPassword!123"})
        self.assertEqual(sixth.status_code, 429)
        self.assertContains(sixth, "Too many failed password attempts", status_code=429)


class PrivacyAndAnonymizationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_registration_does_not_enumerate_existing_emails(self):
        existing = User.objects.create_user(
            email="taken@example.com",
            password="ExistingPassword!123",
            first_name="Existing",
            last_name="User",
            account_status=User.STATUS_ACTIVE,
            is_active=True,
        )
        register_url = reverse("accounts:register")
        resp_existing = self.client.post(
            register_url,
            {
                "email": "taken@example.com",
                "first_name": "Attacker",
                "last_name": "Probe",
                "password1": "Strong!Password842",
                "password2": "Strong!Password842",
                "terms": "on",
            },
            follow=True,
        )
        self.assertRedirects(resp_existing, reverse("accounts:login"))
        self.assertContains(resp_existing, "Your account request was submitted.")
        self.assertNotContains(resp_existing, "already exists")
        existing.refresh_from_db()
        self.assertEqual(existing.first_name, "Existing")
        self.assertTrue(existing.check_password("ExistingPassword!123"))

        resp_new = self.client.post(
            register_url,
            {
                "email": "brandnew@example.com",
                "first_name": "Brand",
                "last_name": "New",
                "password1": "Strong!Password842",
                "password2": "Strong!Password842",
                "terms": "on",
            },
            follow=True,
        )
        self.assertRedirects(resp_new, reverse("accounts:login"))
        self.assertContains(resp_new, "Your account request was submitted.")
        self.assertTrue(User.objects.filter(email="brandnew@example.com").exists())

    def test_ban_stores_reason_on_user_and_anonymize_erases_pii_without_breaking_chain(self):
        super_admin = User.objects.create_user(
            email="super-anon@example.com",
            password="test-password",
            first_name="Super",
            last_name="Admin",
        )
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        super_admin.roles.add(super_role)

        target = User.objects.create_user(
            email="victim@example.com",
            password="VictimPassword!123",
            first_name="Victim",
            last_name="Person",
        )
        inv_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        target.roles.add(inv_role)
        IdempotencyKey.objects.create(
            key="11111111-1111-1111-1111-111111111111",
            user=target,
            action="test.action",
            response_status=200,
            response_body={"ok": True},
        )

        self.client.force_login(super_admin)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()

        ban_resp = self.client.post(
            reverse("accounts:admin_user_detail", args=[target.pk]),
            {"action": "ban", "reason": "Policy violation with PII detail"},
        )
        self.assertRedirects(
            ban_resp, reverse("accounts:admin_user_detail", args=[target.pk])
        )
        target.refresh_from_db()
        self.assertEqual(target.ban_reason, "Policy violation with PII detail")
        ban_log = ActivityLog.objects.get(action="account.ban", entity_id=target.pk)
        self.assertNotIn("reason", ban_log.details)
        self.assertIn("reason_hash", ban_log.details)
        self.assertNotIn("email", ban_log.details)

        target.anonymize()
        target.refresh_from_db()
        self.assertEqual(target.email, f"deleted-{target.pk}@erased.invalid")
        self.assertEqual(target.first_name, "Deleted")
        self.assertEqual(target.last_name, "User")
        self.assertEqual(target.ban_reason, "")
        self.assertFalse(target.is_active)
        self.assertTrue(target.is_viewer_only)
        self.assertFalse(target.roles.exists())
        self.assertFalse(IdempotencyKey.objects.filter(user=target).exists())
        self.assertIsNone(ActivityLog.verify_chain())


@override_settings(
    MAILERS={
        "default": {
            "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        }
    }
)
class AuthFlowsAndAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            email="flow@example.com",
            password="InitialPassword!123",
            first_name="Flow",
            last_name="User",
            account_status=User.STATUS_ACTIVE,
            is_active=True,
        )

    def test_terms_must_be_accepted_to_register(self):
        resp = self.client.post(
            reverse("accounts:register"),
            {
                "email": "noterms@example.com",
                "first_name": "No",
                "last_name": "Terms",
                "password1": "Strong!Password842",
                "password2": "Strong!Password842",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "You must agree to the Terms")
        self.assertFalse(User.objects.filter(email="noterms@example.com").exists())

        self.client.post(reverse("accounts:accept_terms"), {"action": "accept"})
        ok_resp = self.client.post(
            reverse("accounts:register"),
            {
                "email": "acceptedterms@example.com",
                "first_name": "Yes",
                "last_name": "Terms",
                "password1": "Strong!Password842",
                "password2": "Strong!Password842",
            },
        )
        self.assertRedirects(ok_resp, reverse("accounts:login"))
        self.assertTrue(User.objects.filter(email="acceptedterms@example.com").exists())

    def test_cannot_assign_roles_to_pending_or_viewer_only_accounts(self):
        role_admin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_ADMIN, defaults={"is_admin": True}
        )
        role_admin_role.is_admin = True
        role_admin_role.save(update_fields=["is_admin"])
        inv_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)

        admin = User.objects.create_user(
            email="radmin-guard@example.com",
            password="test-password",
            first_name="Role",
            last_name="Admin",
        )
        admin.roles.add(role_admin_role)

        pending = User.objects.create_user(
            email="pending-role@example.com",
            password="test-password",
            first_name="Pend",
            last_name="Ing",
            account_status=User.STATUS_PENDING,
            is_active=False,
        )
        viewer = User.objects.create_user(
            email="viewer-role@example.com",
            password="test-password",
            first_name="View",
            last_name="Er",
            is_viewer_only=True,
        )

        with self.assertRaises(ValidationError):
            UserRole.objects.create(user=viewer, role=inv_role)

        self.client.force_login(admin)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()

        for target in (pending, viewer):
            resp = self.client.post(
                reverse("accounts:admin_user_detail", args=[target.pk]),
                {"action": "save_roles", "role_ids": [str(inv_role.pk)]},
            )
            self.assertRedirects(
                resp, reverse("accounts:admin_user_detail", args=[target.pk])
            )
            self.assertFalse(target.roles.exists())

    def test_password_reset_flow_updates_password_and_rotates_session_version(self):
        old_version = self.user.session_version
        resp_req = self.client.post(
            reverse("accounts:password_reset"), {"email": "flow@example.com"}
        )
        self.assertRedirects(resp_req, reverse("accounts:verify"))
        self.assertEqual(len(mail.outbox), 1)
        code = re.search(r"\b\d{6}\b", mail.outbox[0].body).group()

        resp_verify = self.client.post(reverse("accounts:verify"), {"code": code})
        self.assertRedirects(resp_verify, reverse("accounts:password_reset_confirm"))

        resp_confirm = self.client.post(
            reverse("accounts:password_reset_confirm"),
            {
                "new_password1": "BrandNewPass!987",
                "new_password2": "BrandNewPass!987",
            },
        )
        self.assertRedirects(resp_confirm, reverse("accounts:success"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("BrandNewPass!987"))
        self.assertNotEqual(self.user.session_version, old_version)
        self.assertTrue(
            ActivityLog.objects.filter(action="auth.password_reset", entity_id=self.user.pk).exists()
        )

    def test_profile_and_security_views_update_account_and_log_activity(self):
        self.client.force_login(self.user)
        prof_resp = self.client.post(
            reverse("accounts:profile"), {"first_name": "Updated", "last_name": "Name"}
        )
        self.assertRedirects(prof_resp, reverse("core:menu"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Updated")
        self.assertTrue(
            ActivityLog.objects.filter(action="account.profile.update", entity_id=self.user.pk).exists()
        )

        old_version = self.user.session_version
        sec_resp = self.client.post(
            reverse("accounts:security"),
            {"action": "revoke_sessions"},
        )
        self.assertRedirects(sec_resp, reverse("accounts:security"))
        self.user.refresh_from_db()
        self.assertNotEqual(self.user.session_version, old_version)
        self.assertTrue(
            ActivityLog.objects.filter(action="account.sessions.revoke", entity_id=self.user.pk).exists()
        )

    def test_auth_and_admin_mode_events_log_to_activity_log(self):
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        self.user.roles.add(super_role)

        # Failed login
        self.client.post(
            reverse("accounts:login"),
            {"username": "flow@example.com", "password": "WrongPassword!"},
        )
        # Successful login
        self.client.post(
            reverse("accounts:login"),
            {"username": "flow@example.com", "password": "InitialPassword!123"},
        )
        # Enter & exit Admin Mode
        self.client.post(
            reverse("accounts:admin_enter"), {"password": "InitialPassword!123"}
        )
        code = re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()
        self.client.post(reverse("accounts:admin_verify"), {"code": code})
        self.client.post(reverse("accounts:admin_exit"))
        self.client.post(reverse("accounts:logout"))

        for action in (
            "auth.login_failed",
            "auth.login",
            "admin_mode.enter",
            "admin_mode.exit",
            "auth.logout",
        ):
            self.assertTrue(
                ActivityLog.objects.filter(action=action, entity_id=self.user.pk).exists(),
                f"Missing audit log for {action}",
            )
        self.assertIsNone(ActivityLog.verify_chain())

    def test_login_required_middleware_allows_public_and_protects_private_routes(self):
        for url in (
            reverse("accounts:login"),
            reverse("accounts:register"),
            reverse("accounts:terms"),
            reverse("accounts:password_reset"),
            reverse("offline"),
            "/manifest.json",
            "/serviceworker.js",
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"{url} should be public")

        for protected_url in (reverse("core:home"), reverse("assets:inventory")):
            resp = self.client.get(protected_url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse("accounts:login"), resp.url)

    def test_active_session_count_uses_indexed_user_session_without_decoding_sessions(self):
        from django.contrib.sessions.models import Session
        from accounts.admin_views import _active_session_count
        from accounts.models import UserSession
        from core.views.admin import _active_admin_session_count

        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        self.user.roles.add(super_role)

        self.assertEqual(_active_session_count(self.user), 0)
        self.client.post(
            reverse("accounts:login"),
            {"username": "flow@example.com", "password": "InitialPassword!123"},
        )
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 1)

        with patch.object(
            Session,
            "get_decoded",
            side_effect=AssertionError("Must not decode django_session rows"),
        ):
            self.assertEqual(_active_session_count(self.user), 1)
            self.assertGreaterEqual(_active_admin_session_count(timezone.now()), 1)

        # Enter Admin Mode and verify admin session count tracks it
        self.client.post(
            reverse("accounts:admin_enter"), {"password": "InitialPassword!123"}
        )
        code = re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()
        self.client.post(reverse("accounts:admin_verify"), {"code": code})
        self.assertIsNotNone(
            UserSession.objects.get(user=self.user).admin_mode_expires_at
        )

        # Logout deletes the tracked session cleanly
        self.client.post(reverse("accounts:logout"))
        self.assertEqual(_active_session_count(self.user), 0)

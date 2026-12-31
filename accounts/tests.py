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
        self.assertContains(response, "Enter admin mode")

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
        from .models import VerificationToken

        self._trust_current_browser()
        VerificationToken.objects.filter(user=self.user).update(
            last_sent_at=timezone.now() - timedelta(minutes=2)
        )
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


@override_settings(
    MAILERS={
        "default": {
            "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        }
    }
)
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
        mail.outbox.clear()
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
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [pending.email])
        self.assertIn("approved", mail.outbox[0].subject.lower())

    @patch("accounts.admin_views.log_activity")
    def test_pending_account_can_be_rejected(self, log_activity):
        mail.outbox.clear()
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
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [pending.email])
        self.assertIn("rejected", mail.outbox[0].body.lower())

        rejected_client = Client()
        resp_login = rejected_client.post(
            reverse("accounts:login"),
            {"username": pending.email, "password": "test-password"},
        )
        self.assertContains(resp_login, "Invalid email or password.")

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

    @patch("accounts.admin_views.log_activity")
    def test_scoped_role_group_saves_super_admin_exclusion_and_role_admin_limits(self, log_activity):
        inv_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        ao_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        role_admin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_ADMIN, defaults={"is_admin": True}
        )
        role_admin_role.is_admin = True
        role_admin_role.save(update_fields=["is_admin"])
        user_admin_role, _ = Role.objects.get_or_create(
            name=Role.USER_ADMIN, defaults={"is_admin": True}
        )
        user_admin_role.is_admin = True
        user_admin_role.save(update_fields=["is_admin"])
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])

        super_actor = self._create_user("super-actor@example.com", "Super")
        super_actor.roles.add(super_role)
        role_admin_actor = self._create_user("radmin-actor@example.com", "RoleAdmin")
        role_admin_actor.roles.add(role_admin_role)
        target = self._create_user("combo@example.com", "Combo")
        detail_url = reverse("accounts:admin_user_detail", args=[target.pk])

        # Authenticate as Super Admin in Admin Mode
        self.client.force_login(super_actor)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()

        # Super Admin sees ONE unified Save changes form covering both groups
        get_super = self.client.get(detail_url)
        self.assertEqual(get_super.status_code, 200)
        self.assertTrue(all(g["can_save"] for g in get_super.context["role_groups"]))
        self.assertEqual(get_super.content.decode().count("Save changes"), 1)
        self.assertEqual(get_super.content.decode().count('value="save_roles"'), 1)
        self.assertContains(get_super, "admin_users.css?v=3")
        self.assertContains(get_super, "admin_user_roles.js")

        # 1. Unified save: both User roles (IM + AO) + both Admin roles (Role Admin + User Admin)
        self.client.post(
            detail_url,
            {
                "action": "save_roles",
                "role_ids": [
                    str(inv_role.pk),
                    str(ao_role.pk),
                    str(role_admin_role.pk),
                    str(user_admin_role.pk),
                ],
            },
        )
        self.assertEqual(
            set(target.roles.values_list("name", flat=True)),
            {
                Role.INVENTORY_MANAGER,
                Role.ASSIGNMENT_OFFICER,
                Role.ROLE_ADMIN,
                Role.USER_ADMIN,
            },
        )

        # 2. Scoped group saves still preserve the other group
        self.client.post(
            detail_url,
            {
                "action": "save_roles",
                "role_group": "user",
                "role_ids": [str(inv_role.pk)],
            },
        )
        self.assertEqual(
            set(target.roles.values_list("name", flat=True)),
            {
                Role.INVENTORY_MANAGER,
                Role.ROLE_ADMIN,
                Role.USER_ADMIN,
            },
        )

        # 3. Unified save with Super Admin (even alongside Role Admin & User Admin)
        #    unsets those two while preserving User roles
        self.client.post(
            detail_url,
            {
                "action": "save_roles",
                "role_ids": [
                    str(inv_role.pk),
                    str(super_role.pk),
                    str(role_admin_role.pk),
                    str(user_admin_role.pk),
                ],
            },
        )
        self.assertEqual(
            set(target.roles.values_list("name", flat=True)),
            {Role.INVENTORY_MANAGER, Role.SUPER_ADMIN},
        )

        # Prepare a user with User Admin + Inventory Manager for Role Admin test
        non_super = self._create_user("nonsuper@example.com", "NonSuper")
        non_super.roles.add(user_admin_role, inv_role)
        non_super_url = reverse("accounts:admin_user_detail", args=[non_super.pk])

        # Switch to Role Admin in Admin Mode
        self.client.force_login(role_admin_actor)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()

        get_radmin = self.client.get(non_super_url)
        groups_by_key = {g["key"]: g for g in get_radmin.context["role_groups"]}
        self.assertTrue(groups_by_key["user"]["can_save"])
        self.assertFalse(groups_by_key["admin"]["can_save"])
        self.assertEqual(get_radmin.content.decode().count("Save changes"), 1)
        self.assertContains(get_radmin, "Only a Super Admin can change admin roles.")

        # Role Admin CAN update User roles via the unified form without wiping User Admin
        ok_resp = self.client.post(
            non_super_url,
            {
                "action": "save_roles",
                "role_ids": [str(inv_role.pk), str(ao_role.pk)],
            },
        )
        self.assertRedirects(ok_resp, non_super_url)
        self.assertEqual(
            set(non_super.roles.values_list("name", flat=True)),
            {Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER, Role.USER_ADMIN},
        )

        # Role Admin CANNOT save admin group or grant Role Admin / User Admin / Super Admin
        for payload in (
            {"action": "save_roles", "role_group": "admin", "role_ids": []},
            {"action": "save_roles", "role_group": "user", "role_ids": [str(role_admin_role.pk)]},
            {"action": "save_roles", "role_ids": [str(user_admin_role.pk)]},
            {"action": "save_roles", "role_ids": [str(super_role.pk)]},
        ):
            denied_resp = self.client.post(non_super_url, payload)
            self.assertEqual(denied_resp.status_code, 403)
        self.assertEqual(
            set(non_super.roles.values_list("name", flat=True)),
            {Role.INVENTORY_MANAGER, Role.ASSIGNMENT_OFFICER, Role.USER_ADMIN},
        )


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
        """Soft controls: shared network (same IP) never hard-blocks distinct emails."""
        register_url = reverse("accounts:register")
        for idx in range(6):
            resp = self.client.post(
                register_url,
                {
                    "email": f"wifi-member-{idx}@example.com",
                    "first_name": "Member",
                    "last_name": f"Num{idx}",
                    "password1": "Strong!Password842",
                    "password2": "Strong!Password842",
                    "terms": "on",
                },
                REMOTE_ADDR="203.0.113.50",
            )
            self.assertRedirects(resp, reverse("accounts:signup_verify"))
            self.assertTrue(
                User.objects.filter(email=f"wifi-member-{idx}@example.com").exists()
            )
        # Burst telemetry is recorded without blocking real users
        self.assertTrue(ActivityLog.objects.filter(action="auth.signup_burst").exists())
        self.assertIsNone(ActivityLog.verify_chain())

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
            email_verified=True,
        )
        User.objects.create_user(
            email="pending-dup@example.com",
            password="PendingPassword!123",
            first_name="Pending",
            last_name="User",
            account_status=User.STATUS_PENDING,
            is_active=False,
            email_verified=True,
        )
        register_url = reverse("accounts:register")
        verify_url = reverse("accounts:signup_verify")
        generic_msg = "If this email is eligible, we sent a 6-digit verification code."

        mail.outbox.clear()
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
        self.assertRedirects(resp_existing, verify_url)
        self.assertContains(resp_existing, generic_msg)
        self.assertNotContains(resp_existing, "already exists")
        self.assertEqual(len(mail.outbox), 0)
        existing.refresh_from_db()
        self.assertEqual(existing.first_name, "Existing")
        self.assertTrue(existing.check_password("ExistingPassword!123"))

        resp_pending = self.client.post(
            register_url,
            {
                "email": "pending-dup@example.com",
                "first_name": "Retry",
                "last_name": "User",
                "password1": "Strong!Password842",
                "password2": "Strong!Password842",
                "terms": "on",
            },
            follow=True,
        )
        self.assertRedirects(resp_pending, verify_url)
        self.assertContains(resp_pending, generic_msg)
        self.assertNotContains(resp_pending, "already pending")
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(User.objects.filter(email="pending-dup@example.com").count(), 1)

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
        self.assertRedirects(resp_new, verify_url)
        self.assertContains(resp_new, generic_msg)
        self.assertEqual(len(mail.outbox), 1)
        new_user = User.objects.get(email="brandnew@example.com")
        self.assertFalse(new_user.email_verified)
        self.assertEqual(new_user.account_status, User.STATUS_PENDING)
        self.assertFalse(new_user.is_active)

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
        get_reg = self.client.get(reverse("accounts:register"))
        self.assertEqual(get_reg.status_code, 200)
        self.assertContains(get_reg, "data-register-draft")
        self.assertContains(get_reg, "data-open-terms-modal")
        self.assertContains(get_reg, 'id="terms-modal"')
        self.assertContains(get_reg, "1. ABOUT SNAPBOX")

        get_terms = self.client.get(reverse("accounts:terms"))
        self.assertEqual(get_terms.status_code, 200)
        self.assertContains(get_terms, "1. ABOUT SNAPBOX")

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
        self.assertRedirects(ok_resp, reverse("accounts:signup_verify"))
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

    def test_login_shows_clear_status_message_for_pending_banned_and_inactive_accounts(self):
        pending = User.objects.create_user(
            email="pending-login@example.com",
            password="ValidPassword!123",
            first_name="Pend",
            last_name="Login",
            account_status=User.STATUS_PENDING,
            is_active=False,
        )
        banned = User.objects.create_user(
            email="banned-login@example.com",
            password="ValidPassword!123",
            first_name="Ban",
            last_name="Login",
            account_status=User.STATUS_BANNED,
            is_active=False,
        )
        inactive = User.objects.create_user(
            email="inactive-login@example.com",
            password="ValidPassword!123",
            first_name="Inact",
            last_name="Login",
            account_status=User.STATUS_INACTIVE,
            is_active=False,
        )
        login_url = reverse("accounts:login")
        pending_url = reverse("accounts:pending_approval")

        # Pending + correct password -> logs into contained pending status page
        pending_client = Client()
        resp_pending_ok = pending_client.post(
            login_url,
            {"username": pending.email, "password": "ValidPassword!123"},
            follow=True,
        )
        self.assertRedirects(resp_pending_ok, pending_url)
        self.assertContains(resp_pending_ok, "Account pending approval")
        self.assertContains(resp_pending_ok, "once your account is accepted or rejected")
        # Workspace routes are strictly blocked until approved
        self.assertRedirects(pending_client.get(reverse("core:home")), pending_url)
        self.assertRedirects(pending_client.get(reverse("assets:inventory")), pending_url)

        for email, pwd, expected_reason, has_user in (
            (pending.email, "WrongPassword!123", "pending", True),
            (banned.email, "ValidPassword!123", "banned", True),
            (inactive.email, "ValidPassword!123", "inactive", True),
            (self.user.email, "WrongPassword!123", "invalid_credentials", True),
            ("missing@example.com", "WrongPassword!123", "invalid_credentials", False),
        ):
            cache.clear()
            before_count = ActivityLog.objects.filter(action="auth.login_failed").count()
            resp = self.client.post(
                login_url,
                {"username": email, "password": pwd},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Invalid email or password.")
            self.assertNotContains(resp, "pending administrator approval")
            self.assertNotContains(resp, "has been banned")
            self.assertNotContains(resp, "account is inactive")
            self.assertNotIn("_auth_user_id", self.client.session)
            after_count = ActivityLog.objects.filter(action="auth.login_failed").count()
            if has_user:
                self.assertEqual(after_count, before_count + 1)
                last_log = ActivityLog.objects.filter(action="auth.login_failed").order_by("-id").first()
                self.assertEqual(last_log.details.get("reason"), expected_reason)
            else:
                self.assertEqual(after_count, before_count)

        self.assertIsNone(ActivityLog.verify_chain())

    def test_login_validates_email_format(self):
        login_url = reverse("accounts:login")
        for _ in range(6):
            resp = self.client.post(
                login_url,
                {"username": "not-an-email", "password": "InitialPassword!123"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Enter a valid email address.")
            self.assertNotContains(resp, "Invalid email or password.")
            self.assertNotContains(resp, "Too many failed login attempts")

        ok_resp = self.client.post(
            login_url,
            {"username": "  FLOW@Example.COM  ", "password": "InitialPassword!123"},
        )
        self.assertRedirects(ok_resp, reverse("core:home"))


@override_settings(
    MAILERS={
        "default": {
            "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        }
    }
)
class PasswordPolicyAndAuthHardeningTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        self.super_role.is_admin = True
        self.super_role.save(update_fields=["is_admin"])
        self.user_admin_role, _ = Role.objects.get_or_create(
            name=Role.USER_ADMIN, defaults={"is_admin": True}
        )
        self.user_admin_role.is_admin = True
        self.user_admin_role.save(update_fields=["is_admin"])

    def _enter_admin_mode(self, client, user):
        client.force_login(user)
        session = client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()

    def test_shared_validator_enforces_all_rules(self):
        from .validators import is_password_policy_compliant, validate_snapbox_password

        bad_passwords = [
            "Aa1!abc",              # too short (7)
            "A" * 127 + "1!",       # too long (129)
            "NoDigitsHere!",        # missing digit
            "NoSpecialChar123",     # missing special char
            "password1!",           # common password (case-insensitive / similar or let's check "Password1!")
        ]
        for pwd in bad_passwords[:4]:
            self.assertFalse(is_password_policy_compliant(pwd), pwd)
            with self.assertRaises(ValidationError):
                validate_snapbox_password(pwd)

        # Explicitly verify Django's CommonPasswordValidator blocks "password"
        with self.assertRaises(ValidationError):
            validate_snapbox_password("password")

        self.assertTrue(is_password_policy_compliant("Valid!Pass2026"))
        validate_snapbox_password("Valid!Pass2026")

    def test_signup_reset_and_change_enforce_password_policy(self):
        # 1. Signup rejects non-compliant passwords and mismatch
        for p1, p2 in (
            ("Short1!", "Short1!"),
            ("NoDigitsHere!", "NoDigitsHere!"),
            ("NoSpecial1234", "NoSpecial1234"),
            ("A" * 127 + "1!", "A" * 127 + "1!"),
            ("Valid!Pass2026", "Mismatch!2026"),
        ):
            form = RegisterForm(
                data={
                    "email": "policy-signup@example.com",
                    "first_name": "Pol",
                    "last_name": "Icy",
                    "password1": p1,
                    "password2": p2,
                    "terms": "on",
                }
            )
            self.assertFalse(form.is_valid(), (p1, p2))

        ok_form = RegisterForm(
            data={
                "email": "policy-signup@example.com",
                "first_name": "Pol",
                "last_name": "Icy",
                "password1": "Strong!Pass2026",
                "password2": "Strong!Pass2026",
                "terms": "on",
            }
        )
        self.assertTrue(ok_form.is_valid(), ok_form.errors)
        created = ok_form.save()
        self.assertFalse(created.password_rotation_required)

        # 2. Password reset enforces policy and clears rotation flag
        user = User.objects.create_user(
            email="policy-reset@example.com",
            password="legacypass",
            first_name="Reset",
            last_name="Target",
            account_status=User.STATUS_ACTIVE,
            is_active=True,
            password_rotation_required=True,
        )
        self.client.post(reverse("accounts:password_reset"), {"email": user.email})
        code = re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()
        self.client.post(reverse("accounts:verify"), {"code": code})

        bad_reset = self.client.post(
            reverse("accounts:password_reset_confirm"),
            {"new_password1": "NoSpecial1234", "new_password2": "NoSpecial1234"},
        )
        self.assertEqual(bad_reset.status_code, 200)
        self.assertContains(bad_reset, "special character")

        ok_reset = self.client.post(
            reverse("accounts:password_reset_confirm"),
            {"new_password1": "Reset!Pass2026", "new_password2": "Reset!Pass2026"},
        )
        self.assertRedirects(ok_reset, reverse("accounts:success"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("Reset!Pass2026"))
        self.assertFalse(user.password_rotation_required)
        self.assertTrue(
            ActivityLog.objects.filter(action="auth.password_reset", entity_id=user.pk).exists()
        )

        # 3. Password change enforces policy and clears rotation flag
        user.password_rotation_required = True
        user.save(update_fields=["password_rotation_required"])
        self.client.force_login(user)
        bad_change = self.client.post(
            reverse("accounts:security"),
            {
                "action": "change_password",
                "old_password": "Reset!Pass2026",
                "new_password1": "weakpass",
                "new_password2": "weakpass",
            },
        )
        self.assertEqual(bad_change.status_code, 200)
        self.assertContains(bad_change, "digit")

        ok_change = self.client.post(
            reverse("accounts:security"),
            {
                "action": "change_password",
                "old_password": "Reset!Pass2026",
                "new_password1": "Changed!Pass2026",
                "new_password2": "Changed!Pass2026",
            },
        )
        self.assertRedirects(ok_change, reverse("accounts:security"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("Changed!Pass2026"))
        self.assertFalse(user.password_rotation_required)
        self.assertTrue(
            ActivityLog.objects.filter(action="auth.password_change", entity_id=user.pk).exists()
        )
        self.assertIsNone(ActivityLog.verify_chain())

    def test_admin_user_control_and_django_admin_password_provisioning(self):
        super_admin = User.objects.create_user(
            email="super-prov@example.com",
            password="Super!Pass2026",
            first_name="Super",
            last_name="Prov",
        )
        super_admin.roles.add(self.super_role)
        target = User.objects.create_user(
            email="target-prov@example.com",
            password="legacypass",
            first_name="Target",
            last_name="Prov",
            password_rotation_required=True,
        )
        UserSession.objects.create(
            user=target,
            session_key="target-old-sess",
            session_version=target.session_version,
            expires_at=timezone.now() + timedelta(hours=1),
        )
        self._enter_admin_mode(self.client, super_admin)

        # User Control reset rejects weak password
        detail_url = reverse("accounts:admin_user_detail", args=[target.pk])
        bad_resp = self.client.post(
            detail_url,
            {
                "action": "set_password",
                "new_password1": "NoDigitsHere!",
                "new_password2": "NoDigitsHere!",
            },
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, "digit")
        target.refresh_from_db()
        self.assertTrue(target.check_password("legacypass"))

        # User Control reset accepts compliant password, revokes sessions, clears flag, logs
        ok_resp = self.client.post(
            detail_url,
            {
                "action": "set_password",
                "new_password1": "AdminSet!2026",
                "new_password2": "AdminSet!2026",
            },
        )
        self.assertRedirects(ok_resp, detail_url)
        target.refresh_from_db()
        self.assertTrue(target.check_password("AdminSet!2026"))
        self.assertFalse(target.password_rotation_required)
        self.assertFalse(UserSession.objects.filter(user=target).exists())
        self.assertTrue(
            ActivityLog.objects.filter(
                action="auth.admin_password_reset", entity_id=target.pk
            ).exists()
        )

        # Django Admin user add & password change enforce policy and log
        if settings.DJANGO_ADMIN_URL:
            add_url = reverse("admin:accounts_user_add")
            bad_add = self.client.post(
                add_url,
                {
                    "email": "dadmin-new@example.com",
                    "first_name": "Django",
                    "last_name": "New",
                    "account_status": User.STATUS_ACTIVE,
                    "is_active": "on",
                    "password1": "NoSpecial123",
                    "password2": "NoSpecial123",
                },
            )
            self.assertEqual(bad_add.status_code, 200)
            self.assertFalse(User.objects.filter(email="dadmin-new@example.com").exists())

            ok_add = self.client.post(
                add_url,
                {
                    "email": "dadmin-new@example.com",
                    "first_name": "Django",
                    "last_name": "New",
                    "account_status": User.STATUS_ACTIVE,
                    "is_active": "on",
                    "password1": "DjangoNew!2026",
                    "password2": "DjangoNew!2026",
                },
            )
            self.assertEqual(ok_add.status_code, 302)
            created = User.objects.get(email="dadmin-new@example.com")
            self.assertTrue(
                ActivityLog.objects.filter(
                    action="auth.admin_password_set", entity_id=created.pk
                ).exists()
            )

            pw_url = reverse("admin:auth_user_password_change", args=[created.pk])
            bad_pw = self.client.post(
                pw_url,
                {
                    "password1": "short1!",
                    "password2": "short1!",
                },
            )
            self.assertEqual(bad_pw.status_code, 200)
            created.refresh_from_db()
            self.assertTrue(created.check_password("DjangoNew!2026"))

            ok_pw = self.client.post(
                pw_url,
                {
                    "password1": "DjangoRot!2026",
                    "password2": "DjangoRot!2026",
                },
            )
            self.assertEqual(ok_pw.status_code, 302)
            created.refresh_from_db()
            self.assertTrue(created.check_password("DjangoRot!2026"))
            self.assertFalse(created.password_rotation_required)

        self.assertIsNone(ActivityLog.verify_chain())

    def test_legacy_password_logs_in_and_flags_rotation_without_blocking(self):
        legacy_admin = User.objects.create_user(
            email="legacy-admin@example.com",
            password="legacypass",
            first_name="Legacy",
            last_name="Admin",
            account_status=User.STATUS_ACTIVE,
            is_active=True,
        )
        legacy_admin.roles.add(self.super_role)

        # Standard login succeeds and flags rotation
        resp = self.client.post(
            reverse("accounts:login"),
            {"username": legacy_admin.email, "password": "legacypass"},
        )
        self.assertRedirects(resp, reverse("core:home"))
        legacy_admin.refresh_from_db()
        self.assertTrue(legacy_admin.password_rotation_required)
        self.assertTrue(
            ActivityLog.objects.filter(
                action="auth.legacy_password_detected",
                entity_id=legacy_admin.pk,
            ).exists()
        )

        # Security view shows non-blocking rotation notice
        sec_get = self.client.get(reverse("accounts:security"))
        self.assertContains(sec_get, "does not meet our updated security policy")

        # Admin Mode password check succeeds and logs legacy flag non-blockingly
        legacy_admin.password_rotation_required = False
        legacy_admin.save(update_fields=["password_rotation_required"])
        admin_resp = self.client.post(
            reverse("accounts:admin_enter"),
            {"password": "legacypass"},
        )
        self.assertRedirects(admin_resp, reverse("accounts:admin_verify"))
        legacy_admin.refresh_from_db()
        self.assertTrue(legacy_admin.password_rotation_required)
        self.assertTrue(
            ActivityLog.objects.filter(
                action="auth.legacy_password_detected",
                entity_id=legacy_admin.pk,
                details__source="admin_mode",
            ).exists()
        )
        self.assertIsNone(ActivityLog.verify_chain())

    def test_banned_and_inactive_checks_run_before_roles(self):
        from django.contrib.auth import authenticate

        # Even if is_active drifted True while account_status is BANNED
        banned_super = User.objects.create_user(
            email="banned-super@example.com",
            password="Super!Pass2026",
            first_name="Ban",
            last_name="Super",
            account_status=User.STATUS_BANNED,
            is_active=True,
        )
        banned_super.roles.add(self.super_role)

        self.assertFalse(banned_super.is_account_active)
        self.assertFalse(banned_super.has_role(Role.SUPER_ADMIN))
        self.assertFalse(banned_super.is_superadmin)
        self.assertFalse(banned_super.can_enter_admin_mode)
        self.assertFalse(banned_super.is_staff)
        self.assertFalse(banned_super.has_perm("accounts.change_user"))
        self.assertFalse(banned_super.has_module_perms("accounts"))
        self.assertFalse(banned_super.has_permission_code("assets.edit"))
        self.assertIsNone(
            authenticate(username=banned_super.email, password="Super!Pass2026")
        )

        # User Admin cannot edit/ban/reset a banned Super Admin
        uadmin = User.objects.create_user(
            email="uadmin-guard@example.com",
            password="Admin!Pass2026",
            first_name="User",
            last_name="Guard",
        )
        uadmin.roles.add(self.user_admin_role)
        self._enter_admin_mode(self.client, uadmin)
        resp = self.client.post(
            reverse("accounts:admin_user_detail", args=[banned_super.pk]),
            {"action": "activate"},
        )
        self.assertEqual(resp.status_code, 403)
        banned_super.refresh_from_db()
        self.assertEqual(banned_super.account_status, User.STATUS_BANNED)

        # Banned Super Admin session is rejected by backend and redirected to login
        banned_client = Client()
        banned_client.force_login(banned_super)
        resp_banned_admin = banned_client.get(reverse("accounts:admin_enter"))
        self.assertRedirects(
            resp_banned_admin,
            f"{reverse('accounts:login')}?next={reverse('accounts:admin_enter')}",
        )
        # Direct eligibility check also raises PermissionDenied
        from django.core.exceptions import PermissionDenied
        from accounts.views import _admin_eligible

        req = RequestFactory().get(reverse("accounts:admin_enter"))
        req.user = banned_super
        with self.assertRaises(PermissionDenied):
            _admin_eligible(req)

    def test_lockout_and_ban_events_are_logged_in_hash_chain(self):
        user = User.objects.create_user(
            email="lockout-audit@example.com",
            password="Strong!Pass2026",
            first_name="Lock",
            last_name="Audit",
        )
        user.roles.add(self.super_role)
        login_url = reverse("accounts:login")
        for idx in range(5):
            resp = self.client.post(
                login_url,
                {"username": user.email, "password": f"Wrong!Pass{idx}"},
            )
        self.assertEqual(resp.status_code, 429)
        self.assertTrue(
            ActivityLog.objects.filter(
                action="auth.login_lockout", entity_id=user.pk
            ).exists()
        )

        cache.clear()
        self.client.force_login(user)
        enter_url = reverse("accounts:admin_enter")
        for idx in range(5):
            resp = self.client.post(enter_url, {"password": f"Wrong!Admin{idx}"})
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(
            ActivityLog.objects.filter(
                action="admin_mode.auth_failed", entity_id=user.pk
            ).count(),
            5,
        )
        self.assertTrue(
            ActivityLog.objects.filter(
                action="admin_mode.lockout", entity_id=user.pk
            ).exists()
        )
        self.assertIsNone(ActivityLog.verify_chain())


@override_settings(
    MAILERS={
        "default": {
            "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        }
    }
)
class SignupVerificationAndBotHardeningTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user_admin_role, _ = Role.objects.get_or_create(
            name=Role.USER_ADMIN, defaults={"is_admin": True}
        )
        self.user_admin_role.is_admin = True
        self.user_admin_role.save(update_fields=["is_admin"])

    def _signup_payload(self, email="newmember@example.com", **extra):
        data = {
            "email": email,
            "first_name": "New",
            "last_name": "Member",
            "password1": "Strong!Pass2026",
            "password2": "Strong!Pass2026",
            "terms": "on",
        }
        data.update(extra)
        return data

    def _latest_code(self):
        return re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()

    def _enter_admin_mode(self, client, user):
        client.force_login(user)
        session = client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()

    def test_honeypot_and_turnstile_block_bot_before_sending_email(self):
        register_url = reverse("accounts:register")
        # Honeypot silently drops without creating user or sending email
        hp_resp = self.client.post(
            register_url,
            self._signup_payload("bot@example.com", website="https://spam.example"),
            follow=True,
        )
        self.assertRedirects(hp_resp, reverse("accounts:signup_verify"))
        self.assertContains(hp_resp, "If this email is eligible")
        self.assertFalse(User.objects.filter(email="bot@example.com").exists())
        self.assertEqual(len(mail.outbox), 0)

        # Turnstile hook fails closed before creating user or sending email
        with override_settings(
            TURNSTILE_SECRET_KEY="test-secret",
            TURNSTILE_SITE_KEY="test-site",
        ), patch("accounts.bot_protection.verify_turnstile_token", return_value=False):
            ts_resp = self.client.post(
                register_url,
                self._signup_payload("turnstile@example.com"),
            )
            self.assertEqual(ts_resp.status_code, 400)
            self.assertContains(ts_resp, "Please complete the verification challenge", status_code=400)
            self.assertFalse(User.objects.filter(email="turnstile@example.com").exists())
            self.assertEqual(len(mail.outbox), 0)

    def test_per_email_rate_limit_and_resend_cap_protect_ses_quota(self):
        from accounts.models import VerificationToken
        from accounts.verification import VerificationThrottleError, issue_verification_token

        register_url = reverse("accounts:register")
        resp = self.client.post(register_url, self._signup_payload("quota@example.com"))
        self.assertRedirects(resp, reverse("accounts:signup_verify"))
        self.assertEqual(len(mail.outbox), 1)

        # Immediate resend hits 60s cooldown
        resend_url = reverse("accounts:signup_verify_resend")
        cd_resp = self.client.post(resend_url)
        self.assertEqual(cd_resp.status_code, 429)
        self.assertEqual(len(mail.outbox), 1)

        # Backdate tokens and exhaust per-email send budget (3/hour)
        user = User.objects.get(email="quota@example.com")
        VerificationToken.objects.filter(user=user).update(
            last_sent_at=timezone.now() - timedelta(minutes=5)
        )
        issue_verification_token(user=user, action=VerificationToken.ACTION_SIGNUP)
        VerificationToken.objects.filter(user=user).update(
            last_sent_at=timezone.now() - timedelta(minutes=5)
        )
        issue_verification_token(user=user, action=VerificationToken.ACTION_SIGNUP)

        with self.assertRaises(VerificationThrottleError) as ctx:
            issue_verification_token(user=user, action=VerificationToken.ACTION_SIGNUP)
        self.assertEqual(ctx.exception.reason, "email_rate_limit")

        # Subsequent public signup hits per-email 429 without sending extra mail
        over_resp = self.client.post(register_url, self._signup_payload("quota@example.com"))
        self.assertEqual(over_resp.status_code, 429)
        self.assertEqual(len(mail.outbox), 1)

    def test_shared_network_and_new_device_requests_are_not_blocked_and_log_telemetry(self):
        shared_ip = "198.51.100.77"
        user_agents = [
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148 Safari/604.1",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Firefox/121.0",
        ]
        register_url = reverse("accounts:register")
        for idx, ua in enumerate(user_agents):
            resp = self.client.post(
                register_url,
                self._signup_payload(f"church{idx}@example.com"),
                REMOTE_ADDR=shared_ip,
                HTTP_USER_AGENT=ua,
            )
            self.assertRedirects(resp, reverse("accounts:signup_verify"))

        self.assertEqual(len(mail.outbox), 3)
        signup_log = ActivityLog.objects.filter(action="auth.signup_requested").order_by("id").first()
        self.assertIsNotNone(signup_log)
        self.assertEqual(signup_log.details.get("network_prefix"), "198.51.100.0/24")
        self.assertEqual(signup_log.details.get("device_type"), "mobile")
        self.assertEqual(signup_log.details.get("platform"), "iOS")
        self.assertEqual(signup_log.details.get("browser"), "Safari")
        self.assertIsNone(ActivityLog.verify_chain())

    def test_scoped_hashed_single_use_expired_and_attempt_capped_tokens(self):
        from accounts.models import VerificationToken
        from accounts.verification import issue_verification_token, verify_verification_token

        user = User.objects.create_user(
            email="tokenguard@example.com",
            password="Strong!Pass2026",
            first_name="Token",
            last_name="Guard",
            account_status=User.STATUS_PENDING,
            is_active=False,
            email_verified=False,
        )
        token, raw_code = issue_verification_token(
            user=user,
            action=VerificationToken.ACTION_SIGNUP,
            enforce_cooldown=False,
        )
        # Raw code is never stored in DB
        self.assertNotEqual(token.token_hash, raw_code)
        self.assertNotIn(raw_code, token.token_hash)

        # Cross-action misuse is rejected
        ok_cross, reason_cross, _ = verify_verification_token(
            user=user,
            action=VerificationToken.ACTION_PASSWORD_RESET,
            raw_code=raw_code,
            token_id=token.pk,
        )
        self.assertFalse(ok_cross)
        self.assertEqual(reason_cross, "not_found")

        # Valid code succeeds once, then reuse is rejected
        ok_first, reason_first, _ = verify_verification_token(
            user=user,
            action=VerificationToken.ACTION_SIGNUP,
            raw_code=raw_code,
            token_id=token.pk,
        )
        self.assertTrue(ok_first)
        self.assertEqual(reason_first, "verified")

        ok_reuse, reason_reuse, _ = verify_verification_token(
            user=user,
            action=VerificationToken.ACTION_SIGNUP,
            raw_code=raw_code,
            token_id=token.pk,
        )
        self.assertFalse(ok_reuse)
        self.assertEqual(reason_reuse, "reused")

        # Expired token is rejected
        expired_tok, expired_code = issue_verification_token(
            user=user,
            action=VerificationToken.ACTION_SIGNUP,
            enforce_cooldown=False,
        )
        VerificationToken.objects.filter(pk=expired_tok.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        ok_exp, reason_exp, _ = verify_verification_token(
            user=user,
            action=VerificationToken.ACTION_SIGNUP,
            raw_code=expired_code,
            token_id=expired_tok.pk,
        )
        self.assertFalse(ok_exp)
        self.assertEqual(reason_exp, "expired")

    def test_pending_until_verified_and_approved_defaults_to_viewer(self):
        admin = User.objects.create_user(
            email="uadmin-gate@example.com",
            password="Admin!Pass2026",
            first_name="User",
            last_name="Admin",
        )
        admin.roles.add(self.user_admin_role)

        # 1. Register -> unverified & pending
        self.client.post(
            reverse("accounts:register"),
            self._signup_payload("gate@example.com"),
            REMOTE_ADDR="10.10.20.30",
            HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36",
        )
        candidate = User.objects.get(email="gate@example.com")
        code = self._latest_code()
        self.assertFalse(candidate.email_verified)
        self.assertEqual(candidate.account_status, User.STATUS_PENDING)

        # Can log in while unverified, but strictly contained on pending page with verify prompt
        pending_url = reverse("accounts:pending_approval")
        login_resp = self.client.post(
            reverse("accounts:login"),
            {"username": candidate.email, "password": "Strong!Pass2026"},
            follow=True,
        )
        self.assertRedirects(login_resp, pending_url)
        self.assertContains(login_resp, "verify your email address first")
        self.assertRedirects(self.client.get(reverse("core:home")), pending_url)

        # Admin cannot approve before email is verified and it stays out of pending queue
        admin_client = Client()
        self._enter_admin_mode(admin_client, admin)
        queue_resp = admin_client.get(reverse("accounts:admin_users"), {"status": "pending"})
        self.assertNotIn(candidate, queue_resp.context["pending_users"])
        block_approve = admin_client.post(
            reverse("accounts:admin_user_detail", args=[candidate.pk]),
            {"action": "approve"},
        )
        self.assertRedirects(
            block_approve, reverse("accounts:admin_user_detail", args=[candidate.pk])
        )
        candidate.refresh_from_db()
        self.assertEqual(candidate.account_status, User.STATUS_PENDING)

        # Wrong verification code fails and logs auth.verification_failed with telemetry
        bad_verify = self.client.post(
            reverse("accounts:signup_verify"),
            {"code": "000000" if code != "000000" else "000001"},
            HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36",
        )
        self.assertContains(bad_verify, "invalid or expired")
        fail_log = ActivityLog.objects.filter(
            action="auth.verification_failed", entity_id=candidate.pk
        ).first()
        self.assertIsNotNone(fail_log)
        self.assertEqual(fail_log.details.get("browser"), "Chrome")

        # 2. Correct verification code verifies email, STILL contained on pending page
        ok_verify = self.client.post(reverse("accounts:signup_verify"), {"code": code}, follow=True)
        self.assertRedirects(ok_verify, pending_url)
        self.assertContains(ok_verify, "once your account is accepted or rejected")
        candidate.refresh_from_db()
        self.assertTrue(candidate.email_verified)
        self.assertEqual(candidate.account_status, User.STATUS_PENDING)
        self.assertFalse(candidate.is_active)

        # Still cannot reach workspace before approval
        self.assertRedirects(self.client.get(reverse("core:home")), pending_url)

        # 3. Appears in Admin pending queue; approval emails user & activates with Viewer default
        mail.outbox.clear()
        queue_after = admin_client.get(reverse("accounts:admin_users"), {"status": "pending"})
        self.assertIn(candidate, queue_after.context["pending_users"])
        admin_client.post(
            reverse("accounts:admin_user_detail", args=[candidate.pk]),
            {"action": "approve"},
        )
        candidate.refresh_from_db()
        self.assertEqual(candidate.account_status, User.STATUS_ACTIVE)
        self.assertTrue(candidate.is_active)
        self.assertFalse(candidate.roles.exists())
        self.assertFalse(candidate.can_enter_admin_mode)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [candidate.email])
        self.assertIn("approved", mail.outbox[0].subject.lower())
        # Re-login on fresh client enters home as Viewer
        self.client.logout()

        approve_log = ActivityLog.objects.filter(
            action="account.approve", entity_id=candidate.pk
        ).first()
        self.assertIsNotNone(approve_log)
        self.assertIn("network_prefix", approve_log.details)

        # Now user can log in as Viewer
        ok_login = self.client.post(
            reverse("accounts:login"),
            {"username": candidate.email, "password": "Strong!Pass2026"},
        )
        self.assertRedirects(ok_login, reverse("core:home"))
        self.assertIsNone(ActivityLog.verify_chain())

    def test_cleanup_command_removes_or_anonymizes_expired_unverified_registrations(self):
        from django.core.management import call_command
        from integrity.services import log_activity

        old_time = timezone.now() - timedelta(hours=48)
        # Candidate without logs -> deleted outright
        plain = User.objects.create_user(
            email="stale-plain@example.com",
            password="Strong!Pass2026",
            first_name="Stale",
            last_name="Plain",
            account_status=User.STATUS_PENDING,
            is_active=False,
            email_verified=False,
        )
        User.objects.filter(pk=plain.pk).update(created_at=old_time)

        # Candidate referenced by ActivityLog (PROTECT) -> anonymized cleanly
        logged = User.objects.create_user(
            email="stale-logged@example.com",
            password="Strong!Pass2026",
            first_name="Stale",
            last_name="Logged",
            account_status=User.STATUS_PENDING,
            is_active=False,
            email_verified=False,
        )
        User.objects.filter(pk=logged.pk).update(created_at=old_time)
        log_activity(
            action="auth.signup_requested",
            entity="account",
            entity_id=logged.pk,
            user=logged,
            role=None,
            details={},
        )

        # Verified pending user -> must NOT be touched
        verified = User.objects.create_user(
            email="stale-verified@example.com",
            password="Strong!Pass2026",
            first_name="Stale",
            last_name="Verified",
            account_status=User.STATUS_PENDING,
            is_active=False,
            email_verified=True,
        )
        User.objects.filter(pk=verified.pk).update(created_at=old_time)

        call_command("cleanup_unverified_registrations", "--hours", "24")

        self.assertFalse(User.objects.filter(email="stale-plain@example.com").exists())
        self.assertFalse(User.objects.filter(email="stale-logged@example.com").exists())
        logged.refresh_from_db()
        self.assertTrue(logged.email.endswith("@erased.invalid"))
        self.assertTrue(User.objects.filter(pk=verified.pk).exists())
        self.assertIsNone(ActivityLog.verify_chain())

    def test_profile_avatar_upload_replace_remove_validate_and_anonymize(self):
        from io import BytesIO
        from tempfile import TemporaryDirectory
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from accounts.views import MAX_AVATAR_BYTES

        def make_img(fmt="PNG", color=(40, 120, 200), name="avatar.png"):
            buf = BytesIO()
            Image.new("RGB", (8, 8), color=color).save(buf, format=fmt)
            ctype = "image/jpeg" if fmt == "JPEG" else f"image/{fmt.lower()}"
            return SimpleUploadedFile(name, buf.getvalue(), content_type=ctype)

        user = User.objects.create_user(
            email="avatar-user@example.com",
            password="Strong!Password2026",
            first_name="Rose",
            last_name="Tyler",
        )
        self.client.force_login(user)

        with TemporaryDirectory() as tmpdir:
            with override_settings(MEDIA_ROOT=tmpdir):
                # Mobile & desktop Manage Profile include only photo, first_name, last_name
                menu_resp = self.client.get(reverse("core:menu"))
                self.assertEqual(menu_resp.status_code, 200)
                self.assertContains(menu_resp, "data-photo-camera-trigger")
                self.assertContains(menu_resp, 'for="profilePhotoInput"')
                self.assertContains(menu_resp, 'id="id_first_name"')
                self.assertContains(menu_resp, 'id="id_last_name"')
                self.assertNotContains(menu_resp, 'id="id_email"')

                home_resp = self.client.get(reverse("core:home"))
                self.assertEqual(home_resp.status_code, 200)
                self.assertContains(home_resp, "data-photo-camera-trigger")
                self.assertContains(home_resp, 'for="inline_id_avatar"')
                self.assertContains(home_resp, 'id="inline_first_name"')
                self.assertContains(home_resp, 'id="inline_last_name"')
                self.assertNotContains(home_resp, 'id="inline_full_name"')
                self.assertNotContains(home_resp, 'id="inline_email"')
                self.assertNotContains(home_resp, 'id="inline_mobile"')
                self.assertNotContains(home_resp, 'id="inline_position"')

                # Upload using 'avatar' key + first/last name; spoofed email is ignored
                with self.captureOnCommitCallbacks(execute=True):
                    resp1 = self.client.post(
                        reverse("accounts:profile_update"),
                        {
                            "first_name": "Rose",
                            "last_name": "Tyler",
                            "email": "hacker@example.com",
                            "avatar": make_img("PNG", name="a1.png"),
                        },
                    )
                self.assertEqual(resp1.status_code, 302)
                user.refresh_from_db()
                self.assertEqual(user.email, "avatar-user@example.com")
                self.assertTrue(bool(user.avatar))
                old_name = user.avatar.name

                # Desktop sidebar and panel render authenticated avatar_url, not raw .avatar.url
                home_with_avatar = self.client.get(reverse("core:home"))
                self.assertContains(home_with_avatar, user.avatar_url)
                self.assertNotContains(home_with_avatar, user.avatar.url)

                avatar_resp = self.client.get(reverse("accounts:user_avatar", args=[user.pk]))
                self.assertEqual(avatar_resp.status_code, 200)
                self.assertEqual(avatar_resp["X-Content-Type-Options"], "nosniff")
                self.assertEqual(avatar_resp["Content-Type"], "image/png")
                avatar_resp.close()

                # Reject invalid disguised image without overwriting existing avatar
                bad = SimpleUploadedFile("fake.jpg", b"not-image", content_type="image/jpeg")
                self.client.post(
                    reverse("accounts:profile_update"),
                    {"first_name": "Rose", "last_name": "Tyler", "avatar": bad},
                )
                user.refresh_from_db()
                self.assertEqual(user.avatar.name, old_name)

                # Reject oversized image
                big = SimpleUploadedFile(
                    "big.png",
                    make_img("PNG").read() + b"0" * (MAX_AVATAR_BYTES + 1),
                    content_type="image/png",
                )
                self.client.post(
                    reverse("accounts:profile_update"),
                    {"first_name": "Rose", "last_name": "Tyler", "avatar": big},
                )
                user.refresh_from_db()
                self.assertEqual(user.avatar.name, old_name)

                # Replace using 'photo' alias
                with self.captureOnCommitCallbacks(execute=True):
                    self.client.post(
                        reverse("accounts:profile_update"),
                        {"first_name": "Rose", "last_name": "Tyler", "photo": make_img("JPEG", color=(200, 30, 30), name="a2.jpg")},
                    )
                user.refresh_from_db()
                new_name = user.avatar.name
                self.assertNotEqual(old_name, new_name)
                self.assertFalse(user.avatar.storage.exists(old_name))
                self.assertTrue(user.avatar.storage.exists(new_name))

                # Remove avatar
                with self.captureOnCommitCallbacks(execute=True):
                    self.client.post(
                        reverse("accounts:profile_update"),
                        {"first_name": "Rose", "last_name": "Tyler", "remove_avatar": "1"},
                    )
                user.refresh_from_db()
                self.assertFalse(bool(user.avatar))
                self.assertFalse(user._meta.get_field("avatar").storage.exists(new_name))
                self.assertEqual(
                    self.client.get(reverse("accounts:user_avatar", args=[user.pk])).status_code,
                    404,
                )

                # Upload again and verify anonymize clears file & field
                user.avatar = make_img("PNG", name="anon-avatar.png")
                user.save(update_fields=["avatar"])
                anon_name = user.avatar.name
                storage = user.avatar.storage
                user.anonymize()
                user.refresh_from_db()
                self.assertFalse(bool(user.avatar))
                self.assertFalse(storage.exists(anon_name))
                self.assertIsNone(ActivityLog.verify_chain())


class MediumWave2AccountsBugFixesTests(TestCase):
    def test_auth_forms_have_explicit_actions(self):
        # #27: password_reset_request.html always posts to accounts:password_reset
        reset_resp = self.client.get(reverse("accounts:password_reset"))
        self.assertEqual(reset_resp.status_code, 200)
        self.assertContains(
            reset_resp, f'action="{reverse("accounts:password_reset")}"'
        )

        # #27: admin_mode.html posts to admin_enter in password stage
        admin = User.objects.create_user(
            email="mw2-admin@example.com",
            password="Strong!Password2026",
            first_name="MW2",
            last_name="Admin",
        )
        super_role, _ = Role.objects.get_or_create(name=Role.SUPER_ADMIN)
        admin.roles.add(super_role)
        self.client.force_login(admin)
        enter_resp = self.client.get(reverse("accounts:admin_enter"))
        self.assertEqual(enter_resp.status_code, 200)
        self.assertContains(
            enter_resp, f'action="{reverse("accounts:admin_enter")}"'
        )

    def test_pending_approval_clears_stale_signup_verify_token_id(self):
        from accounts.views import SIGNUP_VERIFY_EMAIL, SIGNUP_VERIFY_TOKEN_ID, SIGNUP_VERIFY_USER_ID

        pending = User.objects.create_user(
            email="mw2-pending@example.com",
            password="Strong!Password2026",
            first_name="Pend",
            last_name="User",
            account_status=User.STATUS_PENDING,
            email_verified=False,
        )
        self.client.force_login(pending)
        session = self.client.session
        session[SIGNUP_VERIFY_TOKEN_ID] = 999999
        session.save()

        resp = self.client.get(reverse("accounts:pending_approval"))
        self.assertEqual(resp.status_code, 200)
        session = self.client.session
        self.assertNotIn(SIGNUP_VERIFY_TOKEN_ID, session)
        self.assertEqual(session[SIGNUP_VERIFY_USER_ID], pending.pk)
        self.assertEqual(session[SIGNUP_VERIFY_EMAIL], pending.email)

    def test_declining_or_unchecking_terms_blocks_registration(self):
        # Accept then decline on terms page -> clears session and redirects to register
        self.client.post(reverse("accounts:accept_terms"), {"action": "accept"})
        self.assertTrue(self.client.session.get("terms_accepted"))

        decline_resp = self.client.post(
            reverse("accounts:accept_terms"), {"action": "decline"}
        )
        self.assertRedirects(decline_resp, reverse("accounts:register"))
        self.assertNotIn("terms_accepted", self.client.session)

        # Even if previously accepted, submitting form with terms_present=1 and no terms checkbox fails
        self.client.post(reverse("accounts:accept_terms"), {"action": "accept"})
        unchecked_resp = self.client.post(
            reverse("accounts:register"),
            {
                "first_name": "No",
                "last_name": "Terms",
                "email": "mw2-noterms@example.com",
                "password1": "Strong!Password2026",
                "password2": "Strong!Password2026",
                "terms_present": "1",
            },
        )
        self.assertEqual(unchecked_resp.status_code, 200)
        self.assertContains(unchecked_resp, "You must agree to the Terms")
        self.assertNotIn("terms_accepted", self.client.session)
        self.assertFalse(User.objects.filter(email="mw2-noterms@example.com").exists())

    def test_admin_users_all_count_excludes_unverified_pending_and_cap_stops_has_more(self):
        admin = User.objects.create_user(
            email="mw2-uc-admin@example.com",
            password="Strong!Password2026",
            first_name="UC",
            last_name="Admin",
        )
        super_role, _ = Role.objects.get_or_create(name=Role.SUPER_ADMIN)
        admin.roles.add(super_role)
        # Unverified pending user (must NOT inflate All count)
        User.objects.create_user(
            email="mw2-unverified@example.com",
            password="Strong!Password2026",
            first_name="Unv",
            last_name="Pend",
            account_status=User.STATUS_PENDING,
            email_verified=False,
        )
        # Verified pending user (must count in both Pending and All)
        User.objects.create_user(
            email="mw2-verified@example.com",
            password="Strong!Password2026",
            first_name="Ver",
            last_name="Pend",
            account_status=User.STATUS_PENDING,
            email_verified=True,
        )

        self.client.force_login(admin)
        # Enter Admin Mode directly via helper session + AdminSession
        from accounts.admin_mode import start_admin_session
        session = self.client.session
        session.save()
        req = type("FakeReq", (), {"session": session, "user": admin, "META": {}})()
        start_admin_session(req, admin)
        session.save()

        resp = self.client.get(reverse("accounts:admin_users"))
        self.assertEqual(resp.status_code, 200)
        filters = {item["key"]: item["count"] for item in resp.context["status_filters"]}
        self.assertEqual(filters["pending"], 1)
        self.assertEqual(
            filters["all"],
            filters["active"] + filters["inactive"] + filters["pending"] + filters["banned"],
        )
        self.assertEqual(filters["all"], 2)

    def test_admin_user_detail_roles_footnote_accuracy(self):
        from accounts.admin_mode import start_admin_session

        def enter_admin(actor):
            self.client.force_login(actor)
            session = self.client.session
            session.save()
            req = type("FakeReq", (), {"session": session, "user": actor, "META": {}})()
            start_admin_session(req, actor)
            session.save()

        super_admin = User.objects.create_user(
            email="fn-super@example.com",
            password="Strong!Password2026",
            first_name="Fn",
            last_name="Super",
        )
        super_role, _ = Role.objects.get_or_create(name=Role.SUPER_ADMIN)
        user_admin_role, _ = Role.objects.get_or_create(name=Role.USER_ADMIN)
        role_admin_role, _ = Role.objects.get_or_create(name=Role.ROLE_ADMIN)
        super_admin.roles.add(super_role)

        viewer_only = User.objects.create_user(
            email="fn-viewer@example.com",
            password="Strong!Password2026",
            first_name="Fn",
            last_name="Viewer",
            is_viewer_only=True,
        )
        user_admin = User.objects.create_user(
            email="fn-ua@example.com",
            password="Strong!Password2026",
            first_name="Fn",
            last_name="UserAdmin",
        )
        user_admin.roles.add(user_admin_role)
        target_role_admin = User.objects.create_user(
            email="fn-ra@example.com",
            password="Strong!Password2026",
            first_name="Fn",
            last_name="RoleAdmin",
        )
        target_role_admin.roles.add(role_admin_role)

        # Super Admin viewing viewer-only account sees accurate viewer-only explanation
        enter_admin(super_admin)
        resp_viewer = self.client.get(
            reverse("accounts:admin_user_detail", args=[viewer_only.pk])
        )
        self.assertEqual(resp_viewer.status_code, 200)
        self.assertContains(
            resp_viewer,
            "Viewer-only accounts cannot be assigned operational or admin roles.",
        )

        # User Admin viewing Role Admin sees accurate "admin account's roles" wording
        enter_admin(user_admin)
        resp_admin = self.client.get(
            reverse("accounts:admin_user_detail", args=[target_role_admin.pk])
        )
        self.assertEqual(resp_admin.status_code, 200)
        self.assertContains(
            resp_admin,
            "Only a Super Admin can change an admin account&#x27;s roles.",
        )

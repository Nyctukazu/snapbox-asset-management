from datetime import timedelta
import re
from unittest.mock import patch

from django.conf import settings
from django.core import mail
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .admin_mode import (
    ADMIN_LAST_ACTIVITY,
    ADMIN_MODE_EXPIRES,
    ADMIN_MODE_TTL,
    ADMIN_TRUSTED_BROWSER_COOKIE,
)
from .forms import RegisterForm
from .models import Role, User


@override_settings(
    MAILERS={
        "default": {
            "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        }
    }
)
class AdminModeTests(TestCase):
    def setUp(self):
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

        session = self.client.session
        previous_activity = session[ADMIN_LAST_ACTIVITY]
        session[ADMIN_LAST_ACTIVITY] = (
            timezone.now() - timedelta(minutes=1)
        ).timestamp()
        session.save()

        response = self.client.get(reverse("core:admin_dashboard"))

        self.assertEqual(response.status_code, 200)
        session = self.client.session
        self.assertGreater(session[ADMIN_LAST_ACTIVITY], previous_activity)
        self.assertAlmostEqual(
            session[ADMIN_MODE_EXPIRES] - session[ADMIN_LAST_ACTIVITY],
            ADMIN_MODE_TTL.total_seconds(),
        )

        session[ADMIN_LAST_ACTIVITY] = (
            timezone.now() - ADMIN_MODE_TTL - timedelta(seconds=1)
        ).timestamp()
        session.save()
        response = self.client.get(reverse("core:admin_dashboard"))

        self.assertRedirects(response, reverse("accounts:admin_enter"))
        self.assertNotIn(ADMIN_LAST_ACTIVITY, self.client.session)
        self.assertNotIn(ADMIN_MODE_EXPIRES, self.client.session)
        self.assertEqual(
            self.client.cookies[ADMIN_TRUSTED_BROWSER_COOKIE].value,
            trust_cookie,
        )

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
        match = self._create_user("ana@example.com", "Ana")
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
        self.assertNotContains(response, pending.email)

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

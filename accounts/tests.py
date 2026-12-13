from datetime import timedelta
import re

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

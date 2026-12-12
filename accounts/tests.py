import re

from django.core import mail
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse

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

    def test_email_code_then_password_opens_core_dashboard(self):
        response = self.client.post(reverse("accounts:admin_enter"))
        self.assertRedirects(response, reverse("accounts:admin_verify"))
        self.assertEqual(len(mail.outbox), 1)

        code = re.search(r"\b\d{6}\b", mail.outbox[0].body).group()
        response = self.client.post(
            reverse("accounts:admin_verify"), {"code": code}
        )
        self.assertRedirects(response, reverse("accounts:admin_password"))

        response = self.client.post(
            reverse("accounts:admin_password"), {"password": "test-password"}
        )
        self.assertRedirects(response, reverse("core:admin_dashboard"))

        response = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Admin Dashboard")

    def test_admin_dashboard_requires_verified_admin_mode(self):
        response = self.client.get(reverse("core:admin_dashboard"))

        self.assertRedirects(response, reverse("accounts:admin_enter"))

    def test_non_admin_cannot_start_admin_mode(self):
        self.user.roles.clear()

        response = self.client.get(reverse("accounts:admin_enter"))

        self.assertEqual(response.status_code, 403)

    def test_verification_code_attempts_are_limited(self):
        self.client.post(reverse("accounts:admin_enter"))
        actual_code = re.search(r"\b\d{6}\b", mail.outbox[0].body).group()
        wrong_code = "000000" if actual_code != "000000" else "000001"

        for _ in range(5):
            response = self.client.post(
                reverse("accounts:admin_verify"), {"code": wrong_code}
            )

        self.assertContains(response, "Too many attempts")
        self.assertRedirects(
            self.client.post(reverse("accounts:admin_verify")),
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

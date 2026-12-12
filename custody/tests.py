from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Role, UserRole
from .models import Holder


class CustodianListAndCreateTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="officer@example.com",
            password="test-password",
            first_name="Assignment",
            last_name="Officer",
        )
        role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        UserRole.objects.create(user=self.user, role=role)
        self.client.force_login(self.user)

    def test_search_and_alphabetical_sort(self):
        Holder.objects.create(
            first_name="Zoe",
            last_name="Zulu",
            email="zoe@example.com",
            contact_number="09170000001",
            ministry="Media",
        )
        Holder.objects.create(
            first_name="Alice",
            last_name="Able",
            email="alice@example.com",
            contact_number="09170000002",
            ministry="Media",
        )

        response = self.client.get(
            reverse("custody:custodian"),
            {"q": "media", "sort": "name_asc"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [holder.name for holder in response.context["custodians"]],
            ["Alice Able", "Zoe Zulu"],
        )

    def test_custodian_create_persists_record(self):
        response = self.client.post(
            reverse("custody:custodian_add"),
            {
                "first_name": "New",
                "last_name": "Custodian",
                "email": "new@example.com",
                "contact_number": "09170000003",
                "ministry": "New Ministry",
            },
        )

        holder = Holder.objects.get(email="new@example.com")
        self.assertRedirects(
            response,
            reverse("custody:custodian_detail", args=[holder.pk]),
        )
        self.assertEqual(holder.ministry, "New Ministry")
        self.assertIsNotNone(holder.created_at)

    @override_settings(DEBUG=True, CUSTODIAN_USE_SAMPLE_DATA=True)
    def test_custodian_create_keeps_preview_record_in_session(self):
        response = self.client.post(
            reverse("custody:custodian_add"),
            {
                "first_name": "Sample",
                "last_name": "Custodian",
                "email": "sample@example.com",
                "contact_number": "09170000004",
                "ministry": "Sample Ministry",
            },
        )

        self.assertRedirects(
            response,
            reverse("custody:custodian_detail", args=[9]),
        )
        self.assertEqual(
            self.client.session["custodian_sample_additions"][0]["name"],
            "Sample Custodian",
        )

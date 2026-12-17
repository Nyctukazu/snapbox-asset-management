from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Role, UserRole
from assets.models import Asset, Category
from .models import Assignment, Holder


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
        alice = Holder.objects.create(
            first_name="Alice",
            last_name="Able",
            email="alice@example.com",
            contact_number="09170000002",
            ministry="Media",
        )
        category = Category.objects.create(name="Camera")
        asset = Asset.objects.create(
            unit_number="CAM-001",
            category=category,
            model="Canon DSLR",
        )
        Assignment.objects.create(
            asset=asset,
            holder=alice,
            assigned_by=self.user,
            assignment_type="checkout",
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
        self.assertEqual(response.context["summary_total"], 2)
        self.assertEqual(response.context["summary_holding"], 1)
        self.assertEqual(response.context["summary_assigned"], 1)
        self.assertEqual(response.context["selected_custodian"].pk, alice.pk)
        self.assertEqual(len(response.context["selected_current_assets"]), 1)

        selected_response = self.client.get(
            reverse("custody:custodian"),
            {"q": "media", "sort": "name_asc", "selected": str(alice.pk)},
        )
        self.assertEqual(
            selected_response.context["selected_custodian"].pk,
            alice.pk,
        )
        self.assertContains(selected_response, "Custodian profile")

    @override_settings(DEBUG=True, CUSTODIAN_USE_SAMPLE_DATA=True)
    def test_custodian_overview_counts_all_preview_records(self):
        response = self.client.get(reverse("custody:custodian"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["summary_total"], 8)
        self.assertEqual(response.context["summary_holding"], 5)
        self.assertEqual(response.context["summary_assigned"], 11)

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

    def test_custodian_add_renders_profile_photo_and_ministry_suggestions(self):
        response = self.client.get(reverse("custody:custodian_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Photo storage is not available yet.")
        self.assertContains(response, 'list="ministry-options"')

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

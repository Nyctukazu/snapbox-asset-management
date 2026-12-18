from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Role, UserRole
from assets.models import Asset, Category
from custody.services import CustodyStateError, checkout_asset
from integrity.models import ActivityLog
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

    def test_viewer_and_inventory_manager_cannot_see_or_search_holder_contact_pii(self):
        alice = Holder.objects.create(
            first_name="Alice",
            last_name="Able",
            email="alice@example.com",
            contact_number="09170000002",
            ministry="Media",
        )
        viewer = get_user_model().objects.create_user(
            email="viewer-cust@example.com",
            password="test-password",
            first_name="View",
            last_name="Only",
            is_viewer_only=True,
        )
        im = get_user_model().objects.create_user(
            email="im-cust@example.com",
            password="test-password",
            first_name="Inv",
            last_name="Mgr",
        )
        im_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        UserRole.objects.create(user=im, role=im_role)

        for account in (viewer, im):
            self.client.force_login(account)
            list_resp = self.client.get(reverse("custody:custodian"))
            self.assertEqual(list_resp.status_code, 200)
            self.assertContains(list_resp, "Alice Able")
            self.assertNotContains(list_resp, "alice@example.com")
            self.assertNotContains(list_resp, "09170000002")

            detail_resp = self.client.get(reverse("custody:custodian_detail", args=[alice.pk]))
            self.assertEqual(detail_resp.status_code, 200)
            self.assertContains(detail_resp, "Alice Able")
            self.assertNotContains(detail_resp, "alice@example.com")
            self.assertNotContains(detail_resp, "09170000002")

            # Searching by email or phone yields 0 matches (prevents search oracle)
            for secret_q in ("alice@example.com", "09170000002"):
                search_resp = self.client.get(reverse("custody:custodian"), {"q": secret_q})
                self.assertEqual(search_resp.context["total"], 0)
            name_resp = self.client.get(reverse("custody:custodian"), {"q": "Alice"})
            self.assertEqual(name_resp.context["total"], 1)

    def test_assignment_officer_can_see_and_search_holder_contact_pii(self):
        alice = Holder.objects.create(
            first_name="Alice",
            last_name="Able",
            email="alice@example.com",
            contact_number="09170000002",
            ministry="Media",
        )
        self.client.force_login(self.user)
        list_resp = self.client.get(reverse("custody:custodian"))
        self.assertContains(list_resp, "alice@example.com")
        self.assertContains(list_resp, "09170000002")

        detail_resp = self.client.get(reverse("custody:custodian_detail", args=[alice.pk]))
        self.assertContains(detail_resp, "alice@example.com")
        self.assertContains(detail_resp, "09170000002")

        for secret_q in ("alice@example.com", "09170000002"):
            search_resp = self.client.get(reverse("custody:custodian"), {"q": secret_q})
            self.assertEqual(search_resp.context["total"], 1)

    def test_holder_anonymize_erases_pii_while_preserving_assignments(self):
        alice = Holder.objects.create(
            first_name="Alice",
            last_name="Able",
            email="alice@example.com",
            contact_number="09170000002",
            ministry="Media",
        )
        category = Category.objects.create(name="Audio")
        asset = Asset.objects.create(
            unit_number="MIC-001",
            category=category,
            model="Shure SM58",
        )
        assignment = Assignment.objects.create(
            asset=asset,
            holder=alice,
            assigned_by=self.user,
            assignment_type="standard",
        )

        alice.anonymize()
        alice.refresh_from_db()
        self.assertEqual(alice.first_name, "Deleted")
        self.assertEqual(alice.last_name, "Custodian")
        self.assertEqual(alice.email, f"deleted-holder-{alice.pk}@erased.invalid")
        self.assertEqual(alice.contact_number, "")
        self.assertEqual(alice.ministry, "")
        assignment.refresh_from_db()
        self.assertEqual(assignment.holder_id, alice.pk)

    def test_checkout_blocks_unusable_stored_and_damaged_assets(self):
        holder = Holder.objects.create(
            first_name="Bob",
            last_name="Builder",
            email="bob@example.com",
            contact_number="09170000099",
            ministry="Ops",
        )
        category = Category.objects.create(name="Tools")
        for idx, (status, condition) in enumerate(
            [("unusable", "good"), ("stored", "good"), ("available", "damaged")]
        ):
            asset = Asset.objects.create(
                unit_number=f"BLK-{idx}",
                category=category,
                model="Test Tool",
                status=status,
                condition=condition,
            )
            with self.assertRaises(CustodyStateError):
                checkout_asset(asset_id=asset.pk, holder=holder, assigned_by=self.user)

    def test_web_custodian_add_and_edit_log_activity_without_pii(self):
        self.client.post(
            reverse("custody:custodian_add"),
            {
                "first_name": "Clara",
                "last_name": "Oswald",
                "email": "clara@example.com",
                "contact_number": "09170001234",
                "ministry": "Media",
            },
        )
        holder = Holder.objects.get(email="clara@example.com")
        create_log = ActivityLog.objects.get(
            action="holder.create", entity="holder", entity_id=holder.pk
        )
        self.assertEqual(create_log.details, {})

        self.client.post(
            reverse("custody:custodian_edit", args=[holder.pk]),
            {
                "first_name": "Clara",
                "last_name": "Prime",
                "email": "clara@example.com",
                "contact_number": "09170001234",
                "ministry": "Media",
            },
        )
        self.assertTrue(
            ActivityLog.objects.filter(
                action="holder.update", entity="holder", entity_id=holder.pk
            ).exists()
        )
        self.assertIsNone(ActivityLog.verify_chain())

    def test_custodian_list_caps_page_and_search_terms(self):
        Holder.objects.create(
            first_name="Alpha",
            last_name="Beta",
            ministry="Gamma Delta Epsilon",
            contact_number="09170009999",
            email="ab@example.com",
        )
        capped = self.client.get(reverse("custody:custodian"), {"page": "100000"})
        self.assertEqual(capped.status_code, 200)
        self.assertEqual(capped.context["page"], 50)

        searched = self.client.get(
            reverse("custody:custodian"),
            {"q": "Alpha Beta Gamma Delta Epsilon SixthTermNotPresent"},
        )
        self.assertEqual(searched.status_code, 200)
        self.assertContains(searched, "Alpha Beta")

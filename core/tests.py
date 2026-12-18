from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.admin_mode import ADMIN_LAST_ACTIVITY, ADMIN_MODE_EXPIRES, ADMIN_MODE_TTL
from accounts.models import Role, User
from assets.models import Asset, Category
from custody.models import Holder
from integrity.services import log_activity


class RoleBadgeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="roles@example.com",
            password="test-password",
            first_name="Role",
            last_name="Holder",
        )
        self.client.force_login(self.user)

    def test_assigned_role_uses_shared_badge_on_home_and_menu(self):
        role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        self.user.roles.add(role)

        for url in (reverse("core:home"), reverse("core:menu")):
            response = self.client.get(url)
            self.assertContains(response, "role-tag--inventory-manager")
            self.assertContains(response, "Inventory Manager")

    def test_user_without_assigned_roles_is_shown_as_viewer_in_menu(self):
        response = self.client.get(reverse("core:menu"))

        self.assertContains(response, "role-tag--viewer")
        self.assertContains(response, "Viewer")

    def test_menu_renders_category_management_view(self):
        response = self.client.get(reverse("core:menu"))

        self.assertContains(response, 'aria-label="Manage Categories"')
        self.assertContains(response, 'id="categorySearchInput"')
        self.assertContains(response, "CATEGORIES (4)")
        self.assertContains(response, "Microphones, speakers, and mixers.")
        self.assertContains(response, "Cameras, lenses, tripods, and lighting.")
        self.assertNotContains(response, "core/js/admin_modal.js")

    def test_home_hides_account_logs_activity_links_and_holder_pii_by_role(self):
        category = Category.objects.create(name="Media")
        asset = Asset.objects.create(
            unit_number="CAM-900",
            category=category,
            model="Sony FX3",
            status="checked_out",
            condition="good",
        )
        holder = Holder.objects.create(
            first_name="Elena",
            last_name="Reyes",
            ministry="Media Ministry",
            contact_number="09170001111",
            email="elena@example.com",
        )
        log_activity(
            user=self.user,
            action="account.ban",
            entity="account",
            entity_id=self.user.pk,
            details={"reason": "Secret reason"},
        )
        log_activity(
            user=self.user,
            action="custody.checkout",
            entity="asset",
            entity_id=asset.pk,
            details={"holder_id": holder.pk},
        )

        # Viewer-only user: no activity links, no account logs, no holder contact PII
        viewer = User.objects.create_user(
            email="viewer-home@example.com",
            password="test-password",
            first_name="View",
            last_name="Home",
            is_viewer_only=True,
        )
        self.client.force_login(viewer)
        viewer_resp = self.client.get(reverse("core:home"))
        self.assertEqual(viewer_resp.status_code, 200)
        self.assertNotContains(viewer_resp, reverse("integrity:activity"))
        self.assertNotContains(viewer_resp, "Account ban")
        self.assertNotContains(viewer_resp, "elena@example.com")
        self.assertNotContains(viewer_resp, "09170001111")

        # Inventory Manager: sees activity link, no account logs, no holder contact PII
        im_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        self.user.roles.add(im_role)
        self.client.force_login(self.user)
        im_resp = self.client.get(reverse("core:home"))
        self.assertContains(im_resp, reverse("integrity:activity"))
        self.assertNotContains(im_resp, "Account ban")
        self.assertNotContains(im_resp, "elena@example.com")
        self.assertNotContains(im_resp, "09170001111")

        # Assignment Officer: sees holder contact PII, still no account logs
        ao_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        self.user.roles.set([ao_role])
        self.client.force_login(self.user)
        ao_resp = self.client.get(reverse("core:home"))
        self.assertContains(ao_resp, "elena@example.com")
        self.assertContains(ao_resp, "09170001111")
        self.assertNotContains(ao_resp, "Account ban")

    def test_admin_dashboard_renders_real_db_metrics_without_placeholder_data(self):
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        self.user.roles.add(super_role)

        User.objects.create_user(
            email="pending-dash@example.com",
            password="test-password",
            first_name="Pend",
            last_name="User",
            account_status=User.STATUS_PENDING,
            is_active=False,
        )
        category = Category.objects.create(name="Cameras")
        Asset.objects.create(
            unit_number="DASH-01",
            category=category,
            model="Sony A7",
            status="available",
            condition="needs_repair",
        )

        self.client.force_login(self.user)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = timezone.now().timestamp()
        session[ADMIN_MODE_EXPIRES] = (timezone.now() + ADMIN_MODE_TTL).timestamp()
        session.save()

        resp = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "1 of 1 need attention")
        self.assertContains(resp, "Intact")
        self.assertContains(resp, "Not configured")
        for fake in ("Jewel D.", "Ruth E.", "OK · 2:00 AM", "3 of 4"):
            self.assertNotContains(resp, fake)

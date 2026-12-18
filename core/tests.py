from django.test import TestCase

from django.urls import reverse

from accounts.models import Role, User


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

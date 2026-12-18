from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.models import Role, UserRole
from .models import Asset, Category


class AssetInventoryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="inventory@example.com",
            password="test-password",
            first_name="Inventory",
            last_name="Manager",
        )
        role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        UserRole.objects.create(user=self.user, role=role)
        self.client.force_login(self.user)
        self.category = Category.objects.create(name="Media Equipment")

    def test_inventory_search_and_name_sort(self):
        Asset.objects.create(
            unit_number="ASSET-002",
            category=self.category,
            model="Zeta Camera",
            status="available",
        )
        Asset.objects.create(
            unit_number="ASSET-001",
            category=self.category,
            model="Alpha Camera",
            status="available",
        )

        response = self.client.get(
            reverse("assets:inventory"),
            {"q": "camera", "sort": "name_asc"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [asset["name"] for asset in response.context["assets"]],
            ["Alpha Camera", "Zeta Camera"],
        )
        self.assertEqual(response.context["total"], 2)
        self.assertEqual(response.context["selected_asset"]["code"], "ASSET-001")

        selected_response = self.client.get(
            reverse("assets:inventory"),
            {"q": "camera", "sort": "name_asc", "selected": "ASSET-002"},
        )
        self.assertEqual(
            selected_response.context["selected_asset"]["code"],
            "ASSET-002",
        )
        self.assertContains(selected_response, "Asset details")

    def test_asset_create_persists_asset(self):
        response = self.client.post(
            reverse("assets:asset_create"),
            {
                "unit_number": "ASSET-NEW",
                "model": "New Camera",
                "category": str(self.category.pk),
                "status": "available",
                "condition": "good",
            },
        )

        asset = Asset.objects.get(unit_number="ASSET-NEW")
        self.assertRedirects(
            response,
            reverse("assets:asset_detail", args=[asset.unit_number]),
        )
        self.assertEqual(asset.model, "New Camera")
        self.assertEqual(asset.category, self.category)

    def test_asset_create_adds_category_and_preselects_it(self):
        self.category.delete()

        response = self.client.post(
            reverse("assets:asset_create"),
            {
                "add_category": "1",
                "name": "Audio Equipment",
                "description": "Microphones and speakers.",
            },
        )

        category = Category.objects.get(name="Audio Equipment")
        self.assertRedirects(
            response,
            f"{reverse('assets:asset_create')}?category={category.pk}",
        )
        self.assertContains(
            self.client.get(response.url),
            f'<option value="{category.pk}" selected>Audio Equipment</option>',
            html=True,
        )

    def test_asset_create_reopens_category_dialog_when_name_is_missing(self):
        self.category.delete()

        response = self.client.post(
            reverse("assets:asset_create"),
            {"add_category": "1", "name": "", "description": ""},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="ae-category-dialog"')
        self.assertContains(response, "data-reopen")
        self.assertContains(response, "This field is required.")

    def test_asset_create_generates_optional_unit_number_and_saves_metadata(self):
        response = self.client.post(
            reverse("assets:asset_create"),
            {
                "name": "Field recorder",
                "model": "Zoom H6",
                "category": str(self.category.pk),
                "status": "available",
                "metadata": '{"color": "black"}',
            },
        )

        asset = Asset.objects.get(name="Field recorder")
        self.assertRegex(asset.unit_number, r"^AUTO-[A-F0-9]{10}$")
        self.assertEqual(asset.model, "Zoom H6")
        self.assertEqual(asset.metadata, {"color": "black"})
        self.assertRedirects(
            response,
            reverse("assets:asset_detail", args=[asset.unit_number]),
        )

    def test_asset_create_stores_uploaded_photo(self):
        image_bytes = BytesIO()
        Image.new("RGB", (2, 2), color="orange").save(image_bytes, format="PNG")
        image = SimpleUploadedFile(
            "asset.png",
            image_bytes.getvalue(),
            content_type="image/png",
        )

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                response = self.client.post(
                    reverse("assets:asset_create"),
                    {
                        "name": "Field recorder",
                        "unit_number": "REC-001",
                        "category": str(self.category.pk),
                        "status": "available",
                        "metadata": "{}",
                        "photo": image,
                    },
                )
                asset = Asset.objects.get(unit_number="REC-001")
                self.assertRedirects(
                    response,
                    reverse("assets:asset_detail", args=[asset.unit_number]),
                )
                self.assertTrue(asset.photo.storage.exists(asset.photo.name))

    @override_settings(DEBUG=True, CUSTODIAN_USE_SAMPLE_DATA=True)
    def test_asset_create_keeps_preview_record_in_session(self):
        response = self.client.post(
            reverse("assets:asset_create"),
            {
                "unit_number": "MY-DEMO-ASSET",
                "model": "Sample Camera",
                "category": "Media Equipment",
                "status": "available",
                "condition": "good",
            },
        )

        self.assertRedirects(
            response,
            reverse("assets:asset_detail", args=["MY-DEMO-ASSET"]),
        )
        self.assertEqual(
            self.client.session["asset_sample_additions"][0]["name"],
            "Sample Camera",
        )

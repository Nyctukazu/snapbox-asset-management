from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.models import Role, UserRole
from core.context_processors import build_user_notifications
from custody.models import Assignment, Holder
from integrity.models import ActivityLog
from .models import Asset, Category, Location
from .services import AssetAlreadyExistsError, create_asset_for_label, link_label_to_asset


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

    def test_asset_create_rejects_invalid_and_reserved_unit_numbers(self):
        for bad_code in ("CAM/01", "CAM?1", "CAM#1", "CAM 01", "add", "ADD"):
            resp = self.client.post(
                reverse("assets:asset_create"),
                {
                    "name": "Bad Asset",
                    "unit_number": bad_code,
                    "category": str(self.category.pk),
                    "status": "available",
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.context["form"].errors.get("unit_number"))
            self.assertFalse(Asset.objects.filter(unit_number__iexact=bad_code).exists())

    def test_label_services_reject_invalid_unit_numbers(self):
        existing = Asset.objects.create(
            name="Existing",
            unit_number="AUTO-1111111111",
            category=self.category,
            status="available",
        )
        for bad_code in ("CAM/01", "add"):
            with self.assertRaises(ValueError):
                create_asset_for_label(
                    unit_number=bad_code,
                    name="Bad",
                    category_id=self.category.pk,
                )
            with self.assertRaises(ValueError):
                link_label_to_asset(asset_id=existing.pk, label_code=bad_code)

    def test_notifications_handle_legacy_invalid_unit_number_without_500(self):
        Asset.objects.create(
            name="Legacy Bad",
            unit_number="BAD/01",
            category=self.category,
            status="available",
            condition="needs_repair",
        )
        req = RequestFactory().get("/")
        req.user = self.user
        req.session = {}
        items = build_user_notifications(req)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], reverse("assets:inventory"))

    def test_active_unit_number_is_case_insensitively_unique_in_db(self):
        Asset.objects.create(
            name="Primary",
            unit_number="CAM-001",
            category=self.category,
            status="available",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Asset.objects.create(
                    name="Duplicate",
                    unit_number="cam-001",
                    category=self.category,
                    status="available",
                )
        # Archived duplicate and blank/null unit_numbers are allowed
        Asset.objects.create(
            name="Archived",
            unit_number="cam-001",
            category=self.category,
            is_archived=True,
        )
        Asset.objects.create(name="Blank1", unit_number="", category=self.category)
        Asset.objects.create(name="Blank2", unit_number=None, category=self.category)

    def test_create_asset_for_label_converts_integrity_error(self):
        Asset.objects.create(
            name="Taken",
            unit_number="MNL-00010",
            category=self.category,
            status="available",
        )
        with self.assertRaises(AssetAlreadyExistsError):
            create_asset_for_label(
                unit_number="mnl-00010",
                name="Duplicate",
                category_id=self.category.pk,
            )

    def test_asset_custody_shows_staff_name_instead_of_email(self):
        officer = get_user_model().objects.create_user(
            email="staff-secret@example.com",
            password="test-password",
            first_name="Assignment",
            last_name="Officer",
        )
        holder = Holder.objects.create(
            first_name="Elena",
            last_name="Reyes",
            ministry="Media",
            contact_number="09170001111",
            email="elena@example.com",
        )
        asset = Asset.objects.create(
            name="Main Camera",
            unit_number="CAM-010",
            category=self.category,
            status="checked_out",
        )
        Assignment.objects.create(
            asset=asset,
            holder=holder,
            assigned_by=officer,
            assignment_type="standard",
        )
        resp = self.client.get(reverse("assets:asset_detail", args=[asset.unit_number]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Assignment Officer")
        self.assertNotContains(resp, "staff-secret@example.com")

    def test_asset_photo_endpoint_requires_login_and_serves_private_image(self):
        image_bytes = BytesIO()
        Image.new("RGB", (2, 2), color="blue").save(image_bytes, format="PNG")
        image = SimpleUploadedFile(
            "photo.png",
            image_bytes.getvalue(),
            content_type="image/png",
        )
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                asset = Asset.objects.create(
                    name="Photo Asset",
                    unit_number="PHO-001",
                    category=self.category,
                    status="available",
                    photo=image,
                )
                photo_url = reverse("assets:asset_photo", args=[asset.unit_number])
                detail_resp = self.client.get(
                    reverse("assets:asset_detail", args=[asset.unit_number])
                )
                self.assertContains(detail_resp, photo_url)
                self.assertNotContains(detail_resp, "/media/")

                ok_resp = self.client.get(photo_url)
                self.assertEqual(ok_resp.status_code, 200)
                self.assertEqual(ok_resp["Cache-Control"], "private, max-age=300")
                self.assertEqual(ok_resp["X-Content-Type-Options"], "nosniff")
                self.assertTrue(ok_resp["Content-Type"].startswith("image/"))
                self.assertEqual(b"".join(ok_resp.streaming_content), image_bytes.getvalue())
                for closer in ok_resp._resource_closers:
                    closer()

                self.client.logout()
                anon_resp = self.client.get(photo_url)
                self.assertRedirects(
                    anon_resp,
                    f"{reverse('accounts:login')}?next={photo_url}",
                )

    def test_asset_edit_updates_name_up_to_100_chars_and_model_separately(self):
        asset = Asset.objects.create(
            name="Old Name",
            model="Old Model",
            unit_number="EDT-001",
            category=self.category,
            status="available",
            condition="good",
        )
        long_name = "S" * 80 + " Studio Rig"
        resp = self.client.post(
            reverse("assets:asset_edit", args=[asset.unit_number]),
            {
                "name": long_name,
                "model": "Sony FX6",
                "category": str(self.category.pk),
                "condition": "fair",
            },
        )
        self.assertRedirects(
            resp,
            f"{reverse('assets:asset_detail', args=[asset.unit_number])}?tab=custody",
        )
        asset.refresh_from_db()
        self.assertEqual(asset.name, long_name)
        self.assertEqual(asset.model, "Sony FX6")
        self.assertEqual(asset.condition, "good")
        detail_resp = self.client.get(
            reverse("assets:asset_detail", args=[asset.unit_number])
        )
        self.assertContains(detail_resp, long_name)

    def test_verify_button_visibility_matches_role_permissions(self):
        asset = Asset.objects.create(
            name="Studio Mic",
            unit_number="VIS-001",
            category=self.category,
            status="available",
            condition="good",
        )
        detail_url = reverse("assets:asset_detail", args=[asset.unit_number])
        verify_url = reverse("operations:asset_verify", args=[asset.unit_number])
        report_url = reverse("operations:asset_report_problem", args=[asset.unit_number])

        # Inventory Manager sees both Verify and Report problem
        im_resp = self.client.get(detail_url)
        self.assertContains(im_resp, verify_url)
        self.assertContains(im_resp, report_url)

        # Assignment Officer sees Report problem, NOT Verify (avoiding 403)
        ao = get_user_model().objects.create_user(
            email="ao-vis@example.com",
            password="test-password",
            first_name="Assign",
            last_name="Officer",
        )
        ao_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        UserRole.objects.create(user=ao, role=ao_role)
        self.client.force_login(ao)
        ao_resp = self.client.get(detail_url)
        self.assertNotContains(ao_resp, verify_url)
        self.assertContains(ao_resp, report_url)

    def test_web_asset_and_category_mutations_log_hash_chained_activity(self):
        # 1. Category create
        self.client.post(
            reverse("assets:asset_create"),
            {"add_category": "1", "name": "Lighting", "description": "LEDs"},
        )
        cat = Category.objects.get(name="Lighting")
        self.assertTrue(
            ActivityLog.objects.filter(action="category.create", entity="category", entity_id=cat.pk).exists()
        )

        # 2. Asset create
        self.client.post(
            reverse("assets:asset_create"),
            {
                "name": "Aputure 120D",
                "unit_number": "LGT-001",
                "category": str(cat.pk),
                "status": "available",
            },
        )
        asset = Asset.objects.get(unit_number="LGT-001")
        self.assertTrue(
            ActivityLog.objects.filter(action="asset.register", entity="asset", entity_id=asset.pk).exists()
        )

        # 3. Asset edit
        self.client.post(
            reverse("assets:asset_edit", args=[asset.unit_number]),
            {
                "name": "Aputure 120D II",
                "model": "120D II",
                "category": str(cat.pk),
                "condition": "good",
            },
        )
        self.assertTrue(
            ActivityLog.objects.filter(action="asset.update", entity="asset", entity_id=asset.pk).exists()
        )
        self.assertIsNone(ActivityLog.verify_chain())


class QRLabelPrintAndHmacTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="labels-mgr@example.com",
            password="test-password",
            first_name="Label",
            last_name="Manager",
        )
        role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        UserRole.objects.create(user=self.user, role=role)

        self.viewer = get_user_model().objects.create_user(
            email="labels-viewer@example.com",
            password="test-password",
            first_name="Read",
            last_name="Only",
            is_viewer_only=True,
        )

        self.category = Category.objects.create(name="AV Gear")
        self.deployed_mnl = Asset.objects.create(
            name="Sanctuary Laptop",
            unit_number="MNL-00002",
            category=self.category,
            model="ThinkPad X1",
            status="available",
            condition="good",
            location="Yadah Room",
        )
        self.deployed_ceb = Asset.objects.create(
            name="Branch Projector",
            unit_number="CEB-00001",
            category=self.category,
            model="Epson EB-X51",
            status="available",
            condition="good",
            location="Cebu Hall",
        )

        self.data_url = reverse("assets:labels_data")
        self.pdf_url = reverse("assets:labels_pdf")
        self.client.force_login(self.user)

    def test_integrity_hmac_payload_signing_verification_and_qr_compactness(self):
        import segno
        from integrity.services import (
            build_qr_payload,
            parse_qr_payload,
            verify_qr_payload,
        )

        batch_payload = build_qr_payload("MNL-00001", label_kind="batch")
        asset_payload = build_qr_payload("MNL-00002", label_kind="asset")
        ceb_payload = build_qr_payload("CEB-00042", label_kind="batch")

        self.assertTrue(batch_payload.startswith("SBX1:B:MNL-00001:"))
        self.assertTrue(asset_payload.startswith("SBX1:A:MNL-00002:"))
        self.assertTrue(ceb_payload.startswith("SBX1:B:CEB-00042:"))
        # Compact payload fits Version 3 (29x29) alphanumeric QR at High (H) EC for 30mm x 40mm stickers
        qr = segno.make(batch_payload, error="h")
        self.assertEqual(qr.mode, "alphanumeric")
        self.assertLessEqual(qr.version, 3)

        ok_batch, reason_batch = verify_qr_payload(batch_payload, expected_identifiers=["MNL-00001"])
        self.assertTrue(ok_batch)
        self.assertEqual(reason_batch, "verified")
        self.assertEqual(parse_qr_payload(batch_payload).label_kind, "batch")

        ok_asset, reason_asset = verify_qr_payload(asset_payload, expected_identifiers=["MNL-00002"])
        self.assertTrue(ok_asset)
        self.assertEqual(reason_asset, "verified")
        self.assertEqual(parse_qr_payload(asset_payload).label_kind, "asset")

        # Tampered kind tag (B -> A without re-signing) fails verification
        swapped_kind = batch_payload.replace("SBX1:B:", "SBX1:A:", 1)
        ok_kind, reason_kind = verify_qr_payload(swapped_kind)
        self.assertFalse(ok_kind)
        self.assertEqual(reason_kind, "invalid_hmac")

        # Swapped identifier fails verification
        ok_swap, reason_swap = verify_qr_payload(batch_payload, expected_identifiers=["MNL-00099"])
        self.assertFalse(ok_swap)
        self.assertEqual(reason_swap, "identifier_mismatch")

        # Manual unsigned ID parses cleanly as manual and fails HMAC gate
        ok_manual, reason_manual = verify_qr_payload("MNL-00002")
        self.assertFalse(ok_manual)
        self.assertEqual(reason_manual, "missing_hmac")

    def test_range_and_selection_filtering_on_real_pools(self):
        from assets.label_services import (
            DEFAULT_POOL_CAPACITY,
            LabelValidationError,
            resolve_labels_for_export,
        )

        # Real pool counts come from DB, not hardcoded 99657 / 342
        resp = self.client.get(self.data_url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["branch"], "MNL")
        self.assertIn("MNL", data["branches"])
        self.assertIn("CEB", data["branches"])
        self.assertEqual(data["used_count"], 2)
        self.assertEqual(data["unused_count"], DEFAULT_POOL_CAPACITY - 1)  # 1 deployed in MNL
        self.assertEqual(data["default_from"], "MNL-00001")
        self.assertEqual(data["default_to"], "MNL-00036")

        # Range MNL-00001..MNL-00005 with only Unused skips deployed MNL-00002
        unused_only = resolve_labels_for_export(
            mode="range",
            from_code="MNL-00001",
            to_code="MNL-00005",
            include_unused=True,
            include_used=False,
        )
        self.assertEqual(
            [item.code for item in unused_only],
            ["MNL-00001", "MNL-00003", "MNL-00004", "MNL-00005"],
        )
        self.assertTrue(all(item.label_kind == "batch" for item in unused_only))

        # Range with only Used returns solely deployed MNL-00002 with asset kind
        used_only = resolve_labels_for_export(
            mode="range",
            from_code="MNL-00001",
            to_code="MNL-00005",
            include_unused=False,
            include_used=True,
        )
        self.assertEqual([item.code for item in used_only], ["MNL-00002"])
        self.assertEqual(used_only[0].label_kind, "asset")

        # Range with both Unused and Used distinguishes kinds accurately
        both = resolve_labels_for_export(
            mode="range",
            from_code="MNL-00001",
            to_code="MNL-00003",
            include_unused=True,
            include_used=True,
        )
        self.assertEqual(
            [(item.code, item.status, item.label_kind) for item in both],
            [
                ("MNL-00001", "unused", "batch"),
                ("MNL-00002", "used", "asset"),
                ("MNL-00003", "unused", "batch"),
            ],
        )

        # Future branch prefix range (CEB-00001..CEB-00003) works cleanly
        ceb_labels = resolve_labels_for_export(
            mode="range",
            from_code="CEB-00001",
            to_code="CEB-00003",
            include_unused=True,
            include_used=True,
        )
        self.assertEqual(
            [(item.code, item.status) for item in ceb_labels],
            [("CEB-00001", "used"), ("CEB-00002", "unused"), ("CEB-00003", "unused")],
        )

        # Selected mode deduplicates and classifies deployed vs unused codes
        selected = resolve_labels_for_export(
            mode="selected",
            selected_codes=["MNL-00002", "MNL-00010", "MNL-00002", "CEB-00001"],
        )
        self.assertEqual(
            [(item.code, item.status, item.label_kind) for item in selected],
            [
                ("MNL-00002", "used", "asset"),
                ("MNL-00010", "unused", "batch"),
                ("CEB-00001", "used", "asset"),
            ],
        )

        # Cross-branch or inverted ranges fail cleanly
        with self.assertRaises(LabelValidationError):
            resolve_labels_for_export(mode="range", from_code="MNL-00001", to_code="CEB-00005")
        with self.assertRaises(LabelValidationError):
            resolve_labels_for_export(mode="range", from_code="MNL-00010", to_code="MNL-00001")

        # Search filtering on labels_data finds deployed asset by room/name
        search_resp = self.client.get(self.data_url, {"filter": "used", "q": "Yadah"})
        self.assertEqual(search_resp.status_code, 200)
        self.assertEqual([i["code"] for i in search_resp.json()["items"]], ["MNL-00002"])

    def test_a4_pdf_36_per_page_pagination_and_figma_print_spec(self):
        from assets.label_pdf import build_a4_labels_pdf
        from assets.label_services import render_labels_pdf, resolve_labels_for_export

        # 36 labels -> 1 page
        pdf_36, labels_36, _ = render_labels_pdf(
            mode="range",
            from_code="MNL-00001",
            to_code="MNL-00036",
            include_unused=True,
            include_used=True,
            compress=False,
        )
        self.assertEqual(len(labels_36), 36)
        self.assertTrue(pdf_36.startswith(b"%PDF-1.4"))
        self.assertIn(b"/Count 1 >>", pdf_36)
        self.assertIn(b"/MediaBox [0 0 595.276 841.890]", pdf_36)
        self.assertIn(b"/ViewerPreferences << /PrintScaling /None >>", pdf_36)
        # Figma #FF8800 orange stroke color and exact label codes appear in vector stream
        self.assertIn(b"1.0000 0.5333 0.0000 RG", pdf_36)
        self.assertIn(b"(MNL-00001) Tj", pdf_36)
        self.assertIn(b"(MNL-00036) Tj", pdf_36)

        # 37 labels -> 2 pages (36 on page 1, 1 on page 2)
        labels_37 = resolve_labels_for_export(
            mode="range",
            from_code="MNL-00001",
            to_code="MNL-00037",
            include_unused=True,
            include_used=True,
        )
        pdf_37 = build_a4_labels_pdf(labels_37, compress=False)
        self.assertIn(b"/Count 2 >>", pdf_37)
        self.assertIn(b"(MNL-00037) Tj", pdf_37)

        # 73 labels -> 3 pages (36 + 36 + 1)
        labels_73 = resolve_labels_for_export(
            mode="range",
            from_code="MNL-00001",
            to_code="MNL-00073",
            include_unused=True,
            include_used=True,
        )
        pdf_73 = build_a4_labels_pdf(labels_73, compress=False)
        self.assertIn(b"/Count 3 >>", pdf_73)

        # HTTP endpoint: inline Preview PDF vs attachment Download PDF + headers
        preview_resp = self.client.get(
            self.pdf_url,
            {
                "mode": "range",
                "from": "MNL-00001",
                "to": "MNL-00037",
                "include_unused": "1",
                "include_used": "1",
            },
        )
        self.assertEqual(preview_resp.status_code, 200)
        self.assertEqual(preview_resp["Content-Type"], "application/pdf")
        self.assertTrue(preview_resp["Content-Disposition"].startswith("inline;"))
        self.assertEqual(preview_resp["X-SnapBox-Label-Count"], "37")
        self.assertEqual(preview_resp["X-SnapBox-Page-Count"], "2")

        dl_resp = self.client.get(
            self.pdf_url,
            {
                "mode": "selected",
                "codes": "MNL-00002,CEB-00001",
                "download": "1",
            },
        )
        self.assertEqual(dl_resp.status_code, 200)
        self.assertTrue(dl_resp["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(dl_resp["X-SnapBox-Label-Count"], "2")
        self.assertEqual(dl_resp["X-SnapBox-Page-Count"], "1")

    def test_viewer_cannot_export_signed_pdf_and_labels_view_has_no_hardcoded_fixtures(self):
        # Menu labels_view.html wires real endpoints and omits old hardcoded fixtures
        menu_resp = self.client.get(reverse("core:menu"))
        self.assertEqual(menu_resp.status_code, 200)
        html = menu_resp.content.decode("utf-8")
        start = html.index('id="manageLabelsView"')
        end = html.index("</section>", start)
        labels_section = html[start:end]
        self.assertIn(f'data-labels-data-url="{self.data_url}"', labels_section)
        self.assertIn(f'data-labels-pdf-url="{self.pdf_url}"', labels_section)
        for stale in ("99657", "342", "SB-00128", "SB-00087", "SB-00042"):
            self.assertNotIn(stale, labels_section)

        # Viewer-only user gets no HMAC payloads in labels_data and 403 on labels_pdf
        self.client.force_login(self.viewer)
        viewer_data = self.client.get(self.data_url).json()
        self.assertFalse(viewer_data["can_export"])
        for item in viewer_data["items"]:
            self.assertNotIn("qr_payload", item)

        viewer_pdf = self.client.get(
            self.pdf_url,
            {"mode": "range", "from": "MNL-00001", "to": "MNL-00002"},
        )
        self.assertEqual(viewer_pdf.status_code, 403)


class InventoryPerformanceAndPhotoLimitTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="perf-im@example.com",
            password="test-password",
            first_name="Perf",
            last_name="Tester",
        )
        im_role, _ = Role.objects.get_or_create(
            name=Role.INVENTORY_MANAGER,
            defaults={"is_admin": False},
        )
        UserRole.objects.create(user=self.user, role=im_role)
        self.category = Category.objects.create(name="Microphones")
        self.holder = Holder.objects.create(
            first_name="Alex",
            last_name="Rivera",
            ministry="Media",
            email="alex@example.com",
        )
        self.client.force_login(self.user)

    def _create_assigned_assets(self, start, count):
        for idx in range(start, start + count):
            asset = Asset.objects.create(
                name=f"Alpha Beta Gamma Delta Epsilon Mic {idx}",
                unit_number=f"MIC-{idx:03d}",
                category=self.category,
                model=f"Model-{idx}",
                status="checked_out",
                condition="good",
            )
            Assignment.objects.create(
                asset=asset,
                holder=self.holder,
                assigned_by=self.user,
                assignment_type="temporary",
            )

    def test_inventory_avoids_n_plus_one_queries_and_caps_page(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self._create_assigned_assets(1, 2)
        inventory_url = reverse("assets:inventory")
        with CaptureQueriesContext(connection) as small_ctx:
            resp_small = self.client.get(inventory_url)
        self.assertEqual(resp_small.status_code, 200)

        self._create_assigned_assets(3, 5)
        with CaptureQueriesContext(connection) as larger_ctx:
            resp_large = self.client.get(inventory_url)
        self.assertEqual(resp_large.status_code, 200)
        # Constant number of queries regardless of row count (no per-row Assignment N+1)
        self.assertEqual(len(larger_ctx), len(small_ctx))

        capped = self.client.get(inventory_url, {"page": "100000"})
        self.assertEqual(capped.status_code, 200)
        self.assertEqual(capped.context["page"], 50)

    def test_inventory_search_caps_terms(self):
        self._create_assigned_assets(1, 1)
        resp = self.client.get(
            reverse("assets:inventory"),
            {"q": "Alpha Beta Gamma Delta Epsilon SixthTermNotInAsset"},
        )
        self.assertEqual(resp.status_code, 200)
        # 6th term is dropped by MAX_SEARCH_TERMS=5 so the match on first 5 words still succeeds
        self.assertContains(resp, "MIC-001")

    def test_asset_create_rejects_oversized_and_invalid_photo(self):
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from assets.forms import MAX_ASSET_PHOTO_BYTES

        buf = io.BytesIO()
        Image.new("RGB", (8, 8), color=(20, 40, 60)).save(buf, format="PNG")
        valid_png = buf.getvalue()

        create_url = reverse("assets:asset_create")

        # Non-image content disguised as .jpg is rejected
        bad_img = SimpleUploadedFile("bad.jpg", b"not-an-image", content_type="image/jpeg")
        resp_bad = self.client.post(
            create_url,
            {"name": "Bad Photo Asset", "category": str(self.category.pk), "status": "available", "photo": bad_img},
        )
        self.assertEqual(resp_bad.status_code, 200)
        self.assertTrue(resp_bad.context["form"].errors.get("photo"))

        # Disallowed format/extension (.gif) is rejected
        gif_buf = io.BytesIO()
        Image.new("RGB", (8, 8), color=(10, 20, 30)).save(gif_buf, format="GIF")
        gif_file = SimpleUploadedFile("anim.gif", gif_buf.getvalue(), content_type="image/gif")
        resp_gif = self.client.post(
            create_url,
            {"name": "Gif Photo Asset", "category": str(self.category.pk), "status": "available", "photo": gif_file},
        )
        self.assertEqual(resp_gif.status_code, 200)
        self.assertIn("JPG, PNG, or WebP", " ".join(resp_gif.context["form"].errors.get("photo", [])))

        # Oversized upload (> 5 MB) is rejected cleanly by form validation
        oversized = SimpleUploadedFile(
            "huge.png",
            valid_png + b"0" * (MAX_ASSET_PHOTO_BYTES + 1),
            content_type="image/png",
        )
        resp_big = self.client.post(
            create_url,
            {"name": "Huge Photo Asset", "category": str(self.category.pk), "status": "available", "photo": oversized},
        )
        self.assertEqual(resp_big.status_code, 200)
        self.assertIn("5 MB", " ".join(resp_big.context["form"].errors.get("photo", [])))

    def test_asset_edit_add_replace_remove_photo_and_rbac(self):
        from assets.forms import MAX_ASSET_PHOTO_BYTES

        def make_img(fmt="PNG", color=(15, 60, 120), name="asset.png"):
            buf = BytesIO()
            Image.new("RGB", (8, 8), color=color).save(buf, format=fmt)
            ctype = "image/jpeg" if fmt == "JPEG" else f"image/{fmt.lower()}"
            return SimpleUploadedFile(name, buf.getvalue(), content_type=ctype)

        with TemporaryDirectory() as tmpdir:
            with override_settings(MEDIA_ROOT=tmpdir):
                asset = Asset.objects.create(
                    unit_number="CAM-EDIT-1",
                    name="Main Camera",
                    model="Sony A7",
                    category=self.category,
                    status="available",
                    version=1,
                )
                edit_url = reverse("assets:asset_edit", args=[asset.unit_number])
                photo_url = reverse("assets:asset_photo", args=[asset.unit_number])

                get_edit = self.client.get(edit_url)
                self.assertEqual(get_edit.status_code, 200)
                self.assertContains(get_edit, 'enctype="multipart/form-data"')
                self.assertContains(get_edit, "data-photo-camera-trigger")
                self.assertContains(get_edit, "data-photo-file-trigger")

                # Add photo on edit
                with self.captureOnCommitCallbacks(execute=True):
                    resp_add = self.client.post(
                        edit_url,
                        {
                            "name": "Main Camera",
                            "model": "Sony A7",
                            "category": str(self.category.pk),
                            "photo": make_img("PNG", name="a1.png"),
                        },
                    )
                self.assertEqual(resp_add.status_code, 302)
                asset.refresh_from_db()
                self.assertEqual(asset.version, 2)
                self.assertTrue(bool(asset.photo))
                old_name = asset.photo.name
                serve1 = self.client.get(photo_url)
                self.assertEqual(serve1.status_code, 200)
                self.assertEqual(serve1["X-Content-Type-Options"], "nosniff")
                serve1.close()

                # Reject invalid file without clobbering existing photo
                bad = SimpleUploadedFile("bad.jpg", b"oops", content_type="image/jpeg")
                resp_bad = self.client.post(
                    edit_url,
                    {
                        "name": "Main Camera",
                        "model": "Sony A7",
                        "category": str(self.category.pk),
                        "photo": bad,
                    },
                )
                self.assertEqual(resp_bad.status_code, 200)
                self.assertTrue(resp_bad.context["form"].errors.get("photo"))
                asset.refresh_from_db()
                self.assertEqual(asset.photo.name, old_name)

                # Reject oversized file on edit
                big = SimpleUploadedFile(
                    "big.png",
                    make_img("PNG").read() + b"0" * (MAX_ASSET_PHOTO_BYTES + 1),
                    content_type="image/png",
                )
                resp_big = self.client.post(
                    edit_url,
                    {
                        "name": "Main Camera",
                        "model": "Sony A7",
                        "category": str(self.category.pk),
                        "photo": big,
                    },
                )
                self.assertEqual(resp_big.status_code, 200)
                self.assertTrue(resp_big.context["form"].errors.get("photo"))

                # Replace photo
                with self.captureOnCommitCallbacks(execute=True):
                    self.client.post(
                        edit_url,
                        {
                            "name": "Main Camera",
                            "model": "Sony A7",
                            "category": str(self.category.pk),
                            "photo": make_img("JPEG", color=(200, 10, 10), name="a2.jpg"),
                        },
                    )
                asset.refresh_from_db()
                new_name = asset.photo.name
                self.assertNotEqual(old_name, new_name)
                self.assertFalse(asset.photo.storage.exists(old_name))
                self.assertTrue(asset.photo.storage.exists(new_name))

                # Remove photo
                with self.captureOnCommitCallbacks(execute=True):
                    self.client.post(
                        edit_url,
                        {
                            "name": "Main Camera",
                            "model": "Sony A7",
                            "category": str(self.category.pk),
                            "remove_photo": "on",
                        },
                    )
                asset.refresh_from_db()
                self.assertFalse(bool(asset.photo))
                self.assertFalse(asset._meta.get_field("photo").storage.exists(new_name))
                self.assertEqual(self.client.get(photo_url).status_code, 404)
                self.assertIsNone(ActivityLog.verify_chain())

                # RBAC: Viewer and Assignment Officer denied
                viewer = get_user_model().objects.create_user(
                    email="viewer-asset-photo@example.com",
                    password="Strong!Password2026",
                    first_name="View",
                    last_name="Only",
                )
                officer = get_user_model().objects.create_user(
                    email="officer-asset-photo@example.com",
                    password="Strong!Password2026",
                    first_name="Assign",
                    last_name="Officer",
                )
                officer_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
                UserRole.objects.create(user=officer, role=officer_role)
                for denied in (viewer, officer):
                    self.client.force_login(denied)
                    self.assertEqual(self.client.get(edit_url).status_code, 403)
                    self.assertEqual(
                        self.client.get(reverse("assets:asset_create")).status_code, 403
                    )

    def test_asset_status_derived_from_qr_deployment_and_condition(self):
        # Create asset without QR code -> stored (condition unset)
        resp_no_qr = self.client.post(
            reverse("assets:asset_create"),
            {
                "name": "Stored Tripod",
                "category": str(self.category.pk),
                "condition": "good",
                "status": "available",
            },
        )
        self.assertEqual(resp_no_qr.status_code, 302)
        stored_asset = Asset.objects.get(name="Stored Tripod")
        self.assertTrue(stored_asset.unit_number.startswith("AUTO-"))
        self.assertEqual(stored_asset.status, "stored")
        self.assertIsNone(stored_asset.condition)

        # Create asset with QR code -> available (condition unset)
        resp_qr = self.client.post(
            reverse("assets:asset_create"),
            {
                "unit_number": "MNL-70001",
                "name": "Deployed Camera",
                "category": str(self.category.pk),
                "condition": "needs_repair",
                "status": "stored",
            },
        )
        self.assertEqual(resp_qr.status_code, 302)
        deployed_asset = Asset.objects.get(unit_number="MNL-70001")
        self.assertEqual(deployed_asset.status, "available")
        self.assertIsNone(deployed_asset.condition)

        # Report problem marks unusable (with QR code); edit does not alter condition
        self.client.post(
            reverse("operations:asset_report_problem", args=[deployed_asset.unit_number]),
            {"issue": "Cracked screen", "condition": "damaged"},
        )
        deployed_asset.refresh_from_db()
        self.assertEqual(deployed_asset.condition, "damaged")
        self.assertEqual(deployed_asset.status, "unusable")

        edit_url = reverse("assets:asset_edit", args=[deployed_asset.unit_number])
        self.client.post(
            edit_url,
            {
                "name": deployed_asset.name,
                "category": str(self.category.pk),
                "condition": "good",
            },
        )
        deployed_asset.refresh_from_db()
        self.assertEqual(deployed_asset.condition, "damaged")
        self.assertEqual(deployed_asset.status, "unusable")

        # Verify back to good -> available (with QR)
        self.client.post(
            reverse("operations:asset_verify", args=[deployed_asset.unit_number]),
            {"condition": "good", "notes": "Repaired"},
        )
        deployed_asset.refresh_from_db()
        self.assertEqual(deployed_asset.condition, "good")
        self.assertEqual(deployed_asset.status, "available")

        repair_asset = Asset.objects.create(
            unit_number="MNL-70002",
            name="Broken Lens",
            category=self.category,
            condition="needs_repair",
            status="unusable",
        )

        # Asset detail hides Check out for stored & unusable assets for Assignment Officers
        officer = get_user_model().objects.create_user(
            email="officer-status-check@example.com",
            password="Strong!Password2026",
            first_name="Assign",
            last_name="Check",
        )
        officer_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        UserRole.objects.create(user=officer, role=officer_role)
        self.client.force_login(officer)

        stored_detail = self.client.get(
            reverse("assets:asset_detail", args=[stored_asset.unit_number])
        )
        self.assertContains(stored_detail, "Stored asset (no QR label)")
        self.assertFalse(stored_detail.context["can_checkout_checkin"])
        self.assertNotContains(stored_detail, "ad-action--primary")

        unusable_detail = self.client.get(
            reverse("assets:asset_detail", args=[repair_asset.unit_number])
        )
        self.assertContains(unusable_detail, "Unusable asset")
        self.assertFalse(unusable_detail.context["can_checkout_checkin"])
        self.assertNotContains(unusable_detail, "ad-action--primary")

        available_detail = self.client.get(
            reverse("assets:asset_detail", args=[deployed_asset.unit_number])
        )
        self.assertTrue(available_detail.context["can_checkout_checkin"])
        self.assertContains(available_detail, "ad-action--primary")

    def test_archive_24h_undo_and_footprint_free_delete(self):
        from datetime import timedelta
        from django.utils import timezone
        from assets.services import AssetLifecycleError, archive_asset, restore_archived_asset

        # 1. Brand-new untagged AUTO-* asset with no footprint can be permanently deleted
        self.client.post(
            reverse("assets:asset_create"),
            {
                "name": "Mistaken Tripod",
                "category": str(self.category.pk),
                "condition": "good",
            },
        )
        mistake = Asset.objects.get(name="Mistaken Tripod")
        mistake_detail = self.client.get(
            reverse("assets:asset_detail", args=[mistake.unit_number])
        )
        self.assertTrue(mistake_detail.context["can_delete_mistake"])
        del_resp = self.client.post(
            reverse("assets:asset_delete", args=[mistake.unit_number])
        )
        self.assertRedirects(del_resp, reverse("assets:inventory"))
        self.assertFalse(Asset.objects.filter(pk=mistake.pk).exists())
        self.assertTrue(
            ActivityLog.objects.filter(action="asset.delete_mistake", entity_id=mistake.pk).exists()
        )

        # 2. Asset with footprint (QR label / version > 1 / custody history) cannot be deleted
        holder = Holder.objects.create(
            first_name="Hist",
            last_name="Keeper",
            email="hist@example.com",
            contact_number="09170001234",
            ministry="Media",
        )
        asset = Asset.objects.create(
            unit_number="MNL-80001",
            name="Field Recorder",
            category=self.category,
            status="available",
            condition="needs_repair",
        )
        now = timezone.now()
        Assignment.objects.create(
            asset=asset,
            holder=holder,
            assigned_by=self.user,
            assignment_type="standard",
            assigned_at=now,
            returned_at=now,
            return_condition="needs_repair",
        )
        self.assertFalse(
            self.client.get(
                reverse("assets:asset_detail", args=[asset.unit_number])
            ).context["can_delete_mistake"]
        )
        self.client.post(reverse("assets:asset_delete", args=[asset.unit_number]))
        self.assertTrue(Asset.objects.filter(pk=asset.pk).exists())

        # 3. needs_repair asset CANNOT be archived (must be marked damaged / beyond repair)
        with self.assertRaises(AssetLifecycleError):
            archive_asset(asset_id=asset.pk, actor=self.user)
        self.assertFalse(
            self.client.get(
                reverse("assets:asset_detail", args=[asset.unit_number])
            ).context["can_archive_asset"]
        )

        # 4. Mark damaged (beyond repair) -> can archive; active inventory hides it, archived filter shows it
        asset.condition = "damaged"
        asset.status = "unusable"
        asset.save(update_fields=["condition", "status"])
        arch_detail = self.client.get(
            reverse("assets:asset_detail", args=[asset.unit_number])
        )
        self.assertTrue(arch_detail.context["can_archive_asset"])

        arch_resp = self.client.post(
            reverse("assets:asset_archive", args=[asset.unit_number])
        )
        self.assertEqual(arch_resp.status_code, 302)
        asset.refresh_from_db()
        self.assertTrue(asset.is_archived)
        self.assertIsNotNone(asset.archived_at)
        self.assertTrue(asset.can_restore_archive)

        active_inv = self.client.get(reverse("assets:inventory"))
        self.assertNotIn("MNL-80001", [a["code"] for a in active_inv.context["assets"]])
        self.assertContains(active_inv, "sb-flash--success")
        archived_inv = self.client.get(reverse("assets:inventory"), {"status": "archived"})
        self.assertContains(archived_inv, "MNL-80001")

        # Custodian past assets still reference it and detail page loads read-only with undo button
        archived_view = self.client.get(
            reverse("assets:asset_detail", args=[asset.unit_number])
        )
        self.assertEqual(archived_view.status_code, 200)
        self.assertTrue(archived_view.context["can_restore_asset"])
        self.assertFalse(archived_view.context["can_edit_asset"])
        self.assertContains(archived_view, "Undo archive (Restore)")

        # 5. Restore within 24 hours succeeds
        restore_resp = self.client.post(
            reverse("assets:asset_restore", args=[asset.unit_number])
        )
        self.assertEqual(restore_resp.status_code, 302)
        asset.refresh_from_db()
        self.assertFalse(asset.is_archived)
        self.assertIsNone(asset.archived_at)

        # 6. Archive again and expire 24-hour window -> cannot restore
        self.client.post(reverse("assets:asset_archive", args=[asset.unit_number]))
        Asset.objects.filter(pk=asset.pk).update(
            archived_at=timezone.now() - timedelta(hours=25)
        )
        asset.refresh_from_db()
        self.assertFalse(asset.can_restore_archive)
        with self.assertRaises(AssetLifecycleError):
            restore_archived_asset(asset_id=asset.pk, actor=self.user)
        expired_view = self.client.get(
            reverse("assets:asset_detail", args=[asset.unit_number])
        )
        self.assertFalse(expired_view.context["can_restore_asset"])
        self.assertContains(expired_view, "Archived permanently")

        # 7. RBAC: Viewer and Assignment Officer get 403 on archive/restore/delete
        viewer = get_user_model().objects.create_user(
            email="viewer-archive@example.com",
            password="Strong!Password2026",
            first_name="Arch",
            last_name="Viewer",
        )
        officer = get_user_model().objects.create_user(
            email="officer-archive@example.com",
            password="Strong!Password2026",
            first_name="Arch",
            last_name="Officer",
        )
        officer_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        UserRole.objects.create(user=officer, role=officer_role)
        for denied in (viewer, officer):
            self.client.force_login(denied)
            self.assertEqual(
                self.client.post(reverse("assets:asset_archive", args=[asset.unit_number])).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(reverse("assets:asset_restore", args=[asset.unit_number])).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(reverse("assets:asset_delete", args=[asset.unit_number])).status_code,
                403,
            )
        self.assertIsNone(ActivityLog.verify_chain())

    def test_asset_create_and_edit_use_database_location_dropdown(self):
        Location.objects.create(location_name="Booth A", description="Main audio booth")
        Location.objects.create(location_name="Storage Room")

        create_get = self.client.get(reverse("assets:asset_create"))
        self.assertEqual(create_get.status_code, 200)
        self.assertContains(create_get, '<select name="location"')
        self.assertContains(create_get, '<option value="Booth A">Booth A</option>')
        self.assertContains(create_get, '<option value="Storage Room">Storage Room</option>')

        invalid_create = self.client.post(
            reverse("assets:asset_create"),
            {
                "unit_number": "ASSET-BAD-LOC",
                "model": "Camera",
                "category": str(self.category.pk),
                "location": "Unlisted Room",
            },
        )
        self.assertEqual(invalid_create.status_code, 200)
        self.assertIn("location", invalid_create.context["form"].errors)
        self.assertFalse(Asset.objects.filter(unit_number="ASSET-BAD-LOC").exists())

        valid_create = self.client.post(
            reverse("assets:asset_create"),
            {
                "unit_number": "ASSET-LOC-1",
                "model": "Camera",
                "category": str(self.category.pk),
                "location": "Booth A",
            },
        )
        self.assertEqual(valid_create.status_code, 302)
        created = Asset.objects.get(unit_number="ASSET-LOC-1")
        self.assertEqual(created.location, "Booth A")

        # Edit preserves a legacy asset.location value not yet in Location table
        legacy = Asset.objects.create(
            unit_number="ASSET-LEGACY-LOC",
            name="Legacy Tripod",
            category=self.category,
            location="Old Balcony",
            status="stored",
        )
        edit_get = self.client.get(reverse("assets:asset_edit", args=[legacy.unit_number]))
        self.assertEqual(edit_get.status_code, 200)
        self.assertContains(edit_get, '<select name="location"')
        self.assertContains(edit_get, '<option value="Old Balcony" selected>Old Balcony</option>')
        self.assertContains(edit_get, '<option value="Storage Room">Storage Room</option>')

        invalid_edit = self.client.post(
            reverse("assets:asset_edit", args=[legacy.unit_number]),
            {
                "name": "Legacy Tripod",
                "category": str(self.category.pk),
                "location": "Ghost Location",
            },
        )
        self.assertEqual(invalid_edit.status_code, 200)
        self.assertIn("location", invalid_edit.context["form"].errors)

        valid_edit = self.client.post(
            reverse("assets:asset_edit", args=[legacy.unit_number]),
            {
                "name": "Legacy Tripod",
                "category": str(self.category.pk),
                "location": "Storage Room",
            },
        )
        self.assertEqual(valid_edit.status_code, 302)
        legacy.refresh_from_db()
        self.assertEqual(legacy.location, "Storage Room")

    def test_asset_create_and_edit_omit_condition_and_edit_saves_metadata(self):
        create_get = self.client.get(reverse("assets:asset_create"))
        self.assertEqual(create_get.status_code, 200)
        self.assertNotContains(create_get, 'name="condition"')

        asset = Asset.objects.create(
            unit_number="ASSET-META-1",
            name="Stage Mixer",
            category=self.category,
            condition="fair",
            status="stored",
            metadata={"Channels": "16", "Voltage": "220V"},
        )
        edit_url = reverse("assets:asset_edit", args=[asset.unit_number])
        edit_get = self.client.get(edit_url)
        self.assertEqual(edit_get.status_code, 200)
        self.assertNotContains(edit_get, 'name="condition"')
        self.assertContains(edit_get, 'id="ae-add-metadata"')
        self.assertContains(edit_get, 'id="ae-metadata-rows"')
        self.assertContains(edit_get, 'id="id_metadata"')
        self.assertContains(edit_get, 'asset-create.js?v=3')
        self.assertContains(edit_get, 'asset_edit.css?v=2')
        self.assertEqual(
            edit_get.context["form"].initial["metadata"],
            {"Channels": "16", "Voltage": "220V"},
        )

        bad_meta = self.client.post(
            edit_url,
            {
                "name": "Stage Mixer",
                "category": str(self.category.pk),
                "metadata": '["not", "an", "object"]',
            },
        )
        self.assertEqual(bad_meta.status_code, 200)
        self.assertIn("metadata", bad_meta.context["form"].errors)

        ok_edit = self.client.post(
            edit_url,
            {
                "name": "Stage Mixer",
                "category": str(self.category.pk),
                "condition": "damaged",
                "metadata": '{"Channels": "24", "Rack": "Main"}',
            },
        )
        self.assertEqual(ok_edit.status_code, 302)
        asset.refresh_from_db()
        self.assertEqual(asset.condition, "fair")
        self.assertEqual(asset.metadata, {"Channels": "24", "Rack": "Main"})

        detail_after_save = self.client.get(
            reverse("assets:asset_detail", args=[asset.unit_number])
        )
        self.assertContains(detail_after_save, "ad-metadata-panel")
        self.assertContains(detail_after_save, "Channels")
        self.assertContains(detail_after_save, "24")
        self.assertContains(detail_after_save, "Rack")
        self.assertContains(detail_after_save, "Main")

        clear_edit = self.client.post(
            edit_url,
            {
                "name": "Stage Mixer",
                "category": str(self.category.pk),
                "metadata": "{}",
            },
        )
        self.assertEqual(clear_edit.status_code, 302)
        asset.refresh_from_db()
        self.assertEqual(asset.metadata, {})

        detail_after_clear = self.client.get(
            reverse("assets:asset_detail", args=[asset.unit_number])
        )
        self.assertNotContains(detail_after_clear, "ad-metadata-panel")

    def test_inventory_desktop_panel_close_and_inline_form_hooks_respect_rbac(self):
        asset = Asset.objects.create(
            unit_number="MNL-88001",
            name="Panel Mic",
            category=self.category,
            status="available",
            condition="good",
        )
        inv_url = reverse("assets:inventory")

        # Inventory Manager: Close + Add/Edit/Verify/Report hooks, no Check out
        im_resp = self.client.get(inv_url, {"selected": asset.unit_number})
        self.assertEqual(im_resp.status_code, 200)
        self.assertContains(im_resp, 'data-desktop-workspace="inventory"')
        self.assertContains(im_resp, 'data-panel-close')
        self.assertContains(im_resp, 'asset_detail.css')
        self.assertContains(im_resp, 'desktop_panel.js?v=2')
        self.assertContains(im_resp, 'data-panel-title="Add asset"')
        self.assertContains(im_resp, 'data-panel-title="Edit asset"')
        self.assertContains(im_resp, 'data-panel-title="Verify asset"')
        self.assertContains(im_resp, 'data-panel-title="Report problem"')
        self.assertContains(im_resp, 'data-panel-title="Asset information"')
        self.assertNotContains(im_resp, 'data-panel-title="Check out asset"')

        # Viewer: Close + View in right panel only, no write form triggers
        viewer = get_user_model().objects.create_user(
            email="viewer-panel@example.com",
            password="Strong!Password2026",
            first_name="View",
            last_name="Panel",
            is_viewer_only=True,
        )
        self.client.force_login(viewer)
        v_resp = self.client.get(inv_url, {"selected": asset.unit_number})
        self.assertEqual(v_resp.status_code, 200)
        self.assertContains(v_resp, 'data-panel-close')
        self.assertEqual(v_resp.content.decode().count('data-panel-title="Asset information"'), 2)
        self.assertNotContains(v_resp, 'data-panel-title="Add asset"')
        self.assertNotContains(v_resp, 'data-panel-title="Edit asset"')
        self.assertNotContains(v_resp, 'data-panel-title="Verify asset"')
        self.assertNotContains(v_resp, 'data-panel-title="Report problem"')


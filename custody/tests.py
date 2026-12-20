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
        self.assertContains(response, "data-photo-file-trigger")
        self.assertContains(response, "data-photo-camera-trigger")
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
        from custody.services import checkin_asset

        holder = Holder.objects.create(
            first_name="Bob",
            last_name="Builder",
            email="bob@example.com",
            contact_number="09170000099",
            ministry="Ops",
        )
        category = Category.objects.create(name="Tools")
        for idx, (code, status, condition) in enumerate(
            [
                ("BLK-0", "unusable", "good"),
                ("BLK-1", "stored", "good"),
                ("BLK-2", "available", "damaged"),
                ("BLK-3", "available", "needs_repair"),
                ("AUTO-9999999999", "available", "good"),
            ]
        ):
            asset = Asset.objects.create(
                unit_number=code,
                category=category,
                model=f"Test Tool {idx}",
                status=status,
                condition=condition,
            )
            with self.assertRaises(CustodyStateError):
                checkout_asset(asset_id=asset.pk, holder=holder, assigned_by=self.user)

        # Deployed QR asset in good condition checks out and returns unusable on needs_repair/damaged
        ok_asset = Asset.objects.create(
            unit_number="MNL-90001",
            category=category,
            model="Good Drill",
            status="available",
            condition="good",
        )
        checkout_asset(asset_id=ok_asset.pk, holder=holder, assigned_by=self.user)
        ok_asset.refresh_from_db()
        self.assertEqual(ok_asset.status, "checked_out")

        checkin_asset(asset_id=ok_asset.pk, return_condition="needs_repair")
        ok_asset.refresh_from_db()
        self.assertEqual(ok_asset.status, "unusable")
        self.assertEqual(ok_asset.condition, "needs_repair")

        with self.assertRaises(CustodyStateError):
            checkout_asset(asset_id=ok_asset.pk, holder=holder, assigned_by=self.user)

        # Repaired asset with active QR can be checked out again and returned good -> available
        ok_asset.condition = "good"
        ok_asset.status = "available"
        ok_asset.save(update_fields=["condition", "status"])
        checkout_asset(asset_id=ok_asset.pk, holder=holder, assigned_by=self.user)
        checkin_asset(asset_id=ok_asset.pk, return_condition="good")
        ok_asset.refresh_from_db()
        self.assertEqual(ok_asset.status, "available")

        checkout_asset(asset_id=ok_asset.pk, holder=holder, assigned_by=self.user)
        checkin_asset(asset_id=ok_asset.pk, return_condition="damaged")
        ok_asset.refresh_from_db()
        self.assertEqual(ok_asset.status, "unusable")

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


def _make_custody_image(fmt="PNG", size=(8, 8), color=(30, 80, 140), name="photo.png"):
    from io import BytesIO
    from PIL import Image
    from django.core.files.uploadedfile import SimpleUploadedFile

    buf = BytesIO()
    Image.new("RGB", size, color=color).save(buf, format=fmt)
    content_type = "image/jpeg" if fmt.upper() == "JPEG" else f"image/{fmt.lower()}"
    return SimpleUploadedFile(name, buf.getvalue(), content_type=content_type)


class CustodianPhotoTests(TestCase):
    def setUp(self):
        self.officer = get_user_model().objects.create_user(
            email="photo-officer@example.com",
            password="Strong!Password2026",
            first_name="Photo",
            last_name="Officer",
        )
        officer_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        UserRole.objects.create(user=self.officer, role=officer_role)

        self.viewer = get_user_model().objects.create_user(
            email="photo-viewer@example.com",
            password="Strong!Password2026",
            first_name="View",
            last_name="Only",
        )
        self.inv_mgr = get_user_model().objects.create_user(
            email="photo-invmgr@example.com",
            password="Strong!Password2026",
            first_name="Inv",
            last_name="Manager",
        )
        inv_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        UserRole.objects.create(user=self.inv_mgr, role=inv_role)

    def test_add_edit_replace_remove_and_serve_custodian_photo(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmpdir:
            with override_settings(MEDIA_ROOT=tmpdir):
                self.client.force_login(self.officer)
                photo1 = _make_custody_image("PNG", color=(10, 100, 200), name="h1.png")
                add_resp = self.client.post(
                    reverse("custody:custodian_add"),
                    {
                        "first_name": "Martha",
                        "last_name": "Jones",
                        "email": "martha@example.com",
                        "contact_number": "09171112222",
                        "ministry": "Worship",
                        "photo": photo1,
                    },
                )
                holder = Holder.objects.get(email="martha@example.com")
                self.assertRedirects(add_resp, reverse("custody:custodian_detail", args=[holder.pk]))
                self.assertTrue(bool(holder.photo))
                old_name = holder.photo.name
                self.assertTrue(holder.photo.storage.exists(old_name))

                serve_resp = self.client.get(reverse("custody:custodian_photo", args=[holder.pk]))
                self.assertEqual(serve_resp.status_code, 200)
                self.assertEqual(serve_resp["X-Content-Type-Options"], "nosniff")
                self.assertEqual(serve_resp["Content-Type"], "image/png")
                serve_resp.close()

                # Check edit page renders photo picker controls and photo img
                edit_get = self.client.get(reverse("custody:custodian_edit", args=[holder.pk]))
                self.assertEqual(edit_get.status_code, 200)
                self.assertContains(edit_get, 'enctype="multipart/form-data"')
                self.assertContains(edit_get, "data-photo-camera-trigger")
                self.assertContains(edit_get, "data-photo-file-trigger")

                # Replace photo
                photo2 = _make_custody_image("JPEG", color=(200, 50, 20), name="h2.jpg")
                with self.captureOnCommitCallbacks(execute=True):
                    self.client.post(
                        reverse("custody:custodian_edit", args=[holder.pk]),
                        {
                            "first_name": "Martha",
                            "last_name": "Jones",
                            "email": "martha@example.com",
                            "contact_number": "09171112222",
                            "ministry": "Worship",
                            "photo": photo2,
                        },
                    )
                holder.refresh_from_db()
                new_name = holder.photo.name
                self.assertNotEqual(old_name, new_name)
                self.assertFalse(holder.photo.storage.exists(old_name))
                self.assertTrue(holder.photo.storage.exists(new_name))

                # Remove photo
                with self.captureOnCommitCallbacks(execute=True):
                    self.client.post(
                        reverse("custody:custodian_edit", args=[holder.pk]),
                        {
                            "first_name": "Martha",
                            "last_name": "Jones",
                            "email": "martha@example.com",
                            "contact_number": "09171112222",
                            "ministry": "Worship",
                            "remove_photo": "on",
                        },
                    )
                holder.refresh_from_db()
                self.assertFalse(bool(holder.photo))
                self.assertFalse(holder._meta.get_field("photo").storage.exists(new_name))
                gone_resp = self.client.get(reverse("custody:custodian_photo", args=[holder.pk]))
                self.assertEqual(gone_resp.status_code, 404)
                self.assertIsNone(ActivityLog.verify_chain())

    def test_custodian_photo_validation_and_anonymize(self):
        from tempfile import TemporaryDirectory
        from django.core.files.uploadedfile import SimpleUploadedFile
        from custody.forms import MAX_HOLDER_PHOTO_BYTES

        with TemporaryDirectory() as tmpdir:
            with override_settings(MEDIA_ROOT=tmpdir):
                self.client.force_login(self.officer)
                bad_file = SimpleUploadedFile("bad.jpg", b"not-an-image", content_type="image/jpeg")
                resp_bad = self.client.post(
                    reverse("custody:custodian_add"),
                    {
                        "first_name": "Bad",
                        "last_name": "Image",
                        "email": "bad@example.com",
                        "contact_number": "09170000000",
                        "ministry": "Media",
                        "photo": bad_file,
                    },
                )
                self.assertEqual(resp_bad.status_code, 200)
                self.assertTrue(resp_bad.context["form"].errors.get("photo"))

                big_png = _make_custody_image("PNG", name="big.png")
                oversized = SimpleUploadedFile(
                    "big.png",
                    big_png.read() + b"0" * (MAX_HOLDER_PHOTO_BYTES + 1),
                    content_type="image/png",
                )
                resp_big = self.client.post(
                    reverse("custody:custodian_add"),
                    {
                        "first_name": "Big",
                        "last_name": "Image",
                        "email": "big@example.com",
                        "contact_number": "09170000000",
                        "ministry": "Media",
                        "photo": oversized,
                    },
                )
                self.assertEqual(resp_big.status_code, 200)
                self.assertTrue(resp_big.context["form"].errors.get("photo"))

                holder = Holder.objects.create(
                    first_name="Anon",
                    last_name="Holder",
                    email="anon@example.com",
                    contact_number="09170001111",
                    ministry="Media",
                    photo=_make_custody_image("PNG", name="anon.png"),
                )
                stored_name = holder.photo.name
                storage = holder.photo.storage
                self.assertTrue(storage.exists(stored_name))
                holder.anonymize()
                holder.refresh_from_db()
                self.assertFalse(bool(holder.photo))
                self.assertFalse(storage.exists(stored_name))

    def test_custodian_photo_rbac(self):
        holder = Holder.objects.create(
            first_name="Rbac",
            last_name="Target",
            email="rbac@example.com",
            contact_number="09170002222",
            ministry="Media",
        )
        for denied_user in (self.viewer, self.inv_mgr):
            self.client.force_login(denied_user)
            self.assertEqual(self.client.get(reverse("custody:custodian_add")).status_code, 403)
            self.assertEqual(
                self.client.get(reverse("custody:custodian_edit", args=[holder.pk])).status_code,
                403,
            )

    def test_custodian_desktop_panel_close_and_inline_form_hooks_respect_rbac(self):
        holder = Holder.objects.create(
            first_name="Panel",
            last_name="Holder",
            email="panel-holder@example.com",
            contact_number="09170003333",
            ministry="Media",
        )
        list_url = reverse("custody:custodian")

        # Assignment Officer: Close + Add/Edit hooks + desktop_panel.js
        self.client.force_login(self.officer)
        ao_resp = self.client.get(list_url, {"selected": holder.pk})
        self.assertEqual(ao_resp.status_code, 200)
        self.assertContains(ao_resp, 'data-desktop-workspace="custodian"')
        self.assertContains(ao_resp, 'data-panel-close')
        self.assertContains(ao_resp, 'desktop_panel.js?v=2')
        self.assertContains(ao_resp, 'data-panel-title="Add custodian"')
        self.assertContains(ao_resp, 'data-panel-title="Edit custodian"')
        self.assertContains(ao_resp, 'data-panel-title="Custodian information"')

        # Viewer: Close + View in right panel only, no Add/Edit hooks
        self.client.force_login(self.viewer)
        v_resp = self.client.get(list_url, {"selected": holder.pk})
        self.assertEqual(v_resp.status_code, 200)
        self.assertContains(v_resp, 'data-panel-close')
        self.assertEqual(v_resp.content.decode().count('data-panel-title="Custodian information"'), 2)
        self.assertNotContains(v_resp, 'data-panel-title="Add custodian"')
        self.assertNotContains(v_resp, 'data-panel-title="Edit custodian"')

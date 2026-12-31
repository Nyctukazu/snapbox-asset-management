from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.admin_mode import ADMIN_LAST_ACTIVITY, ADMIN_MODE_EXPIRES, ADMIN_MODE_TTL
from accounts.models import Role, User, UserSession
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
        cat_audio = Category.objects.create(
            name="DB Audio",
            description="Microphones and mixers from database.",
        )
        cat_cam = Category.objects.create(
            name="DB Cameras",
            description="Cameras and tripods from database.",
        )
        Asset.objects.create(
            unit_number="DBA-001",
            category=cat_audio,
            model="SM58",
            status="available",
            condition="good",
        )

        # Viewer sees real DB categories and counts, without mutation controls
        response = self.client.get(reverse("core:menu"))
        self.assertContains(response, 'aria-label="Manage Categories"')
        self.assertContains(response, 'id="categorySearchInput"')
        self.assertNotContains(response, 'id="inline-categories-panel"')
        self.assertContains(response, "CATEGORIES (2)")
        self.assertContains(response, "DB Audio")
        self.assertContains(response, "Microphones and mixers from database.")
        self.assertContains(response, "1 asset")
        self.assertContains(response, "DB Cameras")
        self.assertNotContains(response, "Cables &amp; Power")
        self.assertNotContains(response, "id=\"addCategoryBtn\"")
        self.assertNotContains(response, "core/js/admin_modal.js")

        # Inventory Manager sees Add/Edit/Delete controls
        im_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        self.user.roles.add(im_role)
        self.client.force_login(self.user)
        im_resp = self.client.get(reverse("core:menu"))
        self.assertContains(im_resp, 'id="addCategoryBtn"')
        self.assertContains(im_resp, "data-edit-category")
        self.assertContains(im_resp, "data-delete-category")
        self.assertEqual(cat_cam.assets.count(), 0)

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

        # Viewer-only user: can see own Activity link, but no account logs or holder contact PII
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
        self.assertContains(viewer_resp, reverse("integrity:activity"))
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

    def test_admin_dashboard_active_users_tracks_online_sessions_and_dynamic_sparklines(self):
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        self.user.roles.add(super_role)

        now = timezone.now()
        online_user = User.objects.create_user(
            email="online-kpi@example.com",
            password="test-password",
            first_name="On",
            last_name="Line",
        )
        stale_user = User.objects.create_user(
            email="stale-kpi@example.com",
            password="test-password",
            first_name="Off",
            last_name="Line",
        )
        User.objects.create_user(
            email="pending-kpi@example.com",
            password="test-password",
            first_name="Pend",
            last_name="Ing",
            account_status=User.STATUS_PENDING,
            is_active=False,
            email_verified=True,
        )
        UserSession.objects.create(
            user=online_user,
            session_key="online-session-key-1234567890",
            session_version=online_user.session_version,
            expires_at=now + timedelta(hours=1),
        )
        stale_session = UserSession.objects.create(
            user=stale_user,
            session_key="stale-session-key-12345678901",
            session_version=stale_user.session_version,
            expires_at=now + timedelta(hours=1),
        )
        UserSession.objects.filter(pk=stale_session.pk).update(
            last_seen_at=now - timedelta(minutes=20)
        )

        self.client.force_login(self.user)
        session = self.client.session
        session[ADMIN_LAST_ACTIVITY] = now.timestamp()
        session[ADMIN_MODE_EXPIRES] = (now + ADMIN_MODE_TTL).timestamp()
        session.save()

        resp = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(resp.status_code, 200)

        kpis = {kpi["key"]: kpi for kpi in resp.context["kpis"]}
        # online_user + self.user (tracked by presence middleware on this request); stale_user excluded
        self.assertEqual(kpis["active_users"]["value"], 2)
        self.assertEqual(kpis["active_users"]["meta"], "Online now · 3 total")
        self.assertContains(resp, "3 staff accounts")

        # No hardcoded static sparkline SVG files remain
        for static_svg in (
            "sparkline-active-users.svg",
            "sparkline-pending.svg",
            "sparkline-banned.svg",
            "sparkline-admin-sessions.svg",
        ):
            self.assertNotContains(resp, static_svg)
        self.assertEqual(resp.content.decode().count('class="kpi-card__sparkline"'), 4)

        # Banned is 0 -> flat baseline; pending created today -> rises from 21.0 to 3.0
        self.assertEqual(kpis["banned"]["sparkline_points"], "3,21 45,21")
        self.assertTrue(kpis["pending_approval"]["sparkline_points"].startswith("3.0,21.0"))
        self.assertTrue(kpis["pending_approval"]["sparkline_points"].endswith("45.0,3.0"))

    def test_user_home_kpis_are_descriptive_with_dynamic_sparklines(self):
        from custody.models import Assignment

        category = Category.objects.create(name="Audio")
        holder = Holder.objects.create(
            first_name="Maria",
            last_name="Cruz",
            ministry="Worship",
            contact_number="09170009999",
            email="maria@example.com",
        )
        Asset.objects.create(
            unit_number="MNL-10001",
            category=category,
            model="Mic 1",
            status="available",
            condition="good",
        )
        out_asset = Asset.objects.create(
            unit_number="MNL-10002",
            category=category,
            model="Mic 2",
            status="checked_out",
            condition="good",
        )
        Assignment.objects.create(
            asset=out_asset,
            holder=holder,
            assigned_by=self.user,
            assigned_at=timezone.now(),
        )
        Asset.objects.create(
            unit_number="AUTO-10003",
            category=category,
            model="Cable Box",
            status="stored",
        )
        Asset.objects.create(
            unit_number="MNL-10004",
            category=category,
            model="Amp 1",
            status="unusable",
            condition="needs_repair",
        )
        Asset.objects.create(
            unit_number="MNL-10005",
            category=category,
            model="Speaker 1",
            status="unusable",
            condition="damaged",
        )

        self.client.force_login(self.user)
        resp = self.client.get(reverse("core:home"))
        self.assertEqual(resp.status_code, 200)
        cards = {c["key"]: c for c in resp.context["kpi_cards"]}

        self.assertEqual(cards["total"]["value"], 5)
        self.assertEqual(cards["total"]["meta"], "+5 this week · 1 stored")
        self.assertEqual(cards["available"]["value"], 1)
        self.assertEqual(cards["available"]["meta"], "20% ready for checkout")
        self.assertEqual(cards["checked_out"]["value"], 1)
        self.assertEqual(cards["checked_out"]["meta"], "With 1 custodian")
        self.assertEqual(cards["attention"]["value"], 2)
        self.assertEqual(cards["attention"]["meta"], "1 repair · 1 damaged")
        self.assertEqual(resp.content.decode().count('class="kpi__sparkline"'), 4)

    def test_pwa_service_worker_manifest_and_offline_banner_contract(self):
        from pathlib import Path
        from django.conf import settings

        sw_path = Path(settings.BASE_DIR) / "config" / "static" / "js" / "serviceworker.js"
        sw_src = sw_path.read_text(encoding="utf-8")
        for required_asset in (
            "/offline/",
            "/manifest.json",
            "/static/operations/js/vendor/zxing-browser.min.js",
            "/static/operations/js/offline_queue.js",
            "/static/js/network_status.js",
        ):
            self.assertIn(required_asset, sw_src)
        for excluded_prefix in (
            "/accounts/admin/",
            "/core/admin/",
            "/integrity/admin/",
            "/operations/scanner/",
        ):
            self.assertIn(excluded_prefix, sw_src)
        self.assertIn('if (req.method !== "GET") return;', sw_src)
        self.assertIn("CLEAR_PAGE_CACHE", sw_src)

        # /offline/ loads without login and exposes banner + scanner hooks
        self.client.logout()
        offline_resp = self.client.get(reverse("offline"))
        self.assertEqual(offline_resp.status_code, 200)
        self.assertContains(offline_resp, 'id="sb-network-banner"')
        self.assertContains(offline_resp, "network_status.js")
        self.assertContains(offline_resp, "offline_queue.js")
        self.assertContains(offline_resp, "data-open-scanner")


class NavBadgesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="badges@example.com",
            password="test-password",
            first_name="Badge",
            last_name="Admin",
        )
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        self.user.roles.add(super_role)

        self.client.force_login(self.user)
        self.category = Category.objects.create(name="Audio")
        self.asset = Asset.objects.create(
            unit_number="BDG-001",
            category=self.category,
            model="Shure SM58",
            status="available",
            condition="good",
        )

    def _enter_admin_mode(self):
        session = self.client.session
        now = timezone.now()
        session[ADMIN_LAST_ACTIVITY] = now.timestamp()
        session[ADMIN_MODE_EXPIRES] = (now + ADMIN_MODE_TTL).timestamp()
        session.save()

    def test_seen_dismissible_badges_clear_on_visit(self):
        # Establish baseline seen cursors for Home, Inventory, and Custodians
        self.client.get(reverse("core:home"))
        self.client.get(reverse("assets:inventory"))
        self.client.get(reverse("custody:custodian"))

        # Create a new asset activity and a custodian activity
        log_activity(
            user=self.user,
            action="asset.register",
            entity="asset",
            entity_id=self.asset.pk,
        )
        holder = Holder.objects.create(
            first_name="Sam",
            last_name="Lee",
            ministry="Audio",
            contact_number="09170001234",
            email="sam@example.com",
        )
        log_activity(
            user=self.user,
            action="holder.create",
            entity="holder",
            entity_id=holder.pk,
        )

        home_resp = self.client.get(reverse("core:home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertEqual(home_resp.context["nav_badges"]["inventory"], 1)
        self.assertEqual(home_resp.context["nav_badges"]["custodians"], 1)
        self.assertEqual(home_resp.context["nav_badges"]["inventory_mobile"], 2)
        self.assertContains(home_resp, "nav-badge")

        # Visiting Inventory clears only Inventory badge, not Custodians
        inv_resp = self.client.get(reverse("assets:inventory"))
        self.assertEqual(inv_resp.context["nav_badges"]["inventory"], 0)
        self.assertEqual(inv_resp.context["nav_badges"]["custodians"], 1)

        # Revisiting Home keeps Inventory at 0
        home_after = self.client.get(reverse("core:home"))
        self.assertEqual(home_after.context["nav_badges"]["inventory"], 0)
        self.assertEqual(home_after.context["nav_badges"]["custodians"], 1)

        # Visiting Custodians clears Custodians badge
        cust_resp = self.client.get(reverse("custody:custodian"))
        self.assertEqual(cust_resp.context["nav_badges"]["custodians"], 0)

    def test_activity_and_system_activity_badges_only_show_unreviewed_anomalies(self):
        from datetime import datetime, timedelta
        from unittest.mock import patch
        from integrity.models import ActivityReview

        # Normal/simple activities must NOT trigger Activity or System Activities badges
        normal_dt = timezone.make_aware(datetime(2026, 12, 18, 10, 0))
        with patch("integrity.models.timezone.now", return_value=normal_dt):
            log_activity(
                user=self.user,
                action="auth.login",
                entity="account",
                entity_id=self.user.pk,
            )
            log_activity(
                user=self.user,
                action="asset.verify",
                entity="asset",
                entity_id=self.asset.pk,
            )

        self._enter_admin_mode()
        home_resp = self.client.get(reverse("core:home"))
        self.assertEqual(home_resp.context["nav_badges"]["activity"], 0)

        admin_dash = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(admin_dash.context["nav_badges"]["admin_activity"], 0)

        # Create 3 failed admin sign-ins within 10 minutes -> 1 open system anomaly
        fail_base = timezone.make_aware(datetime(2026, 12, 18, 11, 0))
        for offset in (0, 1, 2):
            with patch(
                "integrity.models.timezone.now",
                return_value=fail_base + timedelta(minutes=offset),
            ):
                anomaly_log = log_activity(
                    user=self.user,
                    action="admin_mode.failed",
                    entity="account",
                    entity_id=self.user.pk,
                )

        # Visiting System Activities does NOT clear the anomaly badge
        sys_resp = self.client.get(reverse("integrity:admin_system_activity"))
        self.assertEqual(sys_resp.context["nav_badges"]["admin_activity"], 1)

        # Reviewing the anomaly clears the badge to 0
        ActivityReview.objects.create(
            activity_log=anomaly_log,
            reviewed_by=self.user,
            note="Reviewed false alarm.",
        )
        sys_after = self.client.get(reverse("integrity:admin_system_activity"))
        self.assertEqual(sys_after.context["nav_badges"]["admin_activity"], 0)

        # Off-hours checkout shows on regular Activity badge and clears only after review
        off_hours = timezone.make_aware(datetime(2026, 12, 18, 22, 15))
        with patch("integrity.models.timezone.now", return_value=off_hours):
            sus_log = log_activity(
                user=self.user,
                action="custody.checkout",
                entity="asset",
                entity_id=self.asset.pk,
            )

        act_resp = self.client.get(reverse("integrity:activity"))
        self.assertEqual(act_resp.context["nav_badges"]["activity"], 1)
        ActivityReview.objects.create(
            activity_log=sus_log,
            reviewed_by=self.user,
            note="Approved late event.",
        )
        act_after = self.client.get(reverse("integrity:activity"))
        self.assertEqual(act_after.context["nav_badges"]["activity"], 0)

    def test_admin_user_control_badge_clears_only_after_approve_or_reject(self):
        pending_user = User.objects.create_user(
            email="pending-badge@example.com",
            password="test-password",
            first_name="Pend",
            last_name="Badge",
            account_status=User.STATUS_PENDING,
            is_active=False,
        )
        self._enter_admin_mode()

        # Visible across Dashboard, User Control, and System Activities
        for url in (
            reverse("core:admin_dashboard"),
            reverse("accounts:admin_users"),
            reverse("integrity:admin_system_activity"),
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.context["nav_badges"]["admin_users"], 1)

        # Approving the pending user clears the badge everywhere
        self.client.post(
            reverse("accounts:admin_user_detail", args=[pending_user.pk]),
            {"action": "approve"},
        )
        after_resp = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(after_resp.context["nav_badges"]["admin_users"], 0)

    def test_mobile_and_desktop_notifications_popover_and_review_clears_badge(self):
        Asset.objects.create(
            unit_number="NOTIF-001",
            category=self.category,
            model="Sony FX6",
            status="available",
            condition="needs_repair",
        )
        home_resp = self.client.get(reverse("core:home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, 'id="mobile-notif-toggle-btn"')
        self.assertContains(home_resp, 'id="mobile-notif-popover"')
        self.assertNotContains(home_resp, '?condition=needs_repair" class="icon-btn"')
        self.assertEqual(home_resp.context["unread_notifications"], 1)
        self.assertContains(home_resp, 'id="notif-badge"')
        self.assertContains(home_resp, 'id="mobile-notif-badge"')

        # Reviewing notifications marks them seen and removes badge across reloads/pages
        seen_resp = self.client.post(reverse("core:notifications_seen"))
        self.assertEqual(seen_resp.status_code, 204)

        home_after_seen = self.client.get(reverse("core:home"))
        self.assertEqual(home_after_seen.context["unread_notifications"], 0)
        self.assertEqual(len(home_after_seen.context["notifications"]), 1)
        self.assertTrue(home_after_seen.context["notifications"][0]["is_read"])
        self.assertNotContains(home_after_seen, 'id="notif-badge"')
        self.assertNotContains(home_after_seen, 'id="mobile-notif-badge"')

        activity_after_seen = self.client.get(reverse("integrity:activity"))
        self.assertEqual(activity_after_seen.context["unread_notifications"], 0)

        # A new unseen needs-repair asset increments the unread count again
        Asset.objects.create(
            unit_number="NOTIF-002",
            category=self.category,
            model="Rode Mic",
            status="available",
            condition="damaged",
        )
        home_new = self.client.get(reverse("core:home"))
        self.assertEqual(home_new.context["unread_notifications"], 1)
        self.assertEqual(len(home_new.context["notifications"]), 2)

        # Clearing empties the popover list and keeps unread count at 0
        clear_resp = self.client.post(reverse("core:notifications_clear"))
        self.assertEqual(clear_resp.status_code, 204)
        home_cleared = self.client.get(reverse("core:home"))
        self.assertEqual(home_cleared.context["unread_notifications"], 0)
        self.assertEqual(len(home_cleared.context["notifications"]), 0)


class CategoryManagementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="im-cat@example.com",
            password="test-password",
            first_name="Cat",
            last_name="Manager",
        )
        im_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        self.user.roles.add(im_role)
        self.client.force_login(self.user)

    def test_category_crud_permissions_and_protect_guard(self):
        import json
        from integrity.models import ActivityLog

        list_url = reverse("assets:categories_api")

        # Create category (201)
        create_resp = self.client.post(
            list_url,
            data=json.dumps({"name": "Lighting", "description": "Stage lights"}),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 201)
        cat = create_resp.json()["category"]
        self.assertEqual(cat["name"], "Lighting")
        self.assertEqual(cat["description"], "Stage lights")
        detail_url = cat["detail_url"]

        # Duplicate name (case-insensitive) returns 409
        dup_resp = self.client.post(
            list_url,
            data=json.dumps({"name": "lighting", "description": "Dup"}),
            content_type="application/json",
        )
        self.assertEqual(dup_resp.status_code, 409)

        # GET lists real DB categories
        get_resp = self.client.get(list_url)
        self.assertEqual(get_resp.status_code, 200)
        self.assertEqual(len(get_resp.json()["categories"]), 1)

        # Update category (200)
        patch_resp = self.client.patch(
            detail_url,
            data=json.dumps({"name": "Stage Lighting", "description": "DMX & LED"}),
            content_type="application/json",
        )
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.json()["category"]["name"], "Stage Lighting")

        # Referenced category cannot be deleted (409)
        cat_obj = Category.objects.get(pk=cat["id"])
        asset = Asset.objects.create(
            unit_number="LGT-001",
            category=cat_obj,
            model="Par LED",
            status="available",
            condition="good",
        )
        in_use_resp = self.client.delete(detail_url)
        self.assertEqual(in_use_resp.status_code, 409)
        self.assertTrue(Category.objects.filter(pk=cat["id"]).exists())

        # Remove referencing asset and delete successfully (200)
        asset.delete()
        del_resp = self.client.delete(detail_url)
        self.assertEqual(del_resp.status_code, 200)
        self.assertFalse(Category.objects.filter(pk=cat["id"]).exists())

        # Hash-chained audit entries recorded
        for action in ("category.create", "category.update", "category.delete"):
            self.assertTrue(ActivityLog.objects.filter(action=action).exists())
        self.assertIsNone(ActivityLog.verify_chain())

        # Viewer receives 403 on write endpoints
        viewer = User.objects.create_user(
            email="viewer-cat@example.com",
            password="test-password",
            first_name="View",
            last_name="Cat",
            is_viewer_only=True,
        )
        self.client.force_login(viewer)
        forbidden = self.client.post(
            list_url,
            data=json.dumps({"name": "Blocked", "description": ""}),
            content_type="application/json",
        )
        self.assertEqual(forbidden.status_code, 403)


class LocationManagementTests(TestCase):
    def setUp(self):
        from accounts.models import Role, UserRole

        self.manager = User.objects.create_user(
            email="loc-mgr@example.com",
            password="Strong!Password2026",
            first_name="Loc",
            last_name="Manager",
        )
        role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        UserRole.objects.create(user=self.manager, role=role)

        self.viewer = User.objects.create_user(
            email="loc-viewer@example.com",
            password="Strong!Password2026",
            first_name="Loc",
            last_name="Viewer",
            is_viewer_only=True,
        )

    def test_location_crud_syncs_assets_enforces_rbac_and_renders_db_rows(self):
        import json
        from assets.models import Asset, Category, Location
        from integrity.models import ActivityLog

        list_url = reverse("assets:locations_api")
        self.client.force_login(self.manager)

        # Validation: blank location_name rejected (400)
        blank_resp = self.client.post(
            list_url,
            data=json.dumps({"location_name": "   ", "description": ""}),
            content_type="application/json",
        )
        self.assertEqual(blank_resp.status_code, 400)

        # Create location with optional description (201)
        create_resp = self.client.post(
            list_url,
            data=json.dumps(
                {"location_name": "Yadah Room", "description": "Second floor studio"}
            ),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 201)
        loc = create_resp.json()["location"]
        self.assertEqual(loc["location_name"], "Yadah Room")
        self.assertEqual(loc["description"], "Second floor studio")
        detail_url = loc["detail_url"]

        # Duplicate case-insensitive rejected (409)
        dup_resp = self.client.post(
            list_url,
            data=json.dumps({"location_name": "yadah room", "description": ""}),
            content_type="application/json",
        )
        self.assertEqual(dup_resp.status_code, 409)

        # Asset in this location is counted and displayed in mobile menu & desktop drawer
        cat = Category.objects.create(name="Audio")
        asset = Asset.objects.create(
            unit_number="MNL-55001",
            category=cat,
            model="Speaker",
            status="available",
            condition="good",
            location="Yadah Room",
        )
        get_resp = self.client.get(list_url)
        self.assertEqual(get_resp.status_code, 200)
        self.assertEqual(get_resp.json()["locations"][0]["asset_count"], 1)

        menu_resp = self.client.get(reverse("core:menu"))
        self.assertContains(menu_resp, 'data-locations-url="/assets/locations/"')
        self.assertContains(menu_resp, "Yadah Room")
        self.assertContains(menu_resp, "Second floor studio")
        self.assertContains(menu_resp, "1 asset")

        home_resp = self.client.get(reverse("core:home"))
        self.assertNotContains(home_resp, 'id="inline-locations-panel"')

        # Update / rename propagates to existing Asset.location
        patch_resp = self.client.patch(
            detail_url,
            data=json.dumps(
                {"location_name": "Media Control Room", "description": "Booth A"}
            ),
            content_type="application/json",
        )
        self.assertEqual(patch_resp.status_code, 200)
        asset.refresh_from_db()
        self.assertEqual(asset.location, "Media Control Room")
        self.assertEqual(patch_resp.json()["location"]["asset_count"], 1)

        # Viewer can GET list, but gets 403 on write endpoints
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(list_url).status_code, 200)
        self.assertEqual(
            self.client.post(
                list_url,
                data=json.dumps({"location_name": "Nope", "description": ""}),
                content_type="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.patch(
                detail_url,
                data=json.dumps({"location_name": "Nope", "description": ""}),
                content_type="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(self.client.delete(detail_url).status_code, 403)

        # Delete clears Asset.location to None and removes Location row
        self.client.force_login(self.manager)
        del_resp = self.client.delete(detail_url)
        self.assertEqual(del_resp.status_code, 200)
        self.assertFalse(Location.objects.filter(pk=loc["id"]).exists())
        asset.refresh_from_db()
        self.assertIsNone(asset.location)

        for action in ("location.create", "location.update", "location.delete"):
            self.assertTrue(ActivityLog.objects.filter(action=action).exists())
        self.assertIsNone(ActivityLog.verify_chain())


class AsymmetricCompanionShellTests(TestCase):
    MOBILE_HEADERS = {"HTTP_SEC_CH_UA_MOBILE": "?1"}
    DESKTOP_HEADERS = {"HTTP_SEC_CH_UA_MOBILE": "?0"}

    def setUp(self):
        self.viewer = User.objects.create_user(
            email="field-viewer@example.com",
            password="test-password",
            first_name="Field",
            last_name="Viewer",
        )
        self.im_user = User.objects.create_user(
            email="field-im@example.com",
            password="test-password",
            first_name="Inv",
            last_name="Mgr",
        )
        im_role, _ = Role.objects.get_or_create(
            name=Role.INVENTORY_MANAGER, defaults={"is_admin": False}
        )
        self.im_user.roles.add(im_role)

        self.ao_user = User.objects.create_user(
            email="field-ao@example.com",
            password="test-password",
            first_name="Assign",
            last_name="Officer",
        )
        ao_role, _ = Role.objects.get_or_create(
            name=Role.ASSIGNMENT_OFFICER, defaults={"is_admin": False}
        )
        self.ao_user.roles.add(ao_role)

        self.admin_user = User.objects.create_user(
            email="field-admin@example.com",
            password="test-password",
            first_name="Super",
            last_name="Admin",
        )
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        self.admin_user.roles.add(super_role)

        self.category = Category.objects.create(name="Audio")
        self.holder = Holder.objects.create(
            first_name="Maria",
            last_name="Santos",
            ministry="Worship",
            contact_number="09175551234",
            email="maria.santos@example.com",
        )
        self.asset = Asset.objects.create(
            unit_number="MNL-00001",
            name="Wireless Mic",
            category=self.category,
            model="Shure SLXD",
            status="checked_out",
            condition="good",
            location="Main Sanctuary",
        )
        from custody.models import Assignment

        Assignment.objects.create(
            asset=self.asset,
            holder=self.holder,
            assigned_by=self.ao_user,
            assigned_at=timezone.now(),
        )
        self.anomaly_log = log_activity(
            user=self.viewer,
            action="auth.lockout",
            entity="account",
            entity_id=self.viewer.pk,
            details={"critical": True, "reason": "Repeated failures", "token": "secret-tok"},
        )

    def _enter_admin_mode(self):
        session = self.client.session
        now = timezone.now()
        session[ADMIN_LAST_ACTIVITY] = now.timestamp()
        session[ADMIN_MODE_EXPIRES] = (now + ADMIN_MODE_TTL).timestamp()
        session.save()

    def test_mobile_home_and_menu_are_lean_and_omit_desktop_payload(self):
        self.client.force_login(self.ao_user)
        home_resp = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
        self.assertEqual(home_resp.status_code, 200)
        self.assertTemplateUsed(home_resp, "core/home_mobile.html")
        self.assertContains(home_resp, 'data-client-shell="mobile"')
        self.assertContains(home_resp, "mobile-field-bar")
        self.assertContains(home_resp, "mobile_nav.js")
        self.assertContains(home_resp, 'id="sb-top-progress"')
        self.assertContains(home_resp, 'id="field-lookup-input"')
        self.assertContains(home_resp, 'data-field-sync-status=')
        self.assertContains(home_resp, reverse("operations:field_custody"))
        # Heavy desktop-only payload must NOT appear on mobile shell
        self.assertNotContains(home_resp, "inline_settings.js")
        self.assertNotContains(home_resp, "nav_panels.css")
        self.assertNotContains(home_resp, "photo_picker.js")
        self.assertNotContains(home_resp, 'id="inline-labels-panel"')
        self.assertNotContains(home_resp, 'id="inline-categories-panel"')
        self.assertNotContains(home_resp, 'class="desktop-nav"')
        self.assertNotContains(home_resp, 'class="heatmap"')

        # Mobile menu skips Work Tools master-data/PDF panels and links completely
        menu_resp = self.client.get(reverse("core:menu"), **self.MOBILE_HEADERS)
        self.assertEqual(menu_resp.status_code, 200)
        for label in (
            "Manage Labels",
            "Export Reports",
            "Manage Locations",
            "Manage Categories",
        ):
            self.assertNotContains(menu_resp, label)
        self.assertNotContains(menu_resp, 'id="manageLabelsView"')
        self.assertNotContains(menu_resp, 'id="manageLocationsView"')
        self.assertNotContains(menu_resp, 'id="manageCategoriesView"')
        self.assertNotContains(menu_resp, 'id="exportReportsView"')
        self.assertNotContains(menu_resp, "inline_settings.js")
        # Mobile Inventory & Custodian skip split-pane desktop_panel assets
        inv_resp = self.client.get(reverse("assets:inventory"), **self.MOBILE_HEADERS)
        self.assertNotContains(inv_resp, "desktop_panel.js")
        self.assertNotContains(inv_resp, "desktop_panel.css")
        cust_resp = self.client.get(reverse("custody:custodian"), **self.MOBILE_HEADERS)
        self.assertNotContains(cust_resp, "desktop_panel.js")
        self.assertNotContains(cust_resp, "desktop_panel.css")

    def test_mobile_admin_alerts_badge_only_for_admin_roles(self):
        # Non-admin roles must NOT see the Admin Alerts nav link or badge
        for non_admin in (self.viewer, self.im_user, self.ao_user):
            self.client.force_login(non_admin)
            resp = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
            self.assertNotContains(resp, "data-admin-alerts-badge")
            self.assertNotContains(resp, reverse("integrity:admin_alerts_mobile"))
            self.assertNotContains(resp, "Emergency Admin Mode")

        # Admin role DOES see Alerts link, numeric badge, and secondary emergency path
        self.client.force_login(self.admin_user)
        admin_home = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
        self.assertEqual(admin_home.status_code, 200)
        self.assertContains(admin_home, reverse("integrity:admin_alerts_mobile"))
        self.assertContains(admin_home, "data-admin-alerts-badge")
        self.assertContains(admin_home, "Desktop recommended for full management.")
        self.assertContains(admin_home, "Emergency Admin Mode")
        self.assertGreaterEqual(admin_home.context["nav_badges"]["field_alerts"], 1)

    def test_rbac_and_admin_mode_guards_remain_enforced_regardless_of_shell(self):
        # Non-admin users get 403 on mobile alerts endpoints regardless of shell header
        for non_admin in (self.viewer, self.im_user, self.ao_user):
            self.client.force_login(non_admin)
            for headers in (self.MOBILE_HEADERS, self.DESKTOP_HEADERS):
                self.assertEqual(
                    self.client.get(reverse("integrity:admin_alerts_mobile"), **headers).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.get(
                        reverse("integrity:admin_alert_detail_mobile", args=[self.anomaly_log.pk]),
                        **headers,
                    ).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.get(reverse("core:admin_dashboard"), **headers).status_code,
                    302,
                )

        # Viewer gets 403 on master-data writes even with ?shell=desktop
        import json

        self.client.force_login(self.viewer)
        self.assertEqual(
            self.client.post(
                reverse("assets:locations_api") + "?shell=desktop",
                data=json.dumps({"location_name": "Hack Room", "description": ""}),
                content_type="application/json",
            ).status_code,
            403,
        )

        # Admin without elevated Admin Mode session is still redirected to admin_enter on both shells
        self.client.force_login(self.admin_user)
        for headers in (self.MOBILE_HEADERS, self.DESKTOP_HEADERS):
            resp = self.client.get(reverse("core:admin_dashboard"), **headers)
            self.assertRedirects(resp, reverse("accounts:admin_enter"), fetch_redirect_response=False)
            sys_resp = self.client.get(reverse("integrity:admin_system_activity"), **headers)
            self.assertRedirects(sys_resp, reverse("accounts:admin_enter"), fetch_redirect_response=False)

        # Read-only alert summary/detail work for admin with Cache-Control: no-store & omit secrets
        alerts_resp = self.client.get(reverse("integrity:admin_alerts_mobile"), **self.MOBILE_HEADERS)
        self.assertEqual(alerts_resp.status_code, 200)
        self.assertEqual(alerts_resp["Cache-Control"], "no-store")
        self.assertContains(alerts_resp, "Account lockout triggered")
        detail_resp = self.client.get(
            reverse("integrity:admin_alert_detail_mobile", args=[self.anomaly_log.pk]),
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp["Cache-Control"], "no-store")
        self.assertContains(detail_resp, "Repeated failures")
        self.assertNotContains(detail_resp, "secret-tok")

    def test_field_lookup_and_custody_htmx_fragments_mask_pii_by_role(self):
        # Viewer sees asset & holder name/ministry, NOT phone/email
        self.client.force_login(self.viewer)
        resp = self.client.get(
            reverse("operations:field_lookup"),
            {"q": "MNL-00001"},
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Wireless Mic")
        self.assertContains(resp, "Maria Santos")
        self.assertNotContains(resp, "09175551234")
        self.assertNotContains(resp, "maria.santos@example.com")
        self.assertNotContains(resp, "Scan to check in")

        # Assignment Officer sees contact PII and check-in action button
        self.client.force_login(self.ao_user)
        ao_resp = self.client.get(
            reverse("operations:field_custody"),
            {"tab": "checked_out"},
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(ao_resp.status_code, 200)
        self.assertContains(ao_resp, "09175551234")
        self.assertContains(ao_resp, "Scan to check in")
        self.assertNotContains(ao_resp, "<table")

    def test_desktop_shell_retains_full_management_labels_and_admin_mode(self):
        self.client.force_login(self.admin_user)
        home_resp = self.client.get(reverse("core:home"), **self.DESKTOP_HEADERS)
        self.assertEqual(home_resp.status_code, 200)
        self.assertTemplateUsed(home_resp, "core/home.html")
        self.assertContains(home_resp, 'data-client-shell="desktop"')
        self.assertContains(home_resp, 'class="desktop-nav"')
        self.assertContains(home_resp, "nav_panels.css")
        self.assertContains(home_resp, "inline_settings.js")
        self.assertNotContains(home_resp, "mobile_nav.js")
        self.assertNotContains(home_resp, 'id="sb-top-progress"')
        # User-mode desktop sidebar does NOT include the 4 Work Tools (Admin Mode only)
        self.assertNotContains(home_resp, "WORK TOOLS")
        self.assertNotContains(home_resp, 'id="inline-labels-panel"')
        self.assertNotContains(home_resp, 'id="inline-reports-panel"')
        self.assertNotContains(home_resp, 'id="inline-locations-panel"')
        self.assertNotContains(home_resp, 'id="inline-categories-panel"')

        inv_resp = self.client.get(reverse("assets:inventory"), **self.DESKTOP_HEADERS)
        self.assertContains(inv_resp, "desktop_panel.css")
        self.assertContains(inv_resp, "desktop_panel.js")

        self._enter_admin_mode()
        dash_resp = self.client.get(reverse("core:admin_dashboard"), **self.DESKTOP_HEADERS)
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, 'data-theme="admin"')
        self.assertContains(dash_resp, "admin-sidebar")
        self.assertContains(dash_resp, "ADMIN WORK TOOLS")
        for panel_id in (
            'id="inline-labels-panel"',
            'id="inline-reports-panel"',
            'id="inline-locations-panel"',
            'id="inline-categories-panel"',
            'id="inline-loc-form-modal"',
            'id="inline-loc-delete-modal"',
        ):
            self.assertContains(dash_resp, panel_id)
        self.assertContains(dash_resp, "inline_settings.js")
        self.assertNotContains(dash_resp, "mobile-desktop-notice--admin")

        # Mobile Admin Mode hides desktop sidebar & all 4 Work Tools panels/links
        mob_dash = self.client.get(reverse("core:admin_dashboard"), **self.MOBILE_HEADERS)
        self.assertEqual(mob_dash.status_code, 200)
        self.assertNotContains(mob_dash, "admin-sidebar")
        self.assertNotContains(mob_dash, 'id="inline-labels-panel"')
        self.assertNotContains(mob_dash, 'id="inline-reports-panel"')
        self.assertNotContains(mob_dash, 'id="inline-locations-panel"')
        self.assertNotContains(mob_dash, 'id="inline-categories-panel"')
        self.assertNotContains(mob_dash, "inline_settings.js")
        self.assertContains(mob_dash, "mobile-desktop-notice--admin")
        self.assertContains(mob_dash, "Desktop recommended for full management.")

    def test_service_worker_and_companion_module_boundaries(self):
        import ast
        from pathlib import Path
        from django.conf import settings

        base = Path(settings.BASE_DIR)
        sw_src = (base / "config" / "static" / "js" / "serviceworker.js").read_text(encoding="utf-8")
        self.assertIn('"/integrity/alerts/"', sw_src)
        self.assertIn('"/static/css/mobile_field.css"', sw_src)
        self.assertIn('"/static/css/skeleton.css"', sw_src)
        self.assertIn('"/static/js/fragment_cache.js"', sw_src)
        self.assertIn('"/static/js/mobile_nav.js"', sw_src)
        self.assertIn("event.waitUntil(networkUpdate);", sw_src)
        self.assertIn("snapbox-shell-v20", sw_src)
        self.assertIn('if (url.pathname === "/serviceworker.js") return;', sw_src)
        self.assertIn("!isHtmx &&", sw_src)

        for rel in ("core/shell.py", "core/middleware.py", "integrity/views/alerts.py"):
            tree = ast.parse((base / rel).read_text(encoding="utf-8"))
            roots = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    roots.add(node.module.split(".")[0])
            for forbidden in ("assets", "custody", "operations"):
                self.assertNotIn(forbidden, roots, f"{rel} must not import {forbidden}")

    def test_shell_precedence_child_headers_and_lazy_master_data_queries(self):
        from unittest.mock import patch
        from core.shell import SHELL_COOKIE, SHELL_DESKTOP, SHELL_MOBILE

        # Sec-CH-UA-Mobile overrides a stale sb_shell cookie
        self.client.force_login(self.ao_user)
        self.client.cookies[SHELL_COOKIE] = SHELL_DESKTOP
        with patch("core.context_processors.list_locations_with_counts") as loc_spy, patch(
            "core.context_processors.list_categories_with_counts"
        ) as cat_spy:
            mob_home = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
            self.assertEqual(mob_home.status_code, 200)
            self.assertTemplateUsed(mob_home, "core/home_mobile.html")
            self.assertEqual(loc_spy.call_count, 0)
            self.assertEqual(cat_spy.call_count, 0)

            # Child pages that previously hardcoded desktop_nav.html now render mobile_field_bar
            detail_resp = self.client.get(
                reverse("assets:asset_detail", args=[self.asset.unit_number]),
                **self.MOBILE_HEADERS,
            )
            self.assertEqual(detail_resp.status_code, 200)
            self.assertContains(detail_resp, "mobile-field-bar")
            self.assertNotContains(detail_resp, 'class="desktop-nav"')

            cust_resp = self.client.get(reverse("custody:custodian"), **self.MOBILE_HEADERS)
            self.assertEqual(cust_resp.status_code, 200)
            self.assertContains(cust_resp, "mobile-field-bar")
            self.assertNotContains(cust_resp, 'class="desktop-nav"')
            self.assertEqual(loc_spy.call_count, 0)
            self.assertEqual(cat_spy.call_count, 0)

        # Explicit ?shell=desktop overrides Sec-CH-UA-Mobile: ?1
        override_resp = self.client.get(
            reverse("core:home") + "?shell=desktop", **self.MOBILE_HEADERS
        )
        self.assertEqual(override_resp.status_code, 200)
        self.assertTemplateUsed(override_resp, "core/home.html")
        self.assertContains(override_resp, 'data-client-shell="desktop"')
        self.assertEqual(override_resp.cookies["sb_shell_pref"].value, SHELL_DESKTOP)
        # Clear override so it doesn't leak
        self.assertEqual(SHELL_MOBILE, "mobile")

    def test_htmx_fragments_skip_heavy_nav_badge_and_notification_queries(self):
        from unittest.mock import patch

        self.client.force_login(self.admin_user)
        with patch(
            "core.context_processors.count_unreviewed_system_anomalies", return_value=1
        ) as sys_spy, patch(
            "core.context_processors.count_unreviewed_user_suspicious", return_value=0
        ) as user_spy, patch(
            "core.context_processors.build_user_notifications", return_value=[]
        ) as notif_spy:
            frag = self.client.get(
                reverse("operations:field_lookup"),
                {"q": "MNL-00001"},
                HTTP_HX_REQUEST="true",
                **self.MOBILE_HEADERS,
            )
            self.assertEqual(frag.status_code, 200)
            self.assertEqual(sys_spy.call_count, 0)
            self.assertEqual(user_spy.call_count, 0)
            self.assertEqual(notif_spy.call_count, 0)

            # Mobile admin page skips redundant user suspicious scan (uses Alerts badge instead)
            mob_admin_home = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
            self.assertEqual(mob_admin_home.status_code, 200)
            self.assertEqual(user_spy.call_count, 0)
            self.assertEqual(sys_spy.call_count, 1)

    def test_mobile_htmx_fragment_navigation_lazy_menu_pagination_and_no_eager_labels_fetch(self):
        from pathlib import Path
        from django.conf import settings

        self.client.force_login(self.admin_user)
        hx_shell = {
            **self.MOBILE_HEADERS,
            "HTTP_HX_REQUEST": "true",
            "HTTP_HX_TARGET": "sb-page-content",
        }

        # 1. All 4 primary mobile routes return lean fragments on HX-Target: sb-page-content
        for url in (
            reverse("core:home"),
            reverse("core:menu"),
            reverse("operations:field_custody"),
            reverse("integrity:admin_alerts_mobile"),
        ):
            full_resp = self.client.get(url, **self.MOBILE_HEADERS)
            frag_resp = self.client.get(url, **hx_shell)
            self.assertEqual(full_resp.status_code, 200)
            self.assertEqual(frag_resp.status_code, 200)
            self.assertLess(len(frag_resp.content), len(full_resp.content))
            self.assertNotContains(frag_resp, "<!DOCTYPE html>")
            self.assertNotContains(frag_resp, 'id="scanner-overlay"')
            self.assertNotContains(frag_resp, 'class="bottom-nav"')
            self.assertNotContains(frag_resp, "/manifest.json")
            vary_header = frag_resp.get("Vary", "")
            self.assertIn("HX-Request", vary_header)
            self.assertIn("HX-Target", vary_header)

        # 2. Mobile /menu/ omits hidden subviews on initial load & serves them lazily via HTMX
        mob_menu = self.client.get(reverse("core:menu"), **self.MOBILE_HEADERS)
        self.assertContains(mob_menu, 'id="mobile-menu-subview-slot"')
        for hidden_subview in (
            'id="notificationsView"',
            'id="helpCenterView"',
            'id="aboutUsView"',
            'id="manageProfileView"',
            'id="manageLabelsView"',
        ):
            self.assertNotContains(mob_menu, hidden_subview)

        sub_resp = self.client.get(
            reverse("core:menu_subview", args=["profile"]),
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(sub_resp.status_code, 200)
        self.assertContains(sub_resp, 'id="manageProfileView"')
        # Disallowed/removed work tool slugs return 404
        self.assertEqual(
            self.client.get(
                reverse("core:menu_subview", args=["labels"]),
                HTTP_HX_REQUEST="true",
                **self.MOBILE_HEADERS,
            ).status_code,
            404,
        )

        # 3. menu.js does NOT eagerly invoke fetchLabelsPool() on load
        menu_js = (
            Path(settings.BASE_DIR) / "core" / "static" / "core" / "js" / "menu.js"
        ).read_text(encoding="utf-8")
        self.assertNotIn("syncSelectedCount();\n    fetchLabelsPool();", menu_js)
        self.assertNotIn("syncSelectedCount();\r\n    fetchLabelsPool();", menu_js)
        self.assertIn("snapbox:menu-labels-open", menu_js)

        # 4. Custody list paginates at 15 cards per page with an HTMX Load more button
        for idx in range(2, 19):
            Asset.objects.create(
                unit_number=f"MNL-{idx:05d}",
                name=f"Field Cable {idx}",
                category=self.category,
                model="XLR",
                status="available",
                condition="good",
            )
        p1 = self.client.get(
            reverse("operations:field_custody"),
            {"tab": "available"},
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(p1.status_code, 200)
        self.assertEqual(p1.content.decode().count("data-field-asset-code="), 15)
        self.assertContains(p1, "Load more assets")
        p2 = self.client.get(
            reverse("operations:field_custody"),
            {"tab": "available", "page": "2", "append": "1"},
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(p2.status_code, 200)
        self.assertEqual(p2.content.decode().count("data-field-asset-code="), 2)
        self.assertNotContains(p2, "Load more assets")

    def test_htmx_auth_and_admin_mode_redirects_and_pwa_manifest_sw_hygiene(self):
        from unittest.mock import patch

        # 1. Logged-out HTMX request returns 204 + HX-Redirect to login
        self.client.logout()
        anon_hx = self.client.get(
            reverse("core:home"),
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="sb-page-content",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(anon_hx.status_code, 204)
        self.assertIn(reverse("accounts:login"), anon_hx["HX-Redirect"])

        # 2. Pending user HTMX request returns 204 + HX-Redirect to pending approval
        pending_user = User.objects.create_user(
            email="pending-hx@example.com",
            password="test-password",
            first_name="Pend",
            last_name="User",
            account_status=User.STATUS_PENDING,
        )
        self.client.force_login(pending_user)
        pend_hx = self.client.get(
            reverse("core:home"),
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(pend_hx.status_code, 204)
        self.assertEqual(pend_hx["HX-Redirect"], reverse("accounts:pending_approval"))

        # 3. Non-admin HTMX request to Admin Mode returns 204 + HX-Redirect to home
        self.client.force_login(self.viewer)
        non_admin_hx = self.client.get(
            reverse("core:admin_dashboard"),
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(non_admin_hx.status_code, 204)
        self.assertEqual(non_admin_hx["HX-Redirect"], reverse("core:home"))

        # 4. Admin without active Admin Mode session gets 204 + HX-Redirect to admin_enter
        self.client.force_login(self.admin_user)
        no_sess_hx = self.client.get(
            reverse("core:admin_dashboard"),
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(no_sess_hx.status_code, 204)
        self.assertEqual(no_sess_hx["HX-Redirect"], reverse("accounts:admin_enter"))

        # 5. /manifest.json runs 0 context-processor queries and supports Cache-Control + ETag/304
        with patch("core.context_processors.count_unreviewed_system_anomalies") as sys_spy, patch(
            "core.context_processors.build_user_notifications"
        ) as notif_spy:
            man_resp = self.client.get("/manifest.json")
            self.assertEqual(man_resp.status_code, 200)
            self.assertEqual(man_resp["Cache-Control"], "public, max-age=86400")
            self.assertTrue(man_resp.get("ETag"))
            self.assertEqual(sys_spy.call_count, 0)
            self.assertEqual(notif_spy.call_count, 0)

            man_304 = self.client.get(
                "/manifest.json", HTTP_IF_NONE_MATCH=man_resp["ETag"]
            )
            self.assertEqual(man_304.status_code, 304)

        # 6. /serviceworker.js sends Cache-Control: no-cache, Service-Worker-Allowed, ETag & 304
        sw_resp = self.client.get("/serviceworker.js")
        self.assertEqual(sw_resp.status_code, 200)
        self.assertEqual(sw_resp["Cache-Control"], "no-cache")
        self.assertEqual(sw_resp["Service-Worker-Allowed"], "/")
        self.assertTrue(sw_resp.get("ETag"))
        sw_304 = self.client.get(
            "/serviceworker.js", HTTP_IF_NONE_MATCH=sw_resp["ETag"]
        )
        self.assertEqual(sw_304.status_code, 304)

    def test_mobile_skeleton_ghost_states_htmx_lifecycle_and_dedupe_contract(self):
        from pathlib import Path
        from django.conf import settings

        self.client.force_login(self.admin_user)
        mob_home = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
        self.assertEqual(mob_home.status_code, 200)
        html = mob_home.content.decode()

        # 1. Skeleton CSS and all 5 inert ghost templates render on mobile only
        self.assertContains(mob_home, "css/skeleton.css")
        for tpl_id in (
            'id="sb-skeleton-tpl-field"',
            'id="sb-skeleton-tpl-menu"',
            'id="sb-skeleton-tpl-custody"',
            'id="sb-skeleton-tpl-alerts"',
            'id="sb-skeleton-tpl-scan-card"',
        ):
            self.assertContains(mob_home, tpl_id)

        # #sb-network-banner sits BEFORE #sb-page-content (ghost host) so banner is never blocked
        self.assertLess(
            html.index('id="sb-network-banner"'),
            html.index('id="sb-page-content" class="sb-skeleton-host"'),
        )
        self.assertContains(mob_home, 'hx-sync="#sb-page-content:abort"')
        self.assertContains(mob_home, 'data-skeleton-kind="custody"')
        self.assertContains(mob_home, 'data-skeleton-kind="menu"')
        self.assertContains(mob_home, 'data-skeleton-kind="alerts"')

        # Desktop omits mobile skeleton templates & CSS
        desk_home = self.client.get(reverse("core:home"), **self.DESKTOP_HEADERS)
        self.assertNotContains(desk_home, "css/skeleton.css")
        self.assertNotContains(desk_home, 'id="sb-skeleton-tpl-menu"')

        # 2. CSS shimmer + prefers-reduced-motion fallback
        base = Path(settings.BASE_DIR)
        sk_css = (base / "config" / "static" / "css" / "skeleton.css").read_text(encoding="utf-8")
        self.assertIn("@keyframes sb-skeleton-shimmer", sk_css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", sk_css)

        # 3. mobile_nav.js delayed skeleton, HTMX error cleanup, and duplicate GET guard
        nav_js = (base / "config" / "static" / "js" / "mobile_nav.js").read_text(encoding="utf-8")
        self.assertIn("SKELETON_DELAY_MS = 180", nav_js)
        self.assertIn("inflightGetByTarget", nav_js)
        for ev in (
            "htmx:beforeRequest",
            "htmx:afterSwap",
            "htmx:sendError",
            "htmx:responseError",
            "htmx:abort",
        ):
            self.assertIn(ev, nav_js)

        # 4. qr_scanner.js schedules & clears scan-card skeleton inside #scanner-result-slot
        scanner_js = (
            base / "operations" / "static" / "operations" / "js" / "qr_scanner.js"
        ).read_text(encoding="utf-8")
        self.assertIn('SnapBoxSkeleton.schedule(resultSlot, "scan-card"', scanner_js)
        self.assertIn("SnapBoxSkeleton.clear(resultSlot)", scanner_js)

    def test_read_fragment_cache_and_mutation_invalidation_contract(self):
        import json
        import uuid
        from integrity.services import build_qr_payload

        # 1. fragment_cache.js loads on mobile shell only (not desktop)
        self.client.force_login(self.ao_user)
        mob_home = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
        self.assertContains(mob_home, "js/fragment_cache.js")
        self.assertNotIn("X-SnapBox-Mutated", mob_home)

        desk_home = self.client.get(reverse("core:home"), **self.DESKTOP_HEADERS)
        self.assertNotContains(desk_home, "js/fragment_cache.js")

        # 2. Read-only scanner_resolve POST does NOT emit X-SnapBox-Mutated
        signed = build_qr_payload("MNL-00001", label_kind="asset")
        resolve_resp = self.client.post(
            reverse("operations:scanner_resolve"),
            {"raw_payload": signed, "mode": "check-in"},
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(resolve_resp.status_code, 200)
        self.assertNotIn("X-SnapBox-Mutated", resolve_resp)

        # 3. Confirmed check-in mutation emits X-SnapBox-Mutated + HX-Trigger: snapbox:data-mutated
        checkin_resp = self.client.post(
            reverse("operations:scanner_action"),
            {
                "mode": "check-in",
                "raw_payload": signed,
                "return_condition": "good",
                "expected_version": str(self.asset.version),
            },
            HTTP_HX_REQUEST="true",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(checkin_resp.status_code, 200)
        self.assertEqual(checkin_resp.get("X-SnapBox-Mutated"), "1")
        self.assertIn("snapbox:data-mutated", checkin_resp.get("HX-Trigger", ""))

        # 4. Non-HTMX confirmed JSON mutation (location create) also emits X-SnapBox-Mutated
        self.client.force_login(self.im_user)
        loc_resp = self.client.post(
            reverse("assets:locations_api"),
            data=json.dumps({"location_name": "Cache Test Room", "description": ""}),
            content_type="application/json",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(loc_resp.status_code, 201)
        self.assertEqual(loc_resp.get("X-SnapBox-Mutated"), "1")

    def test_admin_exit_and_logout_clear_desktop_shell_override_on_mobile(self):
        from core.shell import SHELL_DESKTOP, SHELL_PREF_COOKIE

        self.client.force_login(self.admin_user)
        self._enter_admin_mode()

        # Mobile admin clicks "Switch to desktop view" (?shell=desktop) while in Admin Mode
        desk_admin = self.client.get(
            reverse("core:admin_dashboard") + "?shell=desktop",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(desk_admin.status_code, 200)
        self.assertEqual(desk_admin.cookies[SHELL_PREF_COOKIE].value, SHELL_DESKTOP)
        self.assertContains(desk_admin, "sb-return-mobile-bar")
        self.assertContains(desk_admin, 'href="?shell=auto"')
        self.assertContains(desk_admin, 'data-no-loader')

        # Exiting Admin Mode on mobile clears sb_shell_pref=desktop and returns to the
        # lean mobile field shell + HTMX transitions instead of the old desktop layout
        exit_resp = self.client.post(
            reverse("accounts:admin_exit"),
            follow=True,
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(exit_resp.status_code, 200)
        self.assertTemplateUsed(exit_resp, "core/home_mobile.html")
        self.assertContains(exit_resp, 'data-client-shell="mobile"')
        self.assertContains(exit_resp, "js/mobile_nav.js")
        self.assertContains(exit_resp, "js/fragment_cache.js")
        self.assertContains(exit_resp, "css/skeleton.css")
        self.assertEqual(self.client.cookies[SHELL_PREF_COOKIE].value, "")

        # On a real desktop client, exiting Admin Mode still returns to desktop home
        self._enter_admin_mode()
        desk_exit = self.client.post(
            reverse("accounts:admin_exit"),
            follow=True,
            **self.DESKTOP_HEADERS,
        )
        self.assertEqual(desk_exit.status_code, 200)
        self.assertTemplateUsed(desk_exit, "core/home.html")
        self.assertContains(desk_exit, 'data-client-shell="desktop"')

        # Full logout also clears any sticky sb_shell_pref override
        self.client.cookies[SHELL_PREF_COOKIE] = SHELL_DESKTOP
        logout_resp = self.client.post(
            reverse("accounts:logout"),
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(logout_resp.status_code, 302)
        self.assertEqual(logout_resp.cookies[SHELL_PREF_COOKIE].value, "")

    def test_admin_mode_and_auth_routes_emit_no_store_and_sw_excludes_them(self):
        from pathlib import Path
        from django.conf import settings

        # 1. Public auth routes emit Cache-Control: no-store
        self.client.logout()
        for url in (
            reverse("accounts:login"),
            reverse("accounts:password_reset"),
            reverse("accounts:register"),
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertIn("no-store", (resp.get("Cache-Control") or "").lower(), url)

        # 2. Admin Mode routes (including /admin-mode/) emit Cache-Control: no-store
        self.client.force_login(self.admin_user)
        self._enter_admin_mode()
        for url in (
            reverse("core:admin_dashboard"),
            reverse("accounts:admin_users"),
            reverse("integrity:admin_system_activity"),
            reverse("integrity:admin_alerts_mobile"),
        ):
            resp = self.client.get(url, **self.DESKTOP_HEADERS)
            self.assertEqual(resp.status_code, 200)
            self.assertIn("no-store", (resp.get("Cache-Control") or "").lower(), url)

        # 3. SW NO_CACHE_PREFIXES covers /admin-mode/, /accounts/reset-password/, and auth routes
        base = Path(settings.BASE_DIR)
        sw_src = (base / "config" / "static" / "js" / "serviceworker.js").read_text(encoding="utf-8")
        for prefix in (
            '"/admin-mode/"',
            '"/accounts/reset-password/"',
            '"/accounts/pending/"',
            '"/accounts/profile/"',
            '"/accounts/success/"',
            '"/accounts/accept-terms/"',
        ):
            self.assertIn(prefix, sw_src)
        self.assertIn("path === prefix.slice(0, -1)", sw_src)

        fc_src = (base / "config" / "static" / "js" / "fragment_cache.js").read_text(encoding="utf-8")
        self.assertIn('"/admin-mode/"', fc_src)

    def test_mobile_htmx_history_restore_preserves_shell_and_avoids_body_wipe(self):
        from pathlib import Path
        from django.conf import settings

        self.client.force_login(self.admin_user)

        # 1. Mobile full shell marks #sb-page-content with hx-history-elt (desktop does not)
        mob_home = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
        self.assertContains(mob_home, 'id="sb-page-content" class="sb-skeleton-host" hx-history-elt')
        desk_home = self.client.get(reverse("core:home"), **self.DESKTOP_HEADERS)
        self.assertNotContains(desk_home, "hx-history-elt")

        # 2. HX-History-Restore-Request (no HX-Target) returns lean page fragments — never
        # full base.html (duplicate shell scripts) and never bare inner partials (body wipe)
        hx_restore = {
            **self.MOBILE_HEADERS,
            "HTTP_HX_REQUEST": "true",
            "HTTP_HX_HISTORY_RESTORE_REQUEST": "true",
        }
        for url, must_contain in (
            (reverse("core:home"), "field-shell"),
            (reverse("core:menu"), 'id="mainMenuView"'),
            (reverse("operations:field_custody"), 'id="field-custody-list"'),
            (reverse("integrity:admin_alerts_mobile"), 'data-admin-alerts-mobile hx-history="false"'),
            (reverse("integrity:activity"), 'id="activity-date-and-feed"'),
        ):
            resp = self.client.get(url, **hx_restore)
            self.assertEqual(resp.status_code, 200, url)
            self.assertNotContains(resp, "<!DOCTYPE html>")
            self.assertNotContains(resp, 'class="bottom-nav"')
            self.assertNotContains(resp, 'id="scanner-overlay"')
            self.assertContains(resp, must_contain)
            self.assertIn("HX-History-Restore-Request", resp.get("Vary", ""))

        # 3. mobile_nav.js does not tag cached pushState entries with htmx:true and yields on HTMX states
        base = Path(settings.BASE_DIR)
        nav_src = (base / "config" / "static" / "js" / "mobile_nav.js").read_text(encoding="utf-8")
        self.assertNotIn("{ htmx: true, sbCached: true }", nav_src)
        self.assertIn("{ sbCached: true, url: fullTarget }", nav_src)
        self.assertIn("if (event && event.state && event.state.htmx) return;", nav_src)
        self.assertIn('window.htmx.ajax("GET", url, { target: "#sb-page-content", swap: "innerHTML" })', nav_src)

    def test_wave_a_high_severity_security_admin_rbac_and_encode_options_fixes(self):
        import json
        from pathlib import Path
        from django.conf import settings
        from django.core.cache import cache
        from accounts.admin_mode import end_admin_session, get_active_admin_session
        from accounts.models import AdminSession
        from accounts.rate_limit import LOGIN_LOCKOUT_SECONDS, LOGIN_MAX_ATTEMPTS, record_attempt
        from assets.models import Location
        from integrity.services import count_unreviewed_system_anomalies, log_activity

        # 1. GET /operations/scanner/encode-options/ works when DB Locations exist
        Location.objects.create(location_name="Main Sanctuary", description="Auditorium")
        self.client.force_login(self.im_user)
        enc_resp = self.client.get(reverse("operations:scanner_encode_options"))
        self.assertEqual(enc_resp.status_code, 200)
        enc_data = enc_resp.json()
        self.assertTrue(enc_data["ok"])
        self.assertIn("Main Sanctuary", enc_data["locations"])

        # 2. Super Admin (without Inventory Manager role) can manage Locations & Categories
        self.client.force_login(self.admin_user)
        self.assertFalse(self.admin_user.has_role(Role.INVENTORY_MANAGER))
        loc_resp = self.client.post(
            reverse("assets:locations_api"),
            data=json.dumps({"location_name": "SuperAdmin Vault", "description": "Lockup"}),
            content_type="application/json",
        )
        self.assertEqual(loc_resp.status_code, 201)
        cat_resp = self.client.post(
            reverse("assets:categories_api"),
            data=json.dumps({"name": "SuperAdmin Gear", "description": "Backstage"}),
            content_type="application/json",
        )
        self.assertEqual(cat_resp.status_code, 201)

        # 3. Revoked AdminSession is NEVER resurrected from request.session
        self._enter_admin_mode()
        dash_before_revoke = self.client.get(reverse("core:admin_dashboard"), **self.DESKTOP_HEADERS)
        self.assertEqual(dash_before_revoke.status_code, 200)
        self.assertTrue(
            AdminSession.objects.filter(user=self.admin_user, is_active=True).exists()
        )
        # Revoke only in DB (leaving request.session[ADMIN_MODE_EXPIRES] untouched)
        end_admin_session(user=self.admin_user)
        dash_after_revoke = self.client.get(reverse("core:admin_dashboard"), **self.DESKTOP_HEADERS)
        self.assertEqual(dash_after_revoke.status_code, 302)
        self.assertIn(reverse("accounts:admin_enter"), dash_after_revoke["Location"])
        self.assertFalse(
            AdminSession.objects.filter(user=self.admin_user, is_active=True).exists()
        )

        # 4. Rate-limited Django Admin login returns 429 and does NOT execute login_view / auth_login
        from unittest.mock import patch

        cache.clear()
        self.admin_user.set_password("Strong!AdminPass2026")
        self.admin_user.save(update_fields=["password"])
        self.client.force_login(self.admin_user)
        self._enter_admin_mode()
        for _ in range(LOGIN_MAX_ATTEMPTS):
            record_attempt("login:email", self.admin_user.email, window_seconds=LOGIN_LOCKOUT_SECONDS)
        with patch("django.contrib.auth.login") as login_spy:
            locked_resp = self.client.post(
                reverse("admin:login"),
                {"username": self.admin_user.email, "password": "Strong!AdminPass2026"},
            )
            self.assertEqual(locked_resp.status_code, 429)
            self.assertContains(locked_resp, "Too many sign-in attempts", status_code=429)
            self.assertEqual(login_spy.call_count, 0)
        cache.clear()

        # 5. admin_mode.auth_failed bursts & admin_mode.lockout trigger anomalies, alerts, and Failed UI
        for _ in range(3):
            log_activity(
                action="admin_mode.auth_failed",
                entity="account",
                entity_id=self.admin_user.pk,
                user=self.admin_user,
                role=None,
                details={"reason": "bad_password"},
            )
        log_activity(
            action="admin_mode.lockout",
            entity="account",
            entity_id=self.admin_user.pk,
            user=self.admin_user,
            role=None,
            details={"reason": "rate_limited"},
        )
        self.assertGreaterEqual(count_unreviewed_system_anomalies(), 2)
        self.client.force_login(self.admin_user)
        alerts_resp = self.client.get(reverse("integrity:admin_alerts_mobile"), **self.MOBILE_HEADERS)
        self.assertEqual(alerts_resp.status_code, 200)
        self.assertContains(alerts_resp, "Failed Admin Mode verification")
        self.assertContains(alerts_resp, "Admin Mode lockout triggered")

        # 6. admin_session.js handles redirects/non-JSON and throttles zero-second retries
        base = Path(settings.BASE_DIR)
        as_src = (base / "config" / "static" / "js" / "admin_session.js").read_text(encoding="utf-8")
        self.assertIn('redirect: "manual"', as_src)
        self.assertIn('resp.type === "opaqueredirect"', as_src)
        self.assertIn("lastZeroSyncAt", as_src)

    def test_wave_b_high_severity_pwa_scanner_labels_badges_and_export_fixes(self):
        from pathlib import Path
        from django.apps import apps
        from django.conf import settings
        from django.utils import timezone
        from assets.label_services import (
            LabelValidationError,
            list_label_pool,
            resolve_labels_for_export,
        )
        from core.models import NavSeenCursor
        from integrity.models import ActivityLog
        from integrity.services import log_activity

        LabelBatch = apps.get_model("operations", "LabelBatch")
        QRLabel = apps.get_model("operations", "QRLabel")

        base = Path(settings.BASE_DIR)

        # 1. Manage Profile subview includes .subview-page so mobile & /menu/ can open it
        self.client.force_login(self.ao_user)
        prof_resp = self.client.get(
            reverse("core:menu_subview", args=["profile"]),
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(prof_resp.status_code, 200)
        self.assertContains(prof_resp, 'class="subview-page profile-page" id="manageProfileView"')

        # 2. mobile_nav.js preserves doc.head CSS, avoids double script execution, and emits mount event
        mnav_src = (base / "config" / "static" / "js" / "mobile_nav.js").read_text(encoding="utf-8")
        self.assertIn("function serializeHeadAssets(doc)", mnav_src)
        self.assertIn("hoistStylesheetsFromRoot(doc.head)", mnav_src)
        self.assertIn("hoistAndDedupeFragmentAssets(target, { executeScripts: false })", mnav_src)
        self.assertIn("hoistAndDedupeFragmentAssets(target, { executeScripts: true })", mnav_src)
        self.assertIn("snapbox:fragment-mounted", mnav_src)

        act_src = (base / "integrity" / "static" / "integrity" / "js" / "activity.js").read_text(encoding="utf-8")
        self.assertIn("__snapboxActivityInit", act_src)
        self.assertIn("getModalRoot()", act_src)
        self.assertIn('target.id === "sb-page-content"', act_src)

        menu_src = (base / "core" / "static" / "core" / "js" / "menu.js").read_text(encoding="utf-8")
        self.assertIn("__snapboxMenuInitialized", menu_src)
        self.assertIn('closest("#helpSearchInput")', menu_src)
        self.assertIn('closest("#helpTopicsList [data-help-topic]")', menu_src)

        # 3. qr_scanner.js handles 204/HX-Redirect/redirected; offline_queue.js runs startup replay under defer
        qr_src = (base / "operations" / "static" / "operations" / "js" / "qr_scanner.js").read_text(encoding="utf-8")
        self.assertIn("response.status === 204 || response.redirected", qr_src)
        self.assertIn("Session expired", qr_src)
        oq_src = (base / "operations" / "static" / "operations" / "js" / "offline_queue.js").read_text(encoding="utf-8")
        self.assertIn("function initStartupReplay()", oq_src)
        self.assertIn("} else {\n    initStartupReplay();", oq_src.replace("\r\n", "\n"))

        # 4. Label pool excludes AUTO-* stored assets, revoked QRLabels, and archived asset codes
        Asset.objects.create(
            unit_number="AUTO-99999999",
            name="Stored Untagged Mic",
            category=self.category,
            model="SM58",
            status="stored",
            condition="good",
        )
        Asset.objects.create(
            unit_number="MNL-00002",
            name="Archived Speaker",
            category=self.category,
            model="JBL",
            status="unusable",
            condition="damaged",
            is_archived=True,
        )
        batch = LabelBatch.objects.create(
            created_by=self.im_user,
            first_code="MNL-00001",
            last_code="MNL-00010",
        )
        QRLabel.objects.create(
            label_code="MNL-00003",
            batch=batch,
            asset=None,
            revoked_at=timezone.now(),
        )
        pool = list_label_pool(branch="MNL", status_filter="all")
        codes = [item["code"] for item in pool["items"]]
        self.assertNotIn("AUTO-99999999", codes)
        self.assertNotIn("MNL-00002", codes)
        self.assertNotIn("MNL-00003", codes)
        # MNL-00001 is active, MNL-00002 is archived, MNL-00003 is revoked -> first unused must be MNL-00004
        self.assertEqual(pool["default_from"], "MNL-00004")

        with self.assertRaises(LabelValidationError):
            resolve_labels_for_export(mode="selected", selected_codes=["MNL-00002"])
        with self.assertRaises(LabelValidationError):
            resolve_labels_for_export(mode="selected", selected_codes=["MNL-00003"])
        with self.assertRaises(LabelValidationError):
            resolve_labels_for_export(mode="selected", selected_codes=["AUTO-99999999"])
        range_labels = resolve_labels_for_export(
            mode="range", from_code="MNL-00001", to_code="MNL-00005", include_unused=True, include_used=False
        )
        self.assertEqual([lbl.code for lbl in range_labels], ["MNL-00004", "MNL-00005"])

        # 5. Mobile Custody clears inventory_mobile badge & Field Home HTMX swap keeps Admin Alerts count
        log_activity(
            action="asset.create",
            entity="asset",
            entity_id=self.asset.pk,
            user=self.im_user,
            role=None,
            details={},
        )
        self.client.force_login(self.admin_user)
        cust_hx = self.client.get(
            reverse("operations:field_custody"),
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="sb-page-content",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(cust_hx.status_code, 200)
        self.assertTrue(
            NavSeenCursor.objects.filter(user=self.admin_user, nav_key="inventory").exists()
        )
        self.assertTrue(
            NavSeenCursor.objects.filter(user=self.admin_user, nav_key="custodians").exists()
        )
        home_after_cust = self.client.get(reverse("core:home"), **self.MOBILE_HEADERS)
        self.assertEqual(home_after_cust.context["nav_badges"]["inventory_mobile"], 0)

        log_activity(
            action="admin_mode.lockout",
            entity="account",
            entity_id=self.admin_user.pk,
            user=self.admin_user,
            role=None,
            details={"reason": "rate_limited"},
        )
        home_hx = self.client.get(
            reverse("core:home"),
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="sb-page-content",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(home_hx.status_code, 200)
        self.assertContains(home_hx, "field-badge--danger")
        self.assertContains(home_hx, "open</span>")
        self.assertNotContains(home_hx, ">Clear<")

        # 6. Real backend Export Reports CSV endpoint (assets + dashboard) & RBAC + no hardcoded dummy CSV
        export_url = reverse("assets:export_report")
        csv_resp = self.client.get(
            export_url,
            {"source": "assets", "cols": "Asset name,Unit code,Status"},
        )
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp["Content-Type"])
        self.assertIn("no-store", (csv_resp.get("Cache-Control") or "").lower())
        csv_body = csv_resp.content.decode("utf-8-sig")
        self.assertIn("Asset name,Unit code,Status", csv_body)
        self.assertIn("MNL-00001", csv_body)
        self.assertNotIn("SN-2026-001", csv_body)

        dash_csv = self.client.get(export_url, {"source": "dashboard"})
        self.assertEqual(dash_csv.status_code, 200)
        self.assertIn("Total active assets", dash_csv.content.decode("utf-8-sig"))
        self.assertTrue(ActivityLog.objects.filter(action="report.export").exists())

        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(export_url).status_code, 403)

        inline_src = (base / "config" / "static" / "js" / "inline_settings.js").read_text(encoding="utf-8")
        self.assertNotIn("SN-2026-001", inline_src)
        self.assertIn("/assets/reports/export/", inline_src)

    def test_medium_wave_1_offline_camera_panel_custody_sort_and_labels_fixes(self):
        from pathlib import Path
        from django.conf import settings

        base = Path(settings.BASE_DIR)

        # 1. #18 & #19: offline_queue.js stops 2s auth retry loop and parses extended QR formats
        oq_src = (base / "operations" / "static" / "operations" / "js" / "offline_queue.js").read_text(encoding="utf-8")
        self.assertIn('item.error_code !== "auth_required"', oq_src)
        self.assertIn("if (!authRequired)", oq_src)
        self.assertIn("SBX1:[AB]:([A-Z0-9._-]+):[0-9A-F]+", oq_src)
        self.assertIn("SBX1[:|]([A-Z0-9._-]+)[:|][0-9A-F]+", oq_src)
        self.assertIn("String(c.unit_number).trim().toUpperCase()", oq_src)

        # 2. #20: qr_scanner.js keeps isPaused in sync with pausedForSingleReview
        qr_src = (base / "operations" / "static" / "operations" / "js" / "qr_scanner.js").read_text(encoding="utf-8")
        self.assertIn("} else if (!isPaused && !pausedForSingleReview) {", qr_src)
        self.assertIn("pausedForSingleReview = false;\n    recentScans.clear();\n    updatePauseUi();", qr_src.replace("\r\n", "\n"))
        self.assertIn("teardownCamera();\n        isPaused = true;\n        updatePauseUi();", qr_src.replace("\r\n", "\n"))

        # 3. #21: desktop_panel.js matches /custody/custodian/<id>/ and current panel selectors
        dp_src = (base / "config" / "static" / "js" / "desktop_panel.js").read_text(encoding="utf-8")
        self.assertIn(r"/^\/(?:custody\/)?custodian\/(\d+)\//", dp_src)
        for sel in (
            ".desktop-panel-form .custodian-asset-tabs a",
            ".desktop-panel-form .ad-report-button",
            ".desktop-panel-form .aa-pagination a",
        ):
            self.assertIn(sel, dp_src)

        # 4. #22: mobile field_custody partial exposes data-active-tab, nav.js syncs tabs,
        # and mobile_nav.js unwraps outer #field-custody-list on cached swaps.
        self.client.force_login(self.ao_user)
        cust_resp = self.client.get(
            reverse("operations:field_custody"),
            {"tab": "available"},
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(cust_resp.status_code, 200)
        self.assertContains(cust_resp, 'id="field-custody-list" data-active-tab="available"')
        cust_full = self.client.get(
            reverse("operations:field_custody"),
            **self.MOBILE_HEADERS,
        )
        self.assertContains(cust_full, 'data-custody-tab="available"')
        self.assertContains(cust_full, 'hx-get="/operations/field/custody/?tab=available"')
        nav_src = (base / "config" / "static" / "js" / "nav.js").read_text(encoding="utf-8")
        self.assertIn("function syncFieldCustodyTabs()", nav_src)
        mnav_src = (base / "config" / "static" / "js" / "mobile_nav.js").read_text(encoding="utf-8")
        self.assertIn('target.id === "field-custody-list"', mnav_src)

        # 5. #23: Inventory "Name A-Z" and "Name Z-A" sort DB assets by name, not model
        Asset.objects.create(
            unit_number="MNL-00901",
            name="Alpha Mic",
            category=self.category,
            model="ZZZ-Model",
            status="available",
            condition="good",
        )
        Asset.objects.create(
            unit_number="MNL-00902",
            name="Zulu Speaker",
            category=self.category,
            model="AAA-Model",
            status="available",
            condition="good",
        )
        self.client.force_login(self.im_user)
        asc_resp = self.client.get(
            reverse("assets:inventory"),
            {"sort": "name_asc", "q": "MNL-0090"},
            **self.DESKTOP_HEADERS,
        )
        self.assertEqual(asc_resp.status_code, 200)
        asc_codes = [row["code"] for row in asc_resp.context["assets"]]
        self.assertEqual(asc_codes, ["MNL-00901", "MNL-00902"])
        desc_resp = self.client.get(
            reverse("assets:inventory"),
            {"sort": "name_desc", "q": "MNL-0090"},
            **self.DESKTOP_HEADERS,
        )
        desc_codes = [row["code"] for row in desc_resp.context["assets"]]
        self.assertEqual(desc_codes, ["MNL-00902", "MNL-00901"])

        # 6. #25: inline_settings.js refreshes labels on range change, shows errors, and preflights summary=1
        inline_src = (base / "config" / "static" / "js" / "inline_settings.js").read_text(encoding="utf-8")
        self.assertIn("scheduleRangeRefresh", inline_src)
        self.assertIn("setLabelsError", inline_src)
        self.assertIn("&summary=1", inline_src)
        self.assertIn("Enable at least one Include filter", inline_src)

    def test_medium_wave_2_flash_mobile_shell_sw_and_activity_alerts_fixes(self):
        from datetime import timedelta
        from pathlib import Path
        from django.conf import settings
        from django.utils import timezone
        from integrity.models import ActivityLog
        from integrity.services import log_activity

        base = Path(settings.BASE_DIR)

        # 1. #31: Flash messages render on / and /menu/ via base.html, without duplicating on /accounts/login/
        self.client.force_login(self.ao_user)
        bad_prof = self.client.post(
            reverse("accounts:profile_update"),
            {"first_name": "", "last_name": ""},
            follow=True,
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(bad_prof.status_code, 200)
        self.assertContains(bad_prof, "sb-flash--error")
        self.assertContains(bad_prof, "Please provide both first and last name.")

        # Login template suppresses base.html flash_messages block so messages aren't double-rendered
        login_tpl = (base / "accounts" / "templates" / "accounts" / "login.html").read_text(encoding="utf-8")
        self.assertIn("{% block flash_messages %}{% endblock %}", login_tpl)

        # 2. #32: Direct mobile /menu/ keeps mobile_field_bar; mobile_nav skips /menu/ seed & reverts active tab on error
        mob_menu = self.client.get(reverse("core:menu"), **self.MOBILE_HEADERS)
        self.assertEqual(mob_menu.status_code, 200)
        self.assertContains(mob_menu, "mobile-field-bar")
        mnav_src = (base / "config" / "static" / "js" / "mobile_nav.js").read_text(encoding="utf-8")
        self.assertIn('!document.getElementById("mainMenuView")', mnav_src)
        self.assertIn("syncBottomNavActive(window.location.pathname);", mnav_src)

        # 3. #33: Service Worker normalizes static cacheKey by pathname & guards missing OFFLINE_URL
        sw_src = (base / "config" / "static" / "js" / "serviceworker.js").read_text(encoding="utf-8")
        self.assertIn("const cacheKey = new Request(url.origin + url.pathname);", sw_src)
        self.assertIn("const offlinePage = await caches.match(OFFLINE_URL);", sw_src)

        # 4. #34a: Admin Dashboard "Failed logins" link uses ?tab=accounts
        admin_views_src = (base / "core" / "views" / "admin.py").read_text(encoding="utf-8")
        self.assertIn('f"{activity_url}?tab=accounts"', admin_views_src)
        self.assertNotIn('?filter=accounts"', admin_views_src)

        # 4. #34b: Mobile alerts uses 1000-row window and exposes data-active-state + tab sync
        alerts_src = (base / "integrity" / "views" / "alerts.py").read_text(encoding="utf-8")
        self.assertIn("[:1000]", alerts_src)
        self.client.force_login(self.admin_user)
        alerts_resp = self.client.get(
            reverse("integrity:admin_alerts_mobile"),
            {"state": "all"},
            HTTP_HX_REQUEST="true",
            **self.MOBILE_HEADERS,
        )
        self.assertEqual(alerts_resp.status_code, 200)
        self.assertContains(alerts_resp, 'id="mobile-admin-alert-list" data-active-state="all"')
        nav_src = (base / "config" / "static" / "js" / "nav.js").read_text(encoding="utf-8")
        self.assertIn("function syncMobileAlertTabs()", nav_src)

        # 4. #34c: anomaly_detail finds an anomaly older than the global 1000-row cap via its date
        old_log = log_activity(
            action="admin_mode.lockout",
            entity="account",
            entity_id=self.admin_user.pk,
            user=self.admin_user,
            role=None,
            details={"reason": "rate_limited"},
        )
        ActivityLog.objects.filter(pk=old_log.pk).update(
            logged_at=timezone.now() - timedelta(days=30)
        )
        self._enter_admin_mode()
        detail_resp = self.client.get(
            reverse("integrity:admin_anomaly_detail", args=[old_log.pk]),
            **self.DESKTOP_HEADERS,
        )
        self.assertEqual(detail_resp.status_code, 200)

        # 4. #34d: user activity_review modal preserves filter & q in hidden inputs
        user_log = log_activity(
            action="custody.checkout",
            entity="asset",
            entity_id=self.asset.pk,
            user=self.admin_user,
            role=None,
            details={"critical": True, "alert_title": "Test Critical"},
        )
        modal_resp = self.client.get(
            reverse("integrity:activity_review", args=[user_log.pk]),
            {"date": timezone.localdate().isoformat(), "filter": "critical", "q": "MNL-00001"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(modal_resp.status_code, 200)
        self.assertContains(modal_resp, 'name="filter" value="critical"')
        self.assertContains(modal_resp, 'name="q" value="MNL-00001"')

    def test_low_severity_fixes_37_to_41(self):
        from pathlib import Path
        from django.conf import settings
        from django.test import RequestFactory
        from core.context_processors import build_user_notifications
        from custody.models import Assignment, Holder

        base = Path(settings.BASE_DIR)

        # 1. #37: Blank Asset.model renders asset.name instead of literal "None"
        blank_model_asset = Asset.objects.create(
            unit_number="MNL-09901",
            name="Fallback Tripod",
            category=self.category,
            model=None,
            status="checked_out",
            condition="good",
        )
        holder = Holder.objects.create(
            first_name="Sam",
            last_name="Helper",
            ministry="Media",
            contact_number="09170001111",
            email="sam-low@example.com",
        )
        Assignment.objects.create(
            asset=blank_model_asset,
            holder=holder,
            assigned_by=self.ao_user,
        )
        self.client.force_login(self.ao_user)
        cust_detail = self.client.get(
            reverse("custody:custodian_detail", args=[holder.pk]),
            **self.DESKTOP_HEADERS,
        )
        self.assertEqual(cust_detail.status_code, 200)
        self.assertContains(cust_detail, "Fallback Tripod")
        self.assertNotContains(cust_detail, ">None<")

        for tpl_rel in (
            "operations/templates/operations/checkout_form.html",
            "operations/templates/operations/checkin_form.html",
            "operations/templates/operations/verify_form.html",
            "operations/templates/operations/report_problem_form.html",
        ):
            src = (base / tpl_rel).read_text(encoding="utf-8")
            self.assertIn("asset.model|default:asset.name|default:asset.unit_number", src)

        # 2. #38: Check-in helper note accurately states Needs repair sets status to Unusable
        checkin_src = (
            base / "operations/templates/operations/checkin_form.html"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "Good or Fair condition sets status to Available; Needs repair or Damaged sets status to Unusable.",
            checkin_src,
        )

        # 3. #39: build_user_notifications excludes cleared IDs BEFORE slicing [:5]
        attention_assets = []
        for idx in range(6):
            attention_assets.append(
                Asset.objects.create(
                    unit_number=f"MNL-0991{idx}",
                    name=f"Faulty Unit {idx}",
                    category=self.category,
                    model=f"Model {idx}",
                    status="unusable",
                    condition="damaged",
                )
            )
        rf = RequestFactory()
        req1 = rf.get("/")
        req1.user = self.im_user
        req1.session = {}
        first_five = build_user_notifications(req1)
        self.assertEqual(len(first_five), 5)

        req2 = rf.get("/")
        req2.user = self.im_user
        req2.session = {"cleared_notification_ids": [item["id"] for item in first_five]}
        after_clear = build_user_notifications(req2)
        self.assertEqual(len(after_clear), 1)
        self.assertEqual(after_clear[0]["id"], f"asset-{attention_assets[0].pk}")

        # 4. #40: Expanded user sidebar selector does not shift Admin Mode Work Tools panel
        nav_panels_css = (base / "config/static/css/nav_panels.css").read_text(encoding="utf-8")
        self.assertIn(
            'html.menu-sidebar-expanded[data-theme="admin"] .inline-settings-panel',
            nav_panels_css,
        )

        # 5. #41: network_status.js re-applies offline form guard on cached fragment swaps
        net_js = (base / "config/static/js/network_status.js").read_text(encoding="utf-8")
        self.assertIn('window.addEventListener("snapbox:fragment-mounted"', net_js)

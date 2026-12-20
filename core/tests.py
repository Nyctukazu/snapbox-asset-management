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
        self.assertContains(response, 'id="inline-categories-panel"')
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
        self.assertContains(home_resp, 'id="inline-locations-panel"')
        self.assertContains(home_resp, "Yadah Room")
        self.assertContains(home_resp, "Second floor studio")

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

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, UserRole
from assets.models import Asset, Category
from custody.models import Holder
from integrity.models import ActivityLog, ActivityReview
from integrity.services import log_activity

User = get_user_model()


class ActivityViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="cruz@example.com",
            password="test-password-123",
            first_name="Cruz",
            last_name="Santos",
        )
        admin_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN,
            defaults={"is_admin": True},
        )
        admin_role.is_admin = True
        admin_role.save(update_fields=["is_admin"])
        UserRole.objects.create(user=self.user, role=admin_role)
        self.url = reverse("integrity:activity")

    def test_requires_login(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp.url)

    def test_renders_demo_timeline_when_db_empty(self):
        self.client.force_login(self.user)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Suspicious activity")
        self.assertContains(resp, "2 critical")
        self.assertContains(resp, "Samsung A53")
        self.assertContains(resp, "Flora Mayumi Sakura")

    def test_search_and_critical_filter_htmx(self):
        self.client.force_login(self.user)
        resp = self.client.get(
            self.url,
            {"q": "SAM-00532", "filter": "critical"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Dell Monitor")
        self.assertNotContains(resp, "Log in")

    def test_review_modal_and_mark_reviewed(self):
        self.client.force_login(self.user)
        review_url = reverse("integrity:activity_review", args=["demo-4"])

        get_resp = self.client.get(review_url)
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, "Mark as reviewed")

        post_resp = self.client.post(
            review_url,
            {"action": "review"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(post_resp.status_code, 200)
        self.assertContains(post_resp, "1 critical")

    def test_renders_real_activity_logs_with_linked_records(self):
        self.client.force_login(self.user)
        category = Category.objects.create(name="Cameras")
        asset = Asset.objects.create(
            unit_number="CAM-001",
            category=category,
            model="Sony A7 IV",
            status="Checked Out",
            condition="Good",
            location="Studio",
        )
        holder = Holder.objects.create(
            first_name="Elena",
            last_name="Reyes",
            ministry="Media Ministry",
            contact_number="09170001111",
            email="elena@example.com",
        )
        off_hours = timezone.make_aware(datetime(2026, 12, 10, 6, 15))
        with patch("integrity.models.timezone.now", return_value=off_hours):
            log_activity(
                user=self.user,
                action="custody.checkout",
                entity="asset",
                entity_id=asset.pk,
                details={"holder_id": holder.pk},
            )

        resp = self.client.get(self.url, {"date": "2026-12-10"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Sony A7 IV")
        self.assertContains(resp, "CAM-001")
        self.assertContains(resp, "Elena Reyes")
        self.assertContains(resp, "1 critical")

    def test_activity_feed_orders_newest_first(self):
        self.client.force_login(self.user)
        # Demo fallback mode (no DB ActivityLog rows yet) -> newest demo event first
        demo_resp = self.client.get(self.url)
        self.assertEqual(demo_resp.status_code, 200)
        demo_events = demo_resp.context["events"]
        self.assertGreater(len(demo_events), 1)
        self.assertNotEqual(demo_events[0]["id"], "demo-1")

        # Real DB logs -> newest timestamp first
        tz = timezone.get_current_timezone()
        earlier = timezone.make_aware(datetime(2026, 12, 10, 9, 0), tz)
        later = timezone.make_aware(datetime(2026, 12, 10, 14, 30), tz)
        with patch("integrity.models.timezone.now", return_value=earlier):
            older_log = log_activity(
                user=self.user,
                action="asset.register",
                entity="asset",
                entity_id=101,
                details={"title": "Earlier event"},
            )
        with patch("integrity.models.timezone.now", return_value=later):
            newer_log = log_activity(
                user=self.user,
                action="asset.update",
                entity="asset",
                entity_id=101,
                details={"title": "Later event"},
            )
        resp = self.client.get(self.url, {"date": "2026-12-10"})
        self.assertEqual(resp.status_code, 200)
        ids = [ev["id"] for ev in resp.context["events"]]
        self.assertEqual(ids[:2], [str(newer_log.pk), str(older_log.pk)])

    def test_date_picker_renders_week_and_distance_states(self):
        self.client.force_login(self.user)
        target_date = timezone.localdate() - timedelta(days=1)
        resp = self.client.get(self.url, {"date": target_date.isoformat()})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="activity-date-picker"')
        self.assertContains(resp, target_date.strftime("%B"))
        self.assertContains(resp, f'data-date="{target_date.isoformat()}"')
        self.assertContains(resp, 'data-distance="0"')
        self.assertContains(resp, "Returned an asset from Media Room")

    def test_swap_week_htmx_returns_date_and_feed(self):
        self.client.force_login(self.user)
        last_week = (timezone.localdate() - timedelta(days=7)).isoformat()
        resp = self.client.get(
            self.url,
            {"date": last_week, "swap_week": "1"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="activity-date-picker"')
        self.assertContains(resp, 'id="activity-feed"')
        self.assertContains(resp, f'data-date="{last_week}"')

    def test_scrollable_centered_date_picker_window(self):
        self.client.force_login(self.user)
        target_date = timezone.localdate() - timedelta(days=2)
        resp = self.client.get(self.url, {"date": target_date.isoformat()})
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertContains(resp, 'id="activity-date-strip"')
        self.assertContains(resp, 'class="date-wheel__center-frame"')
        self.assertContains(resp, f'data-month="{target_date.strftime("%B")}"')
        self.assertContains(resp, f'data-year="{target_date.strftime("%Y")}"')
        self.assertEqual(len(resp.context["week_days"]), 61)
        self.assertEqual(resp.context["week_days"][30]["iso"], target_date.isoformat())
        self.assertEqual(html.count('data-distance="0"'), 1)
        self.assertIn(
            f'data-date="{target_date.isoformat()}"',
            html,
        )
        selected_day = next(d for d in resp.context["week_days"] if d["distance"] == 0)
        self.assertEqual(selected_day["iso"], target_date.isoformat())

    def test_desktop_compact_layout_filters_and_csv_export(self):
        self.client.force_login(self.user)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'class="date-picker__bar"')
        self.assertContains(resp, 'id="date-picker-calendar-btn"')
        self.assertContains(resp, 'class="timeline-filters"')
        self.assertContains(resp, 'id="activity-export-btn"')

        assets_resp = self.client.get(
            self.url,
            {"filter": "assets"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(assets_resp.status_code, 200)
        self.assertContains(assets_resp, "Encoded a new asset")
        self.assertNotContains(assets_resp, "Log in")

        accounts_resp = self.client.get(
            self.url,
            {"filter": "accounts"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(accounts_resp.status_code, 200)
        self.assertContains(accounts_resp, "Log in")
        self.assertNotContains(accounts_resp, "Encoded a new asset")

        csv_resp = self.client.get(self.url, {"export": "csv"})
        self.assertEqual(csv_resp.status_code, 200)
        self.assertEqual(csv_resp["Content-Type"], "text/csv")
        self.assertIn("Timestamp,Title,Tag,Actor,Role,Critical,Description", csv_resp.content.decode("utf-8"))

    def test_viewer_and_no_role_cannot_view_or_export_activity(self):
        viewer = User.objects.create_user(
            email="viewer-act@example.com",
            password="test-password-123",
            first_name="View",
            last_name="Only",
            is_viewer_only=True,
        )
        plain = User.objects.create_user(
            email="plain-act@example.com",
            password="test-password-123",
            first_name="Plain",
            last_name="User",
        )
        category = Category.objects.create(name="Cameras")
        asset = Asset.objects.create(
            unit_number="CAM-VIEW",
            category=category,
            model="Viewer Hidden Cam",
            status="checked_out",
            condition="good",
        )
        holder = Holder.objects.create(
            first_name="Secret",
            last_name="Custodian",
            ministry="Media Ministry",
            contact_number="09179998888",
            email="secret@example.com",
        )
        other_log = log_activity(
            user=self.user,
            action="custody.checkout",
            entity="asset",
            entity_id=asset.pk,
            details={"holder_id": holder.pk, "description": "Other user checkout"},
        )
        gov_log = log_activity(
            user=self.user,
            action="account.ban",
            entity="account",
            entity_id=viewer.pk,
            details={"reason": "Confidential ban reason"},
        )

        today_iso = timezone.localdate().isoformat()
        for account in (viewer, plain):
            own_log = log_activity(
                user=account,
                action="auth.login",
                entity="account",
                entity_id=account.pk,
                details={"description": f"Own login for {account.first_name}"},
            )
            self.client.force_login(account)
            resp = self.client.get(self.url, {"date": today_iso})
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, f"Own login for {account.first_name}")
            self.assertNotContains(resp, "Other user checkout")
            self.assertNotContains(resp, "Confidential ban reason")
            self.assertNotContains(resp, "09179998888")
            self.assertNotContains(resp, "secret@example.com")
            self.assertNotContains(resp, "Export activity")
            # Can inspect own activity, cannot inspect another user's activity
            self.assertEqual(
                self.client.get(reverse("integrity:activity_review", args=[str(own_log.pk)])).status_code,
                200,
            )
            self.assertEqual(
                self.client.get(reverse("integrity:activity_review", args=[str(other_log.pk)])).status_code,
                404,
            )
            self.assertEqual(
                self.client.get(reverse("integrity:activity_review", args=[str(gov_log.pk)])).status_code,
                404,
            )
            # Still cannot export CSV
            self.assertEqual(self.client.get(self.url, {"export": "csv"}).status_code, 403)

    def test_inventory_manager_cannot_see_account_logs_export_or_holder_pii(self):
        im = User.objects.create_user(
            email="im-act@example.com",
            password="test-password-123",
            first_name="Inv",
            last_name="Mgr",
        )
        im_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        UserRole.objects.create(user=im, role=im_role)

        category = Category.objects.create(name="Cameras")
        asset = Asset.objects.create(
            unit_number="CAM-002",
            category=category,
            model="Canon R6",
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
        account_log = log_activity(
            user=self.user,
            action="account.ban",
            entity="account",
            entity_id=im.pk,
            details={"reason": "Confidential ban reason"},
        )
        other_checkout = log_activity(
            user=self.user,
            action="custody.checkout",
            entity="asset",
            entity_id=asset.pk,
            details={"holder_id": holder.pk, "description": "Another user checkout"},
        )
        log_activity(
            user=im,
            action="custody.checkout",
            entity="asset",
            entity_id=asset.pk,
            details={"holder_id": holder.pk},
        )

        self.client.force_login(im)
        today_iso = timezone.localdate().isoformat()
        resp = self.client.get(self.url, {"date": today_iso})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Canon R6")
        self.assertContains(resp, "Elena Reyes")
        self.assertContains(resp, "Media Ministry")
        self.assertNotContains(resp, "Account ban")
        self.assertNotContains(resp, "Another user checkout")
        self.assertNotContains(resp, "09170001111")
        self.assertNotContains(resp, "elena@example.com")
        self.assertNotContains(resp, "Export activity")

        # Cannot access account log review, another user's log, or export CSV
        self.assertEqual(
            self.client.get(reverse("integrity:activity_review", args=[str(account_log.pk)])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse("integrity:activity_review", args=[str(other_checkout.pk)])).status_code,
            404,
        )
        self.assertEqual(self.client.get(self.url, {"export": "csv"}).status_code, 403)

    def test_assignment_officer_sees_holder_contact_but_not_account_logs_or_export(self):
        ao = User.objects.create_user(
            email="ao-act@example.com",
            password="test-password-123",
            first_name="Assign",
            last_name="Officer",
        )
        ao_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        UserRole.objects.create(user=ao, role=ao_role)

        category = Category.objects.create(name="Cameras")
        asset = Asset.objects.create(
            unit_number="CAM-003",
            category=category,
            model="Nikon Z6",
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
            action="account.approve",
            entity="account",
            entity_id=ao.pk,
            details={"email": ao.email},
        )
        log_activity(
            user=self.user,
            action="custody.checkout",
            entity="asset",
            entity_id=asset.pk,
            details={"holder_id": holder.pk, "description": "Admin-only checkout entry"},
        )
        log_activity(
            user=ao,
            action="custody.checkout",
            entity="asset",
            entity_id=asset.pk,
            details={"holder_id": holder.pk},
        )

        self.client.force_login(ao)
        today_iso = timezone.localdate().isoformat()
        resp = self.client.get(self.url, {"date": today_iso})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "09170001111")
        self.assertNotContains(resp, "Account approve")
        self.assertNotContains(resp, "Admin-only checkout entry")
        self.assertEqual(self.client.get(self.url, {"export": "csv"}).status_code, 403)

    def test_csv_export_neutralizes_spreadsheet_formula_injection(self):
        payloads = [
            '=HYPERLINK("http://evil.example","Click")',
            "+1+1",
            "-2+3",
            "@SUM(A1)",
            " =CMD|'/C calc'!A0",
        ]
        category = Category.objects.create(name="Mixers")
        asset = Asset.objects.create(
            unit_number="MIX-001",
            category=category,
            model="X32",
        )
        self.user.first_name = "=FORMULA"
        self.user.save(update_fields=["first_name"])
        for formula in payloads:
            log_activity(
                user=self.user,
                action="asset.verify",
                entity="asset",
                entity_id=asset.pk,
                details={"description": formula},
            )
        # Another user's log must NOT appear on user-facing Activity page even for an Admin
        other_actor = User.objects.create_user(
            email="other-csv@example.com",
            password="test-password-123",
            first_name="Other",
            last_name="Actor",
        )
        log_activity(
            user=other_actor,
            action="asset.verify",
            entity="asset",
            entity_id=asset.pk,
            details={"description": "Should not appear in self feed"},
        )

        self.client.force_login(self.user)
        today_iso = timezone.localdate().isoformat()
        resp = self.client.get(self.url, {"date": today_iso, "export": "csv"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
        body = resp.content.decode("utf-8")
        self.assertNotIn("Should not appear in self feed", body)
        import csv
        import io
        rows = list(csv.reader(io.StringIO(body)))[1:]
        self.assertEqual(len(rows), len(payloads))
        for row, formula in zip(rows, reversed(payloads)):
            self.assertTrue(row[3].startswith("'"), f"Expected sanitized actor cell, got {row[3]!r}")
            self.assertEqual(row[6], f"'{formula}")

    def test_real_activity_review_persists_in_db_across_admins_and_beyond_100_logs(self):
        category = Category.objects.create(name="Audio")
        asset = Asset.objects.create(
            unit_number="AUD-001",
            category=category,
            model="Shure SM58",
        )
        old_time = timezone.make_aware(datetime(2026, 12, 10, 6, 15))
        with patch("integrity.models.timezone.now", return_value=old_time):
            old_log = log_activity(
                user=self.user,
                action="custody.checkout",
                entity="asset",
                entity_id=asset.pk,
            )

        # Create 105 newer logs so old_log falls outside the latest-100 slice
        for idx in range(105):
            log_activity(
                user=self.user,
                action="asset.verify",
                entity="asset",
                entity_id=asset.pk,
                details={"seq": idx},
            )

        self.client.force_login(self.user)
        review_url = reverse("integrity:activity_review", args=[str(old_log.pk)])
        resp = self.client.post(
            review_url,
            {"action": "review", "date": "2026-12-10"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(ActivityReview.objects.filter(activity_log=old_log).exists())
        self.assertTrue(
            ActivityLog.objects.filter(action="activity.review", entity_id=old_log.pk).exists()
        )

        # A different admin session sees the persisted review state (0 unreviewed critical on that date)
        other_admin = User.objects.create_user(
            email="other-admin@example.com",
            password="test-password-123",
            first_name="Other",
            last_name="Admin",
        )
        super_role = Role.objects.get(name=Role.SUPER_ADMIN)
        UserRole.objects.create(user=other_admin, role=super_role)
        self.client.force_login(other_admin)
        feed_resp = self.client.get(self.url, {"date": "2026-12-10"})
        self.assertEqual(feed_resp.status_code, 200)
        self.assertEqual(feed_resp.context["critical_count"], 0)

    def test_activity_log_uses_keyed_hmac_and_detects_wrong_secret_or_tampering(self):
        import hashlib
        import json
        from datetime import timezone as dt_tz
        from django.core.exceptions import ImproperlyConfigured
        from django.test import override_settings

        with override_settings(AUDIT_LOG_HMAC_SECRET="audit-secret-v1"):
            entry = log_activity(
                user=self.user,
                action="asset.verify",
                entity="asset",
                entity_id=999,
                details={"ok": True},
            )
            payload = json.dumps(
                {
                    "prev": entry.prev_hash,
                    "user": entry.user_id,
                    "role": entry.role_id,
                    "holder": entry.holder_id,
                    "action": entry.action,
                    "entity": entry.entity,
                    "entity_id": entry.entity_id,
                    "at": entry.logged_at.astimezone(dt_tz.utc).isoformat(),
                    "details": entry.details,
                },
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            plain_sha256 = hashlib.sha256(payload.encode()).hexdigest()
            self.assertNotEqual(entry.entry_hash, plain_sha256)
            self.assertIsNone(ActivityLog.verify_chain())

        with override_settings(AUDIT_LOG_HMAC_SECRET="wrong-audit-secret"):
            self.assertEqual(ActivityLog.verify_chain(), entry.pk)

        with override_settings(DEBUG=False, RUNNING_TESTS=False, AUDIT_LOG_HMAC_SECRET=""):
            with self.assertRaises(ImproperlyConfigured):
                ActivityLog.verify_chain()

    def test_qr_hmac_uses_dedicated_secret_independent_of_secret_key(self):
        from django.core.exceptions import ImproperlyConfigured
        from django.test import override_settings
        from integrity.services import build_qr_payload, verify_qr_payload

        with override_settings(SECRET_KEY="key-one", QR_HMAC_SECRET="dedicated-qr-secret"):
            signed = build_qr_payload("MNL-00777", label_kind="batch")

        with override_settings(SECRET_KEY="key-two", QR_HMAC_SECRET="dedicated-qr-secret"):
            ok, reason = verify_qr_payload(signed, expected_identifiers=["MNL-00777"])
            self.assertTrue(ok)
            self.assertEqual(reason, "verified")

        with override_settings(DEBUG=False, RUNNING_TESTS=False, QR_HMAC_SECRET=""):
            with self.assertRaises(ImproperlyConfigured):
                build_qr_payload("MNL-00777", label_kind="batch")

    def test_deploy_checks_warn_when_integrity_secrets_missing_and_roles_sql_hardened(self):
        from pathlib import Path
        from django.conf import settings
        from django.test import override_settings
        from integrity.checks import check_integrity_secrets

        with override_settings(DEBUG=False, QR_HMAC_SECRET="", AUDIT_LOG_HMAC_SECRET=""):
            warning_ids = {w.id for w in check_integrity_secrets(None)}
            self.assertEqual(warning_ids, {"integrity.W001", "integrity.W002"})

        with override_settings(
            DEBUG=False,
            QR_HMAC_SECRET="qr-set",
            AUDIT_LOG_HMAC_SECRET="audit-set",
        ):
            self.assertEqual(check_integrity_secrets(None), [])

        roles_sql = (Path(settings.BASE_DIR) / "database" / "roles.sql").read_text(encoding="utf-8")
        self.assertNotIn("change_me", roles_sql)
        self.assertNotIn("pg_read_server_files", roles_sql)
        self.assertNotIn("demo_system_admin", roles_sql)
        self.assertNotRegex(roles_sql, r"\bSUPERUSER\b")


class AdminSystemActivityViewTests(TestCase):
    def setUp(self):
        from accounts.admin_mode import ADMIN_LAST_ACTIVITY, ADMIN_MODE_EXPIRES, ADMIN_MODE_TTL

        self._admin_last_key = ADMIN_LAST_ACTIVITY
        self._admin_exp_key = ADMIN_MODE_EXPIRES
        self._admin_ttl = ADMIN_MODE_TTL

        self.admin = User.objects.create_user(
            email="alyssa@example.com",
            password="test-password-123",
            first_name="Alyssa",
            last_name="Cuerpo",
        )
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN,
            defaults={"is_admin": True},
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        UserRole.objects.create(user=self.admin, role=super_role)

        self.staff_ahron = User.objects.create_user(
            email="ahron@example.com",
            password="test-password-123",
            first_name="Ahron",
            last_name="Ocampo",
        )
        im_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        UserRole.objects.create(user=self.staff_ahron, role=im_role)

        self.staff_laurence = User.objects.create_user(
            email="laurence@example.com",
            password="test-password-123",
            first_name="Laurence",
            last_name="Cruz",
        )
        ao_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        UserRole.objects.create(user=self.staff_laurence, role=ao_role)

        self.url = reverse("integrity:admin_system_activity")

    def _enter_admin_mode(self, user=None):
        user = user or self.admin
        self.client.force_login(user)
        session = self.client.session
        now = timezone.now()
        session[self._admin_last_key] = now.timestamp()
        session[self._admin_exp_key] = (now + self._admin_ttl).timestamp()
        session.save()

    def test_guards_unauthenticated_non_admin_and_inactive_admin_mode(self):
        # Anonymous -> login
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp.url)

        # Non-admin -> home
        self.client.force_login(self.staff_ahron)
        resp_staff = self.client.get(self.url)
        self.assertEqual(resp_staff.status_code, 302)
        self.assertIn(reverse("core:home"), resp_staff.url)

        # Admin without active Admin Mode session -> admin_enter
        self.client.force_login(self.admin)
        resp_expired = self.client.get(self.url)
        self.assertEqual(resp_expired.status_code, 302)
        self.assertIn(reverse("accounts:admin_enter"), resp_expired.url)

    def test_system_wide_visibility_filters_anomalies_pagination_and_csv(self):
        category = Category.objects.create(name="Devices")
        asset_1 = Asset.objects.create(
            unit_number="SAM-00123",
            category=category,
            model="Samsung A53",
            status="checked_out",
            condition="good",
        )
        asset_2 = Asset.objects.create(
            unit_number="SAM-00012",
            category=category,
            model="Canon EOS",
            status="checked_out",
            condition="good",
        )
        holder = Holder.objects.create(
            first_name="Ruth",
            last_name="Esteban",
            ministry="Media Ministry",
            contact_number="09171234567",
            email="ruth@example.com",
        )

        # 3 failed admin sign-ins within 10 minutes -> High anomaly
        base_dt = timezone.make_aware(datetime(2026, 12, 14, 8, 10))
        for minute_offset in (0, 1, 2):
            with patch(
                "integrity.models.timezone.now",
                return_value=base_dt + timedelta(minutes=minute_offset),
            ):
                failed_log = log_activity(
                    user=self.admin,
                    action="admin_mode.failed",
                    entity="account",
                    entity_id=self.admin.pk,
                    details={"device": "Android, Chrome", "network": "Church Wi-Fi"},
                )

        # Self-assigned asset within 10 minutes by Ahron -> Medium anomaly
        with patch(
            "integrity.models.timezone.now",
            return_value=timezone.make_aware(datetime(2026, 12, 14, 8, 34)),
        ):
            log_activity(
                user=self.staff_ahron,
                action="asset.register",
                entity="asset",
                entity_id=asset_1.pk,
            )
        with patch(
            "integrity.models.timezone.now",
            return_value=timezone.make_aware(datetime(2026, 12, 14, 8, 36)),
        ):
            self_assign_log = log_activity(
                user=self.staff_ahron,
                action="custody.checkout",
                entity="asset",
                entity_id=asset_1.pk,
                details={"holder_id": holder.pk},
            )

        # Normal account approval + checkout by Laurence Cruz
        with patch(
            "integrity.models.timezone.now",
            return_value=timezone.make_aware(datetime(2026, 12, 14, 9, 0)),
        ):
            log_activity(
                user=self.admin,
                action="account.approve",
                entity="account",
                entity_id=self.staff_laurence.pk,
            )
        with patch(
            "integrity.models.timezone.now",
            return_value=timezone.make_aware(datetime(2026, 12, 13, 12, 21)),
        ):
            log_activity(
                user=self.staff_laurence,
                action="custody.checkout",
                entity="asset",
                entity_id=asset_2.pk,
                details={"holder_id": holder.pk},
            )

        self._enter_admin_mode()
        resp = self.client.get(self.url, {"date": "2026-12-14"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "System Activities")
        self.assertContains(resp, "Needs attention")
        self.assertContains(resp, "2 open")
        self.assertContains(resp, "Failed admin logins")
        self.assertContains(resp, "Self-assigned asset")
        # All actors visible across the system
        self.assertContains(resp, "Alyssa C.")
        self.assertContains(resp, "Ahron O.")
        self.assertContains(resp, "Laurence C.")
        self.assertContains(resp, "SAM-00123")
        self.assertContains(resp, "SAM-00012")
        self.assertContains(resp, "Showing 7 of 7")

        # Filter by user dropdown (Ahron only)
        user_resp = self.client.get(
            self.url,
            {"date": "2026-12-14", "user": str(self.staff_ahron.pk)},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(user_resp.status_code, 200)
        self.assertContains(user_resp, "SAM-00123")
        self.assertNotContains(user_resp, "SAM-00012")

        # Pagination via limit
        page_resp = self.client.get(self.url, {"date": "2026-12-14", "limit": "2"})
        self.assertEqual(page_resp.status_code, 200)
        self.assertContains(page_resp, "Showing 2 of 7")
        self.assertContains(page_resp, "Load more")

        # CSV export
        csv_resp = self.client.get(self.url, {"date": "2026-12-14", "export": "csv"})
        self.assertEqual(csv_resp.status_code, 200)
        self.assertEqual(csv_resp["Content-Type"], "text/csv")
        self.assertEqual(csv_resp["X-Content-Type-Options"], "nosniff")
        self.assertIn("Timestamp,Title,Category,Status,Actor,Role,Anomaly,Description", csv_resp.content.decode("utf-8"))

        # Anomaly detail page (1076:5543) for failed admin logins
        detail_url = reverse("integrity:admin_anomaly_detail", args=[failed_log.pk])
        detail_resp = self.client.get(detail_url)
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "What happened")
        self.assertContains(detail_resp, "Timeline")
        self.assertContains(detail_resp, "Related")
        self.assertContains(detail_resp, "Review")
        self.assertContains(detail_resp, "Android, Chrome")
        self.assertContains(detail_resp, "Church Wi-Fi")
        self.assertContains(detail_resp, "Alyssa Cuerpo")
        self.assertContains(detail_resp, reverse("accounts:admin_user_detail", args=[self.admin.pk]))

        # Empty note rejected with 400
        bad_post = self.client.post(detail_url, {"action": "review", "note": "   "})
        self.assertEqual(bad_post.status_code, 400)
        self.assertContains(bad_post, "Please write a note", status_code=400)

        # Valid note saves ActivityReview + hash-chained ActivityLog entry
        ok_post = self.client.post(
            detail_url,
            {"action": "review", "note": "Confirmed Alyssa mistyped password on mobile."},
        )
        self.assertEqual(ok_post.status_code, 302)
        review_obj = ActivityReview.objects.get(activity_log=failed_log)
        self.assertEqual(review_obj.note, "Confirmed Alyssa mistyped password on mobile.")
        self.assertTrue(
            ActivityLog.objects.filter(action="activity.review", entity_id=failed_log.pk).exists()
        )

        # System activity counts update (1 open, 1 reviewed)
        after_resp = self.client.get(self.url, {"date": "2026-12-14"})
        self.assertContains(after_resp, "1 open")
        self.assertContains(after_resp, "Reviewed anomalies (1)")

        # Reopen anomaly
        reopen_post = self.client.post(detail_url, {"action": "unreview"})
        self.assertEqual(reopen_post.status_code, 302)
        self.assertFalse(ActivityReview.objects.filter(activity_log=failed_log).exists())
        self.assertIsNotNone(self_assign_log)

    def test_activity_views_display_manila_time_and_day_boundaries(self):
        # 2026-12-14 17:30 UTC == 2026-12-15 01:30 AM Asia/Manila (UTC+8)
        utc_moment = datetime(2026, 12, 14, 17, 30, tzinfo=dt_timezone.utc)
        category = Category.objects.create(name="Audio")
        asset = Asset.objects.create(
            unit_number="MAN-001",
            category=category,
            model="Manila Mic",
        )
        with patch("integrity.models.timezone.now", return_value=utc_moment):
            log_activity(
                user=self.staff_ahron,
                action="asset.register",
                entity="asset",
                entity_id=asset.pk,
            )

        # Staff user sees it on 2026-12-15 at 1:30 AM, not on 2026-12-14
        self.client.force_login(self.staff_ahron)
        user_url = reverse("integrity:activity")
        resp_dec15 = self.client.get(user_url, {"date": "2026-12-15"})
        self.assertEqual(resp_dec15.status_code, 200)
        self.assertContains(resp_dec15, "Manila Mic")
        self.assertContains(resp_dec15, "1:30")
        resp_dec14 = self.client.get(user_url, {"date": "2026-12-14"})
        self.assertNotContains(resp_dec14, "Manila Mic")

        # Admin system activity also renders 1:30 AM under Tuesday, December 15
        self._enter_admin_mode()
        sys_resp = self.client.get(self.url, {"date": "2026-12-15"})
        self.assertEqual(sys_resp.status_code, 200)
        self.assertContains(sys_resp, "Tuesday, December 15")
        self.assertContains(sys_resp, "1:30 AM")
        self.assertContains(sys_resp, "MAN-001")

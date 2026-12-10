from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from assets.models import Asset, Category
from custody.models import Holder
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
        off_hours = datetime(2026, 12, 10, 6, 15, tzinfo=dt_timezone.utc)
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

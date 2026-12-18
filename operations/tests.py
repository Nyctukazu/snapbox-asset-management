import ast
import json
from pathlib import Path
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, UserRole
from assets.models import Asset, Category
from custody.models import Assignment, Holder
from integrity.models import ActivityLog, IdempotencyKey
from operations.models import LabelBatch, QRLabel
from operations.qr_tokens import build_signed_qr_payload, compute_qr_signature

User = get_user_model()


class OperationsScannerTests(TestCase):
    def setUp(self):
        self.officer = User.objects.create_user(
            email="officer@example.com",
            password="test-password-123",
            first_name="Alex",
            last_name="Officer",
        )
        officer_role, _ = Role.objects.get_or_create(name=Role.ASSIGNMENT_OFFICER)
        UserRole.objects.create(user=self.officer, role=officer_role)

        self.viewer = User.objects.create_user(
            email="viewer@example.com",
            password="test-password-123",
            first_name="Val",
            last_name="Viewer",
            is_viewer_only=True,
        )

        self.category = Category.objects.create(name="Audio Visual")
        self.asset = Asset.objects.create(
            name="Main Sanctuary Mixer",
            unit_number="MNL-00001",
            category=self.category,
            model="Behringer X32",
            status="available",
            condition="good",
            location="Main Booth",
        )
        self.asset_two = Asset.objects.create(
            name="Wireless Mic Kit",
            unit_number="MNL-00002",
            category=self.category,
            model="Shure SLXD",
            status="available",
            condition="good",
            location="Main Booth",
        )
        self.holder = Holder.objects.create(
            first_name="Elena",
            last_name="Reyes",
            ministry="Media Ministry",
            contact_number="09170001111",
            email="elena@example.com",
        )

        self.resolve_url = reverse("operations:scanner_resolve")
        self.action_url = reverse("operations:scanner_action")
        self.batch_url = reverse("operations:scanner_batch")
        self.holders_url = reverse("operations:scanner_holders")

        self.client.force_login(self.officer)

    def _post_json(self, url, payload, *, idem_key=None, htmx=False):
        headers = {"HTTP_ACCEPT": "application/json"}
        if idem_key is not None:
            headers["HTTP_IDEMPOTENCY_KEY"] = str(idem_key)
        if htmx:
            headers["HTTP_HX_REQUEST"] = "true"
            return self.client.post(url, data=payload, **headers)
        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            **headers,
        )

    # ---------- 1. HMAC enforcement on scan-gated actions ----------

    def test_manual_id_allowed_in_view_mode_but_blocked_in_gated_modes(self):
        # Non-gated View lookup works with plain manual Asset ID
        view_resp = self._post_json(
            self.resolve_url,
            {"mode": "view", "raw_payload": "MNL-00001"},
        )
        self.assertEqual(view_resp.status_code, 200)
        view_data = view_resp.json()
        self.assertTrue(view_data["ok"])
        self.assertFalse(view_data["verified_qr"])
        self.assertEqual(view_data["asset"]["unit_number"], "MNL-00001")
        self.assertEqual(view_data["asset"]["version"], 1)

        # Gated modes reject unsigned manual Asset ID with 403 and zero writes
        for mode in ("check-out", "check-in", "verify", "audit"):
            resp = self._post_json(
                self.action_url,
                {
                    "mode": mode,
                    "raw_payload": "MNL-00001",
                    "expected_version": 1,
                    "holder_id": self.holder.pk,
                },
                idem_key=uuid.uuid4(),
            )
            self.assertEqual(resp.status_code, 403, f"Expected 403 for unsigned {mode}")
            self.assertEqual(resp.json()["error"], "missing_hmac")

        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 1)
        self.assertEqual(self.asset.status, "available")
        self.assertEqual(ActivityLog.objects.count(), 0)
        self.assertEqual(IdempotencyKey.objects.count(), 0)

    def test_invalid_or_swapped_hmac_signature_rejected_on_gated_actions(self):
        tampered = f"SBX1|MNL-00001|{'0' * 32}"
        resp_tampered = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": tampered,
                "expected_version": 1,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_tampered.status_code, 403)
        self.assertEqual(resp_tampered.json()["error"], "invalid_hmac")

        # Valid signature for MNL-00002 paired with MNL-00001 must fail
        other_sig = compute_qr_signature("MNL-00002")
        resp_swapped = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "code": "MNL-00001",
                "sig": other_sig,
                "expected_version": 1,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_swapped.status_code, 403)
        self.assertEqual(resp_swapped.json()["error"], "invalid_hmac")

        self.assertEqual(ActivityLog.objects.count(), 0)
        self.assertEqual(Assignment.objects.count(), 0)

    def test_revoked_qr_label_rejected_even_with_valid_hmac(self):
        batch = LabelBatch.objects.create(
            created_by=self.officer,
            first_code="LBL-0001",
            last_code="LBL-0010",
        )
        QRLabel.objects.create(
            label_code="LBL-0001",
            batch=batch,
            asset=self.asset,
            linked_at=timezone.now(),
            revoked_at=timezone.now(),
        )
        signed_revoked = build_signed_qr_payload("LBL-0001")
        resp = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": signed_revoked,
                "expected_version": 1,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["error"], "revoked_label")
        self.assertEqual(ActivityLog.objects.count(), 0)

    def test_signed_qr_checkout_checkin_and_verify_append_hash_chained_logs(self):
        signed = build_signed_qr_payload("MNL-00001")

        # 1. Check out
        checkout_resp = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": signed,
                "expected_version": 1,
                "holder_id": self.holder.pk,
                "assignment_type": "event",
                "notes": "Sunday service",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(checkout_resp.status_code, 200)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.status, "checked_out")
        self.assertEqual(self.asset.version, 2)

        # 2. Check in (using URL-formatted signed QR)
        sig = compute_qr_signature("MNL-00001")
        url_signed = f"https://snapbox.local/operations/scan/?code=MNL-00001&sig={sig}"
        checkin_resp = self._post_json(
            self.action_url,
            {
                "mode": "check-in",
                "raw_payload": url_signed,
                "expected_version": 2,
                "return_condition": "good",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(checkin_resp.status_code, 200)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.status, "available")
        self.assertEqual(self.asset.version, 3)

        # 3. Verify / Audit
        verify_resp = self._post_json(
            self.action_url,
            {
                "mode": "audit",
                "raw_payload": signed,
                "expected_version": 3,
                "location": "Storage Vault",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(verify_resp.status_code, 200)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 4)
        self.assertEqual(self.asset.location, "Storage Vault")
        self.assertIsNotNone(self.asset.last_verified_at)

        self.assertEqual(ActivityLog.objects.count(), 3)
        self.assertIsNone(ActivityLog.verify_chain())

    # ---------- 2. Idempotency-Key validation & duplicate replay ----------

    def test_missing_or_invalid_idempotency_key_returns_400(self):
        signed = build_signed_qr_payload("MNL-00001")

        resp_missing = self._post_json(
            self.action_url,
            {"mode": "verify", "raw_payload": signed, "expected_version": 1},
            idem_key=None,
        )
        self.assertEqual(resp_missing.status_code, 400)
        self.assertEqual(resp_missing.json()["error"], "invalid_idempotency_key")

        resp_bad = self._post_json(
            self.action_url,
            {"mode": "verify", "raw_payload": signed, "expected_version": 1},
            idem_key="not-a-uuid",
        )
        self.assertEqual(resp_bad.status_code, 400)
        self.assertEqual(resp_bad.json()["error"], "invalid_idempotency_key")

    def test_duplicate_idempotency_key_replays_single_action_without_double_write(self):
        signed = build_signed_qr_payload("MNL-00001")
        idem_key = uuid.uuid4()
        payload = {
            "mode": "check-out",
            "raw_payload": signed,
            "expected_version": 1,
            "holder_id": self.holder.pk,
        }

        first = self._post_json(self.action_url, payload, idem_key=idem_key)
        self.assertEqual(first.status_code, 200)
        self.assertNotIn("X-Idempotent-Replay", first.headers)
        self.assertFalse(first.json()["replayed"])

        # Exact retry with same Idempotency-Key and original expected_version=1
        second = self._post_json(self.action_url, payload, idem_key=idem_key)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.headers.get("X-Idempotent-Replay"), "true")
        self.assertTrue(second.json()["replayed"])
        self.assertEqual(second.json()["asset"]["version"], 2)

        # Only one mutation, one assignment, one ActivityLog entry
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 2)
        self.assertEqual(Assignment.objects.filter(asset=self.asset).count(), 1)
        self.assertEqual(ActivityLog.objects.count(), 1)
        self.assertIsNone(ActivityLog.verify_chain())

        # Reusing the same Idempotency-Key for a different action fails with 409
        conflict = self._post_json(
            self.action_url,
            {"mode": "verify", "raw_payload": signed, "expected_version": 2},
            idem_key=idem_key,
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"], "idempotency_conflict")

    def test_batch_duplicate_idempotency_key_replays_cleanly(self):
        idem_key = uuid.uuid4()
        batch_payload = {
            "mode": "verify",
            "location": "Main Sanctuary",
            "items": [
                {"raw_payload": build_signed_qr_payload("MNL-00001"), "expected_version": 1},
                {"raw_payload": build_signed_qr_payload("MNL-00002"), "expected_version": 1},
            ],
        }

        first = self._post_json(self.batch_url, batch_payload, idem_key=idem_key)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["processed_count"], 2)
        self.assertFalse(first.json()["replayed"])

        second = self._post_json(self.batch_url, batch_payload, idem_key=idem_key)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.headers.get("X-Idempotent-Replay"), "true")
        self.assertTrue(second.json()["replayed"])
        self.assertEqual(second.json()["processed_count"], 2)

        self.asset.refresh_from_db()
        self.asset_two.refresh_from_db()
        self.assertEqual(self.asset.version, 2)
        self.assertEqual(self.asset_two.version, 2)
        self.assertEqual(ActivityLog.objects.count(), 2)
        self.assertIsNone(ActivityLog.verify_chain())

    def test_batch_rejects_any_unsigned_item_with_zero_writes(self):
        batch_payload = {
            "mode": "verify",
            "items": [
                {"raw_payload": build_signed_qr_payload("MNL-00001"), "expected_version": 1},
                {"raw_payload": "MNL-00002", "expected_version": 1},  # missing HMAC
            ],
        }
        resp = self._post_json(self.batch_url, batch_payload, idem_key=uuid.uuid4())
        self.assertEqual(resp.status_code, 403)
        data = resp.json()
        self.assertEqual(data["error"], "invalid_hmac")
        self.assertEqual(len(data["failed_items"]), 1)
        self.assertEqual(data["failed_items"][0]["code"], "MNL-00002")

        self.asset.refresh_from_db()
        self.asset_two.refresh_from_db()
        self.assertEqual(self.asset.version, 1)
        self.assertEqual(self.asset_two.version, 1)
        self.assertEqual(ActivityLog.objects.count(), 0)

    # ---------- 3. OCC 409 version conflicts ----------

    def test_single_scan_occ_409_conflict_and_htmx_recovery_markup(self):
        signed = build_signed_qr_payload("MNL-00001")
        # Simulate another user updating the asset from v1 -> v3
        Asset.objects.filter(pk=self.asset.pk).update(version=3, location="Backstage")

        resp_json = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": signed,
                "expected_version": 1,
                "location": "Main Booth",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_json.status_code, 409)
        data = resp_json.json()
        self.assertEqual(data["error"], "version_conflict")
        self.assertEqual(data["expected_version"], 1)
        self.assertEqual(data["current_version"], 3)
        self.assertEqual(data["asset"]["location"], "Backstage")
        self.assertEqual(ActivityLog.objects.count(), 0)
        self.assertEqual(IdempotencyKey.objects.count(), 0)

        # HTMX response renders actionable 409 reload-and-retry partial
        resp_htmx = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": signed,
                "expected_version": 1,
                "location": "Main Booth",
            },
            idem_key=uuid.uuid4(),
            htmx=True,
        )
        self.assertEqual(resp_htmx.status_code, 409)
        self.assertContains(resp_htmx, "Conflict (409)", status_code=409)
        self.assertContains(resp_htmx, "data-scanner-reload-retry", status_code=409)
        self.assertContains(resp_htmx, "Reload v3", status_code=409)

        # Retry with current version succeeds
        retry = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": signed,
                "expected_version": 3,
                "location": "Main Booth",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(retry.status_code, 200)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 4)
        self.assertEqual(ActivityLog.objects.count(), 1)

    def test_batch_occ_409_conflict_rolls_back_entire_transaction(self):
        # Advance second asset to v5 while client still expects v1
        Asset.objects.filter(pk=self.asset_two.pk).update(version=5)

        resp = self._post_json(
            self.batch_url,
            {
                "mode": "verify",
                "items": [
                    {"raw_payload": build_signed_qr_payload("MNL-00001"), "expected_version": 1},
                    {"raw_payload": build_signed_qr_payload("MNL-00002"), "expected_version": 1},
                ],
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp.status_code, 409)
        data = resp.json()
        self.assertEqual(data["error"], "version_conflict")
        self.assertEqual(data["conflicts"][0]["unit_number"], "MNL-00002")
        self.assertEqual(data["conflicts"][0]["current_version"], 5)

        # First asset MUST also be rolled back (no partial batch writes, no ActivityLog)
        self.asset.refresh_from_db()
        self.asset_two.refresh_from_db()
        self.assertEqual(self.asset.version, 1)
        self.assertIsNone(self.asset.last_verified_at)
        self.assertEqual(self.asset_two.version, 5)
        self.assertEqual(ActivityLog.objects.count(), 0)
        self.assertEqual(IdempotencyKey.objects.count(), 0)

    # ---------- 4. Permissions, template hooks & modular boundaries ----------

    def test_viewer_cannot_execute_gated_actions_or_fetch_holders(self):
        self.client.force_login(self.viewer)
        signed = build_signed_qr_payload("MNL-00001")

        view_resp = self._post_json(self.resolve_url, {"mode": "view", "raw_payload": "MNL-00001"})
        self.assertEqual(view_resp.status_code, 200)

        verify_resp = self._post_json(
            self.action_url,
            {"mode": "verify", "raw_payload": signed, "expected_version": 1},
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(verify_resp.status_code, 403)
        self.assertEqual(verify_resp.json()["error"], "permission_denied")

        holders_resp = self.client.get(self.holders_url)
        self.assertEqual(holders_resp.status_code, 403)

    def test_scanner_overlay_template_preserves_ids_and_operations_hooks(self):
        resp = self.client.get(reverse("core:home"))
        self.assertEqual(resp.status_code, 200)
        for token in (
            'id="scanner-overlay"',
            'id="scanner-viewfinder"',
            'id="scanner-camera"',
            'id="scanner-torch-button"',
            'id="scanner-mode-selector"',
            'id="scanner-camera-status"',
            'id="scanner-asset-id"',
            'id="scanner-workflow-toggle"',
            'id="scanner-camera-select"',
            'id="scanner-pause-button"',
            'id="scanner-retry-button"',
            'id="scanner-result-slot"',
            'id="scanner-batch-panel"',
            'operations/js/qr_scanner.js',
            'data-resolve-url="/operations/scanner/resolve/"',
            'data-action-url="/operations/scanner/action/"',
            'data-batch-url="/operations/scanner/batch/"',
        ):
            self.assertContains(resp, token)

    def test_modular_monolith_boundaries(self):
        base_dir = Path(settings.BASE_DIR)

        def imported_roots(py_path: Path) -> set[str]:
            tree = ast.parse(py_path.read_text(encoding="utf-8"))
            roots = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        roots.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    roots.add(node.module.split(".")[0])
            return roots

        # Neither core nor integrity may import operations
        for app_name in ("core", "integrity"):
            for py_file in (base_dir / app_name).rglob("*.py"):
                self.assertNotIn(
                    "operations",
                    imported_roots(py_file),
                    f"{py_file} must not import operations",
                )

        # integrity.models and integrity.services must stay completely decoupled
        for rel in ("integrity/models.py", "integrity/services.py"):
            roots = imported_roots(base_dir / rel)
            for forbidden in ("assets", "custody", "operations"):
                self.assertNotIn(forbidden, roots, f"{rel} must not import {forbidden}")

        # assets.services must not import custody or operations
        assets_service_roots = imported_roots(base_dir / "assets/services.py")
        self.assertNotIn("custody", assets_service_roots)
        self.assertNotIn("operations", assets_service_roots)

        # custody.services must not import operations
        custody_service_roots = imported_roots(base_dir / "custody/services.py")
        self.assertNotIn("operations", custody_service_roots)

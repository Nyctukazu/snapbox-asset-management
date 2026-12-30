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
from assets.models import Asset, Category, Location
from custody.models import Assignment, Holder
from integrity.models import ActivityLog, IdempotencyKey
from integrity.services import build_qr_payload, compute_qr_hmac
from operations.models import LabelBatch, QRLabel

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

        self.manager = User.objects.create_user(
            email="manager@example.com",
            password="test-password-123",
            first_name="Morgan",
            last_name="Manager",
        )
        manager_role, _ = Role.objects.get_or_create(name=Role.INVENTORY_MANAGER)
        UserRole.objects.create(user=self.manager, role=manager_role)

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
        self.untagged_asset = Asset.objects.create(
            name="Spare Tripod",
            unit_number="AUTO-1234567890",
            category=self.category,
            model="Manfrotto 055",
            status="available",
            condition="good",
            location="Storage Room",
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
        self.encode_options_url = reverse("operations:scanner_encode_options")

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

    # ---------- 1. Resolution states & View mode ----------

    def test_resolution_states_linked_unlinked_invalid_signature_not_found(self):
        # linked
        linked_qr = build_qr_payload("MNL-00001", label_kind="asset")
        resp_linked = self._post_json(self.resolve_url, {"mode": "view", "raw_payload": linked_qr})
        self.assertEqual(resp_linked.status_code, 200)
        data_linked = resp_linked.json()
        self.assertEqual(data_linked["resolution_state"], "linked")
        self.assertEqual(data_linked["asset"]["unit_number"], "MNL-00001")
        self.assertEqual(data_linked["asset"]["version"], 1)
        self.assertIn("check-out", data_linked["allowed_actions"])

        # unlinked official printed SnapBox blank label in View mode (read-only notice)
        blank_qr = build_qr_payload("MNL-00099", label_kind="batch")
        resp_unlinked = self._post_json(self.resolve_url, {"mode": "view", "raw_payload": blank_qr})
        self.assertEqual(resp_unlinked.status_code, 200)
        data_unlinked = resp_unlinked.json()
        self.assertEqual(data_unlinked["resolution_state"], "unlinked")
        self.assertEqual(data_unlinked["label_code"], "MNL-00099")
        self.assertIn("not linked", data_unlinked["message"].lower())

        # HTMX View on unlinked label renders clear unlinked message
        resp_unlinked_htmx = self._post_json(
            self.resolve_url, {"mode": "view", "raw_payload": blank_qr}, htmx=True
        )
        self.assertEqual(resp_unlinked_htmx.status_code, 200)
        self.assertContains(resp_unlinked_htmx, "Unlinked Label")
        self.assertContains(resp_unlinked_htmx, "MNL-00099")

        # invalid_signature (tampered HMAC)
        tampered = f"SBX1:B:MNL-00099:{'0' * 16}"
        resp_bad = self._post_json(self.resolve_url, {"mode": "view", "raw_payload": tampered})
        self.assertEqual(resp_bad.status_code, 403)
        self.assertEqual(resp_bad.json()["resolution_state"], "invalid_signature")

        # not_found (unknown unsigned manual code)
        resp_404 = self._post_json(self.resolve_url, {"mode": "view", "raw_payload": "UNKNOWN-99999"})
        self.assertEqual(resp_404.status_code, 404)
        self.assertEqual(resp_404.json()["resolution_state"], "not_found")

        # unrecognized external QR scanned by camera -> 422 invalid_qr with clear "QR Not Accepted" UI
        for bad_qr in ("https://google.com", "WIFI:T:WPA;S:Guest;P:secret;;", "RANDOM-NON-SNAPBOX-QR"):
            resp_qr = self._post_json(
                self.resolve_url,
                {"mode": "view", "raw_payload": bad_qr, "input_source": "qr"},
            )
            self.assertEqual(resp_qr.status_code, 422, f"Expected 422 for {bad_qr}")
            self.assertEqual(resp_qr.json()["resolution_state"], "invalid_qr")
            self.assertEqual(resp_qr.json()["error"], "unrecognized_qr")

        resp_qr_htmx = self._post_json(
            self.resolve_url,
            {"mode": "check-out", "raw_payload": "https://google.com", "input_source": "qr"},
            htmx=True,
        )
        self.assertEqual(resp_qr_htmx.status_code, 422)
        self.assertContains(resp_qr_htmx, "QR Not Accepted", status_code=422)

    # ---------- 2. Encode mode: unlinked create/link, linked inline edit, batch create ----------

    def test_unlinked_qr_encode_create_new_asset_and_link_existing(self):
        self.client.force_login(self.manager)
        blank_create_qr = build_qr_payload("MNL-00050", label_kind="batch")

        # Resolve unlinked QR in Encode mode (HTMX shows both Create new & Link existing options)
        res_htmx = self._post_json(
            self.resolve_url, {"mode": "encode", "raw_payload": blank_create_qr}, htmx=True
        )
        self.assertEqual(res_htmx.status_code, 200)
        self.assertContains(res_htmx, "Create new asset")
        self.assertContains(res_htmx, "Link to existing")
        self.assertContains(res_htmx, "MNL-00050")
        self.assertContains(res_htmx, "Spare Tripod")

        # 1. Create new asset bound to scanned QR
        create_resp = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "create",
                "raw_payload": blank_create_qr,
                "name": "Stage Monitor",
                "model": "QSC K12.2",
                "category_id": self.category.pk,
                "location": "Stage Left",
                "serial_number": "SN-QSC-001",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(create_resp.status_code, 200)
        created = Asset.objects.get(unit_number="MNL-00050")
        self.assertEqual(created.name, "Stage Monitor")
        self.assertEqual(created.serial_number, "SN-QSC-001")
        self.assertEqual(created.version, 1)

        # 2. Search linkable assets via encode-options endpoint
        opts_resp = self.client.get(self.encode_options_url, {"q": "Tripod"})
        self.assertEqual(opts_resp.status_code, 200)
        opts_data = opts_resp.json()
        self.assertEqual([a["id"] for a in opts_data["assets"]], [self.untagged_asset.pk])

        # Link an unlinked QR code to existing un-tagged asset with OCC version check
        blank_link_qr = build_qr_payload("MNL-00051", label_kind="batch")
        link_resp = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "link",
                "raw_payload": blank_link_qr,
                "target_asset_id": self.untagged_asset.pk,
                "expected_version": 1,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(link_resp.status_code, 200)
        self.untagged_asset.refresh_from_db()
        self.assertEqual(self.untagged_asset.unit_number, "MNL-00051")
        self.assertEqual(self.untagged_asset.version, 2)

        # Both actions appended hash-chained ActivityLog entries
        self.assertEqual(ActivityLog.objects.count(), 2)
        self.assertIsNone(ActivityLog.verify_chain())

    def test_linked_qr_encode_inline_edit_and_occ_409_conflict(self):
        self.client.force_login(self.manager)
        linked_qr = build_qr_payload("MNL-00001", label_kind="asset")

        # Resolve linked QR in Encode mode -> shows inline edit form
        res_htmx = self._post_json(
            self.resolve_url, {"mode": "encode", "raw_payload": linked_qr}, htmx=True
        )
        self.assertEqual(res_htmx.status_code, 200)
        self.assertContains(res_htmx, 'name="encode_op" value="edit"')
        self.assertContains(res_htmx, "Save changes (v1)")

        # Simulate concurrent edit bumping version 1 -> 4
        Asset.objects.filter(pk=self.asset.pk).update(version=4, location="Balcony")

        stale_resp = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "edit",
                "raw_payload": linked_qr,
                "expected_version": 1,
                "name": "Main Sanctuary Mixer Updated",
                "location": "Control Room",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(stale_resp.status_code, 409)
        self.assertEqual(stale_resp.json()["error"], "version_conflict")
        self.assertEqual(stale_resp.json()["current_version"], 4)
        self.assertEqual(ActivityLog.objects.count(), 0)

        # Retry with fresh version 4 succeeds
        ok_resp = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "edit",
                "raw_payload": linked_qr,
                "expected_version": 4,
                "name": "Main Sanctuary Mixer Updated",
                "location": "Control Room",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 5)
        self.assertEqual(self.asset.location, "Control Room")
        self.assertEqual(ActivityLog.objects.count(), 1)
        self.assertIsNone(ActivityLog.verify_chain())

    def test_batch_similar_asset_creation_from_unlinked_qr_codes(self):
        self.client.force_login(self.manager)
        idem_key = uuid.uuid4()
        payload = {
            "mode": "encode",
            "encode_op": "create",
            "name": "Shure SM58 Vocal Mic",
            "model": "Shure SM58",
            "category_id": self.category.pk,
            "location": "Audio Locker",
            "items": [
                {"raw_payload": build_qr_payload("MNL-00101", label_kind="batch")},
                {"raw_payload": build_qr_payload("MNL-00102", label_kind="batch")},
                {"raw_payload": build_qr_payload("MNL-00103", label_kind="batch")},
            ],
        }

        first = self._post_json(self.batch_url, payload, idem_key=idem_key)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["processed_count"], 3)

        created_qs = Asset.objects.filter(unit_number__in=["MNL-00101", "MNL-00102", "MNL-00103"])
        self.assertEqual(created_qs.count(), 3)
        for item in created_qs:
            self.assertEqual(item.model, "Shure SM58")
            self.assertEqual(item.category, self.category)
            self.assertIsNone(item.serial_number)  # deferred to later

        # Duplicate Idempotency-Key replays cleanly without creating duplicates
        replay = self._post_json(self.batch_url, payload, idem_key=idem_key)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.headers.get("X-Idempotent-Replay"), "true")
        self.assertEqual(ActivityLog.objects.count(), 3)
        self.assertIsNone(ActivityLog.verify_chain())

        # Batch containing an already-linked label fails with 409 and creates zero new assets
        mixed_resp = self._post_json(
            self.batch_url,
            {
                "mode": "encode",
                "name": "Shure SM58 Vocal Mic",
                "model": "Shure SM58",
                "category_id": self.category.pk,
                "items": [
                    {"raw_payload": build_qr_payload("MNL-00104", label_kind="batch")},
                    {"raw_payload": build_qr_payload("MNL-00001", label_kind="asset")},  # already linked
                ],
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(mixed_resp.status_code, 409)
        self.assertFalse(Asset.objects.filter(unit_number="MNL-00104").exists())

    # ---------- 3. Smart Check-in / Check-out custody mismatch redirects ----------

    def test_smart_custody_guard_prompts_switch_between_checkin_and_checkout(self):
        self.client.force_login(self.officer)
        signed = build_qr_payload("MNL-00001", label_kind="asset")

        # Asset is available (not checked out) -> scanning in check-in prompts switch to check-out
        checkin_resolve = self._post_json(
            self.resolve_url, {"mode": "check-in", "raw_payload": signed}
        )
        self.assertEqual(checkin_resolve.status_code, 200)
        data_in = checkin_resolve.json()
        self.assertEqual(data_in["resolution_state"], "linked")
        self.assertEqual(data_in["custody_mismatch"], "not_checked_out")
        self.assertEqual(data_in["suggested_mode"], "check-out")

        checkin_htmx = self._post_json(
            self.resolve_url, {"mode": "check-in", "raw_payload": signed}, htmx=True
        )
        self.assertContains(checkin_htmx, 'data-scanner-switch-mode="check-out"')
        self.assertContains(checkin_htmx, "Switch to Check out")

        # Now check out the asset
        checkout_resp = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": signed,
                "expected_version": 1,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(checkout_resp.status_code, 200)

        # Asset is now checked out to Elena Reyes -> scanning in check-out prompts switch to check-in
        checkout_resolve = self._post_json(
            self.resolve_url, {"mode": "check-out", "raw_payload": signed}
        )
        self.assertEqual(checkout_resolve.status_code, 200)
        data_out = checkout_resolve.json()
        self.assertEqual(data_out["custody_mismatch"], "already_checked_out")
        self.assertEqual(data_out["suggested_mode"], "check-in")
        self.assertIn("Elena Reyes", data_out["mismatch_message"])

        checkout_htmx = self._post_json(
            self.resolve_url, {"mode": "check-out", "raw_payload": signed}, htmx=True
        )
        self.assertContains(checkout_htmx, "Elena Reyes")
        self.assertContains(checkout_htmx, 'data-scanner-switch-mode="check-in"')
        self.assertContains(checkout_htmx, "Switch to Check in")

    # ---------- 4. Strict server-side RBAC guards across all 5 modes ----------

    def test_strict_server_side_role_guards_for_all_modes(self):
        signed = build_qr_payload("MNL-00001", label_kind="asset")
        blank = build_qr_payload("MNL-00088", label_kind="batch")

        # Viewer: view allowed; encode, check-in, check-out, verify, holders, encode-options all 403
        self.client.force_login(self.viewer)
        self.assertEqual(
            self._post_json(self.resolve_url, {"mode": "view", "raw_payload": "MNL-00001"}).status_code,
            200,
        )
        for mode in ("encode", "check-in", "check-out", "verify"):
            resp = self._post_json(
                self.action_url,
                {"mode": mode, "raw_payload": signed, "expected_version": 1},
                idem_key=uuid.uuid4(),
            )
            self.assertEqual(resp.status_code, 403, f"Viewer must be blocked from {mode}")
            self.assertEqual(resp.json()["error"], "permission_denied")
        self.assertEqual(self.client.get(self.holders_url).status_code, 403)
        self.assertEqual(self.client.get(self.encode_options_url).status_code, 403)

        # Assignment Officer: check-in/check-out/holders allowed; encode & verify blocked (403)
        self.client.force_login(self.officer)
        self.assertEqual(self.client.get(self.holders_url).status_code, 200)
        self.assertEqual(self.client.get(self.encode_options_url).status_code, 403)
        for forbidden_mode in ("encode", "verify"):
            resp = self._post_json(
                self.action_url,
                {"mode": forbidden_mode, "raw_payload": blank if forbidden_mode == "encode" else signed},
                idem_key=uuid.uuid4(),
            )
            self.assertEqual(resp.status_code, 403, f"Officer must be blocked from {forbidden_mode}")
            self.assertEqual(resp.json()["error"], "permission_denied")

        # Inventory Manager: encode/verify/encode-options allowed; check-in/check-out/holders blocked (403)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(self.encode_options_url).status_code, 200)
        self.assertEqual(self.client.get(self.holders_url).status_code, 403)
        for forbidden_mode in ("check-in", "check-out"):
            resp = self._post_json(
                self.action_url,
                {
                    "mode": forbidden_mode,
                    "raw_payload": signed,
                    "expected_version": 1,
                    "holder_id": self.holder.pk,
                },
                idem_key=uuid.uuid4(),
            )
            self.assertEqual(resp.status_code, 403, f"Manager must be blocked from {forbidden_mode}")
            self.assertEqual(resp.json()["error"], "permission_denied")

    # ---------- 5. HMAC enforcement on gated modes & verify pass/fail ----------

    def test_hmac_enforcement_on_gated_modes_and_revoked_labels(self):
        # Unsigned manual ID rejected on check-out & check-in (Officer)
        self.client.force_login(self.officer)
        for mode in ("check-out", "check-in"):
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
            self.assertEqual(resp.status_code, 403)
            self.assertEqual(resp.json()["resolution_state"], "invalid_signature")

        # Unsigned & tampered HMAC rejected on verify (Manager)
        self.client.force_login(self.manager)
        resp_unsigned = self._post_json(
            self.action_url,
            {"mode": "verify", "raw_payload": "MNL-00001", "expected_version": 1},
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_unsigned.status_code, 403)
        self.assertEqual(resp_unsigned.json()["error"], "missing_hmac")

        swapped_sig = compute_qr_hmac("MNL-00002", label_kind="asset")
        resp_swapped = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": f"SBX1:A:MNL-00001:{swapped_sig}",
                "expected_version": 1,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_swapped.status_code, 403)
        self.assertEqual(resp_swapped.json()["error"], "invalid_hmac")

        # Revoked QRLabel rejected even with valid HMAC
        batch = LabelBatch.objects.create(
            created_by=self.manager,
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
        resp_revoked = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": build_qr_payload("LBL-0001", label_kind="batch"),
                "expected_version": 1,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_revoked.status_code, 403)
        self.assertEqual(resp_revoked.json()["error"], "revoked_label")

        self.assertEqual(ActivityLog.objects.count(), 0)
        self.assertEqual(IdempotencyKey.objects.count(), 0)

    def test_verify_audit_pass_and_fail_records_hash_chained_logs(self):
        self.client.force_login(self.manager)
        signed = build_qr_payload("MNL-00001", label_kind="asset")

        pass_resp = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": signed,
                "expected_version": 1,
                "audit_status": "pass",
                "location": "Main Booth",
            },
            idem_key=uuid.uuid4(),
            htmx=True,
        )
        self.assertEqual(pass_resp.status_code, 200)
        self.assertContains(pass_resp, "Audit Passed")
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 2)
        self.assertIsNotNone(self.asset.last_verified_at)

        fail_resp = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": signed,
                "expected_version": 2,
                "audit_status": "fail",
                "notes": "Fader channel 3 sticky",
            },
            idem_key=uuid.uuid4(),
            htmx=True,
        )
        self.assertEqual(fail_resp.status_code, 200)
        self.assertContains(fail_resp, "Audit Failed")
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 3)
        self.assertEqual(self.asset.condition, "needs_repair")

        self.assertEqual(ActivityLog.objects.count(), 2)
        self.assertIsNone(ActivityLog.verify_chain())

    # ---------- 6. Idempotency replay & 409 OCC conflicts ----------

    def test_duplicate_idempotency_key_replays_single_and_batch_without_double_write(self):
        self.client.force_login(self.officer)
        signed = build_qr_payload("MNL-00001", label_kind="asset")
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

        second = self._post_json(self.action_url, payload, idem_key=idem_key)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.headers.get("X-Idempotent-Replay"), "true")
        self.assertTrue(second.json()["replayed"])

        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 2)
        self.assertEqual(Assignment.objects.filter(asset=self.asset).count(), 1)
        self.assertEqual(ActivityLog.objects.count(), 1)

        # Reusing key for a different action returns 409
        cross = self._post_json(
            self.action_url,
            {"mode": "check-in", "raw_payload": signed, "expected_version": 2},
            idem_key=idem_key,
        )
        self.assertEqual(cross.status_code, 409)
        self.assertEqual(cross.json()["error"], "idempotency_conflict")

        # Batch verify replay (Inventory Manager)
        self.client.force_login(self.manager)
        batch_key = uuid.uuid4()
        batch_payload = {
            "mode": "verify",
            "audit_status": "pass",
            "items": [
                {"raw_payload": build_qr_payload("MNL-00001", label_kind="asset"), "expected_version": 2},
                {"raw_payload": build_qr_payload("MNL-00002", label_kind="asset"), "expected_version": 1},
            ],
        }
        b1 = self._post_json(self.batch_url, batch_payload, idem_key=batch_key)
        self.assertEqual(b1.status_code, 200)
        self.assertEqual(b1.json()["processed_count"], 2)

        b2 = self._post_json(self.batch_url, batch_payload, idem_key=batch_key)
        self.assertEqual(b2.status_code, 200)
        self.assertEqual(b2.headers.get("X-Idempotent-Replay"), "true")
        self.assertEqual(ActivityLog.objects.count(), 3)
        self.assertIsNone(ActivityLog.verify_chain())

    def test_batch_occ_409_conflict_rolls_back_entire_transaction(self):
        self.client.force_login(self.manager)
        Asset.objects.filter(pk=self.asset_two.pk).update(version=5)

        resp = self._post_json(
            self.batch_url,
            {
                "mode": "verify",
                "items": [
                    {"raw_payload": build_qr_payload("MNL-00001", label_kind="asset"), "expected_version": 1},
                    {"raw_payload": build_qr_payload("MNL-00002", label_kind="asset"), "expected_version": 1},
                ],
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp.status_code, 409)
        data = resp.json()
        self.assertEqual(data["error"], "version_conflict")
        self.assertEqual(data["conflicts"][0]["unit_number"], "MNL-00002")
        self.assertEqual(data["conflicts"][0]["current_version"], 5)

        self.asset.refresh_from_db()
        self.assertEqual(self.asset.version, 1)
        self.assertIsNone(self.asset.last_verified_at)
        self.assertEqual(ActivityLog.objects.count(), 0)
        self.assertEqual(IdempotencyKey.objects.count(), 0)

    # ---------- 7. Template hooks, vendor bundle & modular monolith boundaries ----------

    def test_scanner_overlay_hooks_and_vendored_zxing_bundle(self):
        resp = self.client.get(reverse("core:home"))
        self.assertEqual(resp.status_code, 200)
        for token in (
            'id="scanner-overlay"',
            'id="scanner-result-slot"',
            'id="scanner-batch-panel"',
            'data-resolve-url="/operations/scanner/resolve/"',
            'data-action-url="/operations/scanner/action/"',
            'data-batch-url="/operations/scanner/batch/"',
            'data-holders-url="/operations/scanner/holders/"',
            'data-encode-options-url="/operations/scanner/encode-options/"',
            'operations/js/vendor/zxing-browser.min.js',
            'operations/js/qr_scanner.js',
        ):
            self.assertContains(resp, token)

        vendor_path = Path(settings.BASE_DIR) / "operations/static/operations/js/vendor/zxing-browser.min.js"
        self.assertTrue(vendor_path.is_file())
        self.assertGreater(vendor_path.stat().st_size, 100_000)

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

        for app_name in ("core", "integrity"):
            for py_file in (base_dir / app_name).rglob("*.py"):
                self.assertNotIn(
                    "operations",
                    imported_roots(py_file),
                    f"{py_file} must not import operations",
                )

        for rel in ("integrity/models.py", "integrity/services.py"):
            roots = imported_roots(base_dir / rel)
            for forbidden in ("assets", "custody", "operations"):
                self.assertNotIn(forbidden, roots, f"{rel} must not import {forbidden}")

        assets_service_roots = imported_roots(base_dir / "assets/services.py")
        self.assertNotIn("custody", assets_service_roots)
        self.assertNotIn("operations", assets_service_roots)

        custody_service_roots = imported_roots(base_dir / "custody/services.py")
        self.assertNotIn("operations", custody_service_roots)

    def test_checkout_log_omits_holder_name_pii(self):
        self.client.force_login(self.officer)
        signed = build_qr_payload("MNL-00001", label_kind="asset")
        resp = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": signed,
                "expected_version": 1,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp.status_code, 200)
        log = ActivityLog.objects.get(action="custody.checkout", entity_id=self.asset.pk)
        self.assertEqual(log.details.get("holder_id"), self.holder.pk)
        self.assertNotIn("holder_name", log.details)

    def test_encode_requires_hmac_and_cannot_corrupt_custody_status(self):
        self.client.force_login(self.manager)
        # Unsigned manual ID rejected on encode resolve and action
        resp_unsigned_resolve = self._post_json(
            self.resolve_url, {"mode": "encode", "raw_payload": "MNL-00001"}
        )
        self.assertEqual(resp_unsigned_resolve.status_code, 403)
        self.assertEqual(resp_unsigned_resolve.json()["error"], "missing_hmac")

        resp_unsigned_action = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "edit",
                "raw_payload": "MNL-00001",
                "expected_version": 1,
                "name": "Tampered",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_unsigned_action.status_code, 403)

        # Encode -> Create rejects status="checked_out"
        blank_qr = build_qr_payload("MNL-00060", label_kind="batch")
        resp_create_out = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "create",
                "raw_payload": blank_qr,
                "name": "New Mic",
                "category_id": self.category.pk,
                "status": "checked_out",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_create_out.status_code, 400)
        self.assertEqual(resp_create_out.json()["error"], "invalid_status")

        # Encode -> Edit rejects status="checked_out"
        linked_qr = build_qr_payload("MNL-00001", label_kind="asset")
        resp_edit_out = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "edit",
                "raw_payload": linked_qr,
                "expected_version": 1,
                "status": "checked_out",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_edit_out.status_code, 400)
        self.assertEqual(resp_edit_out.json()["error"], "invalid_status")

        # Check out MNL-00001 properly, then verify Encode -> Edit cannot reset status to available
        self.client.force_login(self.officer)
        out_resp = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": linked_qr,
                "expected_version": 1,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(out_resp.status_code, 200)

        self.client.force_login(self.manager)
        resp_conflict = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "edit",
                "raw_payload": linked_qr,
                "expected_version": 2,
                "status": "available",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_conflict.status_code, 409)
        self.assertEqual(resp_conflict.json()["error"], "custody_state_conflict")
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.status, "checked_out")

    def test_scanner_checkout_blocks_unusable_and_damaged_assets(self):
        self.client.force_login(self.officer)
        Asset.objects.filter(pk=self.asset.pk).update(status="unusable")
        signed = build_qr_payload("MNL-00001", label_kind="asset")
        resp = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": signed,
                "expected_version": 1,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["error"], "custody_state_conflict")

    def test_web_forms_log_scan_verified_false(self):
        self.client.force_login(self.officer)
        self.client.post(
            reverse("operations:asset_checkout", args=[self.asset.unit_number]),
            {"holder": self.holder.pk, "assignment_type": "standard", "notes": "web"},
        )
        checkout_log = ActivityLog.objects.get(action="custody.checkout", entity_id=self.asset.pk)
        self.assertFalse(checkout_log.details["scan_verified"])
        self.assertEqual(checkout_log.details["source"], "web_form")

        self.client.post(
            reverse("operations:asset_checkin", args=[self.asset.unit_number]),
            {"return_condition": "good", "notes": "returned"},
        )
        checkin_log = ActivityLog.objects.get(action="custody.checkin", entity_id=self.asset.pk)
        self.assertFalse(checkin_log.details["scan_verified"])
        self.assertEqual(checkin_log.details["source"], "web_form")

        Location.objects.get_or_create(location_name="Booth")
        self.client.force_login(self.manager)
        self.client.post(
            reverse("operations:asset_verify", args=[self.asset.unit_number]),
            {"condition": "good", "location": "Booth", "notes": "ok"},
        )
        verify_log = ActivityLog.objects.get(action="asset.verify", entity_id=self.asset.pk)
        self.assertFalse(verify_log.details["scan_verified"])
        self.assertEqual(verify_log.details["source"], "web_form")

    def test_batch_size_cap_and_not_found_during_transaction_returns_404(self):
        from unittest.mock import patch
        from assets.services import AssetNotFoundError

        self.client.force_login(self.manager)
        oversized = [
            {"raw_payload": build_qr_payload(f"MNL-{i:05d}", label_kind="batch")}
            for i in range(1, 52)
        ]
        resp_big = self._post_json(
            self.batch_url,
            {
                "mode": "encode",
                "name": "Mic",
                "category_id": self.category.pk,
                "items": oversized,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resp_big.status_code, 400)
        self.assertEqual(resp_big.json()["error"], "batch_too_large")

        signed = build_qr_payload("MNL-00001", label_kind="asset")
        with patch("operations.services.verify_asset", side_effect=AssetNotFoundError("Gone")):
            resp_missing = self._post_json(
                self.batch_url,
                {"mode": "verify", "items": [{"raw_payload": signed, "expected_version": 1}]},
                idem_key=uuid.uuid4(),
            )
        self.assertEqual(resp_missing.status_code, 404)
        self.assertEqual(resp_missing.json()["error"], "not_found")

    def test_reusing_idempotency_key_with_different_payload_returns_409_conflict(self):
        other_asset = self.asset_two
        self.client.force_login(self.officer)
        idem = uuid.uuid4()
        signed_first = build_qr_payload("MNL-00001", label_kind="asset")
        signed_second = build_qr_payload("MNL-00002", label_kind="asset")

        first = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": signed_first,
                "expected_version": 1,
                "holder_id": self.holder.pk,
            },
            idem_key=idem,
        )
        self.assertEqual(first.status_code, 200)

        # Exact same payload replays cleanly
        replay = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": signed_first,
                "expected_version": 1,
                "holder_id": self.holder.pk,
            },
            idem_key=idem,
        )
        self.assertEqual(replay.status_code, 200)
        self.assertTrue(replay.json()["replayed"])

        # Same Idempotency-Key & same mode, but different asset payload -> 409 conflict
        mismatch = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": signed_second,
                "expected_version": other_asset.version,
                "holder_id": self.holder.pk,
            },
            idem_key=idem,
        )
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual(mismatch.json()["error"], "idempotency_conflict")

        # Same behavior on batch scan
        batch_idem = uuid.uuid4()
        signed_b1 = build_qr_payload("MNL-00010", label_kind="batch")
        signed_b2 = build_qr_payload("MNL-00011", label_kind="batch")
        self.client.force_login(self.manager)
        b_ok = self._post_json(
            self.batch_url,
            {
                "mode": "encode",
                "name": "Mic",
                "category_id": self.category.pk,
                "items": [{"raw_payload": signed_b1}],
            },
            idem_key=batch_idem,
        )
        self.assertEqual(b_ok.status_code, 200)

        b_mismatch = self._post_json(
            self.batch_url,
            {
                "mode": "encode",
                "name": "Mic",
                "category_id": self.category.pk,
                "items": [{"raw_payload": signed_b2}],
            },
            idem_key=batch_idem,
        )
        self.assertEqual(b_mismatch.status_code, 409)
        self.assertEqual(b_mismatch.json()["error"], "idempotency_conflict")

    def test_admin_mode_scanner_is_strictly_read_only_in_ui_and_backend(self):
        from datetime import timedelta
        from django.utils import timezone
        from accounts.admin_mode import ADMIN_LAST_ACTIVITY, ADMIN_MODE_EXPIRES, ADMIN_MODE_TTL

        admin = User.objects.create_user(
            email="superadmin-scan@example.com",
            password="test-password-123",
            first_name="Super",
            last_name="Admin",
        )
        super_role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN,
            defaults={"is_admin": True},
        )
        super_role.is_admin = True
        super_role.save(update_fields=["is_admin"])
        UserRole.objects.create(user=admin, role=super_role)

        self.client.force_login(admin)
        session = self.client.session
        now = timezone.now()
        session[ADMIN_LAST_ACTIVITY] = now.timestamp()
        session[ADMIN_MODE_EXPIRES] = (now + ADMIN_MODE_TTL).timestamp()
        session.save()

        # Dashboard renders read-only scanner triggers and the read-only notice
        dash_resp = self.client.get(reverse("core:admin_dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, 'data-open-scanner')
        self.assertContains(dash_resp, 'data-scanner-mode="view"')
        self.assertContains(dash_resp, 'data-scanner-readonly="true"')
        self.assertContains(
            dash_resp,
            "Admin mode is read-only. You can look up assets but not change them.",
        )

        # Even if client tampers with mode="encode" or "check-out", resolve forces view-only
        signed_asset = build_qr_payload("MNL-00001", label_kind="asset")
        res_encode = self._post_json(
            self.resolve_url,
            {"mode": "encode", "raw_payload": signed_asset},
        )
        self.assertEqual(res_encode.status_code, 200)
        encode_data = res_encode.json()
        self.assertEqual(encode_data["mode"], "view")
        self.assertTrue(encode_data["read_only"])
        self.assertFalse(encode_data["can_encode"])

        # Unlinked label in Admin Mode does NOT show "Encode this label" in HTML partial
        blank_qr = build_qr_payload("MNL-00010", label_kind="batch")
        unlinked_html = self.client.post(
            self.resolve_url,
            {"mode": "encode", "raw_payload": blank_qr},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(unlinked_html.status_code, 200)
        self.assertNotContains(unlinked_html, "Encode this label")

        # Write actions are strictly rejected with 403 admin_readonly and no mutations
        before_logs = ActivityLog.objects.count()
        action_resp = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": signed_asset,
                "expected_version": 1,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(action_resp.status_code, 403)
        self.assertEqual(action_resp.json()["error"], "admin_readonly")
        self.assertEqual(
            action_resp.json()["message"],
            "Admin mode is read-only. You can look up assets but not change them.",
        )

        batch_resp = self._post_json(
            self.batch_url,
            {
                "mode": "verify",
                "items": [{"raw_payload": signed_asset, "expected_version": 1}],
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(batch_resp.status_code, 403)
        self.assertEqual(batch_resp.json()["error"], "admin_readonly")

        self.asset.refresh_from_db()
        self.assertEqual(self.asset.status, "available")
        self.assertEqual(ActivityLog.objects.count(), before_logs)

    def test_asset_label_tab_displays_linked_qr_and_remove_replace_flows(self):
        # Create asset via scanner encode.create without pre-seeded LabelBatch
        self.client.force_login(self.manager)
        blank_qr = build_qr_payload("MNL-00077", label_kind="batch")
        create_resp = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "create",
                "raw_payload": blank_qr,
                "name": "Label Tab Mic",
                "category_id": self.category.pk,
                "model": "SM58",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(create_resp.status_code, 200)
        created_asset = Asset.objects.get(unit_number="MNL-00077")
        qr_label = QRLabel.objects.get(label_code="MNL-00077")
        self.assertEqual(qr_label.asset_id, created_asset.pk)
        self.assertIsNotNone(qr_label.linked_at)
        self.assertIsNone(qr_label.revoked_at)

        # Label tab shows Linked, Label code, Linked timestamp, Remove label, Replace label
        # and does NOT show Printed in or View label
        tab_url = f"{reverse('assets:asset_detail', args=[created_asset.unit_number])}?tab=label"
        tab_resp = self.client.get(tab_url)
        self.assertEqual(tab_resp.status_code, 200)
        self.assertContains(tab_resp, "Linked")
        self.assertContains(tab_resp, "MNL-00077")
        self.assertContains(tab_resp, "Remove label")
        self.assertContains(tab_resp, "Replace label")
        self.assertNotContains(tab_resp, "Printed in")
        self.assertNotContains(tab_resp, "View label")

        # RBAC: Viewer and Assignment Officer get 403 and see disabled buttons
        remove_url = reverse("operations:asset_label_remove", args=[created_asset.unit_number])
        replace_url = reverse("operations:asset_label_replace", args=[created_asset.unit_number])
        for denied_user in (self.viewer, self.officer):
            self.client.force_login(denied_user)
            self.assertEqual(self.client.post(remove_url).status_code, 403)
            self.assertEqual(self.client.get(replace_url).status_code, 403)
            denied_tab = self.client.get(tab_url)
            self.assertEqual(denied_tab.status_code, 200)
            self.assertContains(denied_tab, "Remove label")
            self.assertContains(denied_tab, "disabled")

        # Replace label with invalid HMAC payload is rejected
        self.client.force_login(self.manager)
        bad_replace = self.client.post(replace_url, {"label_code": "SB1:MNL-00088:DEADBEEF"})
        self.assertEqual(bad_replace.status_code, 200)
        self.assertTrue(bad_replace.context["form"].errors.get("label_code"))

        # Replace label with valid signed QR payload
        new_qr = build_qr_payload("MNL-00088", label_kind="batch")
        ok_replace = self.client.post(replace_url, {"label_code": new_qr})
        self.assertEqual(ok_replace.status_code, 302)
        created_asset.refresh_from_db()
        self.assertEqual(created_asset.unit_number, "MNL-00088")
        qr_label.refresh_from_db()
        self.assertIsNotNone(qr_label.revoked_at)
        new_label = QRLabel.objects.get(label_code="MNL-00088")
        self.assertEqual(new_label.asset_id, created_asset.pk)
        self.assertIsNone(new_label.revoked_at)

        # Replacing with the already-revoked old code is rejected
        replace_url_new = reverse("operations:asset_label_replace", args=["MNL-00088"])
        revoked_retry = self.client.post(replace_url_new, {"label_code": "MNL-00077"})
        self.assertEqual(revoked_retry.status_code, 200)
        self.assertIn("revoked", " ".join(revoked_retry.context["form"].errors.get("label_code", [])).lower())

        # Remove label revokes active QRLabel and moves asset to AUTO-* ID
        version_before_remove = created_asset.version
        remove_resp = self.client.post(
            reverse("operations:asset_label_remove", args=["MNL-00088"])
        )
        self.assertEqual(remove_resp.status_code, 302)
        created_asset.refresh_from_db()
        self.assertTrue(created_asset.unit_number.startswith("AUTO-"))
        self.assertEqual(created_asset.version, version_before_remove + 1)
        new_label.refresh_from_db()
        self.assertIsNotNone(new_label.revoked_at)

        # Label tab now shows Not linked
        unlinked_tab = self.client.get(
            f"{reverse('assets:asset_detail', args=[created_asset.unit_number])}?tab=label"
        )
        self.assertEqual(unlinked_tab.status_code, 200)
        self.assertContains(unlinked_tab, "Not linked")

        # Scanner rejects revoked label
        revoked_scan = self._post_json(
            self.resolve_url,
            {"mode": "view", "raw_payload": new_qr},
        )
        self.assertEqual(revoked_scan.status_code, 403)
        self.assertEqual(revoked_scan.json()["error"], "revoked_label")

        # Re-link plain code via Replace label
        relink_resp = self.client.post(
            reverse("operations:asset_label_replace", args=[created_asset.unit_number]),
            {"label_code": "MNL-00099"},
        )
        self.assertEqual(relink_resp.status_code, 302)
        created_asset.refresh_from_db()
        self.assertEqual(created_asset.unit_number, "MNL-00099")
        self.assertTrue(
            QRLabel.objects.filter(label_code="MNL-00099", asset=created_asset, revoked_at__isnull=True).exists()
        )
        self.assertIsNone(ActivityLog.verify_chain())

    def test_qr_link_unlink_audit_and_report_problem_drive_asset_status(self):
        # 1. Start with untagged asset in stored state
        self.untagged_asset.status = "stored"
        self.untagged_asset.save(update_fields=["status"])

        # Linking a QR label transitions stored -> available
        self.client.force_login(self.manager)
        link_qr = build_qr_payload("MNL-00105", label_kind="batch")
        link_resp = self._post_json(
            self.action_url,
            {
                "mode": "encode",
                "encode_op": "link",
                "raw_payload": link_qr,
                "target_asset_id": self.untagged_asset.pk,
                "expected_version": self.untagged_asset.version,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(link_resp.status_code, 200)
        self.untagged_asset.refresh_from_db()
        self.assertEqual(self.untagged_asset.unit_number, "MNL-00105")
        self.assertEqual(self.untagged_asset.status, "available")

        # 2. Check out the newly deployed asset, then verify removing QR label is blocked while checked out
        self.client.force_login(self.officer)
        out_resp = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": link_qr,
                "expected_version": self.untagged_asset.version,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(out_resp.status_code, 200)
        self.untagged_asset.refresh_from_db()
        self.assertEqual(self.untagged_asset.status, "checked_out")

        self.client.force_login(self.manager)
        blocked_remove = self.client.post(
            reverse("operations:asset_label_remove", args=["MNL-00105"])
        )
        self.assertEqual(blocked_remove.status_code, 302)
        self.untagged_asset.refresh_from_db()
        self.assertEqual(self.untagged_asset.unit_number, "MNL-00105")

        # 3. Check in as good -> available, then remove QR label -> stored
        self.client.force_login(self.officer)
        in_resp = self._post_json(
            self.action_url,
            {
                "mode": "check-in",
                "raw_payload": link_qr,
                "expected_version": self.untagged_asset.version,
                "return_condition": "good",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(in_resp.status_code, 200)
        self.untagged_asset.refresh_from_db()
        self.assertEqual(self.untagged_asset.status, "available")

        self.client.force_login(self.manager)
        self.client.post(reverse("operations:asset_label_remove", args=["MNL-00105"]))
        self.untagged_asset.refresh_from_db()
        self.assertTrue(self.untagged_asset.unit_number.startswith("AUTO-"))
        self.assertEqual(self.untagged_asset.status, "stored")

        # 4. Verify audit fail (needs_repair) marks asset unusable
        asset_qr = build_qr_payload("MNL-00001", label_kind="asset")
        fail_verify = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": asset_qr,
                "expected_version": self.asset.version,
                "audit_status": "fail",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(fail_verify.status_code, 200)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.condition, "needs_repair")
        self.assertEqual(self.asset.status, "unusable")

        # 5. Report problem with needs_repair marks asset unusable
        self.client.post(
            reverse("operations:asset_report_problem", args=[self.asset_two.unit_number]),
            {"issue": "Loose XLR jack", "condition": "needs_repair"},
        )
        self.asset_two.refresh_from_db()
        self.assertEqual(self.asset_two.condition, "needs_repair")
        self.assertEqual(self.asset_two.status, "unusable")

        # 6. Scanner check-out rejects needs_repair/unusable asset
        self.client.force_login(self.officer)
        co_blocked = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": asset_qr,
                "expected_version": self.asset.version,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(co_blocked.status_code, 409)
        self.assertEqual(co_blocked.json()["error"], "custody_state_conflict")
        self.assertIsNone(ActivityLog.verify_chain())

    def test_verify_separates_good_fair_from_report_problem_and_archived_qr_returns_410(self):
        # Verify web page offers only Keep current / Good / Fair + link to Report a problem
        self.client.force_login(self.manager)
        verify_url = reverse("operations:asset_verify", args=[self.asset.unit_number])
        report_url = reverse("operations:asset_report_problem", args=[self.asset.unit_number])
        v_resp = self.client.get(verify_url)
        self.assertEqual(v_resp.status_code, 200)
        cond_values = [val for val, _ in v_resp.context["form"].fields["condition"].choices]
        self.assertEqual(cond_values, ["", "good", "fair"])
        self.assertContains(v_resp, report_url)
        self.assertContains(v_resp, "Report a problem")

        # Scanner verify partial also omits needs_repair / damaged and links to Report a problem
        signed = build_qr_payload("MNL-00001", label_kind="asset")
        scan_v_html = self.client.post(
            self.resolve_url,
            {"mode": "verify", "raw_payload": signed},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(scan_v_html.status_code, 200)
        self.assertContains(scan_v_html, report_url)
        self.assertNotContains(scan_v_html, '<option value="needs_repair">')
        self.assertNotContains(scan_v_html, '<option value="damaged">')

        # Scanning a QR label tied to an archived asset returns 410 asset_archived (not unlinked)
        batch = LabelBatch.objects.create(
            created_by=self.manager, first_code="MNL-00110", last_code="MNL-00110"
        )
        archived_asset = Asset.objects.create(
            name="Retired Speaker",
            unit_number="MNL-00110",
            category=self.category,
            status="unusable",
            condition="damaged",
            is_archived=True,
            archived_at=timezone.now(),
        )
        QRLabel.objects.create(
            label_code="MNL-00110",
            batch=batch,
            asset=archived_asset,
            linked_at=timezone.now(),
        )
        archived_qr = build_qr_payload("MNL-00110", label_kind="asset")
        arch_scan = self._post_json(
            self.resolve_url,
            {"mode": "view", "raw_payload": archived_qr},
        )
        self.assertEqual(arch_scan.status_code, 410)
        self.assertEqual(arch_scan.json()["error"], "asset_archived")

    def test_verify_and_scanner_use_database_location_dropdowns(self):
        Location.objects.get_or_create(location_name="Media Booth")
        Location.objects.get_or_create(location_name="Storage Vault")
        # self.asset starts with legacy location "Main Booth" (not in Location table)
        self.client.force_login(self.manager)
        verify_url = reverse("operations:asset_verify", args=[self.asset.unit_number])

        v_get = self.client.get(verify_url)
        self.assertEqual(v_get.status_code, 200)
        self.assertContains(v_get, '<select name="location"')
        self.assertContains(v_get, '<option value="Media Booth">Media Booth</option>')
        self.assertContains(v_get, '<option value="Storage Vault">Storage Vault</option>')
        if self.asset.location:
            self.assertContains(
                v_get,
                f'<option value="{self.asset.location}" selected>{self.asset.location}</option>',
            )

        v_invalid = self.client.post(
            verify_url,
            {"condition": "good", "location": "Not A DB Location", "notes": "bad"},
        )
        self.assertEqual(v_invalid.status_code, 200)
        self.assertIn("location", v_invalid.context["form"].errors)

        v_valid = self.client.post(
            verify_url,
            {"condition": "good", "location": "Storage Vault", "notes": "checked"},
        )
        self.assertEqual(v_valid.status_code, 302)
        self.asset.refresh_from_db()
        self.assertEqual(self.asset.location, "Storage Vault")

        # Scanner encode (linked edit) & verify partials render location select with DB rows
        signed_linked = build_qr_payload("MNL-00001", label_kind="asset")
        for mode in ("encode", "verify"):
            resp = self.client.post(
                self.resolve_url,
                {"mode": mode, "raw_payload": signed_linked},
                HTTP_HX_REQUEST="true",
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, '<select name="location">', html=False)
            self.assertContains(
                resp,
                '<option value="Media Booth">Media Booth</option>',
                html=True,
            )
            self.assertContains(
                resp,
                '<option value="Storage Vault" selected>Storage Vault</option>',
                html=True,
            )

        # Scanner encode (unlinked create) partial also renders location select with DB rows
        batch = LabelBatch.objects.create(
            created_by=self.manager, first_code="MNL-00222", last_code="MNL-00222"
        )
        QRLabel.objects.create(label_code="MNL-00222", batch=batch)
        signed_unlinked = build_qr_payload("MNL-00222", label_kind="batch")
        unlinked_resp = self.client.post(
            self.resolve_url,
            {"mode": "encode", "raw_payload": signed_unlinked},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(unlinked_resp.status_code, 200)
        self.assertContains(unlinked_resp, '<select name="location">')
        self.assertContains(unlinked_resp, '<option value="Media Booth">Media Booth</option>')
        self.assertContains(unlinked_resp, '<option value="Storage Vault">Storage Vault</option>')

    def test_offline_queue_replay_idempotency_hmac_and_occ_conflict_contract(self):
        # 1. UI hooks & scripts present in rendered scanner overlay
        self.client.force_login(self.manager)
        home_resp = self.client.get(reverse("core:home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertContains(home_resp, 'id="scanner-offline-queue"')
        self.assertContains(home_resp, 'id="scanner-offline-sync-btn"')
        self.assertContains(home_resp, "operations/js/offline_queue.js")
        self.assertContains(home_resp, "operations/js/qr_scanner.js")

        signed = build_qr_payload("MNL-00001", label_kind="asset")
        tampered = signed[:-2] + ("00" if signed[-2:] != "00" else "FF")

        # 2. Duplicate Idempotency-Key replay safety (verify JSON endpoint)
        idem_key = uuid.uuid4()
        payload = {
            "mode": "verify",
            "raw_payload": signed,
            "expected_version": self.asset.version,
            "audit_status": "pass",
            "notes": "Offline storage room audit",
        }
        first = self._post_json(self.action_url, payload, idem_key=idem_key)
        second = self._post_json(self.action_url, payload, idem_key=idem_key)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.headers.get("X-Idempotent-Replay"), "true")
        self.assertEqual(
            ActivityLog.objects.filter(action="asset.verify", entity_id=self.asset.pk).count(),
            1,
        )

        # 3. HMAC rejection on gated actions during offline replay (verify, check-out, check-in)
        bad_verify = self._post_json(
            self.action_url,
            {"mode": "verify", "raw_payload": "MNL-00001", "audit_status": "pass"},
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(bad_verify.status_code, 403)
        self.assertEqual(bad_verify.json()["error"], "missing_hmac")

        self.client.force_login(self.officer)
        for mode in ("check-out", "check-in"):
            bad_custody = self._post_json(
                self.action_url,
                {
                    "mode": mode,
                    "raw_payload": tampered,
                    "holder_id": self.holder.pk,
                },
                idem_key=uuid.uuid4(),
            )
            self.assertEqual(bad_custody.status_code, 403)
            self.assertEqual(bad_custody.json()["error"], "invalid_hmac")

        # 4. 409 OCC version conflict on stale replay + manual resolution with fresh key
        self.client.force_login(self.manager)
        self.asset.refresh_from_db()
        stale_version = self.asset.version
        Asset.objects.filter(pk=self.asset.pk).update(version=stale_version + 2)

        conflict_resp = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": signed,
                "expected_version": stale_version,
                "audit_status": "pass",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(conflict_resp.status_code, 409)
        self.assertEqual(conflict_resp.json()["error"], "version_conflict")
        self.assertEqual(conflict_resp.json()["current_version"], stale_version + 2)

        resolved_resp = self._post_json(
            self.action_url,
            {
                "mode": "verify",
                "raw_payload": signed,
                "expected_version": stale_version + 2,
                "audit_status": "pass",
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(resolved_resp.status_code, 200)

        # 5. Offline batch replay (no expected_version from offline scan) + HMAC gate + replay safety
        batch_key = uuid.uuid4()
        batch_payload = {
            "mode": "verify",
            "audit_status": "pass",
            "items": [{"raw_payload": signed}],
        }
        batch_1 = self._post_json(self.batch_url, batch_payload, idem_key=batch_key)
        batch_2 = self._post_json(self.batch_url, batch_payload, idem_key=batch_key)
        self.assertEqual(batch_1.status_code, 200)
        self.assertEqual(batch_2.status_code, 200)
        self.assertEqual(batch_2.headers.get("X-Idempotent-Replay"), "true")

        bad_batch = self._post_json(
            self.batch_url,
            {"mode": "verify", "items": [{"raw_payload": tampered}]},
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(bad_batch.status_code, 403)
        self.assertIsNone(ActivityLog.verify_chain())

    def test_medium_wave_1_custody_guard_and_qr_label_lifecycle_fixes(self):
        from operations.services import remove_asset_qr_label, replace_asset_qr_label

        # 1. #17: Check-out on unusable/damaged asset MUST NOT report already_checked_out
        # or suggest switching to check-in mode (prevents infinite check-in/check-out loop).
        damaged = Asset.objects.create(
            unit_number="MNL-00777",
            name="Broken Amp",
            category=self.category,
            model="Fender",
            status="unusable",
            condition="damaged",
        )
        damaged_qr = build_qr_payload("MNL-00777", label_kind="asset")
        self.client.force_login(self.officer)
        out_resp = self._post_json(
            self.action_url,
            {
                "mode": "check-out",
                "raw_payload": damaged_qr,
                "expected_version": damaged.version,
                "holder_id": self.holder.pk,
            },
            idem_key=uuid.uuid4(),
        )
        self.assertEqual(out_resp.status_code, 409)
        body = out_resp.json()
        self.assertEqual(body["error"], "custody_state_conflict")
        self.assertNotIn("custody_mismatch", body)
        self.assertNotIn("suggested_mode", body)

        # 2. #26a: remove_asset_qr_label updates an unlinked QRLabel in place (no IntegrityError 500)
        unlinked_asset = Asset.objects.create(
            unit_number="MNL-00778",
            name="Spare Stand",
            category=self.category,
            model="K&M",
            status="available",
            condition="good",
        )
        batch = LabelBatch.objects.create(
            created_by=self.manager,
            first_code="MNL-00778",
            last_code="MNL-00778",
        )
        QRLabel.objects.create(label_code="MNL-00778", batch=batch, asset=None)

        updated_asset, removed_code = remove_asset_qr_label(
            asset=unlinked_asset, actor=self.manager
        )
        self.assertEqual(removed_code, "MNL-00778")
        self.assertTrue(updated_asset.unit_number.startswith("AUTO-"))
        revoked_row = QRLabel.objects.get(label_code="MNL-00778")
        self.assertIsNotNone(revoked_row.revoked_at)
        self.assertEqual(revoked_row.asset_id, unlinked_asset.pk)
        self.assertIsNotNone(revoked_row.linked_at)

        # 3. #26b: replace_asset_qr_label revokes previous_code even when no QRLabel row existed
        legacy_asset = Asset.objects.create(
            unit_number="MNL-00779",
            name="Legacy Mixer",
            category=self.category,
            model="Behringer",
            status="available",
            condition="good",
        )
        self.assertFalse(QRLabel.objects.filter(label_code="MNL-00779").exists())

        replaced_asset, new_label, prev_code = replace_asset_qr_label(
            asset=legacy_asset,
            raw_code="MNL-00780",
            actor=self.manager,
        )
        self.assertEqual(prev_code, "MNL-00779")
        self.assertEqual(new_label.label_code, "MNL-00780")
        self.assertEqual(replaced_asset.unit_number, "MNL-00780")
        self.assertIsNone(new_label.revoked_at)
        old_label = QRLabel.objects.get(label_code="MNL-00779")
        self.assertIsNotNone(old_label.revoked_at)
        self.assertEqual(old_label.asset_id, legacy_asset.pk)
        self.assertIsNone(ActivityLog.verify_chain())

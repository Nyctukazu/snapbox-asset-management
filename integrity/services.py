"""The only integrity module other apps should import.

    from integrity.services import (
        log_activity,
        parse_idempotency_key,
        claim_idempotency_key,
        store_idempotency_response,
        build_qr_payload,
        compute_qr_hmac,
        parse_qr_payload,
        verify_qr_payload,
    )

Call activity/idempotency helpers inside the same transaction as the change
they describe, so that if the change rolls back, the log entry and idempotency
record roll back with it.
"""

from dataclasses import dataclass
import hashlib
import json
from urllib.parse import parse_qs, urlparse
import uuid

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.models import Role

from .models import ActivityLog, ActivityReview, IdempotencyKey

QR_TOKEN_VERSION = "SBX1"
QR_HMAC_SALT = "snapbox.operations.qr.v1"
QR_SIG_COMPACT_LEN = 16  # 64-bit uppercase hex -> fits QR Version 3 (29x29) at EC Level H
QR_SIG_LEGACY_LEN = 32
QR_KIND_BATCH = "B"      # Pre-printed unused/batch sticker
QR_KIND_ASSET = "A"      # Deployed asset sticker

_KIND_TO_TAG = {
    "batch": QR_KIND_BATCH,
    "unused": QR_KIND_BATCH,
    "b": QR_KIND_BATCH,
    "asset": QR_KIND_ASSET,
    "used": QR_KIND_ASSET,
    "a": QR_KIND_ASSET,
}
_TAG_TO_KIND = {
    QR_KIND_BATCH: "batch",
    QR_KIND_ASSET: "asset",
}


@dataclass(frozen=True)
class ParsedQRPayload:
    code: str
    signature: str | None
    source: str  # "qr" | "manual"
    raw: str
    token_version: str | None = None
    label_kind: str | None = None  # "batch" | "asset" | None


def _qr_hmac_secret():
    secret = getattr(settings, "QR_HMAC_SECRET", "") or ""
    if secret:
        return secret
    if settings.DEBUG or getattr(settings, "RUNNING_TESTS", False):
        return settings.SECRET_KEY
    raise ImproperlyConfigured(
        "QR_HMAC_SECRET must be set when DEBUG is False so rotating SECRET_KEY does not invalidate printed QR labels."
    )


def _normalize_qr_code(identifier: str) -> str:
    return (identifier or "").strip().upper()


def _normalize_label_kind_tag(label_kind: str | None) -> str | None:
    if label_kind is None or str(label_kind).strip() == "":
        return None
    key = str(label_kind).strip().lower()
    if key not in _KIND_TO_TAG:
        raise ValueError(f"Unsupported QR label kind: '{label_kind}'.")
    return _KIND_TO_TAG[key]


def compute_qr_hmac(
    identifier: str,
    *,
    label_kind: str | None = None,
    length: int = QR_SIG_COMPACT_LEN,
) -> str:
    """Compute a deterministic uppercase HMAC-SHA256 hex digest for a QR label.

    Using uppercase hex with colon separators keeps the payload strictly within
    ISO/IEC 18004 QR Alphanumeric mode so 30mm x 40mm labels stay at QR Version 3
    (29x29 modules) even at High (H, 30%) error correction.
    """
    normalized = _normalize_qr_code(identifier)
    if not normalized:
        raise ValueError("Cannot sign an empty QR identifier.")
    kind_tag = _normalize_label_kind_tag(label_kind)
    if kind_tag:
        message = f"{QR_TOKEN_VERSION}:{kind_tag}:{normalized}"
    else:
        message = f"{QR_TOKEN_VERSION}:{normalized}"
    digest = salted_hmac(
        QR_HMAC_SALT,
        message,
        secret=_qr_hmac_secret(),
        algorithm="sha256",
    ).hexdigest().upper()
    if length is None or length >= len(digest):
        return digest
    return digest[:length]


def build_qr_payload(
    identifier: str,
    *,
    label_kind: str | None = "batch",
    sig_length: int = QR_SIG_COMPACT_LEN,
) -> str:
    """Build a compact HMAC-signed QR payload for 30mm x 40mm labels.

    Formats:
    - Pre-printed unused/batch label: ``SBX1:B:MNL-00001:<16-HEX>`` (33 chars)
    - Deployed asset label:           ``SBX1:A:MNL-00001:<16-HEX>`` (33 chars)
    - Legacy/unspecified kind:        ``SBX1:MNL-00001:<16-HEX>``   (31 chars)
    """
    normalized = _normalize_qr_code(identifier)
    kind_tag = _normalize_label_kind_tag(label_kind)
    sig = compute_qr_hmac(normalized, label_kind=kind_tag, length=sig_length)
    if kind_tag:
        return f"{QR_TOKEN_VERSION}:{kind_tag}:{normalized}:{sig}"
    return f"{QR_TOKEN_VERSION}:{normalized}:{sig}"


def parse_qr_payload(
    raw_value: str | None,
    *,
    explicit_sig: str | None = None,
) -> ParsedQRPayload:
    """Parse a raw QR text string or unsigned manual asset ID without trusting it."""
    raw = (raw_value or "").strip()
    fallback_sig = (explicit_sig or "").strip() or None

    if not raw:
        return ParsedQRPayload(code="", signature=fallback_sig, source="manual", raw="")

    upper_raw = raw.upper()

    # 1. Compact colon format: SBX1:B:<CODE>:<SIG>, SBX1:A:<CODE>:<SIG>, or SBX1:<CODE>:<SIG>
    if upper_raw.startswith(f"{QR_TOKEN_VERSION}:"):
        parts = raw.split(":")
        if len(parts) == 4 and parts[1].strip().upper() in _TAG_TO_KIND:
            kind_tag = parts[1].strip().upper()
            return ParsedQRPayload(
                code=parts[2].strip(),
                signature=parts[3].strip() or fallback_sig,
                source="qr",
                raw=raw,
                token_version=parts[0].strip().upper(),
                label_kind=_TAG_TO_KIND[kind_tag],
            )
        if len(parts) == 3:
            return ParsedQRPayload(
                code=parts[1].strip(),
                signature=parts[2].strip() or fallback_sig,
                source="qr",
                raw=raw,
                token_version=parts[0].strip().upper(),
                label_kind=None,
            )
        return ParsedQRPayload(
            code=parts[1].strip() if len(parts) > 1 else "",
            signature=None,
            source="qr",
            raw=raw,
            token_version=parts[0].strip().upper(),
        )

    # 2. Legacy pipe-delimited format: SBX1|<CODE>|<SIG>
    if upper_raw.startswith(f"{QR_TOKEN_VERSION}|"):
        parts = raw.split("|")
        if len(parts) == 3:
            return ParsedQRPayload(
                code=parts[1].strip(),
                signature=parts[2].strip() or fallback_sig,
                source="qr",
                raw=raw,
                token_version=parts[0].strip().upper(),
                label_kind=None,
            )
        return ParsedQRPayload(
            code=parts[1].strip() if len(parts) > 1 else "",
            signature=None,
            source="qr",
            raw=raw,
            token_version=parts[0].strip().upper(),
        )

    # 3. URL format: https://.../operations/scan/?code=MNL-00001&sig=...&kind=B
    if "://" in raw:
        parsed_url = urlparse(raw)
        params = parse_qs(parsed_url.query)
        code = (
            (params.get("code") or params.get("label") or params.get("asset") or [""])[0]
            .strip()
        )
        sig = (params.get("sig") or params.get("hmac") or [""])[0].strip() or fallback_sig
        raw_kind = (params.get("kind") or [""])[0].strip().lower()
        kind_tag = _KIND_TO_TAG.get(raw_kind)
        if not code and parsed_url.path:
            segments = [seg for seg in parsed_url.path.split("/") if seg]
            if segments:
                code = segments[-1].strip()
        return ParsedQRPayload(
            code=code,
            signature=sig,
            source="qr" if sig else "manual",
            raw=raw,
            token_version=QR_TOKEN_VERSION if sig else None,
            label_kind=_TAG_TO_KIND.get(kind_tag) if kind_tag else None,
        )

    # 4. JSON format: {"code": "MNL-00001", "sig": "...", "kind": "B"}
    if raw.startswith("{") and raw.endswith("}"):
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            code = str(data.get("code") or data.get("label") or "").strip()
            sig = str(data.get("sig") or data.get("hmac") or "").strip() or fallback_sig
            raw_kind = str(data.get("kind") or "").strip().lower()
            kind_tag = _KIND_TO_TAG.get(raw_kind)
            return ParsedQRPayload(
                code=code,
                signature=sig,
                source="qr" if sig else "manual",
                raw=raw,
                token_version=str(data.get("v") or QR_TOKEN_VERSION) if sig else None,
                label_kind=_TAG_TO_KIND.get(kind_tag) if kind_tag else None,
            )

    # 5. Plain manual code (e.g. MNL-00001) with optional explicit signature
    return ParsedQRPayload(
        code=raw,
        signature=fallback_sig,
        source="qr" if fallback_sig else "manual",
        raw=raw,
        token_version=QR_TOKEN_VERSION if fallback_sig else None,
        label_kind=None,
    )


def verify_qr_payload(
    parsed_or_raw: ParsedQRPayload | str | None,
    *,
    explicit_sig: str | None = None,
    expected_identifiers: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, str]:
    """Verify the HMAC-SHA256 signature on a QR payload in constant time.

    Returns ``(is_valid, reason)`` where ``reason`` is one of:
    - ``"verified"``
    - ``"missing_code"``
    - ``"missing_hmac"``
    - ``"identifier_mismatch"``
    - ``"invalid_hmac"``
    """
    parsed = (
        parsed_or_raw
        if isinstance(parsed_or_raw, ParsedQRPayload)
        else parse_qr_payload(parsed_or_raw, explicit_sig=explicit_sig)
    )
    code = _normalize_qr_code(parsed.code)
    if not code:
        return False, "missing_code"

    if not parsed.signature:
        return False, "missing_hmac"

    if expected_identifiers is not None:
        normalized_expected = {_normalize_qr_code(item) for item in expected_identifiers if item}
        if code not in normalized_expected:
            return False, "identifier_mismatch"

    provided = parsed.signature.strip().upper()
    full_expected = compute_qr_hmac(code, label_kind=parsed.label_kind, length=64)
    allowed_lengths = (QR_SIG_COMPACT_LEN, QR_SIG_LEGACY_LEN, 64)

    for sig_len in allowed_lengths:
        if len(provided) == sig_len and constant_time_compare(provided, full_expected[:sig_len]):
            return True, "verified"
    return False, "invalid_hmac"


class InvalidIdempotencyKeyError(ValueError):
    """Raised when a required Idempotency-Key header is missing or not a UUID."""


class IdempotencyConflictError(Exception):
    """Raised when an existing Idempotency-Key is reused for a different action."""


def compute_idempotency_request_hash(payload) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_idempotency_key(raw_key):
    """Validate and parse a client-supplied Idempotency-Key string as a UUID."""
    if not raw_key or not isinstance(raw_key, str):
        raise InvalidIdempotencyKeyError("A valid UUID Idempotency-Key header is required.")
    try:
        return uuid.UUID(raw_key.strip())
    except (ValueError, AttributeError, TypeError) as exc:
        raise InvalidIdempotencyKeyError("Idempotency-Key must be a valid UUID.") from exc


def claim_idempotency_key(*, key, action, user=None, holder_id=None, request_payload=None):
    """Claim an idempotency key inside an active ``transaction.atomic()`` block.

    Returns ``(record, is_replay)``:
    - If the key already exists for the same actor, returns ``(record, True)``
      (or raises ``IdempotencyConflictError`` if ``action`` or ``request_payload`` does not match).
    - Otherwise creates the record and returns ``(record, False)``.
    """
    if (user is None) == (holder_id is None):
        raise ValueError("Provide exactly one of user or holder_id.")

    if not isinstance(key, uuid.UUID):
        key = parse_idempotency_key(str(key))

    req_hash = (
        compute_idempotency_request_hash(request_payload)
        if request_payload is not None
        else ""
    )

    lookup = {"key": key}
    if user is not None:
        lookup["user"] = user
    else:
        lookup["holder_id"] = holder_id

    existing = IdempotencyKey.objects.select_for_update().filter(**lookup).first()
    if existing is not None:
        if existing.action != action:
            raise IdempotencyConflictError(
                "Idempotency-Key was already used for a different action."
            )
        if (existing.request_hash or req_hash) and not constant_time_compare(
            existing.request_hash or "", req_hash
        ):
            raise IdempotencyConflictError(
                "Idempotency-Key was already used with a different request payload."
            )
        return existing, True

    try:
        with transaction.atomic():
            record = IdempotencyKey.objects.create(
                key=key,
                user=user,
                holder_id=holder_id,
                action=action,
                request_hash=req_hash,
            )
            return record, False
    except IntegrityError:
        existing = IdempotencyKey.objects.select_for_update().get(**lookup)
        if existing.action != action:
            raise IdempotencyConflictError(
                "Idempotency-Key was already used for a different action."
            )
        if (existing.request_hash or req_hash) and not constant_time_compare(
            existing.request_hash or "", req_hash
        ):
            raise IdempotencyConflictError(
                "Idempotency-Key was already used with a different request payload."
            )
        return existing, True


def store_idempotency_response(record, *, status_code, body):
    """Persist the JSON-safe response payload on a claimed IdempotencyKey."""
    record.response_status = status_code
    record.response_body = json.loads(json.dumps(body, default=str))
    record.save(update_fields=["response_status", "response_body"])
    return record


def log_activity(*, action, entity, entity_id, user=None, role=None,
                 holder_id=None, details=None):
    """Append an entry to the hash-chained activity log.

    - Registered users: pass user and the role that authorised the action.
    - Holders (no account): pass holder_id; leave user and role as None.
    - details must hold JSON-safe values (strings, numbers, booleans).
    """
    return ActivityLog.record(
        action=action, entity=entity, entity_id=entity_id,
        user=user, role=role, holder_id=holder_id, details=details,
    )


ADMIN_GOVERNANCE_ACTIONS = (
    "account.approve",
    "account.reject",
    "account.ban",
    "account.activate",
    "account.roles.update",
    "auth.admin_password_set",
    "auth.admin_password_reset",
    "admin_mode.enter",
    "admin_mode.exit",
    "admin_mode.auth_failed",
    "admin_mode.lockout",
    "admin_mode.failed",
)


def can_view_activity(user) -> bool:
    return (
        bool(user)
        and user.is_authenticated
        and getattr(user, "is_account_active", user.is_active)
    )


def can_view_account_activity(user) -> bool:
    return bool(user) and user.is_authenticated and user.can_enter_admin_mode


def can_export_activity(user) -> bool:
    return can_view_account_activity(user)


def count_activity_updates_since(
    since,
    *,
    actions=None,
    exclude_prefixes=(),
    include_account_events=True,
    actor_user=None,
) -> int:
    """Count ActivityLog updates strictly newer than `since`."""
    qs = ActivityLog.objects.all()
    if since is not None:
        qs = qs.filter(logged_at__gt=since)
    if actor_user is not None:
        qs = qs.filter(user=actor_user)
    if actions is not None:
        qs = qs.filter(action__in=actions)
    for prefix in exclude_prefixes:
        qs = qs.exclude(action__startswith=prefix)
    if not include_account_events:
        qs = qs.exclude(
            Q(entity="account") | Q(action__startswith="account.") | Q(action__startswith="auth.")
        )
    return qs.count()


def _detect_anomaly_log_pks(logs, *, system_mode: bool) -> set[int]:
    """Pure anomaly/suspicious detector using only ActivityLog columns (no cross-app imports).

    Expects `logs` ordered oldest-first (`logged_at`, `id`).
    """
    anomaly_pks: set[int] = set()

    if system_mode:
        # 1. Failed logins / admin logins: 3+ in 10 minutes for same user or target email
        failed_logs = [
            log
            for log in logs
            if log.action in ("auth.login_failed", "admin_mode.failed", "admin_mode.auth_failed")
        ]
        failed_buckets = {}
        for log in failed_logs:
            details = log.details or {}
            key = (
                ("user", log.user_id)
                if log.user_id
                else ("email", (details.get("email") or "").lower())
            )
            failed_buckets.setdefault(key, []).append(log)

        for bucket in failed_buckets.values():
            start = 0
            for idx, log in enumerate(bucket):
                while (log.logged_at - bucket[start].logged_at).total_seconds() > 600:
                    start += 1
                cluster = bucket[start : idx + 1]
                if len(cluster) >= 3:
                    for earlier in cluster[:-1]:
                        anomaly_pks.discard(earlier.pk)
                    anomaly_pks.add(log.pk)

        # 2. Self-assigned asset: register/create followed by checkout by same actor within 10 min
        registrations_by_pair = {}
        for log in logs:
            if not log.user_id:
                continue
            details = log.details or {}
            asset_id = log.entity_id if log.entity == "asset" else details.get("asset_id")
            if not asset_id:
                continue
            pair_key = (log.user_id, asset_id)
            if log.action in ("asset.register", "asset.create"):
                registrations_by_pair[pair_key] = log
            elif log.action == "custody.checkout" and pair_key in registrations_by_pair:
                reg_log = registrations_by_pair[pair_key]
                delta = (log.logged_at - reg_log.logged_at).total_seconds()
                if 0 <= delta <= 600:
                    anomaly_pks.add(log.pk)

    # 3. Off-hours checkout (outside 08:00-18:00 local time)
    for log in logs:
        if log.action != "custody.checkout":
            continue
        local_dt = timezone.localtime(log.logged_at)
        if local_dt.hour < 8 or local_dt.hour >= 18:
            anomaly_pks.add(log.pk)

    # 4. Rapid bulk audit/condition/update changes (3+ in 120 seconds by same user)
    audit_logs = [
        log for log in logs if log.action in ("asset.audit", "asset.condition", "asset.update")
    ]
    for log in audit_logs:
        window = [
            other for other in audit_logs
            if other.user_id == log.user_id
            and abs((other.logged_at - log.logged_at).total_seconds()) <= 120
        ]
        if len(window) >= 3:
            if system_mode:
                if not any(item.pk in anomaly_pks for item in window):
                    anomaly_pks.add(log.pk)
            else:
                for item in window:
                    anomaly_pks.add(item.pk)

    # 5. Explicit critical flags and lockout triggers
    lockout_actions = (
        ("auth.lockout", "auth.admin_login_lockout", "admin_mode.lockout")
        if system_mode
        else ()
    )
    for log in logs:
        if (log.details or {}).get("critical") or log.action in lockout_actions:
            anomaly_pks.add(log.pk)

    return anomaly_pks


def count_unreviewed_user_suspicious(user) -> int:
    """Count unreviewed suspicious/critical events for the user's own activity feed."""
    if not can_view_activity(user):
        return 0
    qs = ActivityLog.objects.only(
        "id", "user_id", "action", "entity", "entity_id", "logged_at", "details"
    ).filter(user=user)
    if not user.can_enter_admin_mode:
        qs = qs.exclude(action__in=ADMIN_GOVERNANCE_ACTIONS).exclude(
            action__startswith="admin_mode."
        )
    logs = list(qs.order_by("-logged_at", "-id")[:1000])
    logs.reverse()
    if not logs:
        return 0
    suspicious_pks = _detect_anomaly_log_pks(logs, system_mode=False)
    if not suspicious_pks:
        return 0
    reviewed_pks = set(
        ActivityReview.objects.filter(activity_log_id__in=suspicious_pks).values_list(
            "activity_log_id", flat=True
        )
    )
    return len(suspicious_pks - reviewed_pks)


def count_unreviewed_system_anomalies() -> int:
    """Count open (unreviewed) system-wide anomalies visible in admin system activities."""
    logs = list(
        ActivityLog.objects.only(
            "id", "user_id", "action", "entity", "entity_id", "logged_at", "details"
        ).order_by("-logged_at", "-id")[:1000]
    )
    logs.reverse()
    if not logs:
        return 0
    anomaly_pks = _detect_anomaly_log_pks(logs, system_mode=True)
    if not anomaly_pks:
        return 0
    reviewed_pks = set(
        ActivityReview.objects.filter(activity_log_id__in=anomaly_pks).values_list(
            "activity_log_id", flat=True
        )
    )
    return len(anomaly_pks - reviewed_pks)

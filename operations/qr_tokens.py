"""Thin operations facade over integrity's canonical HMAC-SHA256 QR helpers.

All signing and constant-time verification live in ``integrity.services`` so
both ``assets`` (A4 QR label PDF printing) and ``operations`` (scan-gated
check-in, check-out, and audit/verify) share one canonical HMAC contract.
"""

from integrity.services import (
    ParsedQRPayload,
    QR_HMAC_SALT,
    QR_KIND_ASSET,
    QR_KIND_BATCH,
    QR_SIG_COMPACT_LEN,
    QR_SIG_LEGACY_LEN,
    QR_TOKEN_VERSION,
    build_qr_payload,
    compute_qr_hmac,
    parse_qr_payload,
    verify_qr_payload,
)


def compute_qr_signature(identifier: str, *, label_kind: str | None = None, full: bool = False) -> str:
    return compute_qr_hmac(
        identifier,
        label_kind=label_kind,
        length=64 if full else QR_SIG_COMPACT_LEN,
    )


def build_signed_qr_payload(identifier: str, *, label_kind: str | None = "asset") -> str:
    return build_qr_payload(identifier, label_kind=label_kind)


def verify_qr_signature(
    parsed: ParsedQRPayload,
    *,
    expected_identifiers: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, str]:
    return verify_qr_payload(parsed, expected_identifiers=expected_identifiers)


__all__ = [
    "ParsedQRPayload",
    "QR_HMAC_SALT",
    "QR_KIND_ASSET",
    "QR_KIND_BATCH",
    "QR_SIG_COMPACT_LEN",
    "QR_SIG_LEGACY_LEN",
    "QR_TOKEN_VERSION",
    "build_qr_payload",
    "build_signed_qr_payload",
    "compute_qr_hmac",
    "compute_qr_signature",
    "parse_qr_payload",
    "verify_qr_payload",
    "verify_qr_signature",
]

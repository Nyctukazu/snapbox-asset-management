from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def check_integrity_secrets(app_configs, **kwargs):
    warnings = []
    if settings.DEBUG:
        return warnings

    if not getattr(settings, "QR_HMAC_SECRET", ""):
        warnings.append(
            Warning(
                "QR_HMAC_SECRET is not set.",
                hint="Set QR_HMAC_SECRET in .env so rotating SECRET_KEY does not invalidate printed QR labels.",
                id="integrity.W001",
            )
        )
    if not getattr(settings, "AUDIT_LOG_HMAC_SECRET", ""):
        warnings.append(
            Warning(
                "AUDIT_LOG_HMAC_SECRET is not set.",
                hint="Set AUDIT_LOG_HMAC_SECRET in .env so the audit log hash chain is keyed independently of SECRET_KEY.",
                id="integrity.W002",
            )
        )
    return warnings

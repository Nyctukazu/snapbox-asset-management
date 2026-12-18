from datetime import timedelta

ADMIN_CODE_HASH = "admin_mode_code_hash"
ADMIN_CODE_EXPIRES = "admin_mode_code_expires"
ADMIN_CODE_ATTEMPTS = "admin_mode_code_attempts"
ADMIN_CODE_LAST_SENT = "admin_mode_code_last_sent"
ADMIN_PASSWORD_VERIFIED_EXPIRES = "admin_mode_password_verified_expires"
ADMIN_PASSWORD_ATTEMPTS = "admin_mode_password_attempts"
ADMIN_MODE_EXPIRES = "admin_mode_expires_at"
ADMIN_LAST_ACTIVITY = "admin_last_activity"
ADMIN_TRUSTED_BROWSER_COOKIE = "admin_mode_trusted_browser"
ADMIN_TRUSTED_BROWSER_SALT = "accounts.admin-mode.trusted-browser"

ADMIN_CODE_TTL = timedelta(minutes=10)
ADMIN_CODE_RESEND_DELAY = timedelta(seconds=60)
ADMIN_PASSWORD_VERIFICATION_TTL = timedelta(minutes=10)
ADMIN_MODE_TTL = timedelta(minutes=15)
ADMIN_TRUSTED_BROWSER_TTL = timedelta(days=7)
ADMIN_CODE_MAX_ATTEMPTS = 5
ADMIN_PASSWORD_MAX_ATTEMPTS = 5
ADMIN_PASSWORD_LOCKOUT_TTL = timedelta(minutes=15)
ADMIN_PASSWORD_IP_MAX_ATTEMPTS = 15

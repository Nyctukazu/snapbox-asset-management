import re

from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError

PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128

DIGIT_RE = re.compile(r"\d")
SPECIAL_CHAR_RE = re.compile(r"[^A-Za-z0-9\s]")


class SnapBoxPasswordValidator:
    """Enforce SnapBox password policy: length 8–128, digit, and special character."""

    def __init__(
        self,
        min_length=PASSWORD_MIN_LENGTH,
        max_length=PASSWORD_MAX_LENGTH,
    ):
        self.min_length = min_length
        self.max_length = max_length

    def validate(self, password, user=None):
        errors = []
        if len(password) < self.min_length:
            errors.append(
                ValidationError(
                    f"Password must be at least {self.min_length} characters long.",
                    code="password_too_short",
                    params={"min_length": self.min_length},
                )
            )
        if len(password) > self.max_length:
            errors.append(
                ValidationError(
                    f"Password must be at most {self.max_length} characters long.",
                    code="password_too_long",
                    params={"max_length": self.max_length},
                )
            )
        if not DIGIT_RE.search(password):
            errors.append(
                ValidationError(
                    "Password must contain at least 1 digit.",
                    code="password_no_digit",
                )
            )
        if not SPECIAL_CHAR_RE.search(password):
            errors.append(
                ValidationError(
                    "Password must contain at least 1 special character.",
                    code="password_no_special",
                )
            )
        if errors:
            raise ValidationError(errors)

    def get_help_text(self):
        return (
            f"Your password must be {self.min_length}–{self.max_length} characters long, "
            "contain at least 1 digit and 1 special character, and not be a common password."
        )


def validate_snapbox_password(password, user=None):
    """Run all configured Django validators and guarantee SnapBoxPasswordValidator runs."""
    validators = password_validation.get_default_password_validators()
    if not any(isinstance(v, SnapBoxPasswordValidator) for v in validators):
        validators = [*validators, SnapBoxPasswordValidator()]
    password_validation.validate_password(
        password,
        user=user,
        password_validators=validators,
    )


def is_password_policy_compliant(raw_password, user=None) -> bool:
    """Return True if raw_password meets current policy. Never used to block login."""
    if not raw_password:
        return False
    try:
        validate_snapbox_password(raw_password, user=user)
    except ValidationError:
        return False
    return True

import uuid
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac


class Role(models.Model):
    """An operational or administrative role. Viewer is NOT stored: every
    authenticated user is a viewer implicitly (see User.is_viewer_only)."""

    SUPER_ADMIN = "Super Admin"
    USER_ADMIN = "User Admin"
    ROLE_ADMIN = "Role Admin"
    INVENTORY_MANAGER = "Inventory Manager"
    ASSIGNMENT_OFFICER = "Assignment Officer"

    name = models.CharField(max_length=50, unique=True)
    # Admin roles require Admin Mode (email verification + session timer).
    is_admin = models.BooleanField(default=False)
    description = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class RolePermission(models.Model):
    role = models.ForeignKey(
        Role, on_delete=models.CASCADE, related_name="permissions"
    )
    permission_code = models.CharField(max_length=25)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["role", "permission_code"],
                name="unique_role_permission",
            )
        ]

    def __str__(self):
        return f"{self.role}: {self.permission_code}"


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Users must have an email address.")
        user = self.model(email=self.normalize_email(email), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        user = self.create_user(email, password, **extra_fields)
        role, _ = Role.objects.get_or_create(
            name=Role.SUPER_ADMIN, defaults={"is_admin": True}
        )
        UserRole.objects.get_or_create(user=user, role=role)
        return user


class User(AbstractBaseUser):
    """Logs in with email. No username. Roles come from UserRole."""

    STATUS_PENDING = "pending"
    STATUS_ACTIVE = "active"
    STATUS_INACTIVE = "inactive"
    STATUS_BANNED = "banned"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_ACTIVE, "Active"),
        (STATUS_INACTIVE, "Inactive"),
        (STATUS_BANNED, "Banned"),
    ]

    email = models.EmailField(max_length=254, unique=True)
    first_name = models.CharField(max_length=50)
    last_name = models.CharField(max_length=50)
    is_active = models.BooleanField(default=True)
    account_status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default=STATUS_ACTIVE,
        db_index=True,
    )
    session_version = models.UUIDField(
        default=uuid.uuid4,
        null=True,
        editable=False,
    )
    # Restricted account: can only view, never holds operational roles.
    is_viewer_only = models.BooleanField(default=False)
    email_verified = models.BooleanField(default=True, db_index=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    password_rotation_required = models.BooleanField(default=False, db_index=True)
    ban_reason = models.TextField(blank=True, default="")
    avatar = models.ImageField(upload_to="accounts/avatars/", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    roles = models.ManyToManyField(
        Role, through="UserRole", related_name="users", blank=True
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name"]

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.email

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    def get_full_name(self):
        return self.full_name

    @property
    def initials(self):
        parts = [p for p in (self.first_name, self.last_name) if p]
        if parts:
            return "".join(p[0] for p in parts[:2]).upper()
        return (self.email[:2] or "SB").upper()

    @property
    def avatar_url(self):
        if self.pk and self.avatar:
            try:
                version = quote(Path(self.avatar.name).name)
                return f"{reverse('accounts:user_avatar', args=[self.pk])}?v={version}"
            except NoReverseMatch:
                return ""
        return ""

    def get_session_auth_hash(self, secret=None):
        auth_hash = super()._get_session_auth_hash(secret=secret)
        if self.session_version is None:
            return auth_hash
        return salted_hmac(
            "accounts.User.session_auth_hash",
            f"{auth_hash}:{self.session_version}",
            secret=secret,
        ).hexdigest()

    def get_session_auth_fallback_hash(self):
        for secret in settings.SECRET_KEY_FALLBACKS:
            yield self.get_session_auth_hash(secret=secret)

    # --- role helpers (cached per instance, so one query per request) ---

    @property
    def is_account_active(self):
        return bool(self.is_active and self.account_status == self.STATUS_ACTIVE)

    def _role_cache(self):
        if not hasattr(self, "_roles_cached"):
            self._roles_cached = list(self.roles.all())
        return self._roles_cached

    def has_role(self, *names):
        if not self.is_account_active or self.is_viewer_only:
            return False
        return any(r.name in names for r in self._role_cache())

    @property
    def is_superadmin(self):
        return self.has_role(Role.SUPER_ADMIN)

    @property
    def can_enter_admin_mode(self):
        """True if the user is active and holds at least one admin role."""
        if not self.is_account_active:
            return False
        return any(r.is_admin for r in self._role_cache())

    def has_permission_code(self, code):
        if not self.is_account_active or self.is_viewer_only:
            return False
        if self.is_superadmin:
            return True
        if not hasattr(self, "_perm_codes"):
            self._perm_codes = set(
                RolePermission.objects.filter(role__in=self._role_cache())
                .values_list("permission_code", flat=True)
            )
        return code in self._perm_codes

    @property
    def is_staff(self):
        if not self.is_account_active:
            return False
        return self.is_superadmin

    def has_perm(self, perm, obj=None):
        if not self.is_account_active:
            return False
        return self.is_superadmin

    def has_module_perms(self, app_label):
        if not self.is_account_active:
            return False
        return self.is_superadmin

    def anonymize(self):
        """Erase personal data in place while keeping append-only audit hashes intact."""
        old_avatar_name = self.avatar.name if self.avatar else ""
        old_avatar_storage = self.avatar.storage if old_avatar_name else None
        self.email = f"deleted-{self.pk}@erased.invalid"
        self.first_name = "Deleted"
        self.last_name = "User"
        self.ban_reason = ""
        self.avatar = ""
        self.is_active = False
        self.account_status = self.STATUS_INACTIVE
        self.is_viewer_only = True
        self.email_verified = False
        self.email_verified_at = None
        self.password_rotation_required = False
        self.session_version = uuid.uuid4()
        self.set_unusable_password()
        self.save(
            update_fields=[
                "email",
                "first_name",
                "last_name",
                "ban_reason",
                "avatar",
                "is_active",
                "account_status",
                "is_viewer_only",
                "email_verified",
                "email_verified_at",
                "password_rotation_required",
                "session_version",
                "password",
            ]
        )
        if old_avatar_name and old_avatar_storage and old_avatar_storage.exists(old_avatar_name):
            old_avatar_storage.delete(old_avatar_name)
        self.user_roles.all().delete()
        self.idempotency_keys.all().delete()
        self.tracked_sessions.all().delete()
        self.admin_sessions.all().delete()
        self.verification_tokens.all().delete()


class UserRole(models.Model):
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="user_roles"
    )
    role = models.ForeignKey(
        Role, on_delete=models.CASCADE, related_name="user_roles"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "role"], name="unique_user_role"
            )
        ]

    def clean(self):
        if self.user_id and self.user.is_viewer_only:
            raise ValidationError(
                "Viewer-only accounts cannot be given roles."
            )

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user} -> {self.role}"


class UserSession(models.Model):
    """Indexed active-session metadata so counts avoid decoding all django_session rows."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="tracked_sessions",
    )
    session_key = models.CharField(max_length=40, unique=True)
    session_version = models.UUIDField()
    admin_mode_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "user_sessions"
        indexes = [
            models.Index(fields=["user", "expires_at"], name="idx_usersess_user_exp"),
        ]

    def __str__(self):
        return f"Session {self.session_key[:8]} for user #{self.user_id}"


class AdminSession(models.Model):
    """Authoritative backend session record for the 15-minute Admin Mode timer."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="admin_sessions",
    )
    session_key = models.CharField(max_length=40, unique=True)
    session_version = models.UUIDField()
    started_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(db_index=True)
    last_activity_at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        db_table = "admin_sessions"
        indexes = [
            models.Index(
                fields=["user", "is_active", "expires_at"],
                name="idx_adminsess_user_exp",
            ),
        ]

    def __str__(self):
        return f"AdminSession {self.session_key[:8]} for user #{self.user_id}"

    def is_expired(self, now=None) -> bool:
        if not self.is_active or self.ended_at is not None:
            return True
        return (now or timezone.now()) >= self.expires_at

    def remaining_seconds(self, now=None) -> int:
        ref = now or timezone.now()
        if self.is_expired(ref):
            return 0
        return max(0, int((self.expires_at - ref).total_seconds()))

    def format_remaining(self, now=None) -> str:
        secs_total = self.remaining_seconds(now)
        mins, secs = divmod(secs_total, 60)
        return f"{mins:02d}:{secs:02d}"


class VerificationToken(models.Model):
    """Hashed, scoped, single-use OTP token for signup, password reset, and admin mode."""

    ACTION_SIGNUP = "signup"
    ACTION_PASSWORD_RESET = "password_reset"
    ACTION_ADMIN_MODE = "admin_mode"
    ACTION_CHOICES = [
        (ACTION_SIGNUP, "Sign-up email verification"),
        (ACTION_PASSWORD_RESET, "Password reset"),
        (ACTION_ADMIN_MODE, "Admin mode verification"),
    ]

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="verification_tokens",
    )
    action = models.CharField(
        max_length=24,
        choices=ACTION_CHOICES,
        db_index=True,
    )
    token_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField(db_index=True)
    used_at = models.DateTimeField(null=True, blank=True, db_index=True)
    invalidated_at = models.DateTimeField(null=True, blank=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    resend_count = models.PositiveSmallIntegerField(default=0)
    max_resends = models.PositiveSmallIntegerField(default=3)
    last_sent_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    request_metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "verification_tokens"
        indexes = [
            models.Index(
                fields=["user", "action", "expires_at"],
                name="idx_vertok_user_act_exp",
            ),
        ]

    def __str__(self):
        return f"VerificationToken({self.action}) for user #{self.user_id}"

    def is_expired(self, now=None) -> bool:
        return (now or timezone.now()) >= self.expires_at

    def is_active(self, now=None) -> bool:
        return (
            self.used_at is None
            and self.invalidated_at is None
            and not self.is_expired(now)
            and self.attempt_count < self.max_attempts
        )

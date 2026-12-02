import hashlib
import json
from datetime import timezone as dt_timezone

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import connection, models, transaction
from django.utils import timezone
from django.utils.functional import cached_property


class Role(models.Model):
    SUPER_ADMIN = 'Super Admin'
    USER_ADMIN = 'User Admin'
    ROLE_ADMIN = 'Role Admin'
    INVENTORY_ENCODER = 'Inventory Encoder'
    ASSIGNMENT_OFFICER = 'Assignment Officer'
    VIEWER = 'Viewer'

    name = models.CharField(max_length=25, unique=True)

    class Meta:
        db_table = 'roles'
        ordering = ['id']

    def __str__(self):
        return self.name


class RolePermission(models.Model):
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name='permissions')
    permission_code = models.CharField(max_length=25)

    class Meta:
        db_table = 'role_permissions'
        constraints = [
            models.UniqueConstraint(fields=['role', 'permission_code'], name='uq_role_permission'),
        ]

    def __str__(self):
        return f'{self.role} -> {self.permission_code}'


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError('Users must have an email address.')
        user = self.model(email=self.normalize_email(email), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        """Used by `manage.py createsuperuser`: creates the user with the Super Admin role."""
        user = self.create_user(email, password, **extra_fields)
        role, _ = Role.objects.get_or_create(name=Role.SUPER_ADMIN)
        UserRole.objects.create(user=user, role=role)
        return user


class User(AbstractBaseUser):
    email = models.EmailField(max_length=50, unique=True)
    first_name = models.CharField(max_length=50)
    last_name = models.CharField(max_length=50)
    # Stored in the ERD's `password_hash` column
    password = models.CharField('password', max_length=255, db_column='password_hash')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_login = None  # not in the ERD

    roles = models.ManyToManyField(Role, through='UserRole', related_name='users')

    objects = UserManager()

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['first_name', 'last_name']

    class Meta:
        db_table = 'users'

    def __str__(self):
        return self.email

    def get_full_name(self):
        return f'{self.first_name} {self.last_name}'.strip()

    # ---- roles and permissions (cached on the instance) ----
    @cached_property
    def role_names(self):
        return set(self.roles.values_list('name', flat=True))

    @cached_property
    def permission_codes(self):
        return set(
            RolePermission.objects.filter(role__users=self).values_list('permission_code', flat=True)
        )

    def has_role(self, *names):
        return self.is_active and bool(self.role_names & set(names))

    @property
    def is_super_admin(self):
        return self.has_role(Role.SUPER_ADMIN)

    # Django admin hooks: only Super Admins may enter /admin
    @property
    def is_staff(self):
        return self.is_super_admin

    @property
    def is_superuser(self):
        return self.is_super_admin

    def has_perm(self, perm, obj=None):
        if not self.is_active:
            return False
        return self.is_super_admin or perm in self.permission_codes

    def has_perms(self, perm_list, obj=None):
        return all(self.has_perm(p, obj) for p in perm_list)

    def has_module_perms(self, app_label):
        return self.is_super_admin


class UserRole(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    role = models.ForeignKey(Role, on_delete=models.CASCADE)

    class Meta:
        db_table = 'user_roles'
        constraints = [
            models.UniqueConstraint(fields=['user', 'role'], name='uq_user_role'),
        ]

    def __str__(self):
        return f'{self.user} -> {self.role}'


GENESIS_HASH = '0' * 64
_CHAIN_LOCK_KEY = 727001  # arbitrary constant for the advisory lock


class ActivityLog(models.Model):
    """Append-only, hash-chained audit trail. UPDATE/DELETE are blocked by a DB trigger."""

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name='activity_logs')
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name='activity_logs')
    action = models.CharField(max_length=50)
    entity = models.CharField(max_length=50)
    entity_id = models.BigIntegerField()
    logged_at = models.DateTimeField(default=timezone.now)
    prev_hash = models.CharField(max_length=64)
    entry_hash = models.CharField(max_length=64, unique=True)
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'activity_logs'
        ordering = ['id']
        indexes = [
            models.Index(fields=['entity', 'entity_id'], name='idx_activity_entity'),
            models.Index(fields=['logged_at'], name='idx_activity_logged_at'),
        ]

    def __str__(self):
        return f'#{self.pk} {self.action} {self.entity}:{self.entity_id}'

    @staticmethod
    def compute_hash(prev_hash, user_id, role_id, action, entity, entity_id, logged_at, details):
        payload = json.dumps(
            {
                'prev': prev_hash,
                'user': user_id,
                'role': role_id,
                'action': action,
                'entity': entity,
                'entity_id': entity_id,
                'at': logged_at.astimezone(dt_timezone.utc).isoformat(),
                'details': details,
            },
            sort_keys=True,
            separators=(',', ':'),
            default=str,
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    @classmethod
    def record(cls, *, user, role, action, entity, entity_id, details=None):
        """Append one entry. Always use this instead of ActivityLog.objects.create()."""
        details = details or {}
        with transaction.atomic():
            # Serialise writers so two requests can't fork the chain
            with connection.cursor() as cur:
                cur.execute('SELECT pg_advisory_xact_lock(%s)', [_CHAIN_LOCK_KEY])
            last = cls.objects.order_by('-id').first()
            prev_hash = last.entry_hash if last else GENESIS_HASH
            logged_at = timezone.now()
            entry_hash = cls.compute_hash(
                prev_hash, user.pk, role.pk, action, entity, entity_id, logged_at, details
            )
            return cls.objects.create(
                user=user, role=role, action=action, entity=entity, entity_id=entity_id,
                logged_at=logged_at, prev_hash=prev_hash, entry_hash=entry_hash, details=details,
            )

    @classmethod
    def verify_chain(cls):
        """Return the id of the first tampered/broken entry, or None if the chain is intact."""
        expected_prev = GENESIS_HASH
        for row in cls.objects.order_by('id').iterator():
            recomputed = cls.compute_hash(
                row.prev_hash, row.user_id, row.role_id, row.action, row.entity,
                row.entity_id, row.logged_at, row.details,
            )
            if row.prev_hash != expected_prev or row.entry_hash != recomputed:
                return row.id
            expected_prev = row.entry_hash
        return None

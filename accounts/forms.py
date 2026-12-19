import uuid

from django import forms
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import authenticate
from django.contrib.auth.forms import (
    AdminPasswordChangeForm,
    AuthenticationForm,
    PasswordChangeForm,
    ReadOnlyPasswordHashField,
    SetPasswordForm,
)

from .models import User
from .validators import validate_snapbox_password

GENERIC_LOGIN_ERROR = "Invalid email or password."


class EmailLoginForm(AuthenticationForm):
    """Django's login form always names the field `username`; it holds the email."""

    username = forms.EmailField(
        label="Email address",
        max_length=254,
        widget=forms.EmailInput(attrs={"autofocus": True}),
        error_messages={
            "required": "Please enter your email address.",
            "invalid": "Enter a valid email address.",
        },
    )
    error_messages = {
        "invalid_login": GENERIC_LOGIN_ERROR,
        "inactive": GENERIC_LOGIN_ERROR,
    }

    def clean_username(self):
        # User.save() lowercases emails, so match that here
        return self.cleaned_data["username"].strip().lower()

    def clean(self):
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")

        if username is not None and password:
            self.user_cache = authenticate(
                self.request, username=username, password=password
            )
            if self.user_cache is None or not (
                self.user_cache.is_account_active
                or self.user_cache.account_status == User.STATUS_PENDING
            ):
                raise self.get_invalid_login_error()
            self.confirm_login_allowed(self.user_cache)

        return self.cleaned_data

    def confirm_login_allowed(self, user):
        if not (
            user.is_account_active
            or user.account_status == User.STATUS_PENDING
        ):
            raise self.get_invalid_login_error()


class SnapBoxDjangoAdminLoginForm(AdminAuthenticationForm):
    """Django Admin login form using normalized email and generic errors."""

    username = forms.EmailField(
        label="Email address",
        max_length=254,
        widget=forms.EmailInput(attrs={"autofocus": True}),
        error_messages={
            "required": "Please enter your email address.",
            "invalid": "Enter a valid email address.",
        },
    )
    error_messages = {
        "invalid_login": GENERIC_LOGIN_ERROR,
        "inactive": GENERIC_LOGIN_ERROR,
    }

    def clean_username(self):
        return self.cleaned_data["username"].strip().lower()

    def confirm_login_allowed(self, user):
        # Enforce account status before role/staff evaluation.
        if not user.is_account_active:
            raise self.get_invalid_login_error()
        if not user.is_staff:
            raise self.get_invalid_login_error()


class RegisterForm(forms.ModelForm):
    password1 = forms.CharField(strip=False, widget=forms.PasswordInput)
    password2 = forms.CharField(strip=False, widget=forms.PasswordInput)
    terms = forms.BooleanField(
        required=True,
        error_messages={
            "required": "You must agree to the Terms & Conditions to register."
        },
    )

    class Meta:
        model = User
        fields = ["email", "first_name", "last_name"]

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def validate_unique(self):
        exclude = self._get_validation_exclusions()
        exclude.add("email")
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as exc:
            self._update_errors(exc)

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Passwords don't match.")
        elif p1:
            candidate = User(
                email=data.get("email") or "",
                first_name=data.get("first_name") or "",
                last_name=data.get("last_name") or "",
            )
            try:
                validate_snapbox_password(p1, user=candidate)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        user.account_status = User.STATUS_PENDING
        user.is_active = False
        user.email_verified = False
        user.email_verified_at = None
        user.password_rotation_required = False
        if commit:
            user.save()
        return user


class SnapBoxSetPasswordForm(SetPasswordForm):
    """Set/reset password form enforcing SnapBox policy and clearing rotation flag."""

    def validate_password_for_user(self, user, password_field_name="new_password2"):
        password = self.cleaned_data.get(password_field_name)
        if password:
            try:
                validate_snapbox_password(password, user=user)
            except forms.ValidationError as error:
                self.add_error(password_field_name, error)

    def save(self, commit=True):
        password = self.cleaned_data["new_password1"]
        self.user.set_password(password)
        self.user.password_rotation_required = False
        self.user.session_version = uuid.uuid4()
        if commit:
            self.user.save(
                update_fields=[
                    "password",
                    "password_rotation_required",
                    "session_version",
                ]
            )
        return self.user


class SnapBoxPasswordChangeForm(PasswordChangeForm):
    """Authenticated password change form enforcing SnapBox policy and clearing rotation flag."""

    def validate_password_for_user(self, user, password_field_name="new_password2"):
        password = self.cleaned_data.get(password_field_name)
        if password:
            try:
                validate_snapbox_password(password, user=user)
            except forms.ValidationError as error:
                self.add_error(password_field_name, error)

    def save(self, commit=True):
        password = self.cleaned_data["new_password1"]
        self.user.set_password(password)
        self.user.password_rotation_required = False
        self.user.session_version = uuid.uuid4()
        if commit:
            self.user.save(
                update_fields=[
                    "password",
                    "password_rotation_required",
                    "session_version",
                ]
            )
        return self.user


class AdminUserCreationForm(forms.ModelForm):
    """Django Admin user creation form enforcing SnapBox password policy."""

    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label="Password confirmation",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    class Meta:
        model = User
        fields = [
            "email",
            "first_name",
            "last_name",
            "account_status",
            "is_active",
            "is_viewer_only",
        ]

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Passwords don't match.")
        elif p1:
            candidate = User(
                email=data.get("email") or "",
                first_name=data.get("first_name") or "",
                last_name=data.get("last_name") or "",
            )
            try:
                validate_snapbox_password(p1, user=candidate)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        user.password_rotation_required = False
        if user.account_status in (
            User.STATUS_BANNED,
            User.STATUS_INACTIVE,
            User.STATUS_PENDING,
        ):
            user.is_active = False
        if commit:
            user.save()
        return user


class AdminUserChangeForm(forms.ModelForm):
    """Django Admin user edit form using read-only password hash display."""

    password = ReadOnlyPasswordHashField(
        label="Password",
        help_text=(
            "Raw passwords are not stored, so there is no way to see this user's "
            'password, but you can change the password using <a href="../password/">this form</a>.'
        ),
    )

    class Meta:
        model = User
        fields = [
            "email",
            "first_name",
            "last_name",
            "password",
            "account_status",
            "is_active",
            "is_viewer_only",
            "password_rotation_required",
            "ban_reason",
        ]

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class SnapBoxAdminPasswordChangeForm(AdminPasswordChangeForm):
    """Django Admin password change form enforcing SnapBox policy and session rotation."""

    def validate_password_for_user(self, user, password_field_name="password2"):
        if "set_usable_password" in self.cleaned_data and not self.cleaned_data["set_usable_password"]:
            return
        password = self.cleaned_data.get(password_field_name)
        if password:
            try:
                validate_snapbox_password(password, user=user)
            except forms.ValidationError as error:
                self.add_error(password_field_name, error)

    def save(self, commit=True):
        if "set_usable_password" in self.cleaned_data and not self.cleaned_data["set_usable_password"]:
            self.user.set_unusable_password()
        else:
            self.user.set_password(self.cleaned_data["password1"])
        self.user.password_rotation_required = False
        self.user.session_version = uuid.uuid4()
        if commit:
            self.user.save(
                update_fields=[
                    "password",
                    "password_rotation_required",
                    "session_version",
                ]
            )
        return self.user


class ProfileUpdateForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["first_name", "last_name"]

    def clean_first_name(self):
        value = (self.cleaned_data.get("first_name") or "").strip()
        if not value:
            raise forms.ValidationError("First name is required.")
        return value

    def clean_last_name(self):
        value = (self.cleaned_data.get("last_name") or "").strip()
        if not value:
            raise forms.ValidationError("Last name is required.")
        return value

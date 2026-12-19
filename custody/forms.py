from pathlib import Path

from django import forms
from .models import Holder

MAX_HOLDER_PHOTO_BYTES = 5 * 1024 * 1024
ALLOWED_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_PHOTO_FORMATS = {"JPEG", "PNG", "WEBP"}


def _validate_holder_photo(photo):
    if not photo:
        return photo
    if getattr(photo, "size", 0) > MAX_HOLDER_PHOTO_BYTES:
        raise forms.ValidationError("Photo must be 5 MB or smaller.")
    ext = Path(getattr(photo, "name", "") or "").suffix.lower()
    if ext not in ALLOWED_PHOTO_EXTENSIONS:
        raise forms.ValidationError("Upload a JPG, PNG, or WebP image.")
    img = getattr(photo, "image", None)
    if img is not None:
        img_format = (getattr(img, "format", "") or "").upper()
        if img_format not in ALLOWED_PHOTO_FORMATS:
            raise forms.ValidationError("Upload a valid JPG, PNG, or WebP image.")
    return photo


class HolderForm(forms.ModelForm):
    ministry = forms.ChoiceField()
    photo = forms.ImageField(
        required=False,
        widget=forms.FileInput(
            attrs={
                "accept": "image/jpeg,image/png,image/webp",
                "class": "photo-picker__input-hidden",
                "data-photo-input": "",
            }
        ),
    )
    remove_photo = forms.BooleanField(
        required=False,
        widget=forms.HiddenInput(attrs={"data-photo-remove-input": ""}),
    )

    class Meta:
        model = Holder
        fields = ("first_name", "last_name", "email", "contact_number", "ministry", "photo")
        labels = {"contact_number": "Phone"}
        widgets = {"contact_number": forms.TextInput(attrs={"type": "tel"})}

    def __init__(self, *args, ministries=(), **kwargs):
        super().__init__(*args, **kwargs)
        options = set(ministries) | {self.instance.ministry}
        self.fields["ministry"].choices = [(m, m) for m in sorted(options) if m]

    def clean_photo(self):
        return _validate_holder_photo(self.cleaned_data.get("photo"))


class HolderCreateForm(forms.ModelForm):
    ministry = forms.CharField(
        max_length=50,
        widget=forms.TextInput(attrs={
            "list": "ministry-options",
            "autocomplete": "organization",
        }),
    )
    photo = forms.ImageField(
        required=False,
        widget=forms.FileInput(
            attrs={
                "accept": "image/jpeg,image/png,image/webp",
                "class": "photo-picker__input-hidden",
                "data-photo-input": "",
            }
        ),
    )

    class Meta:
        model = Holder
        fields = ("first_name", "last_name", "email", "contact_number", "ministry", "photo")
        labels = {"contact_number": "Phone"}
        widgets = {"contact_number": forms.TextInput(attrs={"type": "tel"})}

    def clean_photo(self):
        return _validate_holder_photo(self.cleaned_data.get("photo"))

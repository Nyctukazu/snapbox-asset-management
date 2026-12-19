from pathlib import Path

from django import forms
from .models import Category, Location, validate_unit_number

MAX_ASSET_PHOTO_BYTES = 5 * 1024 * 1024
ALLOWED_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_PHOTO_FORMATS = {"JPEG", "PNG", "WEBP"}

CONDITIONS = [("", "Not set"), ("good", "Good"), ("fair", "Fair"), ("needs_repair", "Needs repair"), ("damaged", "Damaged")]
ASSET_STATUSES = [
    ("available", "Available"),
    ("stored", "Stored"),
    ("unusable", "Unusable"),
]

class CategoryCreateForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ("name", "description")
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "off"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }


def _validate_asset_photo(photo):
    if not photo:
        return None
    if getattr(photo, "size", 0) > MAX_ASSET_PHOTO_BYTES:
        raise forms.ValidationError("Photo must be 5 MB or smaller.")
    ext = Path(getattr(photo, "name", "") or "").suffix.lower()
    if ext not in ALLOWED_PHOTO_EXTENSIONS:
        raise forms.ValidationError("Upload a JPG, PNG, or WebP image.")
    img = getattr(photo, "image", None)
    img_format = (getattr(img, "format", "") or "").upper()
    if img_format not in ALLOWED_PHOTO_FORMATS:
        raise forms.ValidationError("Upload a valid JPG, PNG, or WebP image.")
    return photo


class AssetEditForm(forms.Form):
    name = forms.CharField(label="Name", max_length=100)
    model = forms.CharField(label="Model", max_length=50, required=False)
    category = forms.ChoiceField(label="Category")
    serial_number = forms.CharField(max_length=50, required=False)
    old_tag_number = forms.CharField(max_length=50, required=False)
    location = forms.ChoiceField(label="Location", required=False)
    metadata = forms.JSONField(required=False, widget=forms.HiddenInput, initial=dict)
    warranty_expiry = forms.DateField(required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type":"date"}))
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

    def __init__(self, *args, categories, locations=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = categories
        if locations is None:
            location_names = list(
                Location.objects.all()
                .order_by("location_name")
                .values_list("location_name", flat=True)
            )
        else:
            location_names = [
                str(loc).strip() for loc in locations if loc and str(loc).strip()
            ]
        location_choices = [("", "No location")] + [
            (name, name) for name in location_names
        ]
        current_location = (self.initial.get("location") or "").strip()
        if current_location and current_location not in dict(location_choices):
            location_choices.append((current_location, current_location))
        self.fields["location"].choices = location_choices

    def clean_photo(self):
        return _validate_asset_photo(self.cleaned_data.get("photo"))

    def clean_metadata(self):
        metadata = self.cleaned_data.get("metadata") or {}
        if not isinstance(metadata, dict):
            raise forms.ValidationError("Metadata must be a set of key-value pairs.")
        return metadata


class AssetCreateForm(AssetEditForm):
    name = forms.CharField(label="Name", max_length=100, required=False)
    unit_number = forms.CharField(label="Unit number", max_length=50, required=False)
    model = forms.CharField(label="Model", max_length=50, required=False)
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
    status = forms.ChoiceField(
        choices=ASSET_STATUSES,
        required=False,
        initial="stored",
        widget=forms.HiddenInput,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("remove_photo", None)
        self.fields["category"].choices = [("", "Add"), *self.fields["category"].choices]
        self.order_fields([
            "name", "category", "unit_number", "model",
            "serial_number", "location", "warranty_expiry", "photo",
            "metadata", "old_tag_number", "status",
        ])

    def clean_unit_number(self):
        cleaned = (self.cleaned_data.get("unit_number") or "").strip()
        if cleaned:
            validate_unit_number(cleaned)
        return cleaned

    def clean(self):
        cleaned_data = super().clean()
        name = (cleaned_data.get("name") or "").strip()
        model = (cleaned_data.get("model") or "").strip()
        if not name and model:
            cleaned_data["name"] = model
        elif not name:
            self.add_error("name", "Enter an asset name.")
        return cleaned_data

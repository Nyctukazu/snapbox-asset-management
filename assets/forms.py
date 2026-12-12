from django import forms
from .models import Category

CONDITIONS = [("", "Not set"), ("good", "Good"), ("fair", "Fair"), ("needs_repair", "Needs repair"), ("damaged", "Damaged")]
ASSET_STATUSES = [
    ("available", "Available"),
    ("stored", "Stored"),
    ("unusable", "Unusable"),
]

class AssetEditForm(forms.Form):
    model = forms.CharField(label="Name or model", max_length=50)
    category = forms.ChoiceField(label="Category")
    serial_number = forms.CharField(max_length=50, required=False)
    old_tag_number = forms.CharField(max_length=50, required=False)
    location = forms.CharField(max_length=100, required=False)
    condition = forms.ChoiceField(choices=CONDITIONS, required=False, widget=forms.RadioSelect)
    warranty_expiry = forms.DateField(required=False, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type":"date"}))

    def __init__(self, *args, categories, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].choices = categories
        current = self.initial.get("condition")
        if current and current not in dict(CONDITIONS):
            self.fields["condition"].choices = CONDITIONS + [(current, current.replace("_", " ").title())]


class AssetCreateForm(AssetEditForm):
    unit_number = forms.CharField(label="Asset ID", max_length=50)
    status = forms.ChoiceField(choices=ASSET_STATUSES, initial="available")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.order_fields([
            "unit_number", "model", "category", "status", "serial_number",
            "old_tag_number", "location", "condition", "warranty_expiry",
        ])

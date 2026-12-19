from django import forms
from assets.services import list_locations
from custody.models import Holder

CHECKIN_CONDITIONS = [
    ("good", "Good"),
    ("fair", "Fair"),
    ("needs_repair", "Needs repair (mark unusable)"),
    ("damaged", "Damaged (mark unusable)"),
]

ASSIGNMENT_TYPES = [
    ("standard", "Standard checkout"),
    ("event", "Event / ministry use"),
    ("long_term", "Long-term custody"),
]


class CheckoutForm(forms.Form):
    holder = forms.ModelChoiceField(
        queryset=Holder.objects.all(),
        label="Custodian",
        empty_label="Select a custodian",
    )
    assignment_type = forms.ChoiceField(
        choices=ASSIGNMENT_TYPES,
        initial="standard",
        label="Assignment type",
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Optional checkout notes"}),
    )


class CheckinForm(forms.Form):
    return_condition = forms.ChoiceField(
        choices=CHECKIN_CONDITIONS,
        initial="good",
        label="Return condition",
        widget=forms.RadioSelect,
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Optional return notes"}),
    )


VERIFY_CONDITIONS = [
    ("", "Keep current condition"),
    ("good", "Good"),
    ("fair", "Fair"),
]


class VerifyForm(forms.Form):
    condition = forms.ChoiceField(
        choices=VERIFY_CONDITIONS,
        required=False,
        label="Observed condition",
        widget=forms.RadioSelect,
    )
    location = forms.ChoiceField(
        required=False,
        label="Current location",
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Optional verification notes"}),
    )

    def __init__(self, *args, locations=None, **kwargs):
        super().__init__(*args, **kwargs)
        if locations is None:
            location_names = list_locations()
        else:
            location_names = [
                str(loc).strip() for loc in locations if loc and str(loc).strip()
            ]
        location_choices = [("", "Keep current location")] + [
            (name, name) for name in location_names
        ]
        current_location = (self.initial.get("location") or "").strip()
        if current_location and current_location not in dict(location_choices):
            location_choices.append((current_location, current_location))
        self.fields["location"].choices = location_choices


class ReportProblemForm(forms.Form):
    issue = forms.CharField(
        label="Describe the problem",
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "What is wrong with this asset?"}),
    )
    condition = forms.ChoiceField(
        choices=[
            ("needs_repair", "Needs repair (repairable — marked unusable until fixed)"),
            ("damaged", "Damaged (beyond repair — marked unusable, eligible to archive)"),
        ],
        initial="needs_repair",
        label="Updated condition",
        widget=forms.RadioSelect,
    )


class ReplaceLabelForm(forms.Form):
    label_code = forms.CharField(
        label="New QR label code",
        max_length=120,
        widget=forms.TextInput(
            attrs={
                "placeholder": "e.g. MNL-00005 or paste scanned QR payload",
                "autocomplete": "off",
            }
        ),
    )

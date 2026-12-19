from django import forms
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
    location = forms.CharField(
        max_length=100,
        required=False,
        label="Current location",
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Optional verification notes"}),
    )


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

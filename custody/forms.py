from django import forms
from .models import Holder

class HolderForm(forms.ModelForm):
    ministry = forms.ChoiceField()

    class Meta:
        model = Holder
        fields = ("first_name", "last_name", "email", "contact_number", "ministry")
        labels = {"contact_number": "Phone"}
        widgets = {"contact_number": forms.TextInput(attrs={"type": "tel"})}

    def __init__(self, *args, ministries=(), **kwargs):
        super().__init__(*args, **kwargs)
        options = set(ministries) | {self.instance.ministry}
        self.fields["ministry"].choices = [(m, m) for m in sorted(options) if m]


class HolderCreateForm(forms.ModelForm):
    ministry = forms.CharField(
        max_length=50,
        widget=forms.TextInput(attrs={
            "list": "ministry-options",
            "autocomplete": "organization",
        }),
    )

    class Meta:
        model = Holder
        fields = ("first_name", "last_name", "email", "contact_number", "ministry")
        labels = {"contact_number": "Phone"}
        widgets = {"contact_number": forms.TextInput(attrs={"type": "tel"})}

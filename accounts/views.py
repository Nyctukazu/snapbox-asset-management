from django.contrib.auth.views import LoginView
from django.urls import reverse_lazy
from django.views.generic import CreateView

from .forms import EmailLoginForm, RegisterForm


class SnapBoxLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailLoginForm
    redirect_authenticated_user = True
    # No get_success_url override: LOGIN_REDIRECT_URL in settings ("core:home")
    # handles the default and ?next= keeps working.

class SnapBoxRegisterView(CreateView):
    template_name = "accounts/register.html"
    form_class = RegisterForm
    success_url = reverse_lazy("accounts:login")
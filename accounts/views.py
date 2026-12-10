from django.shortcuts import render

# Create your views here.
from django.contrib.auth import authenticate, login
from django.contrib.auth.views import LoginView
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views.generic import TemplateView
from django.contrib.auth.forms import UserCreationForm  # or your custom form
from django.views.generic import CreateView

class SnapBoxLoginView(LoginView):
    template_name = "accounts/login.html"
    redirect_authenticated_user = True

    def get_success_url(self):
        return reverse_lazy("core:home") 
    
class SnapBoxRegisterView(CreateView):
    template_name = "accounts/register.html"
    form_class = UserCreationForm          
    success_url = reverse_lazy("accounts:login")  

    def form_valid(self, form):
        response = super().form_valid(form)
        return response 
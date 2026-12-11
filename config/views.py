from django.shortcuts import render
from django.contrib.auth.decorators import login_not_required

@login_not_required
def offline(request):
    return render(request, "offline.html")
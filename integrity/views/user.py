from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.shortcuts import render



@login_required
def activity(request):
    return render(request, "integrity/activity.html", {"active_nav": "activity"})
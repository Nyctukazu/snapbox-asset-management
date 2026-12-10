from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

# ---------------------------------------------------------------------------
# TODO: replace the placeholder data below with real queries.
# Keep this view as the *only* place that talks to other modules
# (assets, custody, integrity, operations) so those apps never import core.
# ---------------------------------------------------------------------------


@login_required
def inventory(request):

    context = {
        "active_nav": "inventory",
    }
    return render(request, "assets/inventory.html", context)
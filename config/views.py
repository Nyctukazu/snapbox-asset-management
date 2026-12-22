import hashlib
from pathlib import Path

from django.contrib.auth.decorators import login_not_required
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from pwa import app_settings as pwa_settings


def _etag_for(payload: bytes) -> str:
    return f'"{hashlib.sha256(payload).hexdigest()[:24]}"'


@login_not_required
def offline(request):
    return render(request, "offline.html")


@login_not_required
def manifest_json(request):
    """Serve /manifest.json without running template context processors or DB queries."""
    context = {
        name: getattr(pwa_settings, name)
        for name in dir(pwa_settings)
        if name.startswith("PWA_")
    }
    body = render_to_string("manifest.json", context).encode("utf-8")
    etag = _etag_for(body)
    if request.headers.get("If-None-Match") == etag:
        resp = HttpResponse(status=304)
        resp["ETag"] = etag
        resp["Cache-Control"] = "public, max-age=86400"
        return resp
    resp = HttpResponse(body, content_type="application/manifest+json; charset=utf-8")
    resp["ETag"] = etag
    resp["Cache-Control"] = "public, max-age=86400"
    return resp


@login_not_required
def service_worker_js(request):
    """Serve /serviceworker.js with ETag/304 support and standard no-cache revalidation."""
    sw_path = Path(pwa_settings.PWA_SERVICE_WORKER_PATH)
    body = sw_path.read_bytes()
    etag = _etag_for(body)
    if request.headers.get("If-None-Match") == etag:
        resp = HttpResponse(status=304)
        resp["ETag"] = etag
        resp["Cache-Control"] = "no-cache"
        resp["Service-Worker-Allowed"] = "/"
        return resp
    resp = HttpResponse(body, content_type="application/javascript; charset=utf-8")
    resp["ETag"] = etag
    resp["Cache-Control"] = "no-cache"
    resp["Service-Worker-Allowed"] = "/"
    return resp

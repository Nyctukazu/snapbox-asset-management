"""Presentation middleware for the asymmetric mobile/desktop companion shell.

Sets ``request.client_shell`` (``"mobile"`` or ``"desktop"``). This value only
selects lean vs. full templates/assets. Authorization stays in views/services.
"""

from django.utils.cache import patch_vary_headers

from core.shell import (
    SHELL_COOKIE_MAX_AGE,
    SHELL_PREF_COOKIE,
    VALID_SHELLS,
    detect_client_shell,
    requested_shell_override,
)


_READ_ONLY_POST_PATHS = frozenset(
    {
        "/operations/scanner/resolve/",
        "/notifications/seen/",
    }
)


class ClientShellMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.client_shell = detect_client_shell(request)
        override = requested_shell_override(request)

        response = self.get_response(request)

        if override in VALID_SHELLS:
            response.set_cookie(
                SHELL_PREF_COOKIE,
                override,
                max_age=SHELL_COOKIE_MAX_AGE,
                samesite="Lax",
                secure=request.is_secure(),
                httponly=False,
            )
        elif override == "auto":
            response.delete_cookie(SHELL_PREF_COOKIE, samesite="Lax")

        # Signal client-side read-fragment cache invalidation on confirmed state-changing writes.
        if (
            request.method in ("POST", "PUT", "PATCH", "DELETE")
            and 200 <= getattr(response, "status_code", 500) < 400
            and request.path not in _READ_ONLY_POST_PATHS
        ):
            response["X-SnapBox-Mutated"] = "1"
            if request.headers.get("HX-Request") == "true":
                existing_trigger = (response.get("HX-Trigger") or "").strip()
                if not existing_trigger:
                    response["HX-Trigger"] = "snapbox:data-mutated"
                elif (
                    not existing_trigger.startswith("{")
                    and "snapbox:data-mutated" not in existing_trigger
                ):
                    response["HX-Trigger"] = f"{existing_trigger}, snapbox:data-mutated"

        # Rendered HTML differs per shell and HTMX partial target, so caches must vary on them.
        patch_vary_headers(
            response,
            ("Cookie", "Sec-CH-UA-Mobile", "HX-Request", "HX-Target", "HX-History-Restore-Request"),
        )
        if "Accept-CH" not in response:
            response["Accept-CH"] = "Sec-CH-UA-Mobile"
        return response

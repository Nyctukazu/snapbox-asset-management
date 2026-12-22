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

        # Rendered HTML differs per shell, so caches must key on the hint inputs.
        patch_vary_headers(response, ("Cookie", "Sec-CH-UA-Mobile"))
        if "Accept-CH" not in response:
            response["Accept-CH"] = "Sec-CH-UA-Mobile"
        return response

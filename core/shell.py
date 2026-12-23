"""Client shell detection for SnapBox's asymmetric companion layout.

SnapBox ships ONE Django + HTMX PWA with two presentation shells:

* ``mobile``  – lean field companion (scanner, manual lookup, custody quick view,
  offline sync status, read-only admin alerts).
* ``desktop`` – full management + Admin Mode shell (master data, A4 label PDFs,
  reports, user/role/audit management).

SECURITY CONTRACT: the shell is a *presentation hint only*. It decides which
templates/scripts are rendered to keep the mobile payload small. It MUST NEVER be
used for authorization. RBAC, Admin Mode elevation, HMAC verification,
Idempotency-Key replay protection, OCC version checks, and hash-chained
ActivityLog writes are enforced server-side by the views/services regardless of
the shell value (a phone can always request desktop URLs and vice versa).

Resolution order:
1. Explicit user preference cookie (``sb_shell_pref``) set via ``?shell=mobile|desktop``.
2. Capability cookie (``sb_shell``) written by the inline <head> script from
   ``matchMedia("(hover: none) and (pointer: coarse)")`` – the same input-capability
   split used by the CSS (not viewport width).
3. ``Sec-CH-UA-Mobile`` client hint, then a conservative User-Agent heuristic.
4. Default: ``desktop`` (full shell; never hides management features by accident).
"""

import re

SHELL_MOBILE = "mobile"
SHELL_DESKTOP = "desktop"
VALID_SHELLS = (SHELL_MOBILE, SHELL_DESKTOP)

SHELL_COOKIE = "sb_shell"
SHELL_PREF_COOKIE = "sb_shell_pref"
SHELL_QUERY_PARAM = "shell"
SHELL_COOKIE_MAX_AGE = 60 * 60 * 24 * 365

_MOBILE_UA_RE = re.compile(
    r"(Android.+Mobile|iPhone|iPod|Windows Phone|IEMobile|BlackBerry|Opera Mini|Mobile Safari)",
    re.IGNORECASE,
)


def _clean(value):
    value = (value or "").strip().lower()
    return value if value in VALID_SHELLS else ""


def requested_shell_override(request) -> str:
    """Return an explicit ``?shell=`` override (or ``"auto"`` to clear), else ''."""
    raw = (request.GET.get(SHELL_QUERY_PARAM) or "").strip().lower()
    if raw == "auto":
        return "auto"
    return _clean(raw)


def detect_client_shell(request) -> str:
    """Resolve the presentation shell. Never use the result for authorization."""
    override = requested_shell_override(request)
    if override in VALID_SHELLS:
        return override

    if override != "auto":
        pref = _clean(request.COOKIES.get(SHELL_PREF_COOKIE))
        if pref:
            return pref

    # Authoritative browser client hint takes precedence over the cached cookie so
    # switching devices or emulation updates cleanly (Safari/Firefox fall through to cookie).
    ch_mobile = (request.headers.get("Sec-CH-UA-Mobile") or "").strip()
    if ch_mobile == "?1":
        return SHELL_MOBILE
    if ch_mobile == "?0":
        return SHELL_DESKTOP

    capability = _clean(request.COOKIES.get(SHELL_COOKIE))
    if capability:
        return capability

    if _MOBILE_UA_RE.search(request.headers.get("User-Agent") or ""):
        return SHELL_MOBILE

    return SHELL_DESKTOP


def is_mobile_shell(request) -> bool:
    """Presentation-only helper. Do NOT gate permissions on this value."""
    return getattr(request, "client_shell", None) == SHELL_MOBILE


def is_native_mobile_device(request) -> bool:
    """True when the client's own hints/capability indicate a mobile/touch device,
    ignoring any temporary ``sb_shell_pref`` override."""
    ch_mobile = (request.headers.get("Sec-CH-UA-Mobile") or "").strip()
    if ch_mobile == "?1":
        return True
    if ch_mobile == "?0":
        return False
    capability = _clean(request.COOKIES.get(SHELL_COOKIE))
    if capability:
        return capability == SHELL_MOBILE
    return bool(_MOBILE_UA_RE.search(request.headers.get("User-Agent") or ""))


def is_htmx_page_swap(request) -> bool:
    """True when an HTMX request targets the persistent mobile shell's
    ``#sb-page-content`` container (direct tab swap or history restore)."""
    if request.headers.get("HX-Request") != "true":
        return False
    if request.headers.get("HX-Target") == "sb-page-content":
        return True
    return (
        request.headers.get("HX-History-Restore-Request") == "true"
        and is_mobile_shell(request)
    )

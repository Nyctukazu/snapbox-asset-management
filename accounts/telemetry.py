import hashlib
import ipaddress

from .rate_limit import get_client_ip


def _mask_network_prefix(ip_str: str) -> str:
    if not ip_str or ip_str == "unknown":
        return "unknown"
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return "unknown"
    if isinstance(addr, ipaddress.IPv4Address):
        return str(ipaddress.ip_network(f"{addr}/24", strict=False))
    return str(ipaddress.ip_network(f"{addr}/48", strict=False))


def _parse_browser(ua: str) -> str:
    if not ua:
        return "Other"
    if "Edg/" in ua or "Edge/" in ua:
        return "Edge"
    if "Chrome/" in ua and "Chromium" not in ua:
        return "Chrome"
    if "Firefox/" in ua:
        return "Firefox"
    if "Safari/" in ua and "Chrome/" not in ua:
        return "Safari"
    return "Other"


def _parse_platform(ua: str) -> str:
    if not ua:
        return "Other"
    low = ua.lower()
    if "iphone" in low or "ipad" in low or "ipod" in low:
        return "iOS"
    if "android" in low:
        return "Android"
    if "windows" in low:
        return "Windows"
    if "mac os x" in low or "macintosh" in low:
        return "macOS"
    if "linux" in low:
        return "Linux"
    return "Other"


def _parse_device_type(ua: str) -> str:
    if not ua:
        return "desktop"
    low = ua.lower()
    if "ipad" in low or "tablet" in low:
        return "tablet"
    if "mobile" in low or "iphone" in low or "android" in low:
        return "mobile"
    return "desktop"


def collect_request_telemetry(request, *, trusted_device=None) -> dict:
    """Extract non-blocking device/browser/network telemetry for audit logs."""
    if request is None:
        return {}
    ip = get_client_ip(request)
    raw_ua = (request.META.get("HTTP_USER_AGENT") or "")[:160]
    data = {
        "ip_hash": hashlib.sha256((ip or "unknown").encode("utf-8")).hexdigest()[:16],
        "network_prefix": _mask_network_prefix(ip),
        "user_agent": raw_ua,
        "ua_hash": hashlib.sha256(raw_ua.encode("utf-8")).hexdigest()[:16] if raw_ua else "",
        "browser": _parse_browser(raw_ua),
        "device_type": _parse_device_type(raw_ua),
        "platform": _parse_platform(raw_ua),
    }
    if trusted_device is not None:
        data["trusted_device"] = bool(trusted_device)
    return data

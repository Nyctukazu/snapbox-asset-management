# core/menu.py
from django.urls import reverse, NoReverseMatch

SECTIONS = [
    {"title": "Account", "items": [
        {"slug": "profile",       "icon": "user",     "title": "Manage Profile",     "desc": "View and edit your name, photo and contact details", "url": "accounts:profile"},
        {"slug": "security",      "icon": "password", "title": "Password & Security", "desc": "Change your password and review sessions and login alerts", "url": "accounts:security"},
        {"slug": "notifications", "icon": "bell",     "title": "Notifications",       "desc": "Choose which alerts and reminders you receive", "url": "accounts:notifications"},
    ]},
    {"title": "Support", "items": [
        {"slug": "about",   "icon": "about",   "title": "About Us",       "desc": "Learn what SnapBox does and how to contact us", "url": "core:about"},
        {"slug": "privacy", "icon": "privacy", "title": "Privacy Policy", "desc": "See what we collect and how your data is used", "url": "core:privacy"},
        {"slug": "help",    "icon": "help",    "title": "Help Center",    "desc": "Find answers or contact support", "url": "core:help"},
    ]},
]

def _resolve(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return "#"          # same fallback behavior as before

def menu_sections(request):
    return {"menu_sections": [
        {"title": s["title"],
         "items": [{**i, "href": _resolve(i["url"])} for i in s["items"]]}
        for s in SECTIONS
    ]}
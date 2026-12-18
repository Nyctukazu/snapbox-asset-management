# core/menu.py
from django.urls import reverse, NoReverseMatch

SECTIONS = [
    {"title": "Account", "items": [
        {"icon": "user",     "title": "Manage Profile",     "desc": "View and edit your name, photo and contact details", "url": "accounts:profile"},
        {"icon": "password", "title": "Password & Security", "desc": "Change your password and review sessions and login alerts", "url": "accounts:security"},
        {"icon": "bell",     "title": "Notifications",       "desc": "Choose which alerts and reminders you receive", "url": "accounts:notifications"},
    ]},
    {"title": "Work tools", "items": [
        {"icon": "edit",       "title": "Manage Labels",     "desc": "Browse, filter and export QR labels as a printable PDF", "url": "assets:labels"},
        {"icon": "export",     "title": "Export Reports",    "desc": "Download dashboard data or asset information as Excel", "url": "reports:index"},
        {"icon": "location",   "title": "Manage Locations",  "desc": "Browse rooms and storage areas across inventory", "url": "locations:list"},
        {"icon": "categories", "title": "Manage Categories", "desc": "Add, edit or organize asset categories", "url": "categories:list"},
    ]},
    {"title": "Support", "items": [
        {"icon": "about",   "title": "About Us",       "desc": "Learn what SnapBox does and how to contact us", "url": "core:about"},
        {"icon": "privacy", "title": "Privacy Policy", "desc": "See what we collect and how your data is used", "url": "core:privacy"},
        {"icon": "help",    "title": "Help Center",    "desc": "Find answers or contact support", "url": "core:help"},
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
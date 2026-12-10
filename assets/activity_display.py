from datetime import date
from integrity.models import ActivityLog

PAGE_SIZE = 6
ACTIONS = {
    'custody.checkout': ('Checked out', '⇄'),
    'custody.checkin': ('Returned', '↪'),
    'asset.update': ('Edited asset details', '✎'),
    'asset.verify': ('Verified in place', '✓'),
    'asset.register': ('Registered', '+'),
    'asset.move': ('Moved asset', '↔'),
}


def activity_context(request, asset, db_asset):
    try:
        page = min(1000, max(1, int(request.GET.get('activity_page', '1'))))
    except (ValueError, TypeError):
        page = 1
    limit = page * PAGE_SIZE
    if db_asset is None:
        rows = []
        if asset['code'] == 'DEMO-01-01':
            holder = asset.get('current', {}).get('holder', {}).get('name', 'Custodian')
            examples = [
                (11, 12, f'Checked out to {holder}', '⇄'),
                (10, 28, 'Verified in place', '✓'),
                (10, 21, 'Edited details (location)', '✎'),
                (10, 20, 'Returned', '↪'),
                (10, 4, 'Moved to Storage Closet A', '↔'),
                (9, 15, 'Verified in place', '✓'),
                (9, 1, 'Edited asset details', '✎'),
                (8, 1, 'Registered', '+'),
            ]
            rows = [dict(title=title, icon=icon, when=date(2026, m, d), actor='Sample staff') for m,d,title,icon in examples]
        total = len(rows)
        rows = rows[:limit]
    else:
        qs = ActivityLog.objects.filter(entity='asset', entity_id=db_asset.pk).select_related('user').order_by('-logged_at', '-pk')
        total = qs.count()
        rows = []
        for entry in qs[:limit]:
            title, icon = ACTIONS.get(entry.action, (entry.action.replace('.', ' ').replace('_', ' ').capitalize(), '•'))
            actor = (entry.user.get_full_name() or str(entry.user)) if entry.user_id else f'Holder #{entry.holder_id}'
            rows.append(dict(title=title, icon=icon, when=entry.logged_at, actor=actor))
    return dict(activity_rows=rows, activity_total=total, activity_shown=len(rows), activity_next_page=page+1 if len(rows)<total and page<1000 else None)

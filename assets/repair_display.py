from datetime import date


def repair_context(asset, db_asset=None):
    if db_asset is None:
        if asset['code'] != 'DEMO-01-01':
            return {'repairs': [], 'condition_history': []}
        return {'repairs': [
            dict(issue='Battery drains quickly', reported_at=date(2026,11,14), reporter='Sample reporter', repaired_at=None),
            dict(issue='Damaged camera strap', reported_at=date(2026,10,2), reporter='Sample reporter', repaired_at=date(2026,10,9)),
        ], 'condition_history': []}
    repairs = [dict(issue=r.issue, reported_at=r.reported_at, reporter=(' '.join(filter(None, [r.logged_by.first_name, r.logged_by.last_name])) or str(r.logged_by)), repaired_at=r.repaired_at) for r in db_asset.repair_logs.select_related('logged_by').order_by('-reported_at')]
    repairs.sort(key=lambda r: r["repaired_at"] is not None)
    history = [dict(condition=(a.return_condition or '').replace('_',' ').title(), recorded_at=a.returned_at, reason='After return') for a in db_asset.assignments.filter(returned_at__isnull=False).exclude(return_condition__isnull=True).exclude(return_condition='').order_by('-returned_at')]
    return {'repairs': repairs, 'condition_history': history}

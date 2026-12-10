"""The only integrity function other apps should import.

    from integrity.services import log_activity

Call it inside the same transaction as the change it describes, so that if the
change rolls back, the log entry rolls back with it:

    with transaction.atomic():
        asset.save()
        log_activity(user=request.user, role=acting_role,
                     action='asset.update', entity='asset', entity_id=asset.pk,
                     details={'fields': ['location']})
"""

from .models import ActivityLog


def log_activity(*, action, entity, entity_id, user=None, role=None,
                 holder_id=None, details=None):
    """Append an entry to the hash-chained activity log.

    - Registered users: pass user and the role that authorised the action.
    - Holders (no account): pass holder_id; leave user and role as None.
    - details must hold JSON-safe values (strings, numbers, booleans).
    """
    return ActivityLog.record(
        action=action, entity=entity, entity_id=entity_id,
        user=user, role=role, holder_id=holder_id, details=details,
    )

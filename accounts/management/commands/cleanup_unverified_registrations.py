from django.core.management.base import BaseCommand

from accounts.verification import cleanup_expired_unverified_registrations


class Command(BaseCommand):
    help = "Delete or anonymize expired unverified pending registrations and stale OTP tokens."

    def add_arguments(self, parser):
        parser.add_argument(
            "--hours",
            type=int,
            default=24,
            help="Age threshold in hours for expired unverified registrations (default: 24).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be cleaned up without modifying the database.",
        )

    def handle(self, *args, **options):
        hours = max(1, options["hours"])
        dry_run = options["dry_run"]
        summary = cleanup_expired_unverified_registrations(
            max_age_hours=hours,
            dry_run=dry_run,
        )
        prefix = "[DRY RUN] " if dry_run else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"{prefix}Cleanup complete (>{hours}h): "
                f"deleted={summary['deleted']}, "
                f"anonymized={summary['anonymized']}, "
                f"tokens_purged={summary['tokens_purged']}."
            )
        )

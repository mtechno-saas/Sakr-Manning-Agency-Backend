"""Give a position its canonical code, and rewrite the codes it issued.

The bug
-------
A position whose ``Rank`` row carries a code that is not the canonical one
hands out codes with the wrong prefix, and the codes it issued earlier
keep that wrong prefix forever -- they are stored on the assignment.

The Wiper position is the live example: its ``Rank`` row carried the
hand-typed code ``ER5-0001`` instead of the canonical ``ER-5.000``, so the
codes read ``ER5-0001.015``; the people coded while the position was
still ``SYNC-068`` still read ``SYNC-068.006``.

The fix
-------
The position gets its canonical code, and every assignment of that
position is rewritten with the new prefix -- the person keeps the number
they were given.

Usage
-----
    python manage.py repair_rank_code                              # dry run, the Wiper
    python manage.py repair_rank_code --apply                      # do it
    python manage.py repair_rank_code --name "Assistant Mechanic" --code ER-5.001

Options
-------
--apply       actually change the rows (default: dry run)
--name        the position (the Rank name), default: Wiper
--code        the canonical code of that position, default: ER-5.000
"""

from django.core.management.base import BaseCommand

from api.rank_sync import repair_rank_code


class Command(BaseCommand):
    help = "Give a position its canonical code and rewrite the codes it issued."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually change the rows (default: dry run).",
        )
        parser.add_argument(
            "--name",
            default="Wiper",
            help="The position (the Rank name). Default: Wiper.",
        )
        parser.add_argument(
            "--code",
            default="ER-5.000",
            help="The canonical code of that position. Default: ER-5.000.",
        )

    def handle(self, *args, **options):
        report = repair_rank_code(
            options["name"], options["code"], dry_run=not options["apply"],
        )

        if report["clash"]:
            self.stdout.write(self.style.ERROR(
                f"Refusing to write: {report['clash']}"
            ))
            return

        self.stdout.write(
            f"Position: {report['rank_name']} "
            f"({report['old_code']} -> {report['new_code']})"
        )
        self.stdout.write(f"Rows to rewrite: {report['rows_changed']}")

        for change in report["changes"]:
            self.stdout.write(
                f"  ur#{change['user_rank_id']:<6} user#{change['user_id']:<6} "
                f"{change['old_code'] or '(none)':<14} -> {change['new_code']:<14} "
                f"{change['name'][:40]}"
            )

        if not options["apply"]:
            self.stdout.write(self.style.WARNING(
                "Dry run - nothing changed. Re-run with --apply to write the codes."
            ))
            return

        self.stdout.write(self.style.SUCCESS(
            f"Rewrote {report['rows_changed']} rank assignments."
        ))

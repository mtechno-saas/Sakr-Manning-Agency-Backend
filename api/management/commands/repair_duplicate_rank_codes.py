"""Give every rank assignment a code of its own.

The bug
-------
``UserRank.save()`` issued the next code like this::

    prefix = self.rank.code.split(".")[0]                     # "DR-2"
    last_ur = (UserRank.objects
               .filter(rank__code__startswith=prefix)        # "DR-2" also matches
               .order_by("-assigned_code")                    #   "DR-20" ... "DR-29"
               .first())
    next_code = f"{prefix}.{int(last_ur.assigned_code.split('.')[-1]) + 1:03d}"

Two things went wrong at once:

  1. ``startswith`` is a *raw string* prefix. The prefix of ``DR-2.000`` is
     ``DR-2``, which is also the beginning of ``DR-20.000`` ...
     ``DR-29.000`` -- so the lookup mixed two different positions together.
  2. ``order_by("-assigned_code")`` sorts the codes as **text**, so the
     winner was the biggest *string*, not the biggest number of the rank
     being issued.

The number that came back therefore belonged to somebody else's position
("DR-28.002"), and the same code was handed out again and again: 37
seafarers ended up with ``DR-2.002``, 4 with ``DR-3.003``.

The model now counts per rank and compares the numbers as numbers, so the
next person for a position gets the next number of that position
(``DO-6.001``, ``DO-6.002``, ...).  This command fixes the rows that were
written before the fix.

Usage
-----
    python manage.py repair_duplicate_rank_codes             # dry run
    python manage.py repair_duplicate_rank_codes --apply     # do it
    python manage.py repair_duplicate_rank_codes --apply --dense

Options
-------
--apply           actually change the rows (default: dry run)
--dense           renumber every position from 1 in the order the
                  assignments were created, so the codes of a position
                  read 001, 002, 003 ... with no gaps.  This rewrites
                  codes that are already in use.  Without it only the
                  rows that shared a code are renumbered, and the codes
                  that are already unique are left alone.
"""

from django.core.management.base import BaseCommand

from api.rank_sync import repair_duplicate_rank_codes


class Command(BaseCommand):
    help = "Give every rank assignment a code of its own (no duplicates)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually change the rows (default: dry run).",
        )
        parser.add_argument(
            "--dense",
            action="store_true",
            help=(
                "Renumber every position from 1 (no gaps). This rewrites "
                "codes that are already in use."
            ),
        )
        parser.add_argument(
            "--rank-code",
            default=None,
            help="Only report this rank (e.g. DR-2.000).",
        )

    def handle(self, *args, **options):
        report = repair_duplicate_rank_codes(
            dry_run=not options["apply"],
            dense=options["dense"],
            only_rank_code=options["rank_code"],
        )

        self.stdout.write(
            f"Positions with assignments: {report['ranks_scanned']}"
        )
        self.stdout.write(
            f"Rows to renumber: {report['rows_changed']}"
        )

        for row in report["by_rank"]:
            if row["duplicates"] or row["renumbered"]:
                self.stdout.write(
                    f"  {row['rank_code']:<12} {row['rank_name'][:34]:<34} "
                    f"total={row['total']:<5} duplicates={row['duplicates']:<4} "
                    f"renumbered={row['renumbered']}"
                )

        changes = report["changes"]
        if changes:
            self.stdout.write("")
            self.stdout.write("Changes:")
            for change in changes:
                self.stdout.write(
                    f"  ur#{change['user_rank_id']:<6} user#{change['user_id']:<6} "
                    f"{change['rank_code']:<12} "
                    f"{change['old_code'] or '(none)':<12} -> {change['new_code']:<12} "
                    f"{change['name'][:40]}"
                )

        if not options["apply"]:
            self.stdout.write(self.style.WARNING(
                "Dry run - nothing changed. Re-run with --apply to write the codes."
            ))
            return

        self.stdout.write(self.style.SUCCESS(
            f"Renumbered {report['rows_changed']} rank assignments."
        ))

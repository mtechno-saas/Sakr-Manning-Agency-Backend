"""Give every rank assignment a code of its own, then forbid duplicates.

The historical numbering looked for the highest code with
``rank__code__startswith=prefix``.  The prefix of ``DR-2.000`` is ``DR-2``,
and ``DR-2`` is also the beginning of ``DR-20.000`` ... ``DR-29.000``, so
the lookup mixed two different positions together, took the highest number
of the *wrong* position and handed the same code out again and again
(37 seafarers ended up with ``DR-2.002``).

The data repair runs first, so the constraint can be added safely.
"""

from django.db import migrations, models


def repair_duplicate_rank_codes(apps, schema_editor):
    from api.rank_sync import repair_duplicate_rank_codes as repair

    repair(dry_run=False, dense=False)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0077_users_granted_permissions"),
    ]

    operations = [
        migrations.RunPython(
            repair_duplicate_rank_codes,
            migrations.RunPython.noop,
        ),
        migrations.AddConstraint(
            model_name="userrank",
            constraint=models.UniqueConstraint(
                fields=("rank", "assigned_code"),
                name="unique_assigned_code_per_rank",
            ),
        ),
    ]

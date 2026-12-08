"""Give the Wiper position its canonical code, and rewrite the codes it issued.

The problem
-----------
The ``Rank`` row of the Wiper position carried the code ``ER5-0001`` -- a
hand-typed typo for the canonical ``ER-5.000`` (the code has no dot, so
``UserRank.code_prefix()`` returned the whole string and every code the
position handed out read ``ER5-0001.015``).

The codes the position issued **earlier** keep the prefix they were issued
under, because they are stored on the assignment: the people who were
coded while the position was still ``SYNC-068`` still read
``SYNC-068.006``.  So the same position showed three different prefixes.

The fix
-------
The position gets its canonical code ``ER-5.000`` and every assignment of
that position is rewritten with the new prefix, keeping the number the
person was given (``SYNC-068.006`` -> ``ER-5.006``,
``ER5-0001.015`` -> ``ER-5.015``).

This runs after 0078, so the unique constraint is already in place; the
rewrite is done in two phases, so no row ever holds a code that another
row of the same position holds.

See ``api/rank_sync.py`` (``repair_rank_code``) and
``docs/wiper-rank-code.md``.
"""

from django.db import migrations


def fix_wiper_rank_code(apps, schema_editor):
    from api.rank_sync import repair_rank_code

    repair_rank_code('Wiper', 'ER-5.000', dry_run=False)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0078_userrank_unique_assigned_code"),
    ]

    operations = [
        migrations.RunPython(
            fix_wiper_rank_code,
            migrations.RunPython.noop,
        ),
    ]

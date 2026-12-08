"""
Keeping a POSITION and its RANK CODE in step.

The problem
-----------
A person has a POSITION (what they apply for / hold) and a RANK CODE (the
coded identifier issued for that position). In the database those two live
in different places:

  * ``Users.application_for_position`` -- the position on the profile, as a
    free-text string (the canonical name of a ``Rank``).
  * ``CVSubmission.position`` -- the position of one application, a FK to
    ``Rank``.
  * ``UserRank`` -- the rank *assignments*: one row per (person, rank) pair,
    each carrying the ``assigned_code`` that was issued for it.

Nothing kept them in step. Every read path picked the NEWEST ``UserRank``
row ("last write wins"), so:

  * an admin who changed an application's position from Master to Baker
    kept seeing the OLD position's code whenever the applicant held more
    than one rank -- the code on screen belonged to a rank that was not the
    one in the POSITION column;
  * and changing the position back again changed nothing visible, because
    the newest row never moved.

What this module does
---------------------
One rule, used by every read and write path:

    **the rank shown is the rank of the position shown.**

  * :func:`rank_for_name`       -- resolve a position name to its ``Rank``
  * :func:`assignment_for`      -- the ``UserRank`` a person holds for a rank
  * :func:`ensure_assignment`   -- make sure such an assignment exists
  * :func:`coded_entries`       -- the coded-rank entry to display
  * :func:`ordered_assignments` -- the assignments, the relevant one first

Nothing here deletes a rank assignment: a person who was a Master and is now
a Baker legitimately holds both codes. Only the *display* follows the
position. The one write this module performs is :func:`ensure_assignment`,
which adds an assignment when the person does not hold the new position yet
-- that is what makes "change the position -> the rank code changes" true
for somebody who did not already hold that rank.
"""

from __future__ import annotations

import logging

from django.db import IntegrityError, transaction

logger = logging.getLogger(__name__)


def rank_for_name(name):
    """Return the ``Rank`` row for a position name, or ``None``.

    Resolution order:

      1. an existing rank whose name matches exactly (case-insensitive)
      2. the canonical ``RANKS`` table (code + name) -- the source of truth
         for the position names the system issues
      3. a loose "contains" match against that table

    Never creates a row: this is called while serialising, and a GET must
    not write. A position the system does not know is simply unknown, and
    the caller falls back to the person's existing assignment.
    """
    from api.models import RANKS, Rank

    if not name:
        return None
    name = str(name).strip()
    if not name:
        return None

    rank = Rank.objects.filter(name__iexact=name).first()
    if rank is not None:
        return rank

    low = name.lower()
    for code, rank_name in RANKS:
        if str(rank_name).lower().strip() == low:
            return Rank.objects.filter(code=code).first()
    for code, rank_name in RANKS:
        rank_name = str(rank_name).lower()
        if low in rank_name or rank_name in low:
            return Rank.objects.filter(code=code).first()
    return None


def assignment_for(user, rank):
    """The ``UserRank`` a person holds for a given rank (newest wins).

    ``rank`` may be a ``Rank`` instance or a rank id.

    The assignments are read through the related manager, so a queryset
    that prefetched them (the user list does) costs no extra query.
    """
    if user is None or rank is None:
        return None
    rank_id = getattr(rank, 'id', rank)
    try:
        best = None
        for user_rank in user.user_ranks.all():
            if user_rank.rank_id != rank_id:
                continue
            if best is None or user_rank.id > best.id:
                best = user_rank
        return best
    except (ValueError, TypeError):
        return None


def ensure_assignment(user, rank):
    """Make sure the person holds an assignment for this rank.

    An existing assignment is reused, so saving the same position twice
    never issues a second code. When there is none, one is created -- that
    is what makes "change the position -> the rank code changes" true for
    somebody who did not hold the new rank yet.

    Never raises: a failure to issue a code must not fail the save that
    triggered it.
    """
    if user is None or rank is None:
        return None

    existing = assignment_for(user, rank)
    if existing is not None:
        return existing

    from api.models import UserRank

    try:
        return UserRank.objects.create(user=user, rank=rank)
    except IntegrityError:
        # Somebody else was given the same code in the same instant. Take
        # the next free one instead of failing.
        for _ in range(3):
            code = safe_assigned_code(rank)
            if not code:
                return None
            try:
                # A savepoint, so that the failed attempt does not poison
                # the surrounding transaction.
                with transaction.atomic():
                    return UserRank.objects.create(
                        user=user, rank=rank, assigned_code=code,
                    )
            except IntegrityError:
                continue
        logger.exception(
            "rank_sync: could not issue a free rank code for rank %s (user %s)",
            getattr(rank, 'code', rank), getattr(user, 'id', None),
        )
        return None
    except Exception:
        # The model's own auto-numbering failed (for example a pre-existing
        # row whose assigned_code is not numeric). Retry with an explicit
        # code so the person still ends up with an assignment.
        logger.exception(
            "rank_sync: auto-numbering failed for rank %s (user %s)",
            getattr(rank, 'code', rank), getattr(user, 'id', None),
        )
        code = safe_assigned_code(rank)
        if not code:
            return None
        try:
            return UserRank.objects.create(user=user, rank=rank, assigned_code=code)
        except Exception:
            logger.exception(
                "rank_sync: could not create the rank assignment for user %s",
                getattr(user, 'id', None),
            )
            return None


def safe_assigned_code(rank):
    """A collision-free assigned code for a rank.

    Used only as a fallback when the model's own numbering fails. The
    number is the highest one actually in use **for that rank** -- not
    for every rank whose code starts with the same characters -- so it
    cannot collide with an existing code.
    """
    from api.models import UserRank

    code = UserRank.next_assigned_code(rank)
    if code:
        return code

    prefix = str(getattr(rank, 'code', '') or 'RANK').split('.')[0]
    return f"{prefix}.001"


def rank_for_user_position(user, position_name):
    """The ``Rank`` of a person's position.

    Prefers an assignment the person already holds whose rank name matches
    the position -- that is free, the assignments are usually prefetched --
    and falls back to the canonical position table.
    """
    if user is None or not position_name:
        return None
    wanted = str(position_name).strip().lower()
    if wanted:
        for user_rank in user.user_ranks.all():
            rank = user_rank.rank
            if rank is not None and str(rank.name or '').strip().lower() == wanted:
                return rank
    return rank_for_name(position_name)


def coded_entries(user, rank=None):
    """The coded-rank entry to display for a person, in the context of ``rank``.

    Returns a list with at most one entry -- the shape the dashboard
    expects::

        [{"assigned_code": "DR-32.001", "rank_code": "DR-32.000",
          "rank_name": "Baker"}]

    The rules:

      1. the person's assignment for ``rank`` wins (the position's own code)
      2. if the position is known but not assigned, the rank's own code is
         returned with no assigned code -- the display still follows the
         position
      3. otherwise the person's newest assignment is used
    """
    if user is None:
        return []

    rows = _assignments(user)

    if rank is not None:
        for user_rank in rows:
            if user_rank.rank_id == rank.id:
                return [_entry(
                    user_rank.assigned_code,
                    user_rank.rank.code,
                    user_rank.rank.name,
                )]
        return [{
            'assigned_code': None,
            'rank_code': getattr(rank, 'code', None),
            'rank_name': getattr(rank, 'name', None),
        }]

    if not rows:
        return []
    latest = rows[0]
    return [_entry(latest.assigned_code, latest.rank.code, latest.rank.name)]


def ordered_assignments(user, rank=None):
    """The person's rank assignments, the one for ``rank`` first.

    The dashboard reads ``ranks[0]`` for its Rank and Assigned Code
    columns, so the assignment that matches the position has to come
    first. The sort is stable, so the remaining assignments keep their
    newest-first order.
    """
    rows = _assignments(user)
    if rank is not None:
        rows.sort(key=lambda user_rank: user_rank.rank_id != rank.id)
    return rows


def _assignments(user):
    """The person's assignments, newest first."""
    rows = list(user.user_ranks.all())
    rows.sort(key=lambda user_rank: user_rank.id, reverse=True)
    return rows


def _entry(assigned_code, rank_code, rank_name):
    return {
        'assigned_code': assigned_code,
        'rank_code': rank_code,
        'rank_name': rank_name,
    }


# ── the repair ────────────────────────────────────────────────────────────

def plan_code_repairs(prefix, rows, dense=False):
    """Work out the new code of every assignment of one position.

    ``rows`` is a list of ``(pk, assigned_code)`` pairs in the order the
    assignments were created.  The result is a list of
    ``(pk, old_code, new_code)`` for the rows whose code has to change.

    Two policies:

    ``dense=False`` (the default)
        The **smallest** change: a code that exactly one person holds is
        left alone, and only the rows that shared a code are given a new
        one, continuing after the highest number already in use.

    ``dense=True``
        The position is renumbered from 1 in the order the assignments
        were created, so its codes read ``DR-2.001``, ``DR-2.002`` ...
        with no gaps.  This rewrites codes that are already in use.
    """
    import collections

    holders = collections.OrderedDict()
    for pk, code in rows:
        holders.setdefault(code or '', []).append((pk, code))

    duplicates = sum(len(group) - 1 for code, group in holders.items() if code)

    if dense:
        plan = []
        for number, (pk, code) in enumerate(rows, start=1):
            plan.append((pk, code or '', f"{prefix}.{number:03d}"))
        return plan, duplicates

    used = set(code for code in holders if code)
    highest = 0
    for code in used:
        number = _code_number(code)
        if number is not None:
            highest = max(highest, number)

    plan = []
    for code, group in holders.items():
        for index, (pk, old) in enumerate(group):
            if code and index == 0:
                # the first holder of the code keeps it
                continue
            highest += 1
            while True:
                candidate = f"{prefix}.{highest:03d}"
                if candidate not in used:
                    break
                highest += 1
            used.add(candidate)
            plan.append((pk, old or '', candidate))
    return plan, duplicates


def _code_number(assigned_code):
    """The number part of an assigned code, or ``None``."""
    try:
        return int(str(assigned_code).split(".")[-1])
    except (TypeError, ValueError):
        return None


def repair_duplicate_rank_codes(dry_run=True, dense=False, only_rank_code=None):
    """Give every rank assignment a code of its own.

    The historical numbering handed the same code to several people (37
    seafarers held ``DR-2.002``).  This walks the assignments position by
    position and gives every row a code that nobody else holds.

    See :func:`plan_code_repairs` for the two policies.

    ``only_rank_code`` limits the work to one position (e.g. ``DR-2.000``).

    Returns a report::

        {
            "ranks_scanned": int,
            "rows_changed": int,
            "changes": [{"user_rank_id", "user_id", "name", "rank_code",
                         "rank_name", "old_code", "new_code"}, ...],
            "by_rank": [{"rank_code", "rank_name", "total", "duplicates",
                         "renumbered"}, ...],
        }
    """
    from api.models import Rank, UserRank

    changes = []
    by_rank = []

    ranks = Rank.objects.filter(userrank__isnull=False).distinct().order_by('code')
    if only_rank_code:
        wanted = str(only_rank_code).strip().upper()
        ranks = ranks.filter(code__iexact=wanted)

    for rank in ranks:
        rows = list(UserRank.objects.filter(rank=rank).order_by('id'))
        if not rows:
            continue

        prefix = UserRank.code_prefix(rank)
        plan, duplicates = plan_code_repairs(
            prefix,
            [(row.id, row.assigned_code) for row in rows],
            dense=dense,
        )
        by_pk = {row.id: row for row in rows}

        renumbered = 0
        for pk, old, new in plan:
            row = by_pk[pk]
            if row.assigned_code == new:
                continue
            renumbered += 1
            changes.append({
                'user_rank_id': row.id,
                'user_id': row.user_id,
                'name': (row.user.full_name if row.user_id else '') or '',
                'rank_code': rank.code,
                'rank_name': rank.name,
                'old_code': old,
                'new_code': new,
            })

        if not dry_run and renumbered:
            if dense:
                # Two phases, so that no row ever holds a code that another
                # row of the same position still holds.
                for pk, _old, _new in plan:
                    UserRank.objects.filter(pk=pk).update(
                        assigned_code=f"{prefix}.T{pk:06d}"
                    )
            for pk, _old, new in plan:
                UserRank.objects.filter(pk=pk).update(assigned_code=new)

        by_rank.append({
            'rank_code': rank.code,
            'rank_name': rank.name,
            'total': len(rows),
            'duplicates': duplicates,
            'renumbered': renumbered,
        })

    return {
        'ranks_scanned': len(by_rank),
        'rows_changed': len(changes),
        'changes': changes,
        'by_rank': by_rank,
    }


# ── the code repair of one position ───────────────────────────────────────

def plan_prefix_rewrite(prefix, rows):
    """Work out the new code of every assignment of one position.

    ``rows`` is a list of ``(pk, assigned_code)`` pairs in the order the
    assignments were created.  The result is a list of
    ``(pk, old_code, new_code)``.

    Every code gets the NEW prefix and keeps the number the person was
    given -- that is the point of the repair: the position issued its
    codes under a wrong prefix, and the codes it issued earlier keep that
    prefix forever, because they are stored on the assignment.

    Two rows that carry the same number (one issued under the old prefix,
    one under another) would collide after the rewrite, so the first
    holder keeps the number and the others continue after the highest
    number in use.
    """
    import collections

    groups = collections.OrderedDict()
    highest = 0
    for pk, code in rows:
        number = _code_number(code) if code else None
        groups.setdefault(number, []).append((pk, code))
        if number is not None:
            highest = max(highest, number)

    plan = []
    used = set()
    for number, group in groups.items():
        for index, (pk, old) in enumerate(group):
            if number is not None and index == 0:
                used.add(number)
                plan.append((pk, old or '', f"{prefix}.{number:03d}"))
                continue
            while True:
                highest += 1
                if highest not in used:
                    break
            used.add(highest)
            plan.append((pk, old or '', f"{prefix}.{highest:03d}"))
    return plan


def repair_rank_code(rank_name, new_code, dry_run=True):
    """Give a position its canonical code and rewrite the codes it issued.

    A position whose ``Rank`` row carries a code that is not the canonical
    one hands out codes with the wrong prefix -- and the codes it issued
    earlier keep that wrong prefix forever, because they are stored on the
    assignment.

    The position is found by name, its code is set to ``new_code``, and
    every assignment of that position is rewritten with the new prefix,
    keeping the number the person was given.

    Nothing is written when another position already holds ``new_code``:
    the codes of a position are unique, so the clash has to be resolved by
    hand first.

    Returns a report::

        {
            "rank_code": str, "rank_name": str, "old_code": str,
            "new_code": str, "rows_changed": int, "clash": str or None,
            "changes": [{"user_rank_id", "user_id", "name", "old_code",
                         "new_code"}, ...],
        }
    """
    from api.models import Rank, UserRank

    name = str(rank_name).strip()
    new_code = str(new_code).strip()
    prefix = new_code.split('.')[0]

    rank = Rank.objects.filter(name__iexact=name).first()
    if rank is None:
        return {
            'rank_code': None, 'rank_name': name, 'old_code': None,
            'new_code': new_code, 'rows_changed': 0, 'clash': None,
            'changes': [],
        }

    old_code = rank.code

    clash = Rank.objects.filter(code=new_code).exclude(pk=rank.pk).first()
    if clash is not None:
        return {
            'rank_code': old_code, 'rank_name': rank.name,
            'old_code': old_code, 'new_code': new_code, 'rows_changed': 0,
            'clash': f"{new_code} is already held by {clash.name!r}",
            'changes': [],
        }

    rows = list(UserRank.objects.filter(rank=rank).order_by('id'))
    plan = plan_prefix_rewrite(
        prefix, [(row.id, row.assigned_code) for row in rows],
    )

    by_pk = {row.id: row for row in rows}
    changes = []
    for pk, old, new in plan:
        row = by_pk[pk]
        if row.assigned_code == new:
            continue
        changes.append({
            'user_rank_id': row.id,
            'user_id': row.user_id,
            'name': (row.user.full_name if row.user_id else '') or '',
            'old_code': old,
            'new_code': new,
        })

    if not dry_run and changes:
        # Two phases, so that no row ever holds a code that another row of
        # the same position still holds (the unique constraint).
        for pk, _old, _new in plan:
            UserRank.objects.filter(pk=pk).update(
                assigned_code=f"{prefix}.T{pk:06d}"
            )
        for pk, _old, new in plan:
            UserRank.objects.filter(pk=pk).update(assigned_code=new)

    if not dry_run and old_code != new_code:
        Rank.objects.filter(pk=rank.pk).update(code=new_code)
        rank.code = new_code

    return {
        'rank_code': new_code,
        'rank_name': rank.name,
        'old_code': old_code,
        'new_code': new_code,
        'rows_changed': len(changes),
        'clash': None,
        'changes': changes,
    }

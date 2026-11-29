# The rank code must be unique per person

## The symptom

Several seafarers with the same POSITION showed the **same** rank code:

```
ABLE SEAFARER DECK (DR-2.000)
  37 people  ->  DR-2.002
```

and the same for `DR-3.000` (5 people shared `DR-3.002`, `DR-3.003`, `DR-3.004`).

The expectation is one code per person, counted per position:

```
the 1st ABLE SEAFARER DECK -> DR-2.001
the 2nd ABLE SEAFARER DECK -> DR-2.002
the 3rd ABLE SEAFARER DECK -> DR-2.003
...
```

**This is not a frontend problem.** The dashboard only displays
`assigned_code`; the duplicated codes were really in the database
(`api_userrank`).

## The root cause

`api/models.py` -- `UserRank.save()` issued the next code like this:

```python
prefix = self.rank.code.split(".")[0]                    # "DR-2"
last_ur = (UserRank.objects
           .filter(rank__code__startswith=prefix)       # <-- raw string prefix
           .order_by("-assigned_code")                   # <-- sorts as TEXT
           .first())
next_code = f"{prefix}.{int(last_ur.assigned_code.split('.')[-1]) + 1:03d}"
```

Two things went wrong at the same time.

**1. `startswith` is a raw string prefix.** The prefix of `DR-2.000`
(ABLE SEAFARER DECK) is `DR-2`, and `DR-2` is also the beginning of
`DR-20.000` ... `DR-29.000`. So the lookup for "the highest code of
ABLE SEAFARER DECK" also returned the codes of eight *other* positions.

**2. `order_by("-assigned_code")` sorts the codes as text.** Among the
mixed pool the winner was the biggest *string*, not the biggest number of
the position being issued -- `"DR-28.002"` beat `"DR-2.002"` because
`"8" > "."`.

The number that came back therefore belonged to somebody else's position,
and it was handed out again and again:

```
new ABLE SEAFARER DECK  -> DR-2.002
new ABLE SEAFARER DECK  -> DR-2.002     (same number, every time)
new ABLE SEAFARER DECK  -> DR-2.002
```

Replaying the old algorithm on the production data reproduces the
production state exactly.

## The fix

`UserRank.save()` now counts **per rank** and compares the numbers **as
numbers**:

```python
prefix = cls.code_prefix(rank)                  # "DO-6"
rows = cls.objects.filter(rank_id=rank.id)      # THIS rank only
highest = max(number of the codes in use)
candidate = f"{prefix}.{highest + 1:03d}"       # and it is checked for use
```

So the next person for `DO-6.000` gets `DO-6.004`, the next person for
`DR-2.000` gets `DR-2.004` -- each position has its own counter, and no
code is ever handed out twice.

The same rule was applied to `api/rank_sync.py`
(`safe_assigned_code`) and to the two places where the dashboard can send
a code in (`coded_rank_input` and `assigned_code_updates` in
`api/serializer.py`): a code that somebody else already holds is now
ignored, and a fresh one is issued instead.

## The repair of the existing rows

`api/migrations/0078_userrank_unique_assigned_code.py` repairs the rows
that were written before the fix, and then adds the constraint that keeps
them unique:

```python
migrations.RunPython(repair_duplicate_rank_codes, ...),
migrations.AddConstraint(
    model_name="userrank",
    constraint=models.UniqueConstraint(
        fields=("rank", "assigned_code"),
        name="unique_assigned_code_per_rank",
    ),
),
```

The repair is the **smallest** change: a code that exactly one person
holds is left alone, and only the rows that shared a code are given a new
one, continuing after the highest number already in use.

On the production data (663 assignments) that means **42 rows**:

| position        | rows | duplicates | what happens                                            |
|-----------------|------|------------|---------------------------------------------------------|
| `DR-2.000`      | 400  | 37         | 36 rows `DR-2.002` -> `DR-2.364` ... `DR-2.399`, 1 row `DR-2.003` -> `DR-2.400` |
| `DR-3.000`      | 9    | 5          | `DR-3.002` -> `DR-3.005`, `DR-3.003` -> `DR-3.006/007/008`, `DR-3.004` -> `DR-3.009` |

After the repair: **no duplicate code is left** (checked over all 663
rows). The codes that were already unique are untouched, so nothing that
was printed on a document changes.

If you want the *whole* series renumbered from 1 with no gaps (which
rewrites codes that are already in use):

```bash
python3 manage.py repair_duplicate_rank_codes --apply --dense
```

## The command

```bash
python3 manage.py repair_duplicate_rank_codes                # dry run, prints the plan
python3 manage.py repair_duplicate_rank_codes --apply        # write it
python3 manage.py repair_duplicate_rank_codes --rank-code DR-2.000
```

The migration already does the repair, so the command is only needed for
the dry run, for one position, or for the `--dense` variant.

## Deployment

```bash
cd /opt/sakr/Sakr-Manning-Agency-Backend
git fetch origin && git reset --hard origin/server-updates
source venv/bin/activate
python3 manage.py migrate            # repairs the codes, adds the constraint
MASTER=$(pgrep -f "gunicorn saker.wsgi:application" | sort -n | head -1)
kill -HUP "$MASTER"
```

`manage.py migrate` is required this time -- the migration carries the
data repair and the unique constraint.

## Tests

`api/tests.py` -- `RankCodeNumberingTests` (10 tests):

* two positions whose codes share a prefix keep separate counters
  (`DR-2.000` vs `DR-28.000`, `DO-1.000` vs `DO-10.000`);
* the numbers are compared as numbers, not as text (`DR-2.999` vs
  `DR-2.1000`);
* the same code cannot be saved twice for one position;
* a code that is already taken is not given to another person through the
  CV-submission endpoint;
* the repair gives every row its own code, leaves unique codes alone and
  can renumber a position from 1.

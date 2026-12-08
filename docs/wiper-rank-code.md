# The Wiper position: the canonical code is `ER-5.000`

## The symptom

In **Crew Management**, the people whose position is *Wiper* show three
different kinds of rank code:

```
ER5-0001.015
ER5-0001.013
SYNC-068.006
SYNC-068.005
```

One position, three prefixes — and none of them is the canonical one.

## Why

The `Rank` row of the Wiper carried a **hand-typed** code:

| | |
|---|---|
| live `Rank` row | `name = "Wiper"`, `code = "ER5-0001"` |
| canonical (`api/models.py`, `RANKS`) | `("ER-5.000", "Wiper")` |

`ER5-0001` is a typo for `ER-5.000`, and it has **no dot**. The prefix of
a rank code is `code.split(".")[0]`, so the prefix of `ER5-0001` is the
whole string — every code the position handed out read
`ER5-0001.015` instead of `ER-5.015`.

The people coded *before* that hand-typed fix keep the prefix they were
issued under, because the code is stored on the assignment: while the
position was still `SYNC-068` (a placeholder code from the
`sync_ranks` command), the codes read `SYNC-068.001` … `SYNC-068.006`.

The canonical table did not help, because it did not hold the right pair
either: `RANKS` carried `("ER-5.000", "Wiper/Assistant Mechanic")` — the
right code under a name that no position has.

## The fix

1. **`RANKS` now holds `("ER-5.000", "Wiper")`** — the canonical pair.
2. **The `Rank` row gets the code `ER-5.000`** (migration `0079`).
3. **Every assignment of that position is rewritten with the new
   prefix, keeping the number the person was given**:
   `SYNC-068.006` → `ER-5.006`, `ER5-0001.015` → `ER-5.015`.

The rewrite is done in two phases (every row is first given a temporary
code, then its final one), so no row ever holds a code that another row
of the same position holds — the unique constraint of migration `0078`
stays satisfied.

## The live data it repairs

| | before | after |
|---|---|---|
| the `Rank` row | `ER5-0001` | `ER-5.000` |
| 6 assignments | `SYNC-068.001` … `SYNC-068.006` | `ER-5.001` … `ER-5.006` |
| 10 assignments | `ER5-0001.007` … `ER5-0001.016` | `ER-5.007` … `ER-5.016` |

The Wiper is the **only** position on the server with an orphaned
prefix: every other position's codes match their rank (checked over all
2 851 live assignments).

## The repeatable command

```bash
python manage.py repair_rank_code                       # dry run, the Wiper
python manage.py repair_rank_code --apply               # do it
python manage.py repair_rank_code --name "Wiper" --code ER-5.000
```

The command refuses to write when another position already holds the
code — the codes of a position are unique, so that clash has to be
resolved by hand first.

The migration `0079_wiper_rank_code` runs the same repair on deploy.

## The positions that are still off

These are **not** touched by this repair — they are placeholders or
missing rows, and each one needs a decision:

| live `Rank` row | note |
|---|---|
| `SYNC-066` — Assistant Mechanic | a placeholder code from `sync_ranks`; the canonical table has no separate entry for it (it is folded into the Wiper) |
| `SYNC-081` — Other | a placeholder code from `sync_ranks` |
| `ER-1.000` — Able Seafarer Engine III/5 | no live row at all |
| `ER-10.000` — Water and Pool | no live row; the live table has `DR-8.000` for that name |
| `DO-6.000` — CADET | the code is canonical, only the name differs from `Deck Cadet` |

## Tests

`api/tests.py` — `WiperRankCodeTests` (10 tests): the canonical table
carries the pair, the repair gives the position its canonical code, it
rewrites the codes issued under an older prefix, it keeps the number
everybody was given, a dry run writes nothing, it refuses a clash, it
can be run twice, two rows with the same number do not collide, and the
next Wiper gets a code with the canonical prefix.

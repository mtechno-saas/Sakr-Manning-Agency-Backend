# tools/

Diagnostic scripts that compare the **live** server data with the code in
this repository. They take a JSON dump as an argument, so they never touch
the database and never need credentials beyond a read-only API token.

## Getting the dumps

The live API ignores `?page_size=`, so page through it:

```bash
# the ranks (82 rows, 2 pages of 50)
for p in 1 2; do
  curl -s "https://backend.sakrshipping.com/api/ranks/?page=$p" \
    -H "Authorization: Bearer $TOKEN" > "ranks_p$p.json"
done

# the users (2600+ rows, one file per page)
for p in $(seq 1 60); do
  curl -s "https://backend.sakrshipping.com/api/users/users/?page=$p" \
    -H "Authorization: Bearer $TOKEN" > "users_p$p.json"
done
```

## The scripts

| script | what it answers |
|---|---|
| `compare_live_ranks.py` | Is every live `Rank` code a canonical code? Which canonical codes have no row? |
| `audit_orphaned_rank_codes.py` | Do the codes on the assignments match the rank they belong to? (a position whose code changed leaves the old prefix behind) |
| `audit_duplicate_rank_codes.py` | Does one code still belong to more than one person? |

```bash
python tools/compare_live_ranks.py ranks_p1.json
python tools/audit_orphaned_rank_codes.py users_live/
python tools/audit_duplicate_rank_codes.py users_live/
```

The two audit scripts read a **directory** of user pages (the files
`p1.json`, `p2.json`, ...), and each user carries its full list of
assignments in `ranks[]` — every assignment, not just the one on screen.

After deploying, run all three: a clean report has no rank with a
non-canonical code, no assignment with a foreign prefix, and no code
shared by two people.

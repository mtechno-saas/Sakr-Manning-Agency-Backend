"""Audit the live users dump for rank codes whose prefix does not match
the rank they belong to.

    python tools/audit_orphaned_rank_codes.py <users-dir>
"""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path


def main():
    folder = Path(sys.argv[1])
    rows = []
    for path in sorted(folder.glob("p*.json"), key=lambda p: int(p.stem[1:])):
        data = json.loads(path.read_text(encoding="utf-8"))
        rows.extend(data.get("results", data if isinstance(data, list) else []))

    print(f"users loaded: {len(rows)}")
    sample = next((r for r in rows if r.get("ranks")), None)
    if sample:
        print(f"ranks[0] shape: {json.dumps(sample['ranks'][0])}\n")

    by_rank = defaultdict(list)
    seen = set()
    for r in rows:
        for entry in r.get("ranks") or []:
            key = (r["id"], entry.get("rank_code"), entry.get("assigned_code"))
            if key in seen:
                continue
            seen.add(key)
            by_rank[(entry.get("rank_code"), entry.get("rank_name"))].append(
                (r["id"], entry.get("assigned_code"), r.get("full_name"))
            )

    print(f"assignments seen: {len(seen)}")

    orphans = []
    for (rank_code, rank_name), entries in sorted(by_rank.items()):
        if not rank_code:
            continue
        prefix = str(rank_code).split(".")[0]
        bad = [
            (uid, code, name) for uid, code, name in entries
            if code and not str(code).startswith(prefix + ".")
        ]
        if bad:
            orphans.append((rank_code, rank_name, prefix, bad))

    print(f"\npositions whose assignments carry a foreign prefix: {len(orphans)}")
    for rank_code, rank_name, prefix, bad in orphans:
        prefixes = Counter(str(code).rsplit(".", 1)[0] for _uid, code, _n in bad)
        print(f"\n  rank {rank_code} ({rank_name})  expected prefix '{prefix}'")
        print(f"    rows: {len(bad)}   foreign prefixes: {dict(prefixes)}")
        for uid, code, name in sorted(bad, key=lambda x: str(x[1])):
            print(f"      user#{uid:<6} {str(code):<16} {str(name)[:38]}")

    print("\n--- positions with no assignment (rank list only) ---")
    with_assignments = {rc for rc, _rn in by_rank}
    for rc, rn in sorted(by_rank, key=lambda x: str(x[0])):
        if not rc:
            continue
        entries = by_rank[(rc, rn)]
        codes = sorted(str(c) for _u, c, _n in entries if c)
        if codes:
            nums = [c.rsplit(".", 1)[-1] for c in codes]
            print(f"  {rc:<14} {rn[:34]:<34} n={len(codes):<4} "
                  f"{codes[0]} .. {codes[-1]}")


if __name__ == "__main__":
    main()

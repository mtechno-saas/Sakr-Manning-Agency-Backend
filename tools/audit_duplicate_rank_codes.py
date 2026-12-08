"""Count the live rank assignments that share a code within one position.

    python tools/audit_duplicate_rank_codes.py <users-dir>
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

    per_rank = defaultdict(list)
    seen = set()
    for r in rows:
        for entry in r.get("ranks") or []:
            key = (r["id"], entry.get("id"), entry.get("assigned_code"))
            if key in seen:
                continue
            seen.add(key)
            per_rank[entry.get("rank_code")].append(
                (entry.get("assigned_code"), r["id"], r.get("full_name"))
            )

    total_dup_rows = 0
    print(f"assignments: {len(seen)}")
    for rank_code, entries in sorted(per_rank.items()):
        counts = Counter(code for code, _uid, _n in entries)
        dupes = {c: n for c, n in counts.items() if n > 1}
        if dupes:
            extra = sum(n - 1 for n in dupes.values())
            total_dup_rows += extra
            print(f"\n  {rank_code}: {len(entries)} rows, "
                  f"{len(dupes)} codes shared by more than one person "
                  f"({extra} extra rows)")
            for code, n in sorted(dupes.items(), key=lambda x: str(x[0])):
                people = [f"{name}" for c, _uid, name in entries if c == code]
                print(f"     {code:<14} x{n}")
    print(f"\nrows holding a shared code: {total_dup_rows}")


if __name__ == "__main__":
    main()

"""Print every assignment of one position, sorted by the number.

    python tools/show_position_codes.py <users-dir> <rank name>
"""

import json
import sys
from pathlib import Path


def main():
    folder = Path(sys.argv[1])
    wanted = sys.argv[2].strip().lower()

    rows = []
    for path in sorted(folder.glob("p*.json"), key=lambda p: int(p.stem[1:])):
        data = json.loads(path.read_text(encoding="utf-8"))
        rows.extend(data.get("results", data if isinstance(data, list) else []))

    found = []
    seen = set()
    for r in rows:
        for entry in r.get("ranks") or []:
            if str(entry.get("rank_name", "")).strip().lower() != wanted:
                continue
            key = (r["id"], entry.get("id"))
            if key in seen:
                continue
            seen.add(key)
            found.append((entry.get("assigned_code"), entry.get("rank_code"),
                          r["id"], r.get("full_name")))

    def number(code):
        try:
            return int(str(code).rsplit(".", 1)[-1])
        except (TypeError, ValueError):
            return 0

    found.sort(key=lambda x: number(x[0]))
    print(f"{wanted}: {len(found)} assignments (rank {found[0][1] if found else '-'})")
    for code, rank_code, uid, name in found:
        new = f"ER-5.{number(code):03d}"
        print(f"  {str(code):<16} -> {new:<12} user#{uid:<6} {str(name)[:40]}")


if __name__ == "__main__":
    main()

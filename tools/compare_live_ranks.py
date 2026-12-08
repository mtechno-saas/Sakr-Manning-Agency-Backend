"""Compare the live Rank table against the ``RANKS`` constant in api/models.py.

    python tools/compare_live_ranks.py <path-to-live-ranks.json>

The JSON is the body of ``GET /api/ranks/`` (all pages merged):

    curl -s "https://backend.sakrshipping.com/api/ranks/?page=1" \\
      -H "Authorization: Bearer $TOKEN" > ranks.json

Reports three things:

1. live ranks whose code is not a canonical code (a hand-typed code, or a
   placeholder from the ``sync_ranks`` command);
2. live ranks whose code is canonical but whose name differs (the name is
   the one the business uses, the code is right -- usually fine);
3. canonical entries with no live rank of that name.
"""

import ast
import json
import sys
from pathlib import Path

MODELS = Path(__file__).resolve().parents[1] / "api" / "models.py"


def load_ranks_constant():
    tree = ast.parse(MODELS.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "RANKS":
                    return ast.literal_eval(node.value)
    raise SystemExit("RANKS not found in api/models.py")


def main():
    live = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    canonical = load_ranks_constant()

    by_name = {}
    by_code = {}
    for code, name in canonical:
        by_name.setdefault(name, []).append(code)
        by_code.setdefault(code, []).append(name)

    print(f"RANKS entries: {len(canonical)}   live ranks: {len(live)}\n")

    print("=== live ranks whose code is NOT a canonical code ===")
    for row in live:
        if row["code"] not in by_code:
            print(f"  [{row['id']:>3}] {row['code']:<16} {row['name']}")

    print("\n=== live ranks whose code is canonical but the name differs ===")
    for row in live:
        names = by_code.get(row["code"])
        if names and row["name"] not in names:
            print(f"  [{row['id']:>3}] {row['code']:<16} "
                  f"live={row['name']!r} canonical={names}")

    print("\n=== canonical entries with no live rank of that name ===")
    live_names = {row["name"] for row in live}
    for code, name in canonical:
        if name not in live_names:
            print(f"  {code:<16} {name}")

    print("\n=== live codes with an unexpected shape ===")
    for row in live:
        code = row["code"]
        if "." not in code:
            # code_prefix() returns the whole string -> the codes issued
            # for this position read "<code>.001"
            print(f"  [{row['id']:>3}] {code:<16} {row['name']}"
                  f"   -- no dot, so code_prefix() returns the whole string")
        else:
            _head, _sep, tail = code.partition(".")
            if not tail.isdigit() or len(tail) != 3:
                print(f"  [{row['id']:>3}] {code:<16} {row['name']}"
                      f"   -- the tail is not NNN")


if __name__ == "__main__":
    main()

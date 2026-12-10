"""How many live seafarers have sea-service rows parsed as marine courses?

The parser sometimes puts the "COMPLETE SEA - SERVICE DETAILS" table into
the marine-courses section and leaves the sea-service section empty.  The
signature of that: a course row whose name looks like a COMPANY (or a
table header), not like a course.

    python tools/audit_misparsed_sea_service.py <users-dir>
"""

import json
import re
import sys
from pathlib import Path

# A company / header, not a course.
COMPANY_WORDS = re.compile(
    r"\b(cruises|shipping|lines|maritime|marine|co\.|ltd|inc|company|"
    r"salamis|mirage|med cruises|sea chefs|costa)\b",
    re.IGNORECASE,
)
HEADER_WORDS = re.compile(
    r"(complete sea|specialised experience|^name:?$|^company name$|"
    r"^name$|^rank$|^register code$|i declare that)",
    re.IGNORECASE,
)


def main():
    folder = Path(sys.argv[1])
    rows = []
    for path in sorted(folder.glob("p*.json"), key=lambda p: int(p.stem[1:])):
        data = json.loads(path.read_text(encoding="utf-8"))
        rows.extend(data.get("results", data if isinstance(data, list) else []))

    affected = []
    for r in rows:
        docs = r.get("user_documents") or {}
        courses = docs.get("marine_courses") or []
        junk = [
            c for c in courses
            if COMPANY_WORDS.search(c.get("course_name") or "")
            or HEADER_WORDS.search(c.get("course_name") or "")
        ]
        if junk:
            affected.append((r["id"], r.get("full_name"), len(courses), len(junk)))

    print(f"users scanned: {len(rows)}")
    print(f"users with sea-service rows parsed as marine courses: {len(affected)}")

    buckets = {}
    for _uid, _name, _total, junk in affected:
        buckets[junk] = buckets.get(junk, 0) + 1
    print("\nsuspicious rows per user:")
    for junk in sorted(buckets):
        print(f"  {junk:>3} suspicious rows -> {buckets[junk]:>5} users")
    badly = [a for a in affected if a[3] >= 4]
    print(f"\nusers where the COMPANY rows landed in the courses "
          f"(>= 4 suspicious): {len(badly)}")
    for uid, name, total, junk in badly[:20]:
        print(f"  user#{uid:<6} courses={total:<4} suspicious={junk:<4} {str(name)[:44]}")


if __name__ == "__main__":
    main()

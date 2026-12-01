# The Principal now clears without a frontend change

**Status: the patch in `FIX-clear-principal-in-placement-modal.patch` is
optional now.** The backend was fixed on 2026-11-30 — a blank
`"Applying to Principal"` on an update clears the Principal, so the
"Clear selection" in the dropdown works as it should.

Why the backend could do it alone: the "Principal Placement" modal always
sends the current Principal (its name from the detail payload, its id
from the list row), and the `Select` never blanks a value it cannot
match. The only way an empty string reaches the API is the admin
pressing **"Clear selection"** — so an empty string on an update *is* the
clear.

## Still worth applying the patch?

Yes, but only for the other selects in that modal. `position`, `ship` and
`reviewed_by` still read a blank as "not chosen" (they keep their current
value), because the dashboard can legitimately send an empty value for a
select it did not load. If the admin ever needs to clear one of those,
the explicit `null` in the patch is the way to say it.

An explicit `null` keeps working for the Principal as well — the backend
accepts both.

Details: `docs/clearing-a-principal.md` in the backend repo.

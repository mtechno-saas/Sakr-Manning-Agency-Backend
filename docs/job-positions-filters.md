# `/api/companies/job-positions/` — one endpoint, two audiences

**Status:** ✅ Implemented (backend only)
**Date:** 2026-12-17

The endpoint is read by two very different pages:

| Page | Who | What it needs |
| --- | --- | --- |
| **Job Vacancies** (admin dashboard) | Admin / HR / Recruiter | the full row (salary band, Assigned To, remarks), filters by rank / status / company / vessel, its own page size, server-side paging |
| **Quick Apply** (public landing page) | anonymous visitor | a short list of open vacancies: rank, vessel, principal, free slots — and nothing else |

Both were hitting the same URL and the same representation, which meant the public page
received the agency's internal commercial terms.

---

## 1. The public payload no longer carries the commercial terms

`JobOrderPositionViewSet` uses `PublicJobOrderPermission`, which allows **every GET** —
including anonymous ones. Before this change an anonymous visitor could read the salary
bands, the contract duration and (as soon as somebody is assigned) the names of the
seafarers already hired for the slot:

```bash
curl -s "https://backend.sakrshipping.com/api/companies/job-positions/" | jq '.results[0]'
# → salary_min / salary_max / currency / contract_duration_months / remarks / assigned_to
```

`JobOrderPositionSerializer.to_representation()` now trims the representation for an
anonymous caller down to an explicit **allowlist**:

```
id, rank, rank_name, remaining_slots, status
```

The landing page only needs to know **which rank** is wanted, **how many slots are still
open** and whether the order is open, so nothing else is published: not the commercial
terms (`salary_min`, `salary_max`, `currency`, `contract_duration_months`, `remarks`),
not the names of the seafarers already hired for the slot (`assigned_to`), not the
internal order id (`job_order`), and not the internal context (`company_name`,
`ship_name`, `filled_slots`, `total_slots`, `quantity`).

Everything else is only returned to an authenticated user. Any authenticated user keeps
the full row (the admin table renders salary, Principal, Vessel and Assigned To), so
this is not a role split, only an "anonymous vs. signed in" one.

An allowlist, not a denylist: a field added to the model later is private by default.

> If the agency wants the salary band published on the landing page, add `salary_min`,
> `salary_max` and `currency` to `JobOrderPositionSerializer.PUBLIC_POSITION_FIELDS`.
> If it wants the principal and the vessel advertised, add `company_name` and
> `ship_name`.

## 2. `?page_size=` is honoured

The viewset used the plain `PageNumberPagination`, so `?page_size=` was **silently
ignored** and every page came back with 50 rows — the admin table needed 4 requests for
168 vacancies and the landing page could not ask for a smaller page.

`JobOrderPositionViewSet` now uses `PageSizePagination` (the same class the contracts
endpoint uses):

```bash
curl -s "https://backend.sakrshipping.com/api/companies/job-positions/?page_size=100"   # 100 rows
curl -s "https://backend.sakrshipping.com/api/companies/job-positions/?page_size=20"    # 20 rows
```

## 3. Two new filters

### `ship` — the vessel of the parent job order

```bash
?ship=13              # ship id
?ship=Northern        # ship name, case-insensitive substring
```

The vessel lives on the parent `JobOrder`, not on the position — the same way `company`
works. The admin table's **VESSEL** column was not filterable before this.

### `search` — free text over the rank, the vessel and the principal

```bash
?search=Steward       # rank name
?search=ER-5.000      # rank code
?search=Northern      # vessel name
?search=Alpha         # principal name
```

Comma-separated terms are OR-ed, exactly like the contracts `search` filter:

```bash
?search=Steward,Cook
```

## 4. `has_slots=1` — the positions that still have free slots

`status` filters the **parent order's** status, so it says nothing about the position's
own slots. An order can be `Open` while one of its positions is completely filled — and
the landing page would then advertise a vacancy with 0 free slots.

```bash
?has_slots=1
```

keeps only the positions whose free slots are still open: a slot counts as taken when it
has a contract in `Active`/`Signed` — the same set the dashboard's SIGNED column counts,
so `has_slots=1` and "REMAINING > 0" always agree.

`quantity` is the **required total** (it is never decremented), so "has slots" is
`filled < quantity`.

## 5. Deterministic order

`JobOrderPosition` had no `Meta.ordering`, so the paginated list had no stable order —
Django warns that the page boundaries may drift and a row can appear on two pages or on
none. The model now orders by `id` (migration `companies/0019_alter_joborderposition_options.py`),
which keeps the current insertion order and makes the paging stable.

---

## Full parameter reference

| Param | Values | Match |
| --- | --- | --- |
| `status` | `Open` / `Close` / `Full Filled` | the **parent order's** status; repeated (`?status=A&status=B`) or comma-joined (`?status=A,B`) |
| `rank` | rank id or rank name | id → `rank_id`; name → exact, case-insensitive |
| `company` | company id or name | id → `job_order__company_id`; name → substring |
| `ship` | ship id or name | id → `job_order__ship_id`; name → substring |
| `search` | free text | rank name / rank code / vessel name / principal name; comma-separated terms are OR-ed |
| `has_slots` | `1` | keeps only the positions that still have free slots |
| `page` | integer | page number |
| `page_size` | integer | rows per page (max 1000) |

Spaces must be URL-encoded: `?status=Full%20Filled`.

Unknown parameters are ignored.

### How the two pages should call it

```
Admin dashboard
  GET /api/companies/job-positions/?status=Open&rank=46&company=2&ship=13&search=stew&page=1&page_size=100
  → full rows (salary, assigned_to, remarks), writes via POST/PATCH/DELETE on /{id}/

Public landing page
  GET /api/companies/job-positions/?status=Open&has_slots=1&page=1&page_size=20
  → slim rows, writes via POST /api/companies/job-positions/apply/
```

## Tests

`companies/tests.py` → `JobPositionNewFiltersTests` (11 tests): the `ship` filter by id
and name, `search` over rank name / rank code / vessel / principal, `has_slots` keeping
and dropping the right positions, `status` alone still listing a filled position,
`?page_size=1` honoured, the anonymous row hiding the commercial terms, the crew names
and the internal context (principal, vessel, slot breakdown), and the staff row keeping
them.

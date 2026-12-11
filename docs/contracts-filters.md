# The filters of `/api/contracts/`

## What the endpoint accepts

| param | values | notes |
|---|---|---|
| `status` | `Active` `Completed` `Expired` `Pending` `Signed` `Pending Signature` `Draft` `Cancelled` | repeatable **and** comma-joined; a true typo is a 400 |
| `user` | seafarer ids | repeatable **and** comma-joined |
| `ship` | vessel ids | repeatable **and** comma-joined |
| `company` | principal ids | repeatable **and** comma-joined |
| `rank` / `position` | rank ids | `position` is the dashboard's name for `rank` |
| `sign_on_from` / `sign_on_to` | dates | the sign-on date range |
| `sign_off_from` / `sign_off_to` | dates | the sign-off date range |
| `start_date_from` / `start_date_to` | dates | the dashboard's names for `sign_on_from` / `sign_on_to` |
| `applicant_name` | text | `icontains` on the seafarer's first name |
| `expiry_status` | `expired` `critical` `warning` `notice` `active` | the dashboard's expiry buckets (case-insensitive) |
| `search` | text | the seafarer's name / email, the vessel, the principal |
| `page`, `page_size` | ints | `page_size` is honoured (max 1000) |

## What was broken

The Contracts table sends its filters in a shape the API did not
understand:

```
params.append(key, ["a", "b"].join(","))     // services/Dashboard/documentsApi.js
```

| what the UI sent | what the API did |
|---|---|
| `?status=Signed,Active` | **HTTP 400** — "Signed,Active is not one of the available choices" |
| `?user=1,2` (seafarer, vessel, principal, rank) | **an empty list** — the ids were not digits, so nothing matched |
| `?position=<rank id>` | ignored — the API only knew `rank` |
| `?start_date_from=…` / `?start_date_to=…` | ignored — the API only knew `sign_on_from` / `sign_on_to` |
| `?expiry_status=expired` | ignored — no such filter |
| `?search=…` | ignored — no such filter |

So **four of the eight filter controls did nothing**, and **two of them
broke** as soon as more than one value was picked.

## The fix

1. **Comma-joined values are accepted** everywhere:
   * `CommaMultipleChoiceField` splits the value in `to_python()`
     (which runs *before* the choice check) — so `?status=A,B` is
     `["A", "B"]` and a real typo still answers 400.
   * `ContractFilter._ids_for()` splits each raw value on the comma,
     like the `_strings_for()` helper the other filtersets already use.
   * The same split was applied to `UsersFilter`'s `company` and `ship`
     filters (the Users page sends comma-joined ids the same way).
2. **The dashboard's names are accepted** under both spellings:
   `position` = `rank`, `start_date_from` / `start_date_to` =
   `sign_on_from` / `sign_on_to`.
3. **`expiry_status`** is a new filter with the **frontend's own
   thresholds** (`documentsApi.getExpiryCategory`), measured from the
   sign-off date:

   | bucket | sign-off date |
   |---|---|
   | `expired` | before today |
   | `critical` | today … today + 14 days |
   | `warning` | +15 … +30 days |
   | `notice` | +31 … +90 days |
   | `active` | more than 90 days |

   The dashboard spells the buckets in two ways ("expired" in the
   dropdown, "Critical" in the stat pills), so the values are matched
   case-insensitively.
4. **`search`** matches the seafarer's name / email, the vessel or the
   principal.

## Tests

`api/tests.py` → `ContractDashboardFilterTests` (9): the comma-joined
status, the typo still rejected, the comma-joined ids, the repeated
ids, `position` = `rank`, `start_date_from` = `sign_on_from`, the
expiry buckets (both spellings) and the search.
`ContractFilterStatusChoicesTests` (5) still passes.

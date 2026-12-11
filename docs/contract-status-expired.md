# A contract can be set to "Expired"

## The symptom

In the Documents table the contract status dropdown offers

```
Draft · Pending Signature · Signed · Active · Expired · Cancelled
```

and changing **Active → Expired** failed with

```json
{"status": ["\"Expired\" is not a valid choice."]}
```

The same value is also an option of the status **filter** above the
table, so `GET /api/contracts/?status=Expired` answered `400` as well.

## Why

The backend's enum had no `Expired`:

```python
CONTRACT_STATUS = [
    ('Active', 'Active'),
    ('Completed', 'Completed'),
    ('Pending', 'Pending'),
    ('Signed', 'Signed'),
    ('Pending Signature', 'Pending Signature'),
    ('Draft', 'Draft'),
    ('Cancelled', 'Cancelled'),
]
```

`ContractSerializer` is a plain `ModelSerializer`, so DRF validates the
field against those choices — the write was refused. The filter
(`api/filters.py`) uses `MultipleChoiceFilter(choices=Contract.
CONTRACT_STATUS)`, so it refused the same value on the way in.

The UI and the backend had simply drifted apart: the dropdown was never
derived from the API.

## The fix

`Expired` was added to `Contract.CONTRACT_STATUS` (+ migration
`0080_alter_contract_status.py`), so:

* `PATCH /api/contracts/<id>/ {"status": "Expired"}` → `200`
* `GET /api/contracts/?status=Expired` → `200` (and the expired ones)
* `GET /api/contracts/status/` now also reports an `expired` count

## What "Expired" means for the rest of the system

| place | behaviour with an Expired contract |
|---|---|
| on board / effective status | only `Active` and `Signed` count → the seafarer comes **off board** (`Users.get_effective_status`) |
| the daily sweep in `ContractViewSet.get_queryset()` | rewrites `Active` / `Signed` / `Pending Signature` / `Pending` to `Draft` when the sign-off date passed — an **Expired** contract is left alone |
| job position slots (`serializer.py`) | `Pending` / `Signed` / `Pending Signature` / `Active` hold a slot — an Expired one does not |
| the expiring-documents panel | counts `Active` / `Signed` contracts — an Expired one is out of the "expiring" warnings |

So `Expired` is a manual, terminal state: the contract is over, and the
seafarer is no longer on board.

## Tests

`api/tests.py` → `ContractExpiredStatusTests` (6 tests): the enum
contains `Expired`, an admin can PATCH a contract to `Expired`, it can
be expired before the sign-off date, the seafarer comes off board, the
status filter accepts it, and the daily sweep does not rewrite it.

`ContractFilterStatusChoicesTests` (5 tests) still passes — the filter
keeps rejecting true typos with a 400.

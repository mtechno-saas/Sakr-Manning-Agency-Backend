# NOTE: the contract status lists are not in sync (backend accepts "Expired" now)

The backend now accepts `Expired` as a contract status — `PATCH
/api/contracts/<id>/ {"status": "Expired"}` used to fail with
`"Expired" is not a valid choice.` (the backend enum had no `Expired`;
the UI did). The backend enum is now:

```
Active · Completed · Expired · Pending · Signed · Pending Signature · Draft · Cancelled
```

## What still differs on the frontend

Two places list the statuses **by hand**, so they can drift from the
backend again:

| file | list |
|---|---|
| `src/components/dashboard/Components/Modal/ViewModal/ContractViewModal.jsx` | Active, Completed, Pending, Signed, Pending Signature, Draft, Cancelled — **no "Expired"** |
| `src/components/dashboard/Content/Documents.jsx` (the row dropdown) | Draft, Pending Signature, Signed, Active, **Expired**, Cancelled ✅ |
| `src/components/dashboard/Content/Documents.jsx` (the status filter) | Signed, Pending Signature, Draft, Active, **Expired**, Cancelled ✅ |
| `src/utils/dashboard/fieldConfigs.js` | Pending Signature, Signed, Draft, **Expired**, Cancelled ✅ |
| `src/components/dashboard/Components/Modal/DocumentsFormModal.jsx` | Draft, Pending Signature, Signed, Active, Completed (+ Cancelled) — **no "Expired"** |

So: a contract can be set to Expired from the table, but the contract
**detail** modal and the Documents **form** modal cannot show it as an
option. Both should offer it.

## The real fix (better than a hand-written list)

The dropdowns do not have to repeat the enum — the backend already
exposes it:

```
GET /api/contracts/status/          -> counts per status (now includes "expired")
```

and the serializer sends the allowed values on every contract row, so
one request is enough to build the options. A shared helper
(`getContractStatusOptions()`) that both modals use would stop this
class of bug for good.

Until then: add `{ value: 'Expired', label: 'Expired' }` to the two
lists above.

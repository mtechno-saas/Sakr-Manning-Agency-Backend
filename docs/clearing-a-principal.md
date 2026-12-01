# Clearing the Principal of a CV submission

## The symptom

In **Crew Management**, open a seafarer (eye icon → *Principal Placement*),
clear the **"Applying to Principal"** select and save — the Principal is
still there. Nothing changes and nothing is reported as an error.

## Why

The modal sends the Principal as a **string**, and the API read an empty
string as *"the admin did not choose a Principal"* — so the current value
was kept:

| the modal sends | the API did | the API does now |
|---|---|---|
| `{"company": ""}` | kept the current Principal (**not** cleared) | **clears the Principal** ✅ |
| `{"company": null}` | cleared the Principal ✅ | clears the Principal ✅ |
| `{"company": "Costa Crociere S.p.A."}` | resolves the name → sets it | resolves the name → sets it |

The blank has to be understood against what the modal actually sends:

* the modal is filled with the record's **current** Principal — its *name*
  from the detail payload, its *id* from the list row — so an untouched
  Principal always travels as a **non-blank** value;
* the `Select` never blanks a value it cannot match (it falls back to
  the raw value), so the form cannot lose the Principal on its own;
* the only way a blank is produced is the admin pressing
  **"Clear selection"** in the dropdown.

So a blank that arrives on an update **is** the clear the admin asked for,
and the API honours it.

Verified live on cv 892 (Ahmed / Costa Crociere / Waiter) before the fix:

```
PATCH {"company": ""}    -> company unchanged  (the bug)
PATCH {"company": null}  -> Principal cleared  (the REST contract)
```

## The rules

1. **A blank `company` on an update clears the Principal.** Nothing else on
   the submission changes (the position and the seafarer stay).
2. **An explicit `null` clears it too** — that is the REST contract and
   what any other client should send.
3. **A PATCH that does not mention `company` at all leaves it alone** —
   that is the "untouched" case.
4. **A blank never reaches a name lookup.** `""` is a substring of every
   name, so the old "exact match, then *contains*" fallback matched every
   row and `.first()` returned an arbitrary one — which is how a CV
   submission ended up attached to the first Principal in the list
   ("3 SEAS SHIPPING") with no error anywhere. The blank is turned into
   `None` *before* the lookup.
5. **A blank on a create means "not chosen"** — there is nothing to clear,
   and the row is created without a Principal (never with an arbitrary
   one).

`position`, `ship` and `reviewed_by` keep the older behaviour: a blank
means "not chosen" and the field keeps its current value. Only the
Principal was changed, because it is the one field the dashboard clears
in place.

## The frontend change (optional now)

`src/components/dashboard/Components/Modal/CVSubmissionFormModal.jsx`
— the `useFormModal({...})` call already has a `transformBeforeSave`
hook. Sending an explicit `null` makes the intent unambiguous and is
what the API documents:

```diff
   } = useFormModal({
     fieldConfig: enrichedFieldConfig,
     record: submission,
     onSave,
     onClose,
     successMessage: (isEdit) =>
       isEdit ? "Submission updated successfully" : "Submission created successfully",
+    // An empty string means "not chosen" to the API: it keeps the current
+    // Principal.  When the admin CLEARS the Principal, say so explicitly
+    // with a null -- that is what clears it.
+    transformBeforeSave: (data) => {
+      if (!data.company && submission?.company) {
+        data.company = null;
+      }
+      return data;
+    },
   });
```

The patch is in
`frontend-handoffs/FIX-clear-principal-in-placement-modal.patch`.
**It is not required any more** — the backend honours the blank — but it
is still the cleaner contract, and it protects the other FK selects in
that modal (`position`, `ship`, `reviewed_by`), which keep the "blank =
not chosen" rule.

> Do **not** change `Select.jsx` to emit `null` for every cleared select.
> The Seafarer select would then be able to send `user: null` and the
> application would lose its seafarer.

## The backend changes that ship with this

1. **A blank name never renames a row.** `company_name_input`,
   `position_name_input` and `reviewed_by_name` are ignored when blank, so
   a Principal can never be renamed to "" (that would wipe the name of
   every application attached to it) and a reviewer's first name can never
   be wiped.
2. **The list and the detail expose the same keys.** The list used to
   report `company` / `position` as the FK id with no id sibling, while
   the detail reported the *name* with `company_id` / `position_id`
   next to it. The list now carries `company_id`, `position_id`,
   `ship_id` and `reviewed_by_id` as well, so a client can read the same
   key whichever endpoint it used — and the selects can be filled with the
   id they need.

## Until the backend is deployed

Clear the Principal through the API:

```bash
curl -X PATCH "https://backend.sakrshipping.com/api/cv-submissions/<id>/" \
  -H "Authorization: Bearer <admin JWT>" \
  -H "Content-Type: application/json" \
  --data-binary '{"company": null}'
```

Or with the repeatable command (dry run by default):

```bash
python3 manage.py clear_auto_assigned_principals          # preview
python3 manage.py clear_auto_assigned_principals --apply  # write
```

## Tests

`api/tests.py`

* `ClearPrincipalTests` (9 tests) — an explicit null clears the
  Principal, a blank clears it, a blank `company_id` clears it, a PATCH
  without a Principal keeps it, a Principal sent by name is still
  resolved, clearing keeps the position and the seafarer, a blank name
  never renames a Principal or a reviewer, and the list exposes the same
  FK ids as the detail.
* `BlankForeignKeyLookupTests` (5 tests) — an empty Principal never
  attaches the first company, an empty position never picks the first
  rank, a blank ship is not filled in, and a real Principal is still
  resolved by name.

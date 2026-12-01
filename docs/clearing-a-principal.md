# Clearing the Principal of a CV submission

## The symptom

In **Crew Management**, open a seafarer (eye icon → *Principal Placement*),
clear the **"Applying to Principal"** select and save — the Principal is
still there. Nothing changes and nothing is reported as an error.

## Why

The modal sends the Principal as a **string**, and the API reads an empty
string as *"the admin did not choose a Principal"* — so the current value
is kept:

| the modal sends | the API does |
|---|---|
| `{"company": ""}` | keeps the current Principal (**not** cleared) |
| `{"company": null}` | clears the Principal ✅ |
| `{"company": "Costa Crociere S.p.A."}` | resolves the name → sets it |

The blank is there on purpose: the dashboard's forms send `""` for **every**
select the admin did not touch, and an empty string used to fall through
to a `"contains"` lookup that matched *every* row and attached the first
Principal in the list to the application (the "3 SEAS SHIPPING" bug — see
`api/serializer.py`, the blank-value drop).

The problem: **the API cannot tell "cleared" from "untouched"** — both
arrive as `""`. So the frontend has to say it explicitly.

## What the frontend has to change

`src/components/dashboard/Components/Modal/CVSubmissionFormModal.jsx`
— the `useFormModal({...})` call already has a `transformBeforeSave`
hook for exactly this:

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

One line of logic, no backend change needed — the API already clears the
Principal on an explicit `null` (verified live).

The same applies to the other FK selects in that modal if they ever need
to be cleared (`position`, `ship`, `reviewed_by`): send `null` instead of
`""`.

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

## Until the frontend is updated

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

`api/tests.py` — `ClearPrincipalTests` (6 tests): an explicit null clears
the Principal and keeps the position and the seafarer, a blank keeps the
current Principal, a blank name never renames a Principal or a reviewer,
and the list exposes the same FK ids as the detail.

# The Travel Documents table showed other seafarers' documents

## The symptom

A seafarer is uploaded with **Parse CV**, the admin opens the CV and
scrolls to **Travel Documents & Attachments** — and the table lists
passports, visas and seaman books that belong to **other people**:

| Document Type | Document No. | Issue Date | Expiry Date |
|---|---|---|---|
| Brazil | 372505MT | | |
| Cyprus | CY 341229 | 28-02-2022 | 28-02-2032 |
| Cyprus | CY 385388 | 14-08-2024 | 13-08-2034 |
| Cyprus | CY 341229 | 28-02-2022 | 28-02-2032 |
| Liberian Seaman's Book | 1810538 | 26-06-2023 | 26-06-2028 |
| Panama Seaman's Book | P0129437A | 21-08-2024 | 07-12-2029 |
| … | | | |

The rows are in id order — it is the **whole table**, unfiltered.

## Why

The admin form loads a crew member's travel documents with

```
GET /api/users/personal-documents/?user=<id>
```

(`src/services/Form/documentService.js` — the same shape it uses for the
courses, the sea services, the references, the languages, the licences,
the vaccinations and the next of kin).

`PersonalDocumentViewSet.get_queryset()` ignored the parameter:

```python
def get_queryset(self):
    user = self.request.user
    if user.role in ['Admin', 'HR Manager', 'Recruiter']:
        return PersonalDocument.objects.all()     # ← every document
    return PersonalDocument.objects.filter(user=user)
```

For a staff account the list was **every travel document in the system**.
Every other viewset the form loads honours `?user=` — this one was the
only one that did not.

Verified live before the fix (`?user=1837` returned 17 rows belonging to
7 different seafarers — ids 102, 1788, 2466, 2546, 2554, 2698, 2796).

## The fix

`get_queryset()` honours `?user=` for the staff roles:

```python
if user.role in ['Admin', 'HR Manager', 'Recruiter']:
    target_id = self.request.query_params.get('user')
    if target_id:
        try:
            return PersonalDocument.objects.filter(user_id=int(target_id))
        except (TypeError, ValueError):
            pass
    return PersonalDocument.objects.all()
return PersonalDocument.objects.filter(user=user)   # an employee: own only
```

An **employee** can never ask for somebody else's documents — `?user=` is
a staff convenience, not a way to read another seafarer's passport. The
role-based behaviour without the parameter is unchanged (the
expiring-documents panel needs an admin to see everything).

## The same hole in the other seven endpoints

While checking this, the same parameter turned out to be honoured for
**everyone** — including an employee — on the seven sibling endpoints the
same form loads:

| endpoint | what an employee could read |
|---|---|
| `/api/users/references/` | another seafarer's references (a name, a phone number, an address) |
| `/api/users/sea-services/` | another seafarer's service history |
| `/api/users/user-languages/` | another seafarer's language records |
| `/api/users/next-of-kin/` | another seafarer's emergency contacts |
| `/api/courses/` | another seafarer's courses |
| `/api/my-licenses/` | another seafarer's licences |
| `/api/vaccinations/` | another seafarer's vaccination records |

`NextOfKinViewSet` even had the comment *"Employees still get their own"*
— the code did the opposite: the `?user=` branch ran **before** the role
check.

The vaccinations endpoint had it too, and its `IsOwner` permission class
does **not** cover it: `has_object_permission` only guards one record
(PATCH/DELETE), it does not filter the LIST. Its own comment claimed
*"the security boundary is the user's role, not the URL parameter"* — for
the list, that was not true.

All seven siblings now apply the filter only for a staff account; an
employee always gets their own records. The staff behaviour is unchanged.

## The write side, as a side effect

Six of those endpoints have no object permission class at all — only
`IsAuthenticated`.  Before this change an employee could therefore
**PATCH** another seafarer's reference / sea service / language / next
of kin / course / licence by asking for it with `?user=<id>`: the record
was in the queryset, and nothing else stopped the write.  Now the
record is not in the employee's queryset, so the write is a 404 and the
data stays untouched.

The vaccinations endpoint keeps its **403**: for a PATCH / PUT / DELETE
the object lookup is not limited to the employee's own rows, so `IsOwner`
is the one that refuses — exactly as before this change (the object has
to be *found* for the permission class to reject it).  A GET of
somebody else's record stays a 404.

## Still open (write side)

`perform_create` still takes the `user` from the request payload, so an
employee can **create** a reference / course / licence / sea service
against somebody else's id. That does not leak data — it only writes a
row the employee then cannot read — so it is left alone here rather than
changing six write paths in a commit about the read side.

## Where the CV's own travel documents live

The passport and the seaman book of a parsed CV are **not**
`PersonalDocument` rows — they are the user's own columns, and the form
shows them in the **Passport Details** and **Seaman Book** blocks above
the table:

| parsed from the CV | written to | shown in |
|---|---|---|
| Passport | `Users.passport_no`, `passport_issue_date`, … | the *Passport Details* block |
| Seaman Book | `Users.seaman_book_no`, … | the *Seaman Book* block |
| Other Seaman Book | `Users.other_seaman_book_no`, … | the *Other Seaman Book* block |
| anything else (a visa, a second passport) | a `PersonalDocument` row | the *Travel Documents* table |

That is why a CV with only a passport and a seaman book leaves the table
empty — there is no extra document to list — while the passport and the
seaman book show up in their own blocks. The CV submission's own view
(the eye icon) shows the parsed travel documents as they came out of the
CV.

## Tests

`api/tests.py`

* `PersonalDocumentUserFilterTests` (8 tests) — the admin, the HR manager
  and the recruiter each get only the requested crew member's documents;
  another crew member's documents are not in the list; the crew member
  gets their own; without the parameter an admin still sees every
  document; an employee never sees another crew member's documents; a
  broken parameter does not break the request.
* `StaffOnlyUserFilterTests` (3 tests) — an employee cannot read another
  crew member's records through any of the seven sibling endpoints, still
  gets their own, and an admin may look at another crew member's.

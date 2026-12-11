# A Job Order's status has to follow its positions

## The symptom

The **Job Vacancies** table showed a row that could not be true:

| REQUIRED | SIGNED | REMAINING | STATUS |
|---|---|---|---|
| 13 | 1 | 12 | **Full Filled** |

12 slots were still open, but the order said "Full Filled".

## Why

`JobOrder.is_fully_filled()` still spoke the **old** language:

```python
# pos.quantity is the POST-decrement value (= remaining slots).
if pos.quantity > 0:
    return False        # ← "still has open slots"
```

That was true before the *qty-display patch*: creating a contract
**decremented** `JobOrderPosition.quantity`, so it held the number of
slots still open. The patch changed that — `quantity` is now the
**required total** and it is never decremented (`remaining_slots` is a
computed field, `quantity - filled_slots`).

So the method read a required total as a remaining count:

* every position with `quantity > 0` looked "not filled" → the
  auto-flip to "Full Filled" never fired, and
* an order that *had* been filled kept its "Full Filled" status
  forever, because nothing re-evaluated it when the position was
  edited (13 required instead of 1).

The 5 tests that guarded this behaviour had been failing for a while —
they were written against the old model.

## The fix

### 1. One definition of "filled"

```python
# companies/models.py
class JobOrderPosition(models.Model):
    FILLED_CONTRACT_STATUSES = ("Active", "Signed")

    def filled_slot_count(self) -> int:
        """How many of this position's slots are taken."""
        return len([c for c in self.contracts.all()
                     if c.status in self.FILLED_CONTRACT_STATUSES])
```

`Active` / `Signed` — the **same** set the dashboard's SIGNED column
counts, so "REMAINING = 0" and "Full Filled" always agree.

### 2. `is_fully_filled()` reads the current model

```python
for pos in positions:
    if not pos.quantity or pos.quantity <= 0:
        continue                    # legacy / imported row: skip, don't block
    if pos.filled_slot_count() < pos.quantity:
        return False
return True
```

### 3. One place that reconciles the status

```python
# companies/models.py
def refresh_status_from_fill(self):
    if self.status not in ("Open", "Full Filled"):
        return False                # a "Close" order is never touched
    truth = "Full Filled" if self.is_fully_filled() else "Open"
    ...
```

It is called from every path that changes how full the order is:

| path | where |
|---|---|
| a contract is created | `ContractSerializer.create` |
| a contract's status changes (Signed → Cancelled frees the slot) | `ContractSerializer.update` |
| a contract is deleted | `ContractViewSet.perform_destroy` |
| a position is created | `JobOrderPositionViewSet.perform_create` |
| a position is edited (the quantity!) | `JobOrderPositionViewSet.perform_update` |
| a position is deleted | `JobOrderPositionViewSet.perform_destroy` |

### 4. The status dropdown in the table now works

The Job Vacancies table PATCHes `{"status": ...}` **on the position**
(`jobOrdersApi.updateJobPosition`) — but the position's `status` was a
read-only mirror of the order's status, so the dropdown did nothing at
all. It is now writable and writes through to the parent Job Order
(the status belongs to the order — every position row of that order
shows it).

### 5. The repair command

```bash
python manage.py sync_job_order_status --dry-run   # preview
python manage.py sync_job_order_status              # apply
```

It now reconciles with the corrected `is_fully_filled()` and **skips
closed orders** (before, it would have reopened a "Close" order).

## Tests

* `JobOrderAutoFullFilledStatusTests` (5) — the flip up on the last
  slot, the flip back on delete, "stays Open" when the position needs
  more than one, the idempotent no-op, and the legacy `quantity=0`
  position not blocking the order.
* `SyncJobOrderStatusCommandTests` (6) — the under-filled order goes
  back to "Open", the fully filled one becomes "Full Filled", the
  correct one is untouched, `--dry-run` writes nothing, and a **closed**
  order is left alone.
* `JobOrderStatusReconcileTests` (9) — the stale "Full Filled" is
  reconciled, editing the quantity reconciles both ways, a contract
  status change reconciles both ways, deleting a contract reconciles,
  a closed order is never reconciled, the status dropdown writes
  through to the order, a bogus status is rejected, and the position
  row shows the order's status.

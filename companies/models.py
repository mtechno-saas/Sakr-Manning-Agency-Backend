from django.db import models
from core.models import Flag, CompanyType

class Company(models.Model):
    STATUS_CHOICES = [
        ('Active', 'Active'),
        ('Inactive', 'Inactive'),
        ('Prospect', 'Prospect'),
    ]

    company_name = models.CharField(max_length=200, unique=True)
    company_type = models.ForeignKey(
        CompanyType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='companies'
    )
    open_positions = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Active')
    contact_email = models.EmailField()
    contact_phone = models.CharField(max_length=50, blank=True, null=True)
    owner = models.CharField(max_length=255, blank=True, null=True)
    contact_person = models.CharField(
        max_length=200, blank=True, null=True,
        help_text="Primary contact name at the company",
    )
    alt_phone = models.CharField(
        max_length=50, blank=True, null=True,
        help_text="Alternative phone number",
    )
    address = models.TextField(
        blank=True, null=True,
        help_text="Full postal address",
    )
    notes = models.TextField(
        blank=True, null=True,
        help_text="Internal notes about this company",
    )
    website = models.URLField(max_length=255, blank=True, null=True, help_text="Company website URL")
    company_flag = models.ForeignKey(
        Flag,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='companies_with_flag',
        help_text="Country flag / nationality of the company"
    )
    hourly_rate = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)  # 💰 hourly rate
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Company'
        verbose_name_plural = 'Companies'
        ordering = ['company_name']

    def __str__(self):
        return self.company_name


class JobOrder(models.Model):
    """
    Step 1: Client Management & Job Order Control
    Represents a formal manpower request from a Shipowner/Manager.
    """
    STATUS_CHOICES = [
        ('Open', 'Open / Sourcing'),
        ('Close', 'Closed'),
        ('Full Filled', 'Full Filled'),
    ]

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='job_orders')
    ship = models.ForeignKey('ships.Ship', on_delete=models.SET_NULL, null=True, blank=True, related_name='job_orders')
    reference_number = models.CharField(max_length=50, unique=True, help_text="e.g. JO-2024-001")
    request_date = models.DateField()
    target_joining_date = models.DateField()

    # Details from workflow Step 1B
    vessel_type_override = models.CharField(max_length=100, blank=True, help_text="Override if different from ship's default")
    trading_area = models.CharField(max_length=100, blank=True)

    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='Open')
    notes = models.TextField(blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-request_date']

    def __str__(self):
        return f"{self.reference_number} - {self.company.company_name}"

    def is_fully_filled(self) -> bool:
        """
        True when every position under this job order has been fully
        filled.

        `JobOrderPosition.quantity` is the REQUIRED TOTAL -- it is NOT
        decremented when a contract is created (see the qty-display patch
        in api/serializer.py: `remaining_slots` is a computed field,
        quantity - filled_slots).

        The "signed" slot count is the number of contracts in a
        slot-holding status (Active / Signed) -- the SAME number the
        dashboard shows in the SIGNED column, so "remaining = 0" and
        "Full Filled" always agree.

        So a position is filled when  filled >= quantity.

        NOTE: this method used to read `pos.quantity` as the REMAINING
        slots (the pre-qty-display-patch model, where creating a
        contract decremented it).  Under the current model that made
        every position with quantity > 0 look "not filled", so:
          * the auto-flip to "Full Filled" never fired, and
          * an order that WAS filled kept the stale "Full Filled" status
            forever (the Job Vacancies table showed REQUIRED 13 /
            SIGNED 1 / REMAINING 12 with status "Full Filled").

        Positions with quantity <= 0 (legacy / imported rows, e.g. the
        ETO position on HORIZON ATHANASIA in the 2026-09-04 incident)
        are SKIPPED, not failed -- they don't block the order.

        No positions at all -> not "fully filled" (no work was
        requested to begin with).
        """
        positions = list(self.positions.all())
        if not positions:
            return False
        # Positions with quantity <= 0 are SKIPPED (legacy / imported rows:
        # "no slots requested"). If EVERY position is skipped, nothing was
        # requested at all -> the order is not filled, it is empty. Without
        # the counter below the loop would fall through and report "filled",
        # which promoted an order that had no open slot to "Full Filled".
        considered = 0
        for pos in positions:
            # Legacy / data-quality edge case: quantity <= 0 means
            # "no slots requested" -> skip, don't block the order.
            if not pos.quantity or pos.quantity <= 0:
                continue
            considered += 1
            if pos.filled_slot_count() < pos.quantity:
                return False
        return considered > 0

    def refresh_status_from_fill(self):
        """
        Reconcile this order's `status` with the truth.

          - every position filled  -> "Full Filled"
          - otherwise             -> "Open"

        Only "Open" and "Full Filled" are reconciled: a "Close" order was
        closed on purpose and is never touched.

        Returns True when the status was changed.
        """
        if self.status not in ("Open", "Full Filled"):
            return False
        truth = "Full Filled" if self.is_fully_filled() else "Open"
        if truth == self.status:
            return False
        self.status = truth
        self.save(update_fields=["status", "updated_at"])
        return True


class JobOrderPosition(models.Model):
    """
    Specific ranks required within a Job Order.
    Step 1C: Confirm rank, salary scale, etc.
    """
    job_order = models.ForeignKey(JobOrder, on_delete=models.CASCADE, related_name='positions')
    rank = models.ForeignKey('api.Rank', on_delete=models.SET_NULL, null=True)
    quantity = models.PositiveIntegerField(default=1)
    
    salary_min = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    salary_max = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=10, default='USD')
    
    contract_duration_months = models.PositiveIntegerField(default=6)
    remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # The list endpoint is paginated (PageSizePagination, 50 rows/page
        # by default). Without a deterministic order the page boundaries
        # can drift - a row may show up on two pages or on none.
        # `id` keeps the current insertion order and makes it stable.
        ordering = ["id"]

    def __str__(self):
        return f"{self.rank} ({self.quantity}) for {self.job_order.reference_number}"

    #: Contract statuses that count as "this slot is taken" -- the SAME
    #: set the dashboard's SIGNED column counts, so "remaining = 0" and
    #: "Full Filled" always agree.
    FILLED_CONTRACT_STATUSES = ("Active", "Signed")

    def filled_slot_count(self) -> int:
        """How many of this position's slots are taken."""
        return len([
            c for c in self.contracts.all()
            if c.status in self.FILLED_CONTRACT_STATUSES
        ])


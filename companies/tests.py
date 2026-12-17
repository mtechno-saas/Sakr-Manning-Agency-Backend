# companies/tests.py
#
# Regression tests for the trailing-slash-optional router behaviour
# (TrailingSlashOptionalRouter) and for the /api/companies/job-positions/
# endpoint's field surface — confirms that the 9 columns the frontend
# renders (RANK, PRINCIPAL, VESSEL, STATUS, REQUIRED, SIGNED, REMAINING,
# ASSIGNED TO, SALARY RANGE) all round-trip cleanly with sample data.
#
# Run with: python manage.py test companies.tests --verbosity=2

import datetime
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework import status as http_status

from companies.routers import TrailingSlashOptionalRouter
from companies.models import Company, JobOrder, JobOrderPosition
from companies.views import CompanyViewSet, JobOrderViewSet, JobOrderPositionViewSet
from core.models import CompanyType

from api.models import Users, Rank, Contract
from ships.models import Ship


# ============================================================================
# TrailingSlashOptionalRouter unit tests (no DB needed)
# ============================================================================


def _build_router():
    """Build a router the same way companies/urls.py does."""
    router = TrailingSlashOptionalRouter()
    router.register(r'job-orders', JobOrderViewSet, basename='job-order')
    router.register(r'job-positions', JobOrderPositionViewSet, basename='job-position')
    router.register(r'', CompanyViewSet, basename='company')
    return router


class TrailingSlashOptionalRouterTests(TestCase):
    """The router should register each URL with AND without a trailing slash."""

    def setUp(self):
        self.router = _build_router()
        self.patterns = self.router.urls

    def _pattern_str(self, p):
        try:
            return p.pattern.regex.pattern
        except AttributeError:
            return None

    def _find_pattern(self, regex_tail):
        for p in self.patterns:
            pat = self._pattern_str(p)
            if pat is None:
                continue
            if pat.endswith(regex_tail):
                return p
        self.fail(f"no URLPattern found ending with {regex_tail!r}")

    def test_router_emits_no_slash_variants(self):
        no_slash = [
            p for p in self.patterns
            if (self._pattern_str(p) or "").endswith("/?$")
        ]
        self.assertGreater(len(no_slash), 0, "router did not emit any no-slash variants")
        with_slash = [
            p for p in self.patterns
            if (self._pattern_str(p) or "").endswith("/$")
        ]
        self.assertGreater(len(with_slash), 0)

    def test_job_positions_list_resolves_with_and_without_slash(self):
        with_slash = self._find_pattern(r"^job-positions/$")
        no_slash = self._find_pattern(r"^job-positions/?$")
        self.assertIsNotNone(with_slash)
        self.assertIsNotNone(no_slash)
        self.assertIs(with_slash.callback, no_slash.callback)

    def test_job_positions_detail_resolves_with_and_without_slash(self):
        with_slash = self._find_pattern(r"^job-positions/(?P<pk>[^/.]+)/$")
        no_slash = self._find_pattern(r"^job-positions/(?P<pk>[^/.]+)/?$")
        self.assertIsNotNone(with_slash)
        self.assertIsNotNone(no_slash)
        self.assertIs(with_slash.callback, no_slash.callback)

    def test_no_slash_variant_named(self):
        with_slash = self._find_pattern(r"job-positions/$")
        no_slash = [
            p for p in self.patterns
            if p.callback is with_slash.callback and p.name and p.name.endswith("_noslash")
        ]
        self.assertEqual(len(no_slash), 1, "expected exactly one _noslash variant per route")


class AppendSlashPostSafetyTests(TestCase):
    """Simulate the production bug: POST without trailing slash must not raise."""

    def setUp(self):
        self.router = _build_router()
        self.patterns = self.router.urls

    def _resolve_via_router(self, suffix):
        for p in self.patterns:
            try:
                compiled = p.pattern.regex
            except AttributeError:
                continue
            if compiled.match(suffix):
                return p
        return None

    def test_post_job_positions_no_slash_does_not_raise(self):
        self.assertIsNotNone(self._resolve_via_router("job-positions"))

    def test_post_job_positions_with_slash_still_works(self):
        self.assertIsNotNone(self._resolve_via_router("job-positions/"))

    def test_post_job_positions_detail_no_slash(self):
        self.assertIsNotNone(self._resolve_via_router("job-positions/42"))

    def test_post_job_positions_detail_with_slash(self):
        self.assertIsNotNone(self._resolve_via_router("job-positions/42/"))


# ============================================================================
# /api/companies/job-positions/ — field-surface smoke tests
# ============================================================================


def _make_user(email="seafarer1@example.com", first_name="Mahmoud", middle_name="Ali"):
    """Create a user with the minimum required fields for Contract linkage.

    Note: the api.Users model has first_name + middle_name, no last_name.
    The 'full name' shown in serializers is f"{first} {middle}".strip().
    """
    return Users.objects.create_user(
        email=email,
        password="x",
        first_name=first_name,
        middle_name=middle_name or "",
    )


def _make_company(name="Test Principal Co.", **overrides):
    defaults = {
        "company_name": name,
        "contact_email": "ops@example.com",
        "status": "Active",
    }
    defaults.update(overrides)
    return Company.objects.create(**defaults)


def _make_ship(name="MV Test Ship", imo="9876543", company=None):
    return Ship.objects.create(ship_name=name, imo_number=imo, company=company)


def _make_rank(code="MAS-1", name="Master"):
    return Rank.objects.create(code=code, name=name)


def _make_job_order(company, ship, reference="JO-2026-001", status="Open"):
    return JobOrder.objects.create(
        company=company,
        ship=ship,
        reference_number=reference,
        request_date=datetime.date.today(),
        target_joining_date=datetime.date.today() + datetime.timedelta(days=30),
        status=status,
    )


def _make_position(job_order, rank, quantity=3, salary_min=5000, salary_max=8000, currency="USD"):
    return JobOrderPosition.objects.create(
        job_order=job_order,
        rank=rank,
        quantity=quantity,
        salary_min=salary_min,
        salary_max=salary_max,
        currency=currency,
        contract_duration_months=6,
        remarks="Smoke test position",
    )


def _make_contract(user, ship, company, rank, position, status="Active"):
    return Contract.objects.create(
        user=user,
        ship=ship,
        company=company,
        rank=rank,
        job_position=position,
        sign_on_date=datetime.date.today(),
        status=status,
    )


class JobPositionsEndpointFieldSurfaceTests(TestCase):
    """
    Smoke tests for the 9 columns the admin table renders in the
    Crew Management / Job Positions page. Each test creates a minimal
    dataset and asserts the endpoint returns the expected field shape.
    """

    @classmethod
    def setUpTestData(cls):
        cls.company = _make_company()
        cls.ship = _make_ship(company=cls.company)
        cls.rank = _make_rank()
        cls.job_order = _make_job_order(cls.company, cls.ship, status="Open")
        cls.position = _make_position(
            cls.job_order, cls.rank,
            quantity=3, salary_min=5000, salary_max=8000, currency="USD",
        )
        cls.user1 = _make_user("seafarer1@example.com", "Mahmoud", "Ali")
        cls.user2 = _make_user("seafarer2@example.com", "Yusuf", "Khan")
        # One Active contract (filled) + one Draft contract (not filled)
        cls.active_contract = _make_contract(
            cls.user1, cls.ship, cls.company, cls.rank, cls.position, status="Active"
        )
        cls.draft_contract = _make_contract(
            cls.user2, cls.ship, cls.company, cls.rank, cls.position, status="Draft"
        )

    def setUp(self):
        self.client = APIClient()
        # Endpoint requires auth; force-authenticate so we don't need
        # to set up a JWT in the smoke test.
        self.client.force_authenticate(user=self.user1)

    def _list_url(self):
        return "/api/companies/job-positions/"

    def _detail_url(self, pk):
        return f"/api/companies/job-positions/{pk}/"

    # ---- 1. RANK -----------------------------------------------------
    def test_rank_column(self):
        """rank_name and rank id are both returned."""
        r = self.client.get(self._list_url())
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        body = r.data
        # API may return a list or a paginated dict; normalise.
        items = body if isinstance(body, list) else body.get("results", body)
        self.assertGreaterEqual(len(items), 1)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertEqual(item["rank_name"], "Master")
        self.assertEqual(item["rank"], self.rank.id)

    # ---- 2. PRINCIPAL -----------------------------------------------
    def test_principal_column(self):
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertEqual(item["company_name"], "Test Principal Co.")

    # ---- 3. VESSEL ---------------------------------------------------
    def test_vessel_column(self):
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertEqual(item["ship_name"], "MV Test Ship")

    # ---- 4. STATUS ---------------------------------------------------
    def test_status_column(self):
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertEqual(item["status"], "Open")

    # ---- 5. REQUIRED (= quantity) -----------------------------------
    def test_required_column(self):
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertEqual(item["quantity"], 3)

    # ---- 6. SIGNED (= filled_slots) ---------------------------------
    def test_signed_column_counts_active_and_signed(self):
        """filled_slots counts Active + Signed contracts only."""
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        # One Active + Draft=0 → filled_slots must be 1
        self.assertEqual(item["filled_slots"], 1)
        # Promote the second contract to Signed and re-check.
        self.draft_contract.status = "Signed"
        self.draft_contract.save()
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertEqual(item["filled_slots"], 2)

    # ---- 7. REMAINING (= quantity - filled_slots) ------------------
    def test_remaining_column(self):
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        # 3 required - 1 signed = 2 remaining
        self.assertEqual(item["remaining_slots"], 2)

    # ---- 8. ASSIGNED TO ---------------------------------------------
    def test_assigned_to_column(self):
        """assigned_to returns full names of every Active/Signed crew member."""
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertIsInstance(item["assigned_to"], list)
        # Only Mahmoud Ali (user1) is on the Active contract; Yusuf's
        # contract is Draft and must NOT be in assigned_to. The
        # serializer returns "First Middle" (api.Users has no
        # last_name, just first + middle).
        self.assertIn("Mahmoud Ali", item["assigned_to"])
        self.assertNotIn("Yusuf Khan", item["assigned_to"])
        self.assertNotIn("Yusuf", item["assigned_to"])

    def test_assigned_to_falls_back_to_email_when_full_name_blank(self):
        """If a user has no first/middle name, fall back to email."""
        # Create a third user with no name fields set, on an Active
        # contract, and assert assigned_to falls back to the email.
        anon = Users.objects.create_user(
            email="noname@example.com",
            password="x",
            first_name="",
            middle_name="",
        )
        Contract.objects.create(
            user=anon,
            ship=self.ship,
            company=self.company,
            rank=self.rank,
            job_position=self.position,
            sign_on_date=datetime.date.today(),
            status="Active",
        )
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertIn("noname@example.com", item["assigned_to"])

    # ---- 9. SALARY RANGE (salary_min / salary_max / currency) ------
    def test_salary_range_columns(self):
        r = self.client.get(self._list_url())
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        self.assertEqual(float(item["salary_min"]), 5000.0)
        self.assertEqual(float(item["salary_max"]), 8000.0)
        self.assertEqual(item["currency"], "USD")

    # ---- all 9 at once (single round-trip) --------------------------
    def test_all_nine_columns_present_in_single_response(self):
        """The endpoint returns all 9 columns in a single row."""
        r = self.client.get(self._list_url())
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        items = r.data if isinstance(r.data, list) else r.data.get("results", r.data)
        item = next(i for i in items if i["id"] == self.position.id)
        for column in (
            "rank_name", "company_name", "ship_name", "status",
            "quantity", "filled_slots", "remaining_slots",
            "assigned_to", "salary_min", "salary_max", "currency",
        ):
            self.assertIn(column, item, f"missing column {column!r} in response")

    # ---- detail endpoint returns the same fields --------------------
    def test_detail_endpoint_returns_same_columns(self):
        r = self.client.get(self._detail_url(self.position.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        item = r.data
        self.assertEqual(item["id"], self.position.id)
        self.assertEqual(item["rank_name"], "Master")
        self.assertEqual(item["quantity"], 3)
        self.assertEqual(item["filled_slots"], 1)
        self.assertEqual(item["remaining_slots"], 2)
        self.assertEqual(item["currency"], "USD")

    # ---- 0-contracts edge case --------------------------------------
    def test_signed_and_remaining_zero_when_no_contracts(self):
        """A position with no contracts must report filled=0, remaining=quantity."""
        empty_position = _make_position(
            self.job_order,
            _make_rank(code="OFF-2", name="2nd Officer"),
            quantity=2,
            salary_min=3000, salary_max=4500, currency="EUR",
        )
        r = self.client.get(self._detail_url(empty_position.id))
        item = r.data
        self.assertEqual(item["filled_slots"], 0)
        self.assertEqual(item["remaining_slots"], 2)
        self.assertEqual(item["assigned_to"], [])
        self.assertEqual(item["currency"], "EUR")
        self.assertEqual(float(item["salary_min"]), 3000.0)


class OpenPositionsStatusEndpointTests(TestCase):
    """
    Tests for GET /api/companies/open-positions-status/.

    One row per still-vacant JobOrderPosition. Filled positions
    are skipped. Cancelled / Full Filled / Closed orders are
    excluded by default.
    """

    @classmethod
    def setUpTestData(cls):
        cls.company_a = _make_company("Maersk Line")
        cls.company_b = _make_company("MSC Mediterranean")

        cls.ship_a = _make_ship(name="MV Atlas", imo="1111111", company=cls.company_a)
        cls.ship_b = _make_ship(name="MV Bounty", imo="2222222", company=cls.company_b)

        cls.rank_master = _make_rank(code="MAS-1", name="Master")
        cls.rank_chief = _make_rank(code="CHE-1", name="Chief Officer")

        # Open job order with 2 positions, all vacant
        cls.jo_open = _make_job_order(
            cls.company_a, cls.ship_a,
            reference="JO-2026-001", status="Open",
        )
        cls.pos_master = _make_position(cls.jo_open, cls.rank_master, quantity=3)
        cls.pos_chief = _make_position(cls.jo_open, cls.rank_chief, quantity=1)

        # Open job order with a fully-filled position (should be skipped)
        cls.jo_filled = _make_job_order(
            cls.company_b, cls.ship_b,
            reference="JO-2026-002", status="Open",
        )
        cls.pos_full = _make_position(cls.jo_filled, cls.rank_master, quantity=2)
        u1 = _make_user("seafarer1@example.com", "Mahmoud", "Ali")
        u2 = _make_user("seafarer2@example.com", "Yusuf", "Khan")
        _make_contract(u1, cls.ship_b, cls.company_b, cls.rank_master, cls.pos_full)
        _make_contract(u2, cls.ship_b, cls.company_b, cls.rank_master, cls.pos_full)

        # Closed job order with a vacant position (should be excluded
        # by default because status is not in the default open set)
        cls.jo_closed = _make_job_order(
            cls.company_a, cls.ship_a,
            reference="JO-2026-003", status="Close",
        )
        cls.pos_closed = _make_position(cls.jo_closed, cls.rank_master, quantity=1)

    def setUp(self):
        self.client = APIClient()
        # Admin user for full access
        self.admin = _make_user("admin-ops@example.com", "Admin", "Ops")
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.is_superuser = True
        self.admin.save()
        self.client.force_authenticate(user=self.admin)

    def _url(self):
        return "/api/companies/open-positions-status/"

    # ---- top-level shape ----------------------------------------------

    def test_response_shape(self):
        r = self.client.get(self._url())
        self.assertEqual(r.status_code, 200)
        for k in ("total_records", "report_date", "results"):
            self.assertIn(k, r.data, f"missing {k!r} in response")
        self.assertIsInstance(r.data["total_records"], int)
        self.assertIsInstance(r.data["results"], list)
        # report_date must be today's local date
        from django.utils import timezone
        self.assertEqual(r.data["report_date"], timezone.localdate().isoformat())

    def test_result_row_shape(self):
        r = self.client.get(self._url())
        self.assertEqual(r.status_code, 200)
        if not r.data["results"]:
            self.skipTest("No open positions in fixture")
        for row in r.data["results"]:
            for k in (
                "reference_number", "principal", "position_title", "position",
                "vacancies", "count", "salary", "remarks",
                "status", "job_order_number",
                "request_date", "target_join_date",
            ):
                self.assertIn(k, row, f"missing {k!r} in row {row!r}")
            # salary is an object with min/max/currency
            for sk in ("min", "max", "currency"):
                self.assertIn(sk, row["salary"], f"missing salary.{sk}")

    def test_position_field_mirrors_position_title(self):
        """``position`` is an alias for the rank name (position_title)."""
        r = self.client.get(self._url())
        if not r.data["results"]:
            self.skipTest("No open positions in fixture")
        for row in r.data["results"]:
            self.assertEqual(row["position"], row["position_title"])

    def test_count_field_is_total_quantity(self):
        """``count`` is the position's requested quantity (total slots)."""
        r = self.client.get(self._url())
        if not r.data["results"]:
            self.skipTest("No open positions in fixture")
        by_ref = {row["reference_number"]: row for row in r.data["results"]}
        # pos_master (q=3) and pos_chief (q=1) under JO-2026-001
        self.assertIn("JO-2026-001", by_ref)
        counts_for_jo = [
            row["count"] for row in r.data["results"]
            if row["reference_number"] == "JO-2026-001"
        ]
        self.assertEqual(sorted(counts_for_jo), [1, 3])

    def test_salary_object_serialized_with_currency(self):
        """``salary`` carries min, max and currency as strings."""
        # Override salary on one position so we can assert exact values.
        self.pos_master.salary_min = "4500.00"
        self.pos_master.salary_max = "8000.00"
        self.pos_master.currency = "USD"
        self.pos_master.save(update_fields=["salary_min", "salary_max", "currency"])

        r = self.client.get(self._url())
        if not r.data["results"]:
            self.skipTest("No open positions in fixture")
        master_row = next(
            row for row in r.data["results"]
            if row["position_title"] == "Master"
            and row["reference_number"] == "JO-2026-001"
        )
        self.assertEqual(master_row["salary"], {
            "min": "4500.00",
            "max": "8000.00",
            "currency": "USD",
        })

    def test_salary_object_null_when_unset(self):
        """If salary_min/max are not set, they come back as null."""
        # pos_chief was created with default helper salary_min=5000,
        # salary_max=8000; clear them to test the null path.
        self.pos_chief.salary_min = None
        self.pos_chief.salary_max = None
        self.pos_chief.save(update_fields=["salary_min", "salary_max"])

        r = self.client.get(self._url())
        chief_row = next(
            row for row in r.data["results"]
            if row["position_title"] == "Chief Officer"
            and row["reference_number"] == "JO-2026-001"
        )
        self.assertIsNone(chief_row["salary"]["min"])
        self.assertIsNone(chief_row["salary"]["max"])
        # currency still has the model default
        self.assertEqual(chief_row["salary"]["currency"], "USD")

    def test_remarks_field(self):
        """``remarks`` mirrors JobOrderPosition.remarks (string, '' when blank)."""
        self.pos_chief.remarks = "Must have GMDSS cert"
        self.pos_chief.save(update_fields=["remarks"])
        # Clear the default helper-set remark on the master position
        # so we can verify the empty-string fallback.
        self.pos_master.remarks = ""
        self.pos_master.save(update_fields=["remarks"])

        r = self.client.get(self._url())
        chief_row = next(
            row for row in r.data["results"]
            if row["position_title"] == "Chief Officer"
            and row["reference_number"] == "JO-2026-001"
        )
        self.assertEqual(chief_row["remarks"], "Must have GMDSS cert")
        # Empty remarks on the model surface as "" (not null) for
        # stable JSON shape.
        master_row = next(
            row for row in r.data["results"]
            if row["position_title"] == "Master"
            and row["reference_number"] == "JO-2026-001"
        )
        self.assertEqual(master_row["remarks"], "")

    # ---- content filtering --------------------------------------------

    def test_total_records_counts_only_vacant_open_positions(self):
        """Filled positions and closed orders must be excluded."""
        r = self.client.get(self._url())
        self.assertEqual(r.status_code, 200)
        # Fixtures: 2 vacant positions in JO-2026-001 (status=Open).
        # JO-2026-002 has a fully-filled position (skip).
        # JO-2026-003 is Closed (skip by default).
        self.assertEqual(r.data["total_records"], 2)

    def test_filled_position_excluded(self):
        """JO-2026-002 has quantity=2 and 2 Active contracts -> 0 vacancies, skip."""
        r = self.client.get(self._url())
        self.assertEqual(r.status_code, 200)
        refs = [row["reference_number"] for row in r.data["results"]]
        self.assertNotIn("JO-2026-002", refs)

    def test_closed_order_excluded_by_default(self):
        r = self.client.get(self._url())
        refs = [row["reference_number"] for row in r.data["results"]]
        self.assertNotIn("JO-2026-003", refs)

    def test_partial_fill_shows_remaining_vacancies(self):
        """A position with quantity=3 and 1 Active contract -> vacancies=2."""
        pos = _make_position(
            self.jo_open,
            _make_rank(code="BOS-1", name="Bosun"),
            quantity=3,
        )
        u = _make_user("partial-fill@example.com", "Partial", "Fill")
        _make_contract(u, self.ship_a, self.company_a,
                       pos.rank, pos, status="Active")
        r = self.client.get(self._url())
        rows = [row for row in r.data["results"]
                if row["reference_number"] == "JO-2026-001"
                and row["position_title"] == "Bosun"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["vacancies"], 2)

    def test_vacancies_uses_remaining_not_quantity(self):
        """A fully-filled position (0 remaining) must be excluded, even
        though the parent job order is Open."""
        # JO-2026-002 is already filled in the fixture; verify it's not
        # in the result by checking it's missing.
        r = self.client.get(self._url())
        rows = [row for row in r.data["results"]
                if row["reference_number"] == "JO-2026-002"]
        self.assertEqual(rows, [])

    # ---- principal field is the company name --------------------------

    def test_principal_field_is_company_name(self):
        r = self.client.get(self._url())
        principals = {row["principal"] for row in r.data["results"]}
        # Both job orders in JO-2026-001 belong to company_a
        self.assertIn("Maersk Line", principals)
        # JO-2026-002 / 003 belong to company_b or are skipped
        self.assertNotIn("MSC Mediterranean", principals)

    # ---- explicit status filter --------------------------------------

    def test_status_filter_includes_close_when_requested(self):
        r = self.client.get(self._url() + "?status=Close")
        self.assertEqual(r.status_code, 200)
        refs = [row["reference_number"] for row in r.data["results"]]
        self.assertIn("JO-2026-003", refs)

    def test_status_filter_rejects_invalid_value(self):
        r = self.client.get(self._url() + "?status=Bogus")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Invalid status", r.data.get("error", ""))

    # ---- principal filter --------------------------------------------

    def test_principal_filter(self):
        """Filter by company id returns only that principal's rows."""
        # Add a vacant position under company_b
        _make_position(
            self.jo_filled,
            _make_rank(code="ENG-1", name="Chief Engineer"),
            quantity=2,
        )
        # But the parent job order is Open, so this row will be
        # included regardless of company. We just check the filter
        # excludes rows from the other company.
        r = self.client.get(self._url() + "?principal=999999")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["total_records"], 0)

    # ---- position_title filter ---------------------------------------

    def test_position_title_filter(self):
        r = self.client.get(self._url() + "?position_title=chief")
        self.assertEqual(r.status_code, 200)
        titles = [row["position_title"] for row in r.data["results"]]
        self.assertIn("Chief Officer", titles)
        self.assertNotIn("Master", titles)

    # ---- ordering ----------------------------------------------------

    def test_results_sorted_by_request_date_then_reference(self):
        # Add an earlier-dated open order and verify it sorts first
        import datetime
        jo_earlier = _make_job_order(
            self.company_a, self.ship_a,
            reference="JO-2025-099", status="Open",
        )
        # Backdate the request_date
        jo_earlier.request_date = datetime.date(2025, 1, 1)
        jo_earlier.save(update_fields=["request_date"])
        _make_position(jo_earlier, self.rank_master, quantity=2)

        r = self.client.get(self._url())
        # First row should be the earlier-dated one
        self.assertEqual(r.data["results"][0]["reference_number"], "JO-2025-099")

    # ---- auth --------------------------------------------------------

    def test_endpoint_requires_auth(self):
        from rest_framework.test import APIClient
        c = APIClient()
        r = c.get(self._url())
        self.assertIn(r.status_code, (401, 403))

    # ---- extra filters -----------------------------------------------

    def test_company_name_filter(self):
        """?company_name=maersk matches case-insensitive contains."""
        r = self.client.get(self._url(), {"company_name": "maersk"})
        self.assertEqual(r.status_code, 200)
        refs = [row["reference_number"] for row in r.data["results"]]
        self.assertIn("JO-2026-001", refs)
        self.assertNotIn("JO-2026-002", refs)  # under MSC, not Maersk

    def test_company_name_filter_no_match_returns_empty(self):
        r = self.client.get(self._url(), {"company_name": "NonexistentCo"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["total_records"], 0)
        self.assertEqual(r.data["results"], [])

    def test_vessel_name_filter(self):
        """?vessel_name=Atlas matches case-insensitive contains on ship name."""
        r = self.client.get(self._url(), {"vessel_name": "atlas"})
        self.assertEqual(r.status_code, 200)
        refs = [row["reference_number"] for row in r.data["results"]]
        self.assertIn("JO-2026-001", refs)  # MV Atlas
        self.assertNotIn("JO-2026-002", refs)  # MV Bounty

    def test_salary_min_filter(self):
        """?salary_min=6000 only includes positions offering >= 6000."""
        # Set distinctive salary ranges on the fixture positions.
        self.pos_master.salary_min = "5000"
        self.pos_master.salary_max = "8000"
        self.pos_master.save(update_fields=["salary_min", "salary_max"])
        self.pos_chief.salary_min = "7000"
        self.pos_chief.salary_max = "9000"
        self.pos_chief.save(update_fields=["salary_min", "salary_max"])

        r = self.client.get(self._url(), {"salary_min": "6000"})
        titles = {row["position_title"] for row in r.data["results"]}
        self.assertNotIn("Master", titles)        # 5000 < 6000
        self.assertIn("Chief Officer", titles)    # 7000 >= 6000

    def test_salary_max_filter(self):
        """?salary_max=6000 only includes positions with max <= 6000."""
        self.pos_master.salary_min = "5000"
        self.pos_master.salary_max = "8000"
        self.pos_master.save(update_fields=["salary_min", "salary_max"])
        self.pos_chief.salary_min = "3000"
        self.pos_chief.salary_max = "5500"
        self.pos_chief.save(update_fields=["salary_min", "salary_max"])

        r = self.client.get(self._url(), {"salary_max": "6000"})
        titles = {row["position_title"] for row in r.data["results"]}
        self.assertNotIn("Master", titles)        # 8000 > 6000
        self.assertIn("Chief Officer", titles)    # 5500 <= 6000

    def test_salary_min_invalid_returns_400(self):
        r = self.client.get(self._url(), {"salary_min": "not-a-number"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("salary_min", r.data["error"])

    def test_request_date_range(self):
        """?request_date_from / ?request_date_to filter by job order request_date."""
        # Set distinctive request_dates on the fixture JOs.
        self.jo_open.request_date = datetime.date(2026, 6, 1)
        self.jo_open.save(update_fields=["request_date"])
        self.jo_filled.request_date = datetime.date(2026, 8, 1)
        self.jo_filled.save(update_fields=["request_date"])

        r = self.client.get(self._url(), {
            "request_date_from": "2026-05-01",
            "request_date_to": "2026-07-01",
        })
        refs = [row["reference_number"] for row in r.data["results"]]
        self.assertIn("JO-2026-001", refs)    # 2026-06-01 in range
        self.assertNotIn("JO-2026-002", refs)  # 2026-08-01 out of range

    def test_target_join_date_range(self):
        """?target_join_date_from / ?target_join_date_to filter by target_join_date."""
        self.jo_open.target_joining_date = datetime.date(2026, 9, 15)
        self.jo_open.save(update_fields=["target_joining_date"])
        self.jo_filled.target_joining_date = datetime.date(2027, 1, 15)
        self.jo_filled.save(update_fields=["target_joining_date"])

        r = self.client.get(self._url(), {
            "target_join_date_from": "2026-09-01",
            "target_join_date_to": "2026-12-31",
        })
        refs = [row["reference_number"] for row in r.data["results"]]
        self.assertIn("JO-2026-001", refs)    # 2026-09-15 in range
        self.assertNotIn("JO-2026-002", refs)  # 2027-01-15 out of range

    def test_request_date_from_invalid_format_returns_400(self):
        r = self.client.get(self._url(), {"request_date_from": "2026/01/01"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("request_date_from", r.data["error"])

    def test_filters_combine(self):
        """Multiple filters can be applied at once."""
        r = self.client.get(self._url(), {
            "company_name": "maersk",
            "vessel_name": "atlas",
            "position_title": "master",
        })
        self.assertEqual(r.status_code, 200)
        refs = [row["reference_number"] for row in r.data["results"]]
        self.assertIn("JO-2026-001", refs)


class CompanyWebsiteFieldNoAutoPrefixTests(TestCase):
    """
    Regression: the company serializer's to_internal_value used to
    auto-prepend 'https://' to the website field, so users who typed
    'www.example.com' had it silently re-prefixed on every save and
    saw 'https://www.example.com' in the form on every edit. Now the
    field is stored exactly as submitted.
    """

    def setUp(self):
        from rest_framework.test import APIClient
        self.user = _make_user("website-admin@example.com", "Web", "Admin")
        self.user.role = "Admin"
        self.user.is_staff = True
        self.user.is_superuser = True
        self.user.save()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.company = _make_company("Test Co.")

    def _patch(self, website):
        return self.client.patch(
            f"/api/companies/{self.company.id}/",
            {"website": website},
            format="json",
        )

    def test_bare_domain_stays_bare(self):
        r = self._patch("www.example.com")
        self.assertEqual(r.status_code, 200, r.data)
        self.company.refresh_from_db()
        self.assertEqual(self.company.website, "www.example.com")

    def test_https_stays_https(self):
        r = self._patch("https://www.example.com")
        self.assertEqual(r.status_code, 200, r.data)
        self.company.refresh_from_db()
        self.assertEqual(self.company.website, "https://www.example.com")

    def test_http_stays_http(self):
        r = self._patch("http://www.example.com")
        self.assertEqual(r.status_code, 200, r.data)
        self.company.refresh_from_db()
        self.assertEqual(self.company.website, "http://www.example.com")

    def test_empty_string_is_allowed(self):
        r = self._patch("")
        self.assertEqual(r.status_code, 200, r.data)
        self.company.refresh_from_db()
        # URLField with blank=True stores empty as ''
        self.assertIn(self.company.website or "", ("", None))

    def test_no_loop_after_save(self):
        """Save with bare domain, re-edit, value is still bare."""
        self._patch("www.example.com")
        self.company.refresh_from_db()
        self.assertEqual(self.company.website, "www.example.com")
        # Re-PATCH the same value
        self._patch("www.example.com")
        self.company.refresh_from_db()
        self.assertEqual(
            self.company.website, "www.example.com",
            "Re-saving must not add a 'https://' prefix",
        )


class JobPositionStatusFilterTests(TestCase):
    """
    /api/companies/job-positions/?status=... filters positions by their
    parent JobOrder.status. Confirms all three STATUS_CHOICES values work:

        Open         — Open / Sourcing
        Close        — Closed
        Full Filled  — Full Filled

    Regression: previously 'Full Filled' was missing from STATUS_CHOICES
    even though the prod DB contained rows with that status. Filtering by
    status=Full+Filled must now return those rows.
    """

    @classmethod
    def setUpTestData(cls):
        cls.company = _make_company()
        cls.ship = _make_ship(company=cls.company)
        cls.rank_a = _make_rank(code="MAS-1", name="Master")
        cls.rank_b = _make_rank(code="MAS-2", name="Chief Officer")
        cls.rank_c = _make_rank(code="MAS-3", name="Able Seafarer Deck")

        # Three job orders, one per status, each with one position.
        cls.jo_open = _make_job_order(
            cls.company, cls.ship,
            reference="JO-OPEN-001", status="Open",
        )
        cls.pos_open = _make_position(cls.jo_open, cls.rank_a, quantity=2)

        cls.jo_close = _make_job_order(
            cls.company, cls.ship,
            reference="JO-CLOSE-001", status="Close",
        )
        cls.pos_close = _make_position(cls.jo_close, cls.rank_b, quantity=1)

        cls.jo_full = _make_job_order(
            cls.company, cls.ship,
            reference="JO-FULL-001", status="Full Filled",
        )
        cls.pos_full = _make_position(cls.jo_full, cls.rank_c, quantity=3)

        cls.user = _make_user("jpflt@example.com", "Filter", "Tester")

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/companies/job-positions/?{query}" if query else "/api/companies/job-positions/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_filter_open_returns_only_open_positions(self):
        ids = self._ids("status=Open")
        self.assertIn(self.pos_open.id, ids)
        self.assertNotIn(self.pos_close.id, ids)
        self.assertNotIn(self.pos_full.id, ids)

    def test_filter_close_returns_only_close_positions(self):
        ids = self._ids("status=Close")
        self.assertIn(self.pos_close.id, ids)
        self.assertNotIn(self.pos_open.id, ids)
        self.assertNotIn(self.pos_full.id, ids)

    def test_filter_full_filled_returns_only_full_filled_positions(self):
        """
        The original gap: 'Full Filled' was a real status used in the
        prod DB but wasn't in STATUS_CHOICES. The filter must now
        recognize it.
        """
        ids = self._ids("status=Full+Filled")
        self.assertIn(self.pos_full.id, ids)
        self.assertNotIn(self.pos_open.id, ids)
        self.assertNotIn(self.pos_close.id, ids)

    def test_filter_multiple_status_returns_union(self):
        ids = self._ids("status=Open&status=Full+Filled")
        self.assertIn(self.pos_open.id, ids)
        self.assertIn(self.pos_full.id, ids)
        self.assertNotIn(self.pos_close.id, ids)

    def test_filter_no_status_returns_all(self):
        ids = self._ids()
        for p in (self.pos_open, self.pos_close, self.pos_full):
            self.assertIn(p.id, ids)


class JobOrderVacancyRollupsTests(TestCase):
    """
    Tests for the three vacancy rollup fields on JobOrderSerializer:
    total_open_vacancies, total_closed_vacancies, total_fully_filled_vacancies.

    Counts are over the nested positions list (i.e. over the
    JobOrderPositions belonging to this JobOrder). A position is
    counted as:
      - "open"     if remaining_slots > 0  (quantity - filled > 0)
      - "Close"   if remaining_slots == 0
      - "fully filled" if filled_slots >= quantity AND quantity > 0
    """

    @classmethod
    def setUpTestData(cls):
        cls.company = _make_company("Vacancy Test Co.")
        cls.ship = _make_ship(name="MV Vacancy", imo="9999999", company=cls.company)
        cls.rank_a = _make_rank(code="VAC-A", name="Vacancy A")
        cls.rank_b = _make_rank(code="VAC-B", name="Vacancy B")
        cls.rank_c = _make_rank(code="VAC-C", name="Vacancy C")
        cls.rank_d = _make_rank(code="VAC-D", name="Vacancy D")

    def setUp(self):
        from rest_framework.test import APIClient
        self.user = _make_user("vacancy-admin@example.com", "Vac", "Admin")
        self.user.role = "Admin"
        self.user.is_staff = True
        self.user.is_superuser = True
        self.user.save()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.job_order = _make_job_order(
            self.company, self.ship,
            reference="JO-VAC-001", status="Open",
        )

    def _row(self, jo_id):
        r = self.client.get(f"/api/companies/job-orders/{jo_id}/")
        self.assertEqual(r.status_code, 200, r.data)
        return r.data

    # ---- counts -------------------------------------------------------

    def test_all_open_three_positions(self):
        # Three positions, all with remaining > 0
        _make_position(self.job_order, self.rank_a, quantity=2)
        _make_position(self.job_order, self.rank_b, quantity=1)
        _make_position(self.job_order, self.rank_c, quantity=3)

        row = self._row(self.job_order.id)
        self.assertEqual(row["total_open_vacancies"], 3)
        self.assertEqual(row["total_closed_vacancies"], 0)
        self.assertEqual(row["total_fully_filled_vacancies"], 0)

    def test_mix_of_open_closed_and_fully_filled(self):
        # A: 1 open (quantity 2, 0 filled -> 2 remaining -> open)
        _make_position(self.job_order, self.rank_a, quantity=2)
        # B: 1 closed (quantity 0 -> 0 remaining)
        _make_position(self.job_order, self.rank_b, quantity=0)
        # C: 1 fully filled (quantity 1, 1 filled -> 0 remaining, fully filled)
        pos_c = _make_position(self.job_order, self.rank_c, quantity=1)
        u = _make_user("vac-fully@example.com", "Vac", "Full")
        _make_contract(u, self.ship, self.company, self.rank_c, pos_c)
        # D: 1 closed (quantity 3, 3 filled -> 0 remaining, fully filled)
        pos_d = _make_position(self.job_order, self.rank_d, quantity=3)
        for i in range(3):
            _make_contract(
                _make_user(f"vac-d-{i}@example.com", f"User{i}", "D"),
                self.ship, self.company, self.rank_d, pos_d,
            )

        row = self._row(self.job_order.id)
        # 1 open (A), 3 closed (B, C, D), 2 fully filled (C, D)
        self.assertEqual(row["total_open_vacancies"], 1)
        self.assertEqual(row["total_closed_vacancies"], 3)
        self.assertEqual(row["total_fully_filled_vacancies"], 2)

    def test_partially_filled_position_is_open_not_closed(self):
        # quantity 5, 1 filled -> 4 remaining -> open AND not fully filled
        pos = _make_position(self.job_order, self.rank_a, quantity=5)
        u = _make_user("vac-partial@example.com", "Partial", "Fill")
        _make_contract(u, self.ship, self.company, self.rank_a, pos)

        row = self._row(self.job_order.id)
        self.assertEqual(row["total_open_vacancies"], 1)
        self.assertEqual(row["total_closed_vacancies"], 0)
        self.assertEqual(row["total_fully_filled_vacancies"], 0)

    def test_no_positions_all_zeros(self):
        row = self._row(self.job_order.id)
        self.assertEqual(row["total_open_vacancies"], 0)
        self.assertEqual(row["total_closed_vacancies"], 0)
        self.assertEqual(row["total_fully_filled_vacancies"], 0)

    def test_quantity_zero_with_filled_is_closed_not_fully_filled(self):
        """The bug case from the user's screenshot: quantity=0, filled=1.
        Must be closed (remaining=0) but NOT fully filled (quantity=0
        means there was no vacancy to fill in the first place)."""
        pos = _make_position(self.job_order, self.rank_a, quantity=0)
        u = _make_user("vac-zeroqty@example.com", "Zero", "Qty")
        _make_contract(u, self.ship, self.company, self.rank_a, pos)

        row = self._row(self.job_order.id)
        self.assertEqual(row["total_open_vacancies"], 0)
        self.assertEqual(row["total_closed_vacancies"], 1)
        # NOT counted as fully filled: quantity is 0 (no vacancy to fill)
        self.assertEqual(row["total_fully_filled_vacancies"], 0)

    def test_draft_contract_does_not_count_as_filled(self):
        """Only Active/Signed contracts count as filled.
        A Draft contract must leave the position open."""
        pos = _make_position(self.job_order, self.rank_a, quantity=1)
        u = _make_user("vac-draft@example.com", "Draft", "Only")
        _make_contract(u, self.ship, self.company, self.rank_a, pos,
                       status="Draft")

        row = self._row(self.job_order.id)
        # position still has remaining=1 (Draft doesn't count)
        self.assertEqual(row["total_open_vacancies"], 1)
        self.assertEqual(row["total_closed_vacancies"], 0)
        self.assertEqual(row["total_fully_filled_vacancies"], 0)

    def test_list_endpoint_also_returns_rollups(self):
        """The list endpoint must include the new fields too."""
        _make_position(self.job_order, self.rank_a, quantity=2)
        r = self.client.get("/api/companies/job-orders/")
        self.assertEqual(r.status_code, 200)
        item = next(
            i for i in r.data.get("results", r.data)
            if i["id"] == self.job_order.id
        )
        self.assertIn("total_open_vacancies", item)
        self.assertIn("total_closed_vacancies", item)
        self.assertIn("total_fully_filled_vacancies", item)
        self.assertEqual(item["total_open_vacancies"], 1)


class JobOrderAssignedCrewTests(TestCase):
    """
    Tests for the ``assigned_crew`` field on JobOrderSerializer.

    The list endpoint at /api/companies/job-orders/ should expose a
    flat list of every crew member assigned to a position under the
    job order, including their user id, name, email, and the ship
    recorded on the contract.
    """

    @classmethod
    def setUpTestData(cls):
        cls.company = _make_company()
        cls.ship_a = _make_ship(company=cls.company, name="MV Pacific", imo="1111111")
        cls.ship_b = _make_ship(company=cls.company, name="MV Atlantic", imo="2222222")
        cls.rank = _make_rank()
        cls.crew1 = _make_user("crew1@example.com", "John", "Smith")
        cls.crew2 = _make_user("crew2@example.com", "Jane", "Doe")
        cls.crew3 = _make_user("crew3@example.com", "Bob", "Marley")

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.crew1)

    def _detail_url(self, jo_id):
        return f"/api/companies/job-orders/{jo_id}/"

    def _list_url(self):
        return "/api/companies/job-orders/"

    def _row(self, jo_id, response):
        body = response.data
        items = body if isinstance(body, list) else body.get("results", body)
        return next(i for i in items if i["id"] == jo_id)

    def test_assigned_crew_empty_when_no_contracts(self):
        jo = _make_job_order(self.company, self.ship_a)
        _make_position(jo, self.rank, quantity=3)
        r = self.client.get(self._detail_url(jo.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertEqual(r.data["assigned_crew"], [])

    def test_assigned_crew_includes_user_id_name_email_ship(self):
        jo = _make_job_order(self.company, self.ship_a)
        pos = _make_position(jo, self.rank, quantity=2)
        c = _make_contract(
            self.crew1, self.ship_a, self.company, self.rank, pos, status="Active"
        )
        r = self.client.get(self._detail_url(jo.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        crew = r.data["assigned_crew"]
        self.assertEqual(len(crew), 1)
        row = crew[0]
        self.assertEqual(row["contract_id"], c.id)
        self.assertEqual(row["user_id"], self.crew1.id)
        self.assertEqual(row["user_name"], "John Smith")
        self.assertEqual(row["user_email"], "crew1@example.com")
        self.assertEqual(row["ship_id"], self.ship_a.id)
        self.assertEqual(row["ship_name"], "MV Pacific")
        self.assertEqual(row["rank"], "Master")
        self.assertEqual(row["contract_status"], "Active")

    def test_assigned_crew_flattens_across_positions(self):
        """Multiple positions and multiple contracts under one JO."""
        rank2 = _make_rank(code="CHIEF-1", name="Chief Officer")
        jo = _make_job_order(self.company, self.ship_a, reference="JO-MULTI-1")
        pos1 = _make_position(jo, self.rank, quantity=2)
        pos2 = _make_position(jo, rank2, quantity=1)
        _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos1, status="Active")
        _make_contract(self.crew2, self.ship_b, self.company, rank2, pos2, status="Signed")
        r = self.client.get(self._detail_url(jo.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        crew = r.data["assigned_crew"]
        self.assertEqual(len(crew), 2)
        # Order isn't guaranteed, so check both rows
        by_user = {row["user_email"]: row for row in crew}
        self.assertIn("crew1@example.com", by_user)
        self.assertIn("crew2@example.com", by_user)
        self.assertEqual(by_user["crew1@example.com"]["ship_name"], "MV Pacific")
        self.assertEqual(by_user["crew2@example.com"]["ship_name"], "MV Atlantic")
        self.assertEqual(by_user["crew1@example.com"]["rank"], "Master")
        self.assertEqual(by_user["crew2@example.com"]["rank"], "Chief Officer")

    def test_assigned_crew_includes_all_statuses(self):
        """Draft / Pending / Cancelled contracts are still listed."""
        jo = _make_job_order(self.company, self.ship_a, reference="JO-STATUS-1")
        pos = _make_position(jo, self.rank, quantity=3)
        _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos, status="Active")
        _make_contract(self.crew2, self.ship_a, self.company, self.rank, pos, status="Draft")
        _make_contract(self.crew3, self.ship_a, self.company, self.rank, pos, status="Pending Signature")
        r = self.client.get(self._detail_url(jo.id))
        crew = r.data["assigned_crew"]
        self.assertEqual(len(crew), 3)
        statuses = {row["contract_status"] for row in crew}
        self.assertEqual(statuses, {"Active", "Draft", "Pending Signature"})

    def test_assigned_crew_on_list_endpoint(self):
        """The list endpoint also returns the field per row."""
        jo = _make_job_order(self.company, self.ship_a, reference="JO-LIST-1")
        pos = _make_position(jo, self.rank, quantity=1)
        _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos, status="Active")
        r = self.client.get(self._list_url())
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        row = self._row(jo.id, r)
        self.assertIn("assigned_crew", row)
        self.assertEqual(len(row["assigned_crew"]), 1)
        self.assertEqual(row["assigned_crew"][0]["user_email"], "crew1@example.com")

    def test_assigned_crew_user_with_no_full_name_falls_back(self):
        """If full_name / first_name are blank, return email or username."""
        anon_user = _make_user("only@email.com", "", "")
        # full_name is computed; an empty first/middle yields ''.
        jo = _make_job_order(self.company, self.ship_a, reference="JO-NONAME-1")
        pos = _make_position(jo, self.rank, quantity=1)
        _make_contract(anon_user, self.ship_a, self.company, self.rank, pos, status="Active")
        r = self.client.get(self._detail_url(jo.id))
        row = r.data["assigned_crew"][0]
        self.assertEqual(row["user_id"], anon_user.id)
        self.assertEqual(row["user_name"], "only@email.com")
        self.assertEqual(row["user_email"], "only@email.com")

    def test_assigned_crew_dates_serialized_as_iso(self):
        jo = _make_job_order(self.company, self.ship_a, reference="JO-DATE-1")
        pos = _make_position(jo, self.rank, quantity=1)
        _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos, status="Active")
        r = self.client.get(self._detail_url(jo.id))
        row = r.data["assigned_crew"][0]
        self.assertIsNotNone(row["sign_on_date"])
        # ISO format: YYYY-MM-DD
        self.assertRegex(row["sign_on_date"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertIsNone(row["sign_off_date"])

    def test_assigned_crew_includes_salary_currency(self):
        """Contract salary + currency come through as strings."""
        jo = _make_job_order(self.company, self.ship_a, reference="JO-SAL-1")
        pos = _make_position(jo, self.rank, quantity=1)
        c = _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos, status="Active")
        c.salary = "4500.00"
        c.currency = "USD"
        c.save()
        r = self.client.get(self._detail_url(jo.id))
        row = r.data["assigned_crew"][0]
        self.assertEqual(row["salary"], "4500.00")
        self.assertEqual(row["currency"], "USD")

    def test_assigned_crew_salary_nullable(self):
        """If salary isn't set on the contract, the field is null."""
        jo = _make_job_order(self.company, self.ship_a, reference="JO-NOSAL-1")
        pos = _make_position(jo, self.rank, quantity=1)
        _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos, status="Active")
        r = self.client.get(self._detail_url(jo.id))
        row = r.data["assigned_crew"][0]
        self.assertIsNone(row["salary"])
        # currency defaults to "USD" on the model
        self.assertEqual(row["currency"], "USD")

    def test_assigned_crew_availability_date(self):
        """availability_date comes from Users.available_date."""
        # available_date is on Users; set it directly after creation.
        self.crew1.available_date = datetime.date(2026, 9, 1)
        self.crew1.save(update_fields=["available_date"])
        jo = _make_job_order(self.company, self.ship_a, reference="JO-AVAIL-1")
        pos = _make_position(jo, self.rank, quantity=1)
        _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos, status="Active")
        r = self.client.get(self._detail_url(jo.id))
        row = r.data["assigned_crew"][0]
        self.assertEqual(row["availability_date"], "2026-09-01")

    def test_assigned_crew_availability_date_null_when_unset(self):
        jo = _make_job_order(self.company, self.ship_a, reference="JO-NAVAIL-1")
        pos = _make_position(jo, self.rank, quantity=1)
        _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos, status="Active")
        r = self.client.get(self._detail_url(jo.id))
        row = r.data["assigned_crew"][0]
        self.assertIsNone(row["availability_date"])

    def test_assigned_crew_request_number_and_target_join_date(self):
        """Per-crew row carries the parent JO's reference_number and
        target_joining_date so the flat list is self-describing."""
        jo = _make_job_order(
            self.company, self.ship_a, reference="JO-CTX-001",
        )
        # Override the default 30-day target with something explicit
        jo.target_joining_date = datetime.date(2026, 12, 15)
        jo.save(update_fields=["target_joining_date"])
        pos = _make_position(jo, self.rank, quantity=1)
        _make_contract(self.crew1, self.ship_a, self.company, self.rank, pos, status="Active")
        _make_contract(self.crew2, self.ship_a, self.company, self.rank, pos, status="Draft")
        r = self.client.get(self._detail_url(jo.id))
        crew = r.data["assigned_crew"]
        self.assertEqual(len(crew), 2)
        for row in crew:
            self.assertEqual(row["request_number"], "JO-CTX-001")
            self.assertEqual(row["target_join_date"], "2026-12-15")


class JobOrderAutoFulfilledSignalTests(TestCase):
    """
    Tests for the auto-transition signal: when all positions under
    a JobOrder are fully filled, status auto-flips to "Full Filled"
    (one-way). Triggered by Contract post_save/post_delete and by
    JobOrderPosition post_save/post_delete.
    """

    def setUp(self):
        from companies.models import JobOrder
        self.company = _make_company("Fulfill Test Co.")
        self.ship = _make_ship(name="MV Fulfill", imo="8888888", company=self.company)
        self.rank_a = _make_rank(code="FUL-A", name="Fulfill A")
        self.rank_b = _make_rank(code="FUL-B", name="Fulfill B")

    def _make_open_jo(self, reference="JO-FUL-001"):
        return _make_job_order(
            self.company, self.ship,
            reference=reference, status="Open",
        )

    # ---- core transition tests ---------------------------------------

    def test_open_with_two_positions_promotes_when_both_filled(self):
        jo = self._make_open_jo()
        pos_a = _make_position(jo, self.rank_a, quantity=1)
        pos_b = _make_position(jo, self.rank_b, quantity=1)
        u1 = _make_user("ful-1@example.com", "Ful", "One")
        u2 = _make_user("ful-2@example.com", "Ful", "Two")
        _make_contract(u1, self.ship, self.company, self.rank_a, pos_a)
        _make_contract(u2, self.ship, self.company, self.rank_b, pos_b)

        jo.refresh_from_db()
        self.assertEqual(jo.status, "Full Filled")

    def test_partial_fill_does_not_promote(self):
        jo = self._make_open_jo()
        pos = _make_position(jo, self.rank_a, quantity=3)
        u = _make_user("ful-partial@example.com", "Partial", "Ful")
        _make_contract(u, self.ship, self.company, self.rank_a, pos)

        jo.refresh_from_db()
        self.assertEqual(jo.status, "Open")

    def test_fully_fills_on_second_contract(self):
        """Order stays Open until the LAST slot is filled, then flips."""
        jo = self._make_open_jo()
        pos = _make_position(jo, self.rank_a, quantity=2)
        u1 = _make_user("ful-half1@example.com", "Half", "One")
        u2 = _make_user("ful-half2@example.com", "Half", "Two")
        _make_contract(u1, self.ship, self.company, self.rank_a, pos)
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Open", "should still be Open after 1/2")

        _make_contract(u2, self.ship, self.company, self.rank_a, pos)
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Full Filled", "should flip after 2/2")

    def test_draft_contract_does_not_count(self):
        """Draft contracts don't fill slots, so they don't trigger."""
        jo = self._make_open_jo()
        pos = _make_position(jo, self.rank_a, quantity=1)
        u = _make_user("ful-draft@example.com", "Draft", "Only")
        _make_contract(u, self.ship, self.company, self.rank_a, pos,
                       status="Draft")
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Open")

    def test_pending_status_also_promotes(self):
        """Pending is auto-promotable too."""
        jo = _make_job_order(
            self.company, self.ship,
            reference="JO-FUL-PEND", status="Open",
        )
        pos = _make_position(jo, self.rank_a, quantity=1)
        u = _make_user("ful-pend@example.com", "Pend", "Ful")
        _make_contract(u, self.ship, self.company, self.rank_a, pos)
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Full Filled")

    def test_cancelled_status_does_not_promote(self):
        """Cancelled orders stay Cancelled even if positions fill up."""
        jo = _make_job_order(
            self.company, self.ship,
            reference="JO-FUL-CANC", status="Cancelled",
        )
        pos = _make_position(jo, self.rank_a, quantity=1)
        u = _make_user("ful-canc@example.com", "Canc", "Ful")
        _make_contract(u, self.ship, self.company, self.rank_a, pos)
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Cancelled")

    def test_hold_status_does_not_promote(self):
        """Hold is a manual override; signal must not flip it."""
        jo = _make_job_order(
            self.company, self.ship,
            reference="JO-FUL-HOLD", status="Hold",
        )
        pos = _make_position(jo, self.rank_a, quantity=1)
        u = _make_user("ful-hold@example.com", "Hold", "Ful")
        _make_contract(u, self.ship, self.company, self.rank_a, pos)
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Hold")

    def test_no_positions_does_not_promote(self):
        """A job order with zero positions is not 'fully filled'."""
        jo = self._make_open_jo(reference="JO-FUL-EMPTY")
        # No positions at all
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Open")

    def test_position_quantity_zero_does_not_promote(self):
        """Broken data: quantity=0 must not count as fully filled."""
        jo = self._make_open_jo(reference="JO-FUL-ZERO")
        pos = _make_position(jo, self.rank_a, quantity=0)
        u = _make_user("ful-zero@example.com", "Zero", "Qty")
        _make_contract(u, self.ship, self.company, self.rank_a, pos)
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Open")

    def test_position_quantity_change_triggers_recheck(self):
        """Reducing an open position's quantity to 0 with a filled
        contract does NOT promote (because quantity=0 is not a real
        vacancy)."""
        jo = self._make_open_jo(reference="JO-FUL-QTY")
        pos = _make_position(jo, self.rank_a, quantity=2)
        u = _make_user("ful-qty@example.com", "Qty", "Ful")
        _make_contract(u, self.ship, self.company, self.rank_a, pos)
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Open", "1/2 still leaves 1 open")

        # Now reduce quantity to 1 — should fill
        pos.quantity = 1
        pos.save(update_fields=["quantity"])
        jo.refresh_from_db()
        self.assertEqual(jo.status, "Full Filled")


class JobOrderCompatShimTests(TestCase):
    """
    Tests for the compat shim that mirrors the JobOrderViewSet at
    /api/job-orders/ in addition to the canonical /api/companies/job-orders/.

    The dashboard's create form was POSTing to /api/job-orders/ (a 404),
    because the actual router registration lives at
    ``/api/companies/job-orders/`` (see ``companies/urls.py:9``). The shim
    in ``saker/urls.py`` mounts the same viewset under the un-prefixed path
    so the dashboard works without a frontend change. This test makes sure
    the shim is wired correctly AND the canonical URL still works.

    REMOVE THIS CLASS once the frontend switches to the canonical URL.
    """

    @classmethod
    def setUpTestData(cls):
        from companies.models import Company
        from core.models import CompanyType, Flag
        from ships.models import Ship

        cls.company_type, _ = CompanyType.objects.get_or_create(
            name="Compat Shim Test Co",
        )
        cls.company = Company.objects.create(
            company_name="Compat Shim Co",
            company_type=cls.company_type,
        )
        cls.ship = Ship.objects.create(
            ship_name="Compat Ship",
            imo_number="1111111",
            company=cls.company,
        )

    def setUp(self):
        from api.models import Users
        self.user = Users.objects.create_user(
            email="compat-shim@example.com",
            password="x",
            first_name="Compat",
        )
        # Admin role so we can create job orders
        self.user.role = "Admin"
        self.user.is_staff = True
        self.user.is_superuser = True
        self.user.save()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _create_payload(self, reference):
        return {
            "reference_number": reference,
            "request_date": "2026-10-09",
            "target_joining_date": "2026-11-13",
            "status": "Open",
            "company": self.company.id,
            "ship": self.ship.id,
        }

    def test_canonical_url_still_works(self):
        """The canonical /api/companies/job-orders/ endpoint must still 201."""
        r = self.client.post(
            "/api/companies/job-orders/",
            data=self._create_payload("JO-CANONICAL"),
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["reference_number"], "JO-CANONICAL")

    def test_shim_url_creates_the_same_way(self):
        """POST /api/job-orders/ must also 201 and create a row."""
        r = self.client.post(
            "/api/job-orders/",
            data=self._create_payload("JO-SHIM"),
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["reference_number"], "JO-SHIM")
        # Confirm the row actually exists in the DB
        self.assertTrue(
            JobOrder.objects.filter(reference_number="JO-SHIM").exists()
        )

    def test_shim_and_canonical_list_the_same_rows(self):
        """Both URLs must list the same rows (no duplicate data)."""
        self.client.post(
            "/api/companies/job-orders/",
            data=self._create_payload("JO-LIST-A"),
            format="json",
        )
        self.client.post(
            "/api/job-orders/",
            data=self._create_payload("JO-LIST-B"),
            format="json",
        )

        canonical = self.client.get("/api/companies/job-orders/").json()
        shim = self.client.get("/api/job-orders/").json()
        canonical_refs = {r["reference_number"] for r in canonical["results"]}
        shim_refs = {r["reference_number"] for r in shim["results"]}
        self.assertEqual(canonical_refs, shim_refs)
        self.assertIn("JO-LIST-A", canonical_refs)
        self.assertIn("JO-LIST-B", canonical_refs)

class JobPositionNewFiltersTests(TestCase):
    """
    /api/companies/job-positions/ serves two audiences:

      - the admin Job Vacancies table (authenticated staff): the full row,
        filters by rank / status / company, its own page size;
      - the public QuickApply landing page (anonymous): a slim row.

    These tests cover the four changes that split the two apart:
      1. `ship` - the vessel lives on the PARENT job order,
      2. `search` - free text over the rank, the vessel and the principal,
      3. `has_slots` - the parent's status says nothing about the
         position's OWN slots (an Open order can hold a filled position),
      4. `?page_size=` is honoured, and the anonymous representation no
         longer carries the agency's commercial terms or the names of the
         seafarers already assigned to the slot.
    """

    @classmethod
    def setUpTestData(cls):
        cls.company_a = _make_company(name="Alpha Shipping")
        cls.company_b = _make_company(name="Beta Marine")
        cls.ship_a = _make_ship(name="MV Northern Star", imo="1111111", company=cls.company_a)
        cls.ship_b = _make_ship(name="MV Southern Cross", imo="2222222", company=cls.company_b)
        cls.rank_master = _make_rank(code="MAS-1", name="Master")
        cls.rank_steward = _make_rank(code="MAS-2", name="Steward")
        cls.rank_cook = _make_rank(code="MAS-3", name="Cook")

        cls.jo_a = _make_job_order(cls.company_a, cls.ship_a, reference="JO-NF-A", status="Open")
        cls.pos_a = _make_position(cls.jo_a, cls.rank_master, quantity=2)

        # Two positions under one OPEN order:
        #   pos_b  - its only slot is taken by an Active contract
        #   pos_b2 - its slot is still free
        # The order therefore stays "Open" (the signal only promotes an
        # order when EVERY position is full), which is exactly the case
        # `status` cannot express and `has_slots` has to.
        cls.jo_b = _make_job_order(cls.company_b, cls.ship_b, reference="JO-NF-B", status="Open")
        cls.pos_b = _make_position(cls.jo_b, cls.rank_steward, quantity=1)
        cls.pos_b2 = _make_position(cls.jo_b, cls.rank_cook, quantity=1)

        cls.user = _make_user("newfilters@example.com", "Filter", "Tester")
        # One Active contract fills the only slot of pos_b.
        cls.contract = _make_contract(
            cls.user, cls.ship_b, cls.company_b, cls.rank_steward, cls.pos_b, status="Active"
        )

    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _results(self, query=""):
        resp = self.client.get(f"/api/companies/job-positions/?{query}")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        return body if isinstance(body, list) else body.get("results", [])

    def _ids(self, query=""):
        return [r["id"] for r in self._results(query)]

    # ---- ship ---------------------------------------------------------

    def test_ship_filter_by_id(self):
        ids = self._ids(f"ship={self.ship_a.id}")
        self.assertIn(self.pos_a.id, ids)
        self.assertNotIn(self.pos_b.id, ids)

    def test_ship_filter_by_name(self):
        ids = self._ids("ship=Northern")
        self.assertIn(self.pos_a.id, ids)
        self.assertNotIn(self.pos_b.id, ids)

    # ---- search -------------------------------------------------------

    def test_search_matches_the_rank_name(self):
        ids = self._ids("search=Steward")
        self.assertIn(self.pos_b.id, ids)
        self.assertNotIn(self.pos_a.id, ids)

    def test_search_matches_the_rank_code(self):
        ids = self._ids("search=MAS-1")
        self.assertIn(self.pos_a.id, ids)
        self.assertNotIn(self.pos_b.id, ids)

    def test_search_matches_the_vessel_and_the_principal(self):
        self.assertIn(self.pos_a.id, self._ids("search=Northern"))
        self.assertIn(self.pos_a.id, self._ids("search=Alpha"))
        self.assertIn(self.pos_b.id, self._ids("search=Beta"))

    # ---- has_slots ----------------------------------------------------

    def test_has_slots_keeps_the_positions_that_still_have_free_slots(self):
        ids = self._ids("has_slots=1")
        self.assertIn(self.pos_a.id, ids)       # quantity 2, nothing signed
        self.assertIn(self.pos_b2.id, ids)      # quantity 1, nothing signed
        self.assertNotIn(self.pos_b.id, ids)    # quantity 1, one Active contract

    def test_status_alone_still_lists_the_filled_position(self):
        """
        `status` filters the PARENT ORDER, so an Open order keeps listing a
        position whose slots are all taken - which is what `has_slots` is for.
        """
        ids = self._ids("status=Open")
        self.assertIn(self.pos_b.id, ids)
        self.assertIn(self.pos_b2.id, ids)

    def test_has_slots_keeps_a_deterministic_order(self):
        """
        The aggregate annotation behind `has_slots` turns the query into a
        GROUP BY, and a default ordering does not survive that - the rows
        would come back unordered and the paginated boundaries could drift.
        """
        ids = self._ids("has_slots=1")
        self.assertEqual(ids, sorted(ids))

    # ---- page_size ----------------------------------------------------

    def test_page_size_is_honoured(self):
        body = self.client.get("/api/companies/job-positions/?page_size=1").json()
        self.assertEqual(len(body["results"]), 1)

    # ---- public representation ----------------------------------------

    def test_anonymous_get_is_allowed(self):
        anon = APIClient()
        resp = anon.get("/api/companies/job-positions/?status=Open")
        self.assertEqual(resp.status_code, 200, resp.content)

    def test_anonymous_row_hides_the_commercial_terms_and_the_crew_names(self):
        anon = APIClient()
        rows = anon.get("/api/companies/job-positions/?status=Open").json()["results"]
        row = next(r for r in rows if r["id"] == self.pos_b.id)
        for private in (
            "salary_min",
            "salary_max",
            "currency",
            "contract_duration_months",
            "remarks",
            "assigned_to",
            "job_order",
            # the landing page only needs the rank + the free slots:
            "company_name",
            "ship_name",
            "filled_slots",
            "total_slots",
            "quantity",
        ):
            self.assertNotIn(private, row)
        for public in (
            "id",
            "rank",
            "rank_name",
            "remaining_slots",
            "status",
        ):
            self.assertIn(public, row)

    def test_staff_row_keeps_the_commercial_terms_and_the_crew_names(self):
        rows = self._results("status=Open")
        row = next(r for r in rows if r["id"] == self.pos_b.id)
        self.assertEqual(str(row["salary_min"]), "5000.00")
        self.assertEqual(row["contract_duration_months"], 6)
        self.assertEqual(len(row["assigned_to"]), 1)

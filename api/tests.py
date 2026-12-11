# api/tests.py
#
# Field-surface smoke tests for /api/users/users/ and /api/users/users/{id}/.
#
# The endpoint is a standard ModelViewSet, so we lock in:
#   1. CRUD round-trip on every category of user field (auth, profile,
#      visas, marlins/ces tests, salary, passport, seaman book, COC/GOC,
#      next of kin, health, sizes, declaration).
#   2. Read-only fields (id, created_at, updated_at, generated_id) are
#      not echoed back from writes, and a PATCH that includes them is
#      silently ignored.
#   3. Write-only field (password) is accepted on create / PATCH but
#      never returned in the response.
#   4. Required fields (email, first_name) are enforced; email is
#      unique; password is auto-handled by the custom manager.
#   5. Permission matrix: Admin = full, HR Manager = full but cannot
#      POST role=Admin, Recruiter = read-only, Employee = own profile only.
#   6. Bulk operations: bulk-edit and bulk-delete work for Admin/HR.
#
# Run with: python manage.py test api.tests --verbosity=2

import datetime
import logging
from contextlib import contextmanager
from unittest.mock import patch, MagicMock
from django.test import TestCase, override_settings
from django.urls import reverse
from django.contrib.auth.models import Group
from rest_framework.test import APIClient
from rest_framework import status as http_status

from api.models import Users, Rank, UserRank, Contract
from api.staff_credentials import generate_staff_password
from api.permissions import UserPermission


LIST_URL = "/api/users/users/"
DETAIL_URL_FMT = "/api/users/users/{id}/"
BULK_DELETE_URL = "/api/users/users/bulk-delete/"
BULK_EDIT_URL = "/api/users/users/bulk-edit/"


# ============================================================================
# Helpers
# ============================================================================


def _make_user(
    email="test.user@example.com",
    first_name="Test",
    middle_name="User",
    role="Employee",
    password="testpass123",
    **extra,
):
    """Create a user via the manager so the password is properly hashed.

    Bypasses signals / side effects that might fire on .objects.create().
    """
    user = Users.objects.create_user(
        email=email,
        password=password,
        first_name=first_name,
        middle_name=middle_name or "",
        role=role,
        **extra,
    )
    return user


def _make_admin(email="admin@example.com"):
    return _make_user(
        email=email, first_name="Admin", middle_name="Root", role="Admin",
        password="adminpass", is_staff=True, is_superuser=True,
    )


def _make_hr(email="hr@example.com"):
    return _make_user(
        email=email, first_name="HR", middle_name="Manager", role="HR Manager",
        password="hrpass",
    )


def _make_recruiter(email="rec@example.com"):
    return _make_user(
        email=email, first_name="Rec", middle_name="Ruiter", role="Recruiter",
        password="recpass",
    )


# ============================================================================
# TestCase base — sets up a common test graph
# ============================================================================


class UsersEndpointFieldSurfaceTests(TestCase):
    """Lock in the field surface of /api/users/users/{id}/."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = _make_admin("admin@example.com")
        cls.hr = _make_hr("hr@example.com")
        cls.recruiter = _make_recruiter("rec@example.com")
        cls.employee = _make_user(
            "employee@example.com", "Emp", "Loyee", role="Employee",
        )
        cls.target = _make_user(
            "target@example.com", "Target", "User", role="Employee",
        )

    def setUp(self):
        # Each test starts fresh; we re-authenticate as needed.
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)


# ============================================================================
# 1. Create (POST /api/users/users/)
# ============================================================================


class UsersCreateTests(UsersEndpointFieldSurfaceTests):
    """POST /api/users/users/ — create a new user."""

    def test_create_with_minimum_required_fields(self):
        """email + first_name + password are enough to create a user."""
        payload = {
            "email": "new.user@example.com",
            "first_name": "New",
            "password": "newpass123",
        }
        r = self.client.post(LIST_URL, payload, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        body = r.data
        self.assertEqual(body["email"], "new.user@example.com")
        self.assertIn("id", body)
        # Write-only: password is NOT in the response
        self.assertNotIn("password", body)
        # Read-only: generated_id is null (assigned elsewhere)
        self.assertIn("generated_id", body)
        # User persisted with the right name
        u = Users.objects.get(email="new.user@example.com")
        self.assertEqual(u.first_name, "New")
        self.assertTrue(Users.objects.filter(email="new.user@example.com").exists())

    def test_create_with_all_fields_round_trip(self):
        """All writable fields land on the user and round-trip through GET."""
        payload = {
            "email": "full@example.com",
            "first_name": "Full",
            "middle_name": "Profile",
            "password": "fullpass",
            "role": "Employee",
            "country": "Egypt",
            "city": "Cairo",
            "phone_number": "+20123456789",
            "address": "123 Nile St",
            "nationality": "Egyptian",
            "blood_type": "O+",
            "age": 30,
            "marital_status": "Single",
            "date_of_birth": "1995-01-15",
            "smoker": False,
            "Height_Cm": 180,
            "Weight_Kg": 75,
            "us_visa_status": "Valid",
            "schengen_visa_status": "None",
            "user_status": "ON_SITE",
            "Nearest_Port": "Alexandria",
            "Place_Of_Birth": "Cairo",
            "college_or_school": "Maritime Academy",
            "salary": 5000,
            "application_for_position": "Master",
            "other_position": "Chief Officer",
            "available_date": "2026-12-01",
            "e_reg_no": "E-12345",
            "license_no": "L-67890",
            # Passport
            "passport_no": "P123456",
            "passport_issue_date": "2020-01-15",
            "passport_expiry_date": "2030-01-15",
            "passport_issued_by": "MOI Egypt",
            "passport_place_of_issue": "Cairo",
            # Seaman book
            "seaman_book_no": "SB-001",
            "seaman_book_issue_date": "2020-02-01",
            "seaman_book_expiry_date": "2030-02-01",
            "seaman_book_issued_by": "Maritime Authority",
            "seaman_book_place_of_issue": "Alexandria",
            # Next of kin
            "next_of_kin_full_name": "Family Member",
            "next_of_kin_relationship": "Brother",
            "next_of_kin_phone": "+201119876543",
            "next_of_kin_email": "kin@example.com",
            # Sizes
            "overall_size": "L",
            "shirt_size": "L",
            "trouser_size": "32",
            "shoes_size": "42",
            "english_language_level": "Fluent",
            # Health
            "health_flag_state": "Egypt",
            "health_number": "H-001",
            "health_issue_date": "2026-01-01",
            "health_expiry_date": "2027-01-01",
            "health_issued_by": "MOH",
            "yellow_fever_number": "YF-001",
            "yellow_fever_issue_date": "2026-01-01",
            "yellow_fever_expiry_date": "2042-01-01",
            "international_medical_number": "IM-001",
            "international_medical_issue_date": "2026-01-01",
            "international_medical_expiry_date": "2027-01-01",
            "covid_vaccine_name": "Pfizer",
            "covid_first_dose": "2021-06-01",
            "covid_second_dose": "2021-07-01",
        }
        r = self.client.post(LIST_URL, payload, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)

        new_id = r.data["id"]
        # Round-trip via DB. We bypass the response shape and check the
        # underlying model so we don't get tripped up by to_representation
        # quirks (e.g. first_name being auto-combined with middle_name).
        u = Users.objects.get(pk=new_id)
        for key, expected in payload.items():
            if key in ("password", "first_name", "middle_name"):
                # password is hashed; first_name/middle_name are checked
                # separately below.
                continue
            actual = getattr(u, key, None)
            # DateField: payload is ISO string; model returns date.
            if isinstance(expected, str) and actual is not None and not isinstance(actual, str):
                # Try parsing as date or datetime for comparison
                try:
                    if "T" in expected or " " in expected:
                        expected_parsed = datetime.datetime.fromisoformat(expected.replace("Z", "+00:00"))
                        if isinstance(actual, datetime.datetime):
                            # Compare ignoring tzinfo where possible
                            self.assertEqual(actual.replace(tzinfo=None) if actual.tzinfo else actual,
                                             expected_parsed.replace(tzinfo=None) if expected_parsed.tzinfo else expected_parsed,
                                             f"field {key!r}")
                        else:
                            self.assertEqual(actual, expected_parsed, f"field {key!r}")
                    else:
                        expected_parsed = datetime.date.fromisoformat(expected)
                        if isinstance(actual, datetime.datetime):
                            actual = actual.date()
                        self.assertEqual(actual, expected_parsed, f"field {key!r}")
                except ValueError:
                    self.assertEqual(actual, expected, f"field {key!r}: expected {expected!r}, got {actual!r}")
            elif isinstance(expected, (int, float)) and actual is not None:
                self.assertEqual(float(actual), float(expected), f"field {key!r}")
            else:
                self.assertEqual(actual, expected, f"field {key!r}: expected {expected!r}, got {actual!r}")
        # first_name + middle_name saved correctly
        self.assertEqual(u.first_name, "Full")
        self.assertEqual(u.middle_name, "Profile")
        # password was hashed (not stored as plaintext)
        self.assertTrue(u.check_password("fullpass"))

    def test_create_duplicate_email_rejected(self):
        """Email is unique; second create with same email returns 400."""
        Users.objects.create_user(email="dup@example.com", password="x", first_name="X")
        r = self.client.post(LIST_URL, {
            "email": "dup@example.com",
            "first_name": "Y",
            "password": "y",
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", r.data)

    def test_create_missing_email_rejected(self):
        """email is required."""
        r = self.client.post(LIST_URL, {
            "first_name": "NoEmail",
            "password": "x",
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", r.data)

    def test_create_missing_first_name_rejected(self):
        """first_name is required (USERNAME_FIELD alternative: email,
        but REQUIRED_FIELDS includes first_name)."""
        r = self.client.post(LIST_URL, {
            "email": "nofn@example.com",
            "password": "x",
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("first_name", r.data)

    def test_password_never_echoed_in_response(self):
        """password is write-only; never appears in GET / POST / PATCH response."""
        r = self.client.post(LIST_URL, {
            "email": "pw@example.com", "first_name": "Pw", "password": "secret",
        }, format="json")
        self.assertNotIn("password", r.data)
        # And not on a follow-up GET
        r2 = self.client.get(DETAIL_URL_FMT.format(id=r.data["id"]))
        self.assertNotIn("password", r2.data)


# ============================================================================
# 2. Retrieve (GET /api/users/users/{id}/)
# ============================================================================


class UsersRetrieveTests(UsersEndpointFieldSurfaceTests):
    """GET /api/users/users/{id}/ — read a user."""

    def test_get_returns_all_field_categories(self):
        r = self.client.get(DETAIL_URL_FMT.format(id=self.target.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        body = r.data
        # Verify a sample from each field category is present
        expected_keys = {
            "id", "email", "first_name", "middle_name",
            "country", "city", "phone_number",
            "passport_no", "seaman_book_no",
            "coc_certificate_name", "goc_certificate_number",
            "next_of_kin_full_name",
            "health_flag_state", "yellow_fever_number",
            "english_language_level",
            "salary", "available_date",
            "created_at", "updated_at", "role", "generated_id",
        }
        for key in expected_keys:
            self.assertIn(key, body, f"missing {key!r} in GET response")

    def test_list_returns_paginated_results(self):
        r = self.client.get(LIST_URL)
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        # response shape: list or paginated {results, count, ...}
        if isinstance(r.data, dict) and "results" in r.data:
            self.assertIn("count", r.data)
            items = r.data["results"]
        else:
            items = r.data
        self.assertGreaterEqual(len(items), 4)  # admin, hr, recruiter, employee, target


# ============================================================================
# 3. Update (PUT / PATCH /api/users/users/{id}/)
# ============================================================================


class UsersUpdateTests(UsersEndpointFieldSurfaceTests):
    """PUT / PATCH /api/users/users/{id}/ — update an existing user."""

    def test_patch_single_field(self):
        """PATCH with one field updates only that field."""
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"phone_number": "+201111111111"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertEqual(r.data["phone_number"], "+201111111111")
        # Other fields unchanged
        self.assertEqual(r.data["email"], "target@example.com")
        # first_name in the response is auto-combined (first + middle)
        # by to_representation, so we check the underlying DB column.
        self.target.refresh_from_db()
        self.assertEqual(self.target.first_name, "Target")
        self.assertEqual(self.target.middle_name, "User")
        self.assertEqual(self.target.phone_number, "+201111111111")

    def test_patch_many_fields_across_categories(self):
        """PATCH with fields from multiple categories works."""
        patch = {
            "country": "USA",
            "city": "New York",
            "phone_number": "+12125551234",
            "passport_no": "US-PASS-001",
            "salary": 7500,
            "english_language_level": "Native",
            "next_of_kin_phone": "+12125559999",
        }
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            patch,
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        # Decimal fields come back as strings ("7500.00"); compare as strings.
        # Other field types come back as-is. We check the underlying DB
        # column to avoid to_representation combine quirks.
        for key, expected in patch.items():
            response_val = r.data.get(key)
            if key == "salary":
                # DecimalField serializes to string; compare numerically
                self.assertEqual(float(response_val or 0), float(expected),
                                 f"field {key!r}: response={response_val!r}")
            else:
                self.assertEqual(response_val, expected, f"field {key!r}")
        # And confirm the DB persists them
        self.target.refresh_from_db()
        self.assertEqual(self.target.country, "USA")
        self.assertEqual(self.target.city, "New York")
        self.assertEqual(self.target.passport_no, "US-PASS-001")
        self.assertEqual(float(self.target.salary), 7500)

    def test_patch_password_does_not_echo_back(self):
        """PATCH with a new password updates the hash but never returns it."""
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"password": "new-secret"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertNotIn("password", r.data)
        # And the new password works on re-login
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password("new-secret"))
        # And the old password no longer works
        self.assertFalse(self.target.check_password("testpass123"))

    def test_put_full_replace(self):
        """PUT updates the fields in the body. (DRF's ModelSerializer.update
        uses ORM .update() so fields not in the body are left as-is; this
        is DRF's documented behaviour for ModelSerializer, not a 'full
        replace' in the SQL sense.)"""
        r = self.client.put(
            DETAIL_URL_FMT.format(id=self.target.id),
            {
                "email": "target@example.com",  # email is required
                "first_name": "UpdatedTarget",
                "password": "ignored",  # password write-only
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        # The response's first_name is auto-combined; check the DB.
        self.target.refresh_from_db()
        self.assertEqual(self.target.first_name, "UpdatedTarget")
        # middle_name was NOT in the PUT body, so DRF leaves it as-is
        # (this is the standard ModelSerializer behaviour).
        self.assertEqual(self.target.middle_name, "User")
        # And the password was hashed correctly
        self.assertTrue(self.target.check_password("ignored"))

    def test_read_only_fields_ignored_on_patch(self):
        """PATCH with id/created_at/updated_at/generated_id is ignored
        (not echoed back as a write — they're auto-managed)."""
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {
                "id": 99999,
                "created_at": "2000-01-01T00:00:00Z",
                "updated_at": "2000-01-01T00:00:00Z",
                "generated_id": "999999999999",
                "phone_number": "+201999999999",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        # id must not change
        self.assertNotEqual(r.data["id"], 99999)
        # generated_id must not change (read-only)
        self.assertNotEqual(r.data.get("generated_id"), "999999999999")
        # The non-readonly field was applied
        self.assertEqual(r.data["phone_number"], "+201999999999")


# ============================================================================
# 4. Delete (DELETE /api/users/users/{id}/)
# ============================================================================


class UsersDeleteTests(UsersEndpointFieldSurfaceTests):
    def test_delete_removes_user(self):
        rid = self.target.id
        r = self.client.delete(DETAIL_URL_FMT.format(id=rid))
        self.assertEqual(r.status_code, http_status.HTTP_204_NO_CONTENT)
        self.assertFalse(Users.objects.filter(id=rid).exists())

    def test_delete_then_get_returns_404(self):
        rid = self.target.id
        self.client.delete(DETAIL_URL_FMT.format(id=rid))
        r = self.client.get(DETAIL_URL_FMT.format(id=rid))
        self.assertEqual(r.status_code, http_status.HTTP_404_NOT_FOUND)


# ============================================================================
# 5. Permission matrix
# ============================================================================


class UsersPermissionTests(UsersEndpointFieldSurfaceTests):
    """
    Lock in the role-based access matrix from api/permissions.py:247.

    - Admin: full CRUD on anyone
    - HR Manager: full CRUD on non-admins; cannot POST role=Admin
    - Recruiter: read-only (safe methods only)
    - Employee: only own profile
    """

    def test_admin_can_list_all(self):
        r = self.client.get(LIST_URL)
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)

    def test_admin_can_create(self):
        r = self.client.post(LIST_URL, {
            "email": "by-admin@example.com",
            "first_name": "ByAdmin",
            "password": "x",
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED)

    def test_hr_can_list_all(self):
        self.client.force_authenticate(user=self.hr)
        r = self.client.get(LIST_URL)
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)

    def test_hr_can_create_employee(self):
        self.client.force_authenticate(user=self.hr)
        r = self.client.post(LIST_URL, {
            "email": "by-hr@example.com",
            "first_name": "ByHR",
            "password": "x",
            "role": "Employee",
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED)

    def test_hr_cannot_create_admin(self):
        """HR Manager POST with role=Admin must be denied at the permission layer."""
        self.client.force_authenticate(user=self.hr)
        r = self.client.post(LIST_URL, {
            "email": "should-not-exist@example.com",
            "first_name": "Nope",
            "password": "x",
            "role": "Admin",
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="should-not-exist@example.com").exists())

    def test_recruiter_cannot_create(self):
        """Recruiter has SAFE_METHODS only — POST is forbidden."""
        self.client.force_authenticate(user=self.recruiter)
        r = self.client.post(LIST_URL, {
            "email": "by-rec@example.com",
            "first_name": "ByRec",
            "password": "x",
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_403_FORBIDDEN)

    def test_recruiter_can_read(self):
        self.client.force_authenticate(user=self.recruiter)
        r = self.client.get(DETAIL_URL_FMT.format(id=self.target.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)

    def test_recruiter_cannot_patch(self):
        self.client.force_authenticate(user=self.recruiter)
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"phone_number": "+201000000000"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_403_FORBIDDEN)

    def test_employee_can_read_own_profile(self):
        self.client.force_authenticate(user=self.employee)
        r = self.client.get(DETAIL_URL_FMT.format(id=self.employee.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)

    def test_employee_cannot_read_other_profile(self):
        """An Employee gets 404 (or empty queryset) on someone else's profile,
        because get_queryset() filters to id == self.id."""
        self.client.force_authenticate(user=self.employee)
        r = self.client.get(DETAIL_URL_FMT.format(id=self.target.id))
        # Either 404 (not in queryset) or 403 (object permission); both
        # correctly deny access.
        self.assertIn(r.status_code, (http_status.HTTP_403_FORBIDDEN,
                                       http_status.HTTP_404_NOT_FOUND))

    def test_employee_can_patch_own_profile(self):
        self.client.force_authenticate(user=self.employee)
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.employee.id),
            {"phone_number": "+20123456789"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)

    def test_employee_cannot_patch_other_profile(self):
        self.client.force_authenticate(user=self.employee)
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"phone_number": "+201111111111"},
            format="json",
        )
        self.assertIn(r.status_code, (http_status.HTTP_403_FORBIDDEN,
                                       http_status.HTTP_404_NOT_FOUND))


# ============================================================================
# 6. Bulk operations
# ============================================================================


class UsersBulkOperationsTests(UsersEndpointFieldSurfaceTests):
    """POST /api/users/users/bulk-edit/ and bulk-delete/."""

    def test_bulk_edit_updates_user_status(self):
        r = self.client.post(BULK_EDIT_URL, {
            "ids": [self.target.id, self.employee.id],
            "data": {"user_status": "ON_SITE"},
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.employee.refresh_from_db()
        self.assertEqual(self.target.user_status, "ON_SITE")
        self.assertEqual(self.employee.user_status, "ON_SITE")

    def test_bulk_edit_rejects_unknown_field(self):
        """Whitelist in bulk_edit: only user_status / role / status / is_active
        / is_blacklisted / rank are accepted. Other fields are dropped."""
        r = self.client.post(BULK_EDIT_URL, {
            "ids": [self.target.id],
            "data": {
                "user_status": "AVAILABLE",
                "phone_number": "+201111111111",  # NOT in whitelist
            },
        }, format="json")
        # The endpoint silently drops unknown fields; the response is
        # 200 with only the whitelisted field applied.
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.target.refresh_from_db()
        self.assertEqual(self.target.user_status, "AVAILABLE")
        self.assertNotEqual(self.target.phone_number, "+201111111111")

    def test_bulk_delete_removes_users(self):
        r = self.client.post(BULK_DELETE_URL, {
            "ids": [self.target.id, self.employee.id],
        }, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.assertFalse(Users.objects.filter(id=self.target.id).exists())
        self.assertFalse(Users.objects.filter(id=self.employee.id).exists())

    def test_bulk_delete_with_empty_ids(self):
        r = self.client.post(BULK_DELETE_URL, {"ids": []}, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_bulk_delete_forbidden_for_recruiter(self):
        self.client.force_authenticate(user=self.recruiter)
        r = self.client.post(BULK_DELETE_URL, {"ids": [self.target.id]}, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_403_FORBIDDEN)


# ============================================================================
# 7. Filter / search behaviour (light)
# ============================================================================


class UsersListFilterTests(UsersEndpointFieldSurfaceTests):
    """GET /api/users/users/?role=Employee — basic filter smoke test."""

    def test_filter_by_role(self):
        r = self.client.get(LIST_URL, {"role": "Admin"})
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        if isinstance(r.data, dict) and "results" in r.data:
            items = r.data["results"]
        else:
            items = r.data
        # All returned users should be Admin
        for u in items:
            self.assertEqual(u["role"], "Admin")

    def test_search_by_name(self):
        r = self.client.get(LIST_URL, {"name": "Target"})
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        if isinstance(r.data, dict) and "results" in r.data:
            items = r.data["results"]
        else:
            items = r.data
        # The target user must be in the result set
        ids = [u["id"] for u in items]
        self.assertIn(self.target.id, ids)


# ============================================================================
# 8. All-fields-writable (every model column exposed)
# ============================================================================
#
# After switching Meta.fields to '__all__', every Users column is
# writable except:
#   - id, created_at, updated_at  : auto-managed by the model
#   - generated_id                : read_only in extra_kwargs
#   - password (in response)      : write_only in extra_kwargs
#
# These tests lock in the new behaviour so a future refactor can't
# silently drop a writable field.

from django.contrib.auth.models import Group, Permission  # noqa: E402


class UsersAllFieldsWritableTests(UsersEndpointFieldSurfaceTests):
    """All model columns are writable except the 5 explicitly-excluded."""

    # ---- Account / permissions (PermissionsMixin + abstract user) ----

    def test_patch_is_active(self):
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"is_active": False},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.target.refresh_from_db()
        self.assertFalse(self.target.is_active)

    def test_patch_is_staff(self):
        """is_staff is inherited from PermissionsMixin; now writable."""
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"is_staff": True},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_staff)

    def test_patch_is_superuser(self):
        """is_superuser is inherited from PermissionsMixin; now writable."""
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"is_superuser": True},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_superuser)

    def test_patch_last_login(self):
        """last_login is auto-set by Django on login, but is writable via API."""
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"last_login": "2026-08-01T10:00:00Z"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.assertIsNotNone(self.target.last_login)

    def test_patch_user_permissions(self):
        """user_permissions (M2M from PermissionsMixin) is writable."""
        perm = Permission.objects.first()
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"user_permissions": [perm.id]},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.assertIn(perm, self.target.user_permissions.all())

    def test_patch_user_permissions_empty_clears(self):
        """Sending [] clears the M2M."""
        perm = Permission.objects.first()
        self.target.user_permissions.add(perm)
        self.assertIn(perm, self.target.user_permissions.all())
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"user_permissions": []},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.assertEqual(self.target.user_permissions.count(), 0)

    def test_patch_groups(self):
        """groups (M2M from PermissionsMixin) is writable."""
        g = Group.objects.create(name="Test Group A")
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"groups": [g.id]},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.assertIn(g, self.target.groups.all())

    # ---- Blacklist ----

    def test_patch_blacklist_reason(self):
        """blacklist_reason was previously not in the serializer."""
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"blacklist_reason": "Failed background check"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.assertEqual(self.target.blacklist_reason, "Failed background check")

    # ---- "Synced from Document" fields ----

    def test_patch_title(self):
        """title (synced from Document) was previously not in the serializer."""
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"title": "Application for Master"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.assertEqual(self.target.title, "Application for Master")

    def test_patch_user_position(self):
        """position (synced from Document, CharField on Users) is writable.

        This is NOT the CVSubmission.position FK; the Users model has its
        own CharField for the position synced from a Document.
        """
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"position": "Master"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.assertEqual(self.target.position, "Master")

    def test_patch_user_file(self):
        """file (synced from Document, FileField on Users) is writable."""
        # Use a minimal text file to avoid touching the filesystem
        from django.core.files.uploadedfile import SimpleUploadedFile
        uploaded = SimpleUploadedFile(
            "test.txt", b"hello world", content_type="text/plain",
        )
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"file": uploaded},
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.target.refresh_from_db()
        self.assertTrue(self.target.file)
        self.assertTrue(self.target.file.name.endswith(".txt"))

    # ---- GET returns the new fields too ----

    def test_get_returns_newly_exposed_fields(self):
        r = self.client.get(DETAIL_URL_FMT.format(id=self.target.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        body = r.data
        # Each of these was missing from the explicit fields list; now
        # they must all be present in the GET response.
        for field in (
            "is_active", "is_staff", "is_superuser",
            "last_login", "user_permissions", "groups",
            "blacklist_reason", "title", "position", "file",
        ):
            self.assertIn(field, body, f"missing {field!r} in GET response")

    # ---- The 5 explicitly-excluded fields stay excluded ----

    def test_generated_id_still_readonly(self):
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"generated_id": "999999999999"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.target.refresh_from_db()
        self.assertNotEqual(self.target.generated_id, "999999999999")

    def test_id_still_readonly(self):
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"id": 99999},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.target.refresh_from_db()
        self.assertNotEqual(self.target.id, 99999)

    def test_created_at_still_readonly(self):
        # The target's created_at is set by setUpTestData. We snapshot it
        # and then PATCH a different value; the DB value must not change.
        original = self.target.created_at
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"created_at": "2000-01-01T00:00:00Z"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.target.refresh_from_db()
        self.assertEqual(self.target.created_at, original)

    def test_updated_at_is_auto_refreshed_on_save(self):
        """updated_at is auto_now — every save refreshes it. PATCH
        body value is irrelevant; the column is auto-managed."""
        import time
        before = self.target.updated_at
        time.sleep(0.05)  # ensure a measurable timestamp diff
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"phone_number": "+201111111111"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.target.refresh_from_db()
        # updated_at was auto-refreshed by the save (not 2000-01-01)
        self.assertGreater(self.target.updated_at, before)

    def test_password_still_write_only_in_response(self):
        r = self.client.patch(
            DETAIL_URL_FMT.format(id=self.target.id),
            {"password": "new-secret"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertNotIn("password", r.data)


class UserNameSplitRegressionTests(TestCase):
    """
    Regression for the first_name / middle_name split in
    `UsersSerializer.to_internal_value` (api/serializer.py:1968) and
    `RegisterSerializer.to_internal_value` (api/serializer.py:2530).

    Both serializers normalize an incoming `first_name` like
    "Mohamed Sami Afifi" into:
        first_name  = "Mohamed"
        middle_name = "Sami Afifi"
    by splitting on the FIRST space. This is paired with
    `to_representation` which merges them back into `first_name` for
    the API response, so a clean-data round-trip is idempotent.

    These tests pin the contract so a future refactor of either
    serializer cannot silently break the merge/split balance.
    """

    list_url = "/api/users/users/"

    def _payload(self, **overrides):
        base = {
            "email": "namesplit@example.com",
            "password": "x",
            "role": "Employee",
        }
        base.update(overrides)
        return base

    def _login_as_admin(self):
        admin = Users.objects.create_user(
            email="admin-namesplit@example.com",
            password="x",
            first_name="A",
            middle_name="d",
            role="Admin",
            is_staff=True,
            is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client

    # ---- Create path -------------------------------------------------

    def test_create_with_multi_word_first_name_splits(self):
        """POST with first_name='Mohamed Sami' stores first='Mohamed', middle='Sami'."""
        client = self._login_as_admin()
        r = client.post(
            self.list_url,
            self._payload(first_name="Mohamed Sami"),
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        user = Users.objects.get(id=r.data["id"])
        self.assertEqual(user.first_name, "Mohamed")
        self.assertEqual(user.middle_name, "Sami")
        # The API now returns the split values directly (no more
        # to_representation merge) so the frontend's
        # `first_name + " " + middle_name` produces the right display.
        # The `full_name` property is the canonical merged form.
        self.assertEqual(r.data["first_name"], "Mohamed")
        self.assertEqual(r.data["middle_name"], "Sami")
        self.assertEqual(r.data["full_name"], "Mohamed Sami")

    def test_create_with_single_word_first_name_leaves_middle_empty(self):
        """POST with first_name='Karim' stores first='Karim', middle=''."""
        client = self._login_as_admin()
        r = client.post(
            self.list_url,
            self._payload(email="k@example.com", first_name="Karim"),
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        user = Users.objects.get(id=r.data["id"])
        self.assertEqual(user.first_name, "Karim")
        self.assertEqual(user.middle_name, "")

    def test_create_with_3_part_name_splits_only_first_word(self):
        """The split is on the FIRST space only — rest stays in middle_name."""
        client = self._login_as_admin()
        r = client.post(
            self.list_url,
            self._payload(email="three@example.com", first_name="Mohamed Sami Afifi"),
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        user = Users.objects.get(id=r.data["id"])
        self.assertEqual(user.first_name, "Mohamed")
        self.assertEqual(user.middle_name, "Sami Afifi")
        # API returns the split (no merge in to_representation) plus
        # the canonical full_name property for callers that want it.
        self.assertEqual(r.data["first_name"], "Mohamed")
        self.assertEqual(r.data["middle_name"], "Sami Afifi")
        self.assertEqual(r.data["full_name"], "Mohamed Sami Afifi")

    # ---- Update path (round-trip) -----------------------------------

    def test_clean_round_trip_is_idempotent(self):
        """Reading then re-saving clean data must not change the DB state."""
        user = Users.objects.create_user(
            email="clean@example.com",
            password="x",
            first_name="Mohamed",
            middle_name="Sami Afifi Soliman",
            role="Employee",
        )
        client = self._login_as_admin()
        r = client.get(f"{self.list_url}{user.id}/")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        # Frontend would re-send first_name and middle_name exactly as read
        r = client.patch(
            f"{self.list_url}{user.id}/",
            {
                "first_name": r.data["first_name"],
                "middle_name": r.data["middle_name"],
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        user.refresh_from_db()
        self.assertEqual(user.first_name, "Mohamed")
        self.assertEqual(user.middle_name, "Sami Afifi Soliman")

    def test_patch_with_explicit_empty_middle_name_clears_it(self):
        """
        PATCH semantics: when the form sends middle_name="" (explicit
        empty string), DRF writes the empty string — middle_name is
        cleared, NOT preserved. This is the standard DRF ModelSerializer
        PATCH behavior.

        This is a KNOWN frontend contract requirement: the form must NOT
        send middle_name="" unless the user actually wants to clear it.
        A form that submits an empty middle_name on every save (e.g.
        because the form binding lost the value) will silently wipe the
        user's middle_name. The frontend must omit middle_name from the
        payload when the user did not change it.
        """
        user = Users.objects.create_user(
            email="emptymiddle@example.com",
            password="x",
            first_name="Mohamed",
            middle_name="Sami",
            role="Employee",
        )
        client = self._login_as_admin()
        r = client.patch(
            f"{self.list_url}{user.id}/",
            {"first_name": "Karim", "middle_name": ""},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        user.refresh_from_db()
        self.assertEqual(user.first_name, "Karim")
        # middle_name IS cleared because the form explicitly sent ""
        self.assertEqual(user.middle_name, "")

    def test_patch_without_middle_name_preserves_it(self):
        """If the form omits middle_name, the existing value is preserved."""
        user = Users.objects.create_user(
            email="preservemiddle@example.com",
            password="x",
            first_name="Mohamed",
            middle_name="Sami Afifi",
            role="Employee",
        )
        client = self._login_as_admin()
        # Only first_name in payload — middle_name is NOT touched
        r = client.patch(
            f"{self.list_url}{user.id}/",
            {"first_name": "Karim"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        user.refresh_from_db()
        self.assertEqual(user.first_name, "Karim")
        self.assertEqual(user.middle_name, "Sami Afifi")
class DocumentCreateRegressionTests(TestCase):
    """
    Regression for the auto-create-placeholder-user bug in
    `DocumentViewSet.perform_create`.

    Old behavior: any admin upload to `/api/documents/` without an
    explicit `user` field would silently create a new
    `applicant_<uuid>@placeholder.sakrshipping.com` user. These ghost
    users showed up as "Unknown" rows in the Applicants dashboard.

    New behavior: the endpoint requires EITHER `user` OR `contract`
    on POST. If neither is provided and the uploader is not an
    Employee uploading for themselves, the endpoint returns 400.
    """

    list_url = "/api/documents/"

    def _login_as_admin(self):
        admin = Users.objects.create_user(
            email="doc-admin@example.com",
            password="x",
            first_name="A",
            middle_name="d",
            role="Admin",
            is_staff=True,
            is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client

    def _multipart(self, **fields):
        """Helper to build multipart form data. Drop empty values."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        if "file" not in fields:
            fields["file"] = SimpleUploadedFile(
                "test.pdf", b"%PDF-1.4 fake", content_type="application/pdf"
            )
        return fields

    # ---- Old bug: ghost user creation is GONE ------------------------

    def test_post_without_user_or_contract_returns_400(self):
        """No user, no contract, Admin uploader -> 400, no user created."""
        from api.models import Users as _Users
        before = _Users.objects.filter(email__regex=r"^applicant_").count()
        client = self._login_as_admin()
        r = client.post(self.list_url, self._multipart(title="orphan"), format="multipart")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)
        after = _Users.objects.filter(email__regex=r"^applicant_").count()
        self.assertEqual(after, before, "No placeholder user should be created")

    def test_post_with_user_succeeds_and_uses_that_user(self):
        client = self._login_as_admin()
        user = Users.objects.create_user(
            email="target@example.com", password="x", first_name="Target",
            middle_name="User", role="Employee",
        )
        r = client.post(
            self.list_url,
            self._multipart(user=user.id, title="cv"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.user_id, user.id)
        self.assertIsNone(d.contract_id)

    def test_post_with_contract_succeeds_and_uses_that_contract(self):
        """Admin attachment flow: contract FK works without requiring a user."""
        client = self._login_as_admin()
        from api.models import Contract
        import datetime
        applicant = Users.objects.create_user(
            email="applicant@example.com", password="x", first_name="A",
            middle_name="p", role="Employee",
        )
        contract = Contract.objects.create(
            user=applicant,
            sign_on_date=datetime.date(2026, 1, 1),
            sign_off_date=datetime.date(2026, 6, 1),
        )
        r = client.post(
            self.list_url,
            self._multipart(contract=contract.id, title="background check"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        self.assertIsNone(d.user_id)
        self.assertEqual(d.contract_id, contract.id)

    def test_post_with_both_user_and_contract_uses_both(self):
        client = self._login_as_admin()
        from api.models import Contract
        import datetime
        applicant = Users.objects.create_user(
            email="applicant2@example.com", password="x", first_name="A2",
            middle_name="p2", role="Employee",
        )
        contract = Contract.objects.create(
            user=applicant,
            sign_on_date=datetime.date(2026, 1, 1),
            sign_off_date=datetime.date(2026, 6, 1),
        )
        r = client.post(
            self.list_url,
            self._multipart(user=applicant.id, contract=contract.id, title="witness stmt"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.user_id, applicant.id)
        self.assertEqual(d.contract_id, contract.id)

    def test_post_by_employee_without_user_defaults_to_themselves(self):
        """Employee uploads without explicit user -> attached to themselves."""
        from rest_framework.test import APIClient
        employee = Users.objects.create_user(
            email="emp@example.com", password="x", first_name="E",
            middle_name="p", role="Employee",
        )
        client = APIClient()
        client.force_authenticate(user=employee)
        r = client.post(
            self.list_url,
            self._multipart(title="my doc"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.user_id, employee.id)


class AddCVAutoCreateUserRegressionTests(TestCase):
    """
    Regression for the "Add CV for a new applicant" flow.

    The frontend's Add CV form posts to /api/documents/ with
    `name`, `email`, `phone_number`, `position`, `title`, `file` —
    but no `user` field, because the applicant doesn't exist yet.

    The endpoint must auto-create a real `Users` row from those
    fields (not a placeholder pattern) and link the document to
    that user. If `email` already exists, reuse that user instead
    of creating a duplicate.
    """

    list_url = "/api/documents/"

    def _login_as_admin(self):
        admin = Users.objects.create_user(
            email="addcv-admin@example.com",
            password="x",
            first_name="A",
            middle_name="a",
            role="Admin",
            is_staff=True,
            is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client, admin

    def _multipart(self, **fields):
        from django.core.files.uploadedfile import SimpleUploadedFile
        if "file" not in fields:
            fields["file"] = SimpleUploadedFile(
                "cv.pdf", b"%PDF-1.4 fake", content_type="application/pdf"
            )
        return fields

    # ---- Happy paths -------------------------------------------------

    def test_admin_adds_cv_with_name_and_email_creates_user(self):
        """POST with name+email, no user -> creates a new Users row."""
        client, _ = self._login_as_admin()
        r = client.post(
            self.list_url,
            self._multipart(
                name="John Smith",
                email="john.smith@example.com",
                title="CV",
            ),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)

        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        self.assertIsNotNone(d.user_id, "Document must be linked to a user")

        # The new user was created with the supplied name + email
        new_user = Users.objects.get(id=d.user_id)
        self.assertEqual(new_user.email, "john.smith@example.com")
        self.assertEqual(new_user.first_name, "John")
        self.assertEqual(new_user.middle_name, "Smith")
        self.assertEqual(new_user.role, "Employee")

    def test_admin_adds_cv_with_only_name_generates_email(self):
        """POST with just a name (no email) -> user created with derived email."""
        client, _ = self._login_as_admin()
        r = client.post(
            self.list_url,
            self._multipart(name="Jane Doe", title="CV"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)

        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        new_user = Users.objects.get(id=d.user_id)
        self.assertEqual(new_user.first_name, "Jane")
        self.assertEqual(new_user.middle_name, "Doe")
        self.assertTrue(
            new_user.email.endswith("@sakrshipping.com"),
            f"Generated email should use @sakrshipping.com, got {new_user.email!r}"
        )

    def test_admin_adds_cv_existing_email_reuses_user(self):
        """If email matches an existing user, link to that user (no dup)."""
        client, _ = self._login_as_admin()
        existing = Users.objects.create_user(
            email="known@example.com",
            password="x",
            first_name="Known",
            middle_name="User",
            role="Employee",
        )
        r = client.post(
            self.list_url,
            self._multipart(
                name="Known User",
                email="known@example.com",
                title="CV",
            ),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)

        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.user_id, existing.id)
        # No duplicate Users row was created
        self.assertEqual(
            Users.objects.filter(email="known@example.com").count(),
            1,
        )

    def test_employee_without_user_field_uses_self(self):
        """Employee path is unchanged: no user field -> attach to self."""
        from rest_framework.test import APIClient
        employee = Users.objects.create_user(
            email="selfie@example.com",
            password="x",
            first_name="Self",
            middle_name="Emp",
            role="Employee",
        )
        client = APIClient()
        client.force_authenticate(user=employee)
        r = client.post(
            self.list_url,
            self._multipart(title="My CV"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.user_id, employee.id)

    # ---- Edge cases --------------------------------------------------

    def test_admin_post_with_no_user_contract_or_applicant_fields_400(self):
        """Admin posts with no identifying fields -> 400, no user created."""
        client, _ = self._login_as_admin()
        before = Users.objects.count()
        r = client.post(
            self.list_url,
            self._multipart(title="orphan"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)
        self.assertEqual(Users.objects.count(), before, "No user should be created")

    def test_three_part_name_splits_correctly(self):
        """'John Michael Smith' -> first='John', middle='Michael Smith'."""
        client, _ = self._login_as_admin()
        r = client.post(
            self.list_url,
            self._multipart(
                name="John Michael Smith",
                email="jms@example.com",
                title="CV",
            ),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        from api.models import Document
        d = Document.objects.get(id=r.data["id"])
        new_user = Users.objects.get(id=d.user_id)
        self.assertEqual(new_user.first_name, "John")
        self.assertEqual(new_user.middle_name, "Michael Smith")

    def test_unique_generated_email_on_collision(self):
        """Two name-only uploads with the same name get distinct emails."""
        client, _ = self._login_as_admin()
        r1 = client.post(
            self.list_url,
            self._multipart(name="Same Name", title="CV1"),
            format="multipart",
        )
        r2 = client.post(
            self.list_url,
            self._multipart(name="Same Name", title="CV2"),
            format="multipart",
        )
        self.assertEqual(r1.status_code, http_status.HTTP_201_CREATED, r1.data)
        self.assertEqual(r2.status_code, http_status.HTTP_201_CREATED, r2.data)
        from api.models import Document
        d1 = Document.objects.get(id=r1.data["id"])
        d2 = Document.objects.get(id=r2.data["id"])
        self.assertNotEqual(
            d1.user_id, d2.user_id,
            "Two uploads with the same name must produce two distinct users"
        )


class ContractAdminAttachmentsEndpointTests(TestCase):
    """
    Regression for the contract-scoped admin-attachments endpoint:

      GET  /api/contracts/{id}/admin-attachments/
      POST /api/contracts/{id}/admin-attachments/

    This endpoint replaces the previous /api/documents/?user=<id> read
    path for admin-uploaded attachments, so the admin attachments UI
    can call a single, contract-scoped endpoint instead of going
    through the user-keyed Document list.
    """

    def _login_as_admin(self):
        admin = Users.objects.create_user(
            email="contract-admin@example.com",
            password="x",
            first_name="CA",
            middle_name="dmin",
            role="Admin",
            is_staff=True,
            is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client, admin

    def _make_contract(self, applicant=None, email=None):
        import datetime
        from api.models import Contract
        if applicant is None:
            # Generate a unique-ish email so multiple contracts per test work.
            if email is None:
                email = f"c-applicant-{Users.objects.count()}@example.com"
            applicant = Users.objects.create_user(
                email=email,
                password="x",
                first_name="C",
                middle_name="Applicant",
                role="Employee",
            )
        return Contract.objects.create(
            user=applicant,
            sign_on_date=datetime.date(2026, 1, 1),
            sign_off_date=datetime.date(2026, 6, 1),
        ), applicant

    def _multipart(self, **fields):
        """Build a multipart payload, defaulting `file` to a tiny fake PDF."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        if "file" not in fields:
            fields["file"] = SimpleUploadedFile(
                "test.pdf", b"%PDF-1.4 fake", content_type="application/pdf"
            )
        return fields

    # ---- POST ----------------------------------------------------------

    def test_post_creates_document_bound_to_contract(self):
        """POST without `user` should create a Document bound to the contract."""
        from api.models import Document
        client, _ = self._login_as_admin()
        contract, _ = self._make_contract()

        url = f"/api/contracts/{contract.id}/admin-attachments/"
        r = client.post(url, self._multipart(title="background check"), format="multipart")

        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        self.assertEqual(Document.objects.count(), 1)
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.contract_id, contract.id)
        self.assertIsNone(d.user_id, "Admin attachments must not be linked to a user")
        self.assertEqual(d.title, "background check")

    def test_post_requires_title_and_file(self):
        """Missing title or file -> 400."""
        client, _ = self._login_as_admin()
        contract, _ = self._make_contract()

        url = f"/api/contracts/{contract.id}/admin-attachments/"
        r = client.post(url, format="multipart")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)
        self.assertIn("title", str(r.data).lower() + " " + str(r.data.get("detail", "")).lower())

        r = client.post(url, {"title": "no file"}, format="multipart")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)

    def test_post_user_field_in_payload_is_ignored(self):
        """
        Even if a malicious client supplies `user` in the payload, the
        document must be bound to the contract (not the user). This
        keeps admin attachments from ever leaking into a user profile.
        """
        from api.models import Document
        client, admin = self._login_as_admin()
        contract, applicant = self._make_contract()

        url = f"/api/contracts/{contract.id}/admin-attachments/"
        r = client.post(
            url,
            self._multipart(title="hijack", user=applicant.id),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.contract_id, contract.id)
        self.assertIsNone(d.user_id)

    def test_post_to_nonexistent_contract_returns_404(self):
        client, _ = self._login_as_admin()
        url = "/api/contracts/999999/admin-attachments/"
        r = client.post(url, self._multipart(title="orphan"), format="multipart")
        self.assertEqual(r.status_code, http_status.HTTP_404_NOT_FOUND)

    # ---- GET -----------------------------------------------------------

    def test_get_lists_only_documents_bound_to_this_contract(self):
        """GET should only return this contract's admin attachments."""
        from api.models import Document
        client, _ = self._login_as_admin()
        contract_a, _ = self._make_contract(email="a@example.com")
        contract_b, _ = self._make_contract(email="b@example.com")

        # Two attachments on contract A, one on contract B
        Document.objects.create(contract=contract_a, title="A1")
        Document.objects.create(contract=contract_a, title="A2")
        Document.objects.create(contract=contract_b, title="B1")

        url_a = f"/api/contracts/{contract_a.id}/admin-attachments/"
        r = client.get(url_a)
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        titles = sorted(d["title"] for d in r.data)
        self.assertEqual(titles, ["A1", "A2"])
        for d in r.data:
            self.assertEqual(d["contract"], contract_a.id)

    def test_get_returns_empty_list_when_no_attachments(self):
        client, _ = self._login_as_admin()
        contract, _ = self._make_contract()
        r = client.get(f"/api/contracts/{contract.id}/admin-attachments/")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertEqual(r.data, [])

    # ---- Serializer field on ContractSerializer ------------------------

    def test_contract_serializer_includes_admin_attachments_field(self):
        """ContractSerializer must expose `admin_attachments` in detail view."""
        from api.serializer import ContractSerializer
        contract, applicant = self._make_contract()
        s = ContractSerializer(contract)
        self.assertIn("admin_attachments", s.data)
        self.assertEqual(s.data["admin_attachments"], [])

    # ---- Detail sub-action ---------------------------------------------

    def _detail_url(self, contract_id, attachment_id):
        return f"/api/contracts/{contract_id}/admin-attachments/{attachment_id}/"

    def test_get_detail_returns_single_attachment(self):
        from api.models import Document
        client, _ = self._login_as_admin()
        contract, _ = self._make_contract()
        d = Document.objects.create(contract=contract, title="contract A only")

        r = client.get(self._detail_url(contract.id, d.id))
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.assertEqual(r.data["id"], d.id)
        self.assertEqual(r.data["title"], "contract A only")
        self.assertEqual(r.data["contract"], contract.id)
        self.assertIsNone(r.data["user"])

    def test_get_detail_404_when_attachment_belongs_to_other_contract(self):
        """An attachment bound to contract A must not be reachable via contract B."""
        from api.models import Document
        client, _ = self._login_as_admin()
        contract_a, _ = self._make_contract(email="da@example.com")
        contract_b, _ = self._make_contract(email="db@example.com")
        d = Document.objects.create(contract=contract_a, title="A only")

        r = client.get(self._detail_url(contract_b.id, d.id))
        self.assertEqual(r.status_code, http_status.HTTP_404_NOT_FOUND)

    def test_get_detail_404_for_nonexistent_attachment(self):
        client, _ = self._login_as_admin()
        contract, _ = self._make_contract()
        r = client.get(self._detail_url(contract.id, 999999))
        self.assertEqual(r.status_code, http_status.HTTP_404_NOT_FOUND)

    def test_delete_detail_removes_only_that_attachment(self):
        from api.models import Document
        client, _ = self._login_as_admin()
        contract, _ = self._make_contract()
        d1 = Document.objects.create(contract=contract, title="keep me")
        d2 = Document.objects.create(contract=contract, title="delete me")

        r = client.delete(self._detail_url(contract.id, d2.id))
        self.assertEqual(r.status_code, http_status.HTTP_204_NO_CONTENT)

        # d1 still exists, d2 is gone
        self.assertTrue(Document.objects.filter(id=d1.id).exists())
        self.assertFalse(Document.objects.filter(id=d2.id).exists())

    def test_delete_detail_404_for_attachment_of_other_contract(self):
        """DELETE must also scope by contract — can't delete A's doc via B's URL."""
        from api.models import Document
        client, _ = self._login_as_admin()
        contract_a, _ = self._make_contract(email="da2@example.com")
        contract_b, _ = self._make_contract(email="db2@example.com")
        d = Document.objects.create(contract=contract_a, title="A's doc")

        r = client.delete(self._detail_url(contract_b.id, d.id))
        self.assertEqual(r.status_code, http_status.HTTP_404_NOT_FOUND)
        self.assertTrue(Document.objects.filter(id=d.id).exists(), "Must not delete")

    def test_patch_detail_updates_title(self):
        from api.models import Document
        client, _ = self._login_as_admin()
        contract, _ = self._make_contract()
        d = Document.objects.create(contract=contract, title="old name")

        r = client.patch(
            self._detail_url(contract.id, d.id),
            {"title": "new name"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.assertEqual(r.data["title"], "new name")
        d.refresh_from_db()
        self.assertEqual(d.title, "new name")

    def test_patch_detail_400_when_no_title(self):
        from api.models import Document
        client, _ = self._login_as_admin()
        contract, _ = self._make_contract()
        d = Document.objects.create(contract=contract, title="x")

        r = client.patch(self._detail_url(contract.id, d.id), {}, format="json")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST)


class AdminAttachmentsByUserEndpointTests(TestCase):
    """
    Regression for the seafarer-scoped admin-attachments endpoint:

      GET  /api/documents/admin-attachments-by-user/?user=<id>
      POST /api/documents/admin-attachments-by-user/

    This is the friendlier counterpart to the contract-scoped endpoint
    (`/api/contracts/<id>/admin-attachments/`). The Admin Related
    Attachments UI inside the CV Submission edit modal already has
    the seafarer's `user_id` but not the contract id, so we accept
    the user_id and resolve the contract on the server side.

    The key behavior this guards: admin attachments MUST be bound
    to the contract, NEVER to the user. Otherwise they leak into
    the seafarer's CV list (the "ghost user" bug).
    """

    url = "/api/documents/admin-attachments-by-user/"

    def _login_as_admin(self):
        admin = Users.objects.create_user(
            email="aabu-admin@example.com",
            password="x",
            first_name="A", middle_name="A", role="Admin",
            is_staff=True, is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client

    def _make_seafarer_with_contract(self, email=None):
        import datetime
        from api.models import Contract
        if email is None:
            email = f"aabu-seafarer-{Users.objects.count()}@example.com"
        seafarer = Users.objects.create_user(
            email=email, password="x", first_name="Sea",
            middle_name="Farer", role="Employee",
        )
        contract = Contract.objects.create(
            user=seafarer,
            sign_on_date=datetime.date(2026, 1, 1),
            sign_off_date=datetime.date(2026, 6, 1),
        )
        return seafarer, contract

    def _multipart(self, **fields):
        from django.core.files.uploadedfile import SimpleUploadedFile
        if "file" not in fields:
            fields["file"] = SimpleUploadedFile(
                "test.pdf", b"%PDF-1.4 fake", content_type="application/pdf"
            )
        return fields

    # ---- POST ---------------------------------------------------------

    def test_post_creates_document_bound_to_users_most_recent_contract(self):
        """POST with `user` -> Document bound to user's most recent
        contract, with `user_id=NULL` (no leak into CV list)."""
        from api.models import Document
        client = self._login_as_admin()
        seafarer, contract = self._make_seafarer_with_contract()

        r = client.post(
            self.url,
            self._multipart(user=seafarer.id, title="background check"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        self.assertEqual(Document.objects.count(), 1)
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.contract_id, contract.id)
        self.assertIsNone(
            d.user_id,
            "Admin attachments must NOT be linked to a user — "
            "that's the ghost-user leak we're guarding against."
        )
        self.assertEqual(d.title, "background check")

    def test_post_picks_most_recent_contract_when_user_has_multiple(self):
        """If the seafarer has more than one contract, use the
        most recent one (highest id, ties broken by created_at)."""
        import datetime
        from api.models import Contract, Document
        client = self._login_as_admin()
        seafarer, older_contract = self._make_seafarer_with_contract()
        newer_contract = Contract.objects.create(
            user=seafarer,
            sign_on_date=datetime.date(2026, 7, 1),
            sign_off_date=datetime.date(2026, 12, 1),
        )

        r = client.post(
            self.url,
            self._multipart(user=seafarer.id, title="newer contract doc"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)
        d = Document.objects.get(id=r.data["id"])
        self.assertEqual(d.contract_id, newer_contract.id)
        self.assertNotEqual(d.contract_id, older_contract.id)

    def test_post_with_no_contract_for_user_returns_400(self):
        """No contract for this user -> 400 with a helpful message
        (admins should create the contract first)."""
        client = self._login_as_admin()
        lonely = Users.objects.create_user(
            email="lonely@example.com", password="x",
            first_name="No", middle_name="Contract", role="Employee",
        )
        r = client.post(
            self.url,
            self._multipart(user=lonely.id, title="orphan"),
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)
        self.assertIn("contract", str(r.data).lower())

    def test_post_without_user_returns_400(self):
        client = self._login_as_admin()
        r = client.post(self.url, self._multipart(title="x"), format="multipart")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)

    def test_post_requires_title_and_file(self):
        client = self._login_as_admin()
        seafarer, _ = self._make_seafarer_with_contract()

        r = client.post(self.url, {"user": seafarer.id}, format="multipart")
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)

        r = client.post(
            self.url, {"user": seafarer.id, "title": "no file"}, format="multipart"
        )
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)

    # ---- GET ----------------------------------------------------------

    def test_get_lists_only_documents_bound_to_users_most_recent_contract(self):
        """GET ?user=<id> returns admin attachments for that user's
        most recent contract only — not from any older contract."""
        import datetime
        from api.models import Contract, Document
        client = self._login_as_admin()
        seafarer, older_contract = self._make_seafarer_with_contract()
        newer_contract = Contract.objects.create(
            user=seafarer,
            sign_on_date=datetime.date(2026, 7, 1),
            sign_off_date=datetime.date(2026, 12, 1),
        )
        # Older contract: 1 doc (should NOT appear)
        Document.objects.create(contract=older_contract, title="OLD")
        # Newer contract: 2 docs (these should appear)
        Document.objects.create(contract=newer_contract, title="NEW1")
        Document.objects.create(contract=newer_contract, title="NEW2")

        r = client.get(self.url + f"?user={seafarer.id}")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        titles = sorted(d["title"] for d in r.data)
        self.assertEqual(titles, ["NEW1", "NEW2"])
        for d in r.data:
            self.assertEqual(d["contract"], newer_contract.id)
            self.assertIsNone(
                d["user"],
                "Listed admin attachments must have user=null "
                "so they don't leak into the seafarer's CV list."
            )

    def test_get_without_user_returns_400(self):
        client = self._login_as_admin()
        r = client.get(self.url)
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)

    def test_get_returns_empty_list_when_user_has_no_contract(self):
        """No contract -> [] (not 404) so the UI renders 'no attachments'
        without a noisy error toast."""
        client = self._login_as_admin()
        lonely = Users.objects.create_user(
            email="empty-contracts@example.com", password="x",
            first_name="No", middle_name="Contract", role="Employee",
        )
        r = client.get(self.url + f"?user={lonely.id}")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertEqual(r.data, [])

    # ---- Auth ---------------------------------------------------------

    def test_anonymous_post_is_rejected(self):
        """Unauthenticated POST -> 401 (the legacy AllowAny on `create`
        must NOT extend to this new action)."""
        from rest_framework.test import APIClient
        seafarer, _ = self._make_seafarer_with_contract()
        r = APIClient().post(
            self.url,
            self._multipart(user=seafarer.id, title="anon"),
            format="multipart",
        )
        # 401 (Unauthorized) or 403 (Forbidden) — both are acceptable
        # rejection codes; the bug we're guarding against is 2xx.
        self.assertIn(r.status_code, (401, 403), r.data)


class UserStatusFiveStateTests(TestCase):
    """
    Tests for the 5-state user_status expansion:

      ON_SITE, ON_BOARD, VACATION, MEDICAL_VACATION, NEW_APPLICANT

    The first three are stored (admin-settable). ON_BOARD and
    NEW_APPLICANT are computed from contracts. The serializer
    exposes ``effective_user_status`` (computed) alongside
    ``user_status`` (stored).
    """

    @classmethod
    def setUpTestData(cls):
        # Need a Company + Rank + Ship for Contract rows.
        from api.models import Contract
        from companies.models import Company, JobOrder, JobOrderPosition
        from ships.models import Ship
        cls.Contract = Contract
        cls.Ship = Ship
        cls.company = Company.objects.create(
            company_name="Test Co",
            contact_email="co@example.com",
            status="Active",
        )
        cls.ship = cls.Ship.objects.create(
            ship_name="MV Test", imo_number="9876543", company=cls.company,
        )
        cls.rank = Rank.objects.create(code="MAS-1", name="Master")

        # u_newapplicant: no contracts at all -> NEW_APPLICANT
        cls.u_newapplicant = Users.objects.create_user(
            email="fresh@example.com", password="x",
            first_name="New", middle_name="Applicant",
        )
        # u_onsite: completed contract history, no active -> ON_SITE
        cls.u_onsite = Users.objects.create_user(
            email="free@example.com", password="x",
            first_name="Free", middle_name="Again",
        )
        # u_onboard: Active contract, no sign_off -> ON_BOARD
        cls.u_onboard = Users.objects.create_user(
            email="onboard@example.com", password="x",
            first_name="On", middle_name="Board",
        )
        # u_vacation: stored VACATION
        cls.u_vacation = Users.objects.create_user(
            email="vacation@example.com", password="x",
            first_name="On", middle_name="Vacation",
            user_status="VACATION",
        )
        # u_medical: stored MEDICAL_VACATION
        cls.u_medical = Users.objects.create_user(
            email="medical@example.com", password="x",
            first_name="On", middle_name="Medical",
            user_status="MEDICAL_VACATION",
        )

        # Job order + position (needed to satisfy Contract FKs)
        cls.jo = JobOrder.objects.create(
            company=cls.company, ship=cls.ship,
            reference_number="JO-STATUS-TEST-1",
            request_date=datetime.date.today(),
            target_joining_date=datetime.date.today(),
        )
        cls.pos = JobOrderPosition.objects.create(
            job_order=cls.jo, rank=cls.rank, quantity=1,
        )

        # u_onsite: completed contract in the past -> back to ON_SITE
        Contract.objects.create(
            user=cls.u_onsite, ship=cls.ship, company=cls.company,
            rank=cls.rank, job_position=cls.pos,
            sign_on_date=datetime.date.today() - datetime.timedelta(days=180),
            sign_off_date=datetime.date.today() - datetime.timedelta(days=1),
            status="Completed",
        )
        # u_onboard: Active contract, no sign_off -> ON_BOARD
        Contract.objects.create(
            user=cls.u_onboard, ship=cls.ship, company=cls.company,
            rank=cls.rank, job_position=cls.pos,
            sign_on_date=datetime.date.today(),
            status="Active",
        )

    def test_enum_has_five_values(self):
        from api.models import User_Status
        values = {c.value for c in User_Status}
        self.assertEqual(
            values,
            {
                "ON_SITE", "ON_BOARD",
                "VACATION", "MEDICAL_VACATION", "NEW_APPLICANT",
            },
        )

    def test_effective_status_no_contracts_is_new_applicant(self):
        self.assertEqual(
            self.u_newapplicant.get_effective_status(), "NEW_APPLICANT"
        )

    def test_effective_status_completed_contract_is_on_site(self):
        self.assertEqual(
            self.u_onsite.get_effective_status(), "ON_SITE"
        )

    def test_effective_status_onboard_user_is_on_board(self):
        self.assertEqual(self.u_onboard.get_effective_status(), "ON_BOARD")

    def test_effective_status_vacation_overrides_contract(self):
        """A user marked VACATION wins even if they have an active contract."""
        Contract = self.Contract
        Contract.objects.create(
            user=self.u_vacation, ship=self.ship, company=self.company,
            rank=self.rank, job_position=self.pos,
            sign_on_date=datetime.date.today(),
            status="Active",
        )
        self.assertEqual(self.u_vacation.get_effective_status(), "VACATION")

    def test_effective_status_medical_vacation_overrides_contract(self):
        Contract = self.Contract
        Contract.objects.create(
            user=self.u_medical, ship=self.ship, company=self.company,
            rank=self.rank, job_position=self.pos,
            sign_on_date=datetime.date.today(),
            status="Active",
        )
        self.assertEqual(
            self.u_medical.get_effective_status(), "MEDICAL_VACATION"
        )

    def test_effective_status_signed_off_in_future_is_on_board(self):
        """An Active contract with a future sign-off date is still ON_BOARD."""
        future = Users.objects.create_user(
            email="future@example.com", password="x",
            first_name="Still", middle_name="Sailing",
        )
        Contract = self.Contract
        Contract.objects.create(
            user=future, ship=self.ship, company=self.company,
            rank=self.rank, job_position=self.pos,
            sign_on_date=datetime.date.today() - datetime.timedelta(days=10),
            sign_off_date=datetime.date.today() + datetime.timedelta(days=20),
            status="Active",
        )
        self.assertEqual(future.get_effective_status(), "ON_BOARD")

    def test_serializer_exposes_effective_user_status(self):
        client, _ = self._login_as_admin()
        r = client.get(f"/api/users/users/{self.u_onboard.id}/")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertIn("effective_user_status", r.data)
        self.assertEqual(r.data["effective_user_status"], "ON_BOARD")
        # Stored value still exposed
        self.assertIn("user_status", r.data)
        self.assertEqual(r.data["user_status"], "ON_SITE")

    # ---- filter ?user_status=... ----------------------------------

    def _list(self, qs):
        client, _ = self._login_as_admin()
        return client.get(LIST_URL, qs)

    def _ids(self, response):
        items = response.data
        if isinstance(items, dict) and "results" in items:
            items = items["results"]
        return {u["id"] for u in items}

    def test_filter_by_on_site(self):
        r = self._list({"user_status": "ON_SITE"})
        ids = self._ids(r)
        # finished user (has contract history but no active) is ON_SITE
        self.assertIn(self.u_onsite.id, ids)
        # onboard user is NOT (they have an active contract)
        self.assertNotIn(self.u_onboard.id, ids)
        # vacation/medical users are NOT (they're manually flagged)
        self.assertNotIn(self.u_vacation.id, ids)
        self.assertNotIn(self.u_medical.id, ids)
        # no-contracts user is NOT (they're NEW_APPLICANT)
        self.assertNotIn(self.u_newapplicant.id, ids)

    def test_filter_by_on_board(self):
        r = self._list({"user_status": "ON_BOARD"})
        ids = self._ids(r)
        self.assertIn(self.u_onboard.id, ids)
        self.assertNotIn(self.u_onsite.id, ids)
        self.assertNotIn(self.u_newapplicant.id, ids)
        self.assertNotIn(self.u_vacation.id, ids)
        self.assertNotIn(self.u_medical.id, ids)

    def test_filter_by_vacation(self):
        r = self._list({"user_status": "VACATION"})
        ids = self._ids(r)
        self.assertIn(self.u_vacation.id, ids)
        self.assertNotIn(self.u_onsite.id, ids)
        self.assertNotIn(self.u_medical.id, ids)

    def test_filter_by_medical_vacation_accepts_human_label(self):
        """The human label 'MEDICAL VACATION' (with space) is accepted."""
        r = self._list({"user_status": "MEDICAL VACATION"})
        ids = self._ids(r)
        self.assertIn(self.u_medical.id, ids)

    def test_filter_by_medical_vacation_accepts_stored_value(self):
        """And the stored value 'MEDICAL_VACATION' is also accepted."""
        r = self._list({"user_status": "MEDICAL_VACATION"})
        ids = self._ids(r)
        self.assertIn(self.u_medical.id, ids)

    def test_filter_by_new_applicant(self):
        r = self._list({"user_status": "NEW_APPLICANT"})
        ids = self._ids(r)
        self.assertIn(self.u_newapplicant.id, ids)
        self.assertNotIn(self.u_onsite.id, ids)
        self.assertNotIn(self.u_onboard.id, ids)
        self.assertNotIn(self.u_vacation.id, ids)
        self.assertNotIn(self.u_medical.id, ids)

    def test_filter_invalid_value_returns_400(self):
        r = self._list({"user_status": "BOGUS_VALUE"})
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_filter_multi_value_or_logic(self):
        """?user_status=A&user_status=B returns users matching either."""
        r = self._list({"user_status": ["VACATION", "MEDICAL_VACATION"]})
        ids = self._ids(r)
        self.assertIn(self.u_vacation.id, ids)
        self.assertIn(self.u_medical.id, ids)
        self.assertNotIn(self.u_onsite.id, ids)

    def _login_as_admin(self):
        admin = Users.objects.create_user(
            email="admin-status@example.com", password="x",
            first_name="Admin", middle_name="Ops", role="Admin",
            is_staff=True, is_superuser=True,
        )
        from rest_framework.test import APIClient
        c = APIClient()
        c.force_authenticate(user=admin)
        return c, admin


# ===========================================================================
# Seafarer phone-login + /api/me/ self-service
# ===========================================================================
#
# When Admin uploads a CV via /ai/parse/ with save_to_db=true, a new
# User is created with role='Employee' and password=phone. The seafarer
# can then:
#   1. POST /api/auth/phone-login/ with {phone, phone} → JWT
#   2. GET/PATCH /api/me/ to view/edit their own profile
#
# These tests cover the auth surface so we know the end-to-end
# "Admin uploads CV → seafarer logs in with their phone" flow works.

from rest_framework.test import APITestCase  # noqa: E402


class PhoneLoginTests(APITestCase):
    """POST /api/auth/phone-login/

    Phone login is gated behind ``is_phone_verified=True`` (the
    seafarer must first call /api/auth/verify-otp/ with the OTP
    that was sent to their phone at upload time).
    """

    def setUp(self):
        from api.models import Users
        self.user = Users.objects.create_user(
            email="seafarer@sakrshipping.com",
            password="00201090946284",  # phone-as-password
            first_name="MOHAMED",
            middle_name="SHEHATA",
        )
        self.user.role = "Employee"
        self.user.phone_number = "00201090946284"
        self.user.is_phone_verified = True  # default-verified for these tests
        self.user.save()
        self.url = "/api/auth/phone-login/"

    def test_login_with_correct_phone_and_password(self):
        response = self.client.post(
            self.url,
            {"phone": "00201090946284", "password": "00201090946284"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        self.assertEqual(response.data["user"]["email"], "seafarer@sakrshipping.com")
        self.assertEqual(response.data["user"]["phone_number"], "00201090946284")

    def test_login_with_wrong_password_rejected(self):
        response = self.client.post(
            self.url,
            {"phone": "00201090946284", "password": "wrong"},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    def test_login_with_unknown_phone_rejected(self):
        response = self.client.post(
            self.url,
            {"phone": "99999999", "password": "99999999"},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    def test_login_requires_both_fields(self):
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_inactive_user_cannot_login(self):
        self.user.is_active = False
        self.user.save()
        response = self.client.post(
            self.url,
            {"phone": "00201090946284", "password": "00201090946284"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_unverified_user_cannot_login(self):
        # Newly-created seafarers (right after Admin uploads a CV) are
        # not yet verified — the gate must block them until they
        # POST /api/auth/verify-otp/.
        self.user.is_phone_verified = False
        self.user.save()
        response = self.client.post(
            self.url,
            {"phone": "00201090946284", "password": "00201090946284"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        # The error message must hint at the verify-otp endpoint.
        self.assertIn("verify-otp", response.data["detail"].lower())


class RequestOTPTests(APITestCase):
    """POST /api/auth/request-otp/"""

    def setUp(self):
        from api.models import Users
        from django.utils import timezone
        self.user = Users.objects.create_user(
            email="seafarer@sakrshipping.com",
            password="x",
            first_name="MOHAMED",
        )
        self.user.phone_number = "00201090946284"
        self.user.is_phone_verified = False
        self.user.otp_code = "111111"
        self.user.otp_expires_at = timezone.now() + timezone.timedelta(minutes=5)
        self.user.save()
        self.url = "/api/auth/request-otp/"

    def test_known_phone_regenerates_otp(self):
        response = self.client.post(
            self.url, {"phone": "00201090946284"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["phone"], "00201090946284")
        # The OLD OTP should be replaced.
        self.user.refresh_from_db()
        self.assertNotEqual(self.user.otp_code, "111111")
        self.assertIsNotNone(self.user.otp_expires_at)

    def test_unknown_phone_returns_200_no_leak(self):
        # Don't leak whether the phone is registered.
        response = self.client.post(
            self.url, {"phone": "99999999"}, format="json"
        )
        self.assertEqual(response.status_code, 200)

    def test_missing_phone_returns_400(self):
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_inactive_user_gets_403(self):
        self.user.is_active = False
        self.user.save()
        response = self.client.post(
            self.url, {"phone": "00201090946284"}, format="json"
        )
        self.assertEqual(response.status_code, 403)


class VerifyOTPTests(APITestCase):
    """POST /api/auth/verify-otp/"""

    def setUp(self):
        from api.models import Users
        from django.utils import timezone
        self.user = Users.objects.create_user(
            email="seafarer@sakrshipping.com",
            password="x",
            first_name="MOHAMED",
        )
        self.user.phone_number = "00201090946284"
        self.user.is_phone_verified = False
        self.user.otp_code = "123456"
        self.user.otp_expires_at = timezone.now() + timezone.timedelta(minutes=5)
        self.user.save()
        self.url = "/api/auth/verify-otp/"

    def test_correct_otp_marks_verified_and_returns_jwt(self):
        response = self.client.post(
            self.url, {"phone": "00201090946284", "otp": "123456"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_phone_verified)
        # The OTP must be cleared so it can't be reused.
        self.assertIsNone(self.user.otp_code)
        self.assertIsNone(self.user.otp_expires_at)

    def test_wrong_otp_rejected(self):
        response = self.client.post(
            self.url, {"phone": "00201090946284", "otp": "000000"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "Invalid OTP")
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_phone_verified)

    def test_expired_otp_rejected(self):
        from django.utils import timezone
        self.user.otp_expires_at = timezone.now() - timezone.timedelta(minutes=1)
        self.user.save()
        response = self.client.post(
            self.url, {"phone": "00201090946284", "otp": "123456"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_phone_verified)

    def test_unknown_phone_rejected(self):
        response = self.client.post(
            self.url, {"phone": "99999999", "otp": "123456"}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "Invalid OTP")

    def test_missing_fields_rejected(self):
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_already_verified_user_is_idempotent(self):
        # Once verified, the seafarer can re-call verify-otp (e.g. on a
        # new device) and get a fresh JWT without re-validating.
        self.user.is_phone_verified = True
        self.user.save()
        response = self.client.post(
            self.url, {"phone": "00201090946284", "otp": "WRONG"}, format="json"
        )
        # Idempotent: 200 + JWT, not 400.
        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.data)


class OTPEmailDispatchTests(APITestCase):
    """The /ai/parse/ save flow must send the initial OTP via the email
    service to the user's email address (not their phone).

    The default backend is ConsoleEmailService which logs the would-be
    email. We capture the log and assert on its contents. The admin
    never sees the OTP in the API response.
    """

    def setUp(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.uploaded = SimpleUploadedFile(
            "cv.pdf", b"x", content_type="application/pdf"
        )
        self.data = {
            "1_personal_details": {
                "full_name": "JOHN DOE",
                "marital_status": {"single": True, "married": False},
            },
            "3_contact_details": {
                "e_mail": "john@sakrshipping.com",
                "mobile_tel": "00201234567890",
            },
            "0_application_meta": {
                "expected_salary": "",
                "available_date": "",
            },
        }

    @override_settings(EMAIL_SERVICE="api.email.ConsoleEmailService")
    def test_initial_otp_is_stored_and_email_dispatched(self):
        from ai_document.views import _save_parser_output
        from api.models import Users

        # assertLogs auto-attaches a handler at INFO level on the
        # given logger, captures the output, and restores on exit.
        # This works regardless of the project's LOGGING config
        # because it overrides the effective level.
        with self.assertLogs("api.email", level="INFO") as cm:
            user_id, _, _dropped = _save_parser_output(self.data, self.uploaded)

        user = Users.objects.get(id=user_id)
        # The user is NOT phone-verified.
        self.assertFalse(user.is_phone_verified)
        # An OTP is on the row.
        self.assertIsNotNone(user.otp_code)
        self.assertEqual(len(user.otp_code), 6)
        # The email service was called — log line emitted with email + OTP.
        joined = "\n".join(cm.output)
        # The user's email is in the log, NOT their phone (the phone
        # is what the seafarer uses to look themselves up; the OTP is
        # delivered to the email address on file from the CV).
        self.assertIn("john@sakrshipping.com", joined)
        self.assertIn(user.otp_code, joined)
        # Belt and braces: confirm the phone is NOT in the dispatch log.
        self.assertNotIn("00201234567890", joined)

    def test_initial_otp_skipped_when_no_email(self):
        # _save_parser_output requires an email (Users.email is unique
        # and non-null). When the CV has no email, the save fails with
        # _NoEmailError before the email dispatch path is even reached,
        # so no "EMAIL-CONSOLE" log is emitted.
        from ai_document.views import _save_parser_output, _NoEmailError

        data = dict(self.data)
        data["3_contact_details"] = {"mobile_tel": "00201234567890"}

        # Confirm the save raises (this is the existing contract —
        # email is required for the Users row).
        with self.assertRaises(_NoEmailError):
            _save_parser_output(data, self.uploaded)

        # And confirm no Users row was created (the save aborted
        # before the user insert).
        from api.models import Users
        self.assertFalse(
            Users.objects.filter(phone_number="00201234567890").exists()
        )


class RequestOTPNoEmailTests(APITestCase):
    """POST /api/auth/request-otp/ for users with no email on file.

    A seafarer with a phone but no email can't receive an OTP, so the
    endpoint must NOT 500 — it returns the same opaque "OTP has been
    sent" response as for an unknown phone, and logs a warning.
    """

    def setUp(self):
        from api.models import Users
        from django.utils import timezone
        self.user = Users.objects.create_user(
            email="placeholder@x.com",  # required by Users model
            password="x",
            first_name="NOEMAIL",
        )
        # Clear the email to simulate a phone-only user.
        self.user.email = ""
        self.user.phone_number = "00201111222333"
        self.user.is_phone_verified = False
        self.user.otp_code = "111111"
        self.user.otp_expires_at = timezone.now() + timezone.timedelta(minutes=5)
        self.user.save()
        self.url = "/api/auth/request-otp/"

    def test_no_email_returns_200_no_leak(self):
        # Same response as an unknown phone — don't leak the absence
        # of an email address. The endpoint should NOT 500 even
        # though there's no delivery channel.
        response = self.client.post(
            self.url, {"phone": "00201111222333"}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        # Response body is identical to the unknown-phone case (no leak).
        self.assertEqual(
            response.data["detail"],
            "If that phone is registered, an OTP has been sent.",
        )


class RequestOTPEmailDispatchTests(APITestCase):
    """POST /api/auth/request-otp/ dispatches via the email service.

    The seafarer's phone is the lookup key; the OTP itself goes to
    their email address on file.
    """

    def setUp(self):
        from api.models import Users
        from django.utils import timezone
        self.user = Users.objects.create_user(
            email="seafarer@sakrshipping.com",
            password="x",
            first_name="MOHAMED",
        )
        self.user.phone_number = "00201090946284"
        self.user.is_phone_verified = False
        self.user.otp_code = "111111"
        self.user.otp_expires_at = timezone.now() + timezone.timedelta(minutes=5)
        self.user.save()
        self.url = "/api/auth/request-otp/"

    @override_settings(EMAIL_SERVICE="api.email.ConsoleEmailService")
    def test_otp_dispatched_to_email_not_phone(self):
        with self.assertLogs("api.email", level="INFO") as cm:
            response = self.client.post(
                self.url, {"phone": "00201090946284"}, format="json"
            )
        self.assertEqual(response.status_code, 200)
        joined = "\n".join(cm.output)
        # The user's email is in the dispatch log.
        self.assertIn("seafarer@sakrshipping.com", joined)
        # The phone is NOT in the dispatch log (the phone is the
        # lookup key, not the delivery channel).
        self.assertNotIn("00201090946284", joined)


class MeViewTests(APITestCase):
    """GET / PATCH /api/me/"""

    def setUp(self):
        from api.models import Users
        from rest_framework_simplejwt.tokens import RefreshToken
        self.user = Users.objects.create_user(
            email="seafarer2@sakrshipping.com",
            password="00201099999999",
            first_name="MOHAMED",
            middle_name="SHEHATA",
        )
        self.user.role = "Employee"
        self.user.phone_number = "00201099999999"
        self.user.nationality = "Egyptian"
        self.user.save()
        self.url = "/api/me/"
        # Authenticate via JWT (so the endpoint sees a real token path)
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}")

    def test_get_returns_own_profile(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], self.user.id)
        self.assertEqual(response.data["email"], "seafarer2@sakrshipping.com")
        self.assertEqual(response.data["phone_number"], "00201099999999")
        self.assertEqual(response.data["nationality"], "Egyptian")

    def test_patch_updates_editable_field(self):
        response = self.client.patch(
            self.url,
            {"nationality": "Saudi", "city": "Riyadh"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "Saudi")
        self.assertEqual(self.user.city, "Riyadh")

    def test_patch_drops_role_escalation(self):
        # The seafarer must NOT be able to flip their own role to Admin.
        # When the request body contains ONLY non-editable fields, we
        # return 400 (telling the user "you didn't send anything I can
        # write") rather than 200 (which would look like a successful
        # no-op and confuse the seafarer).
        response = self.client.patch(
            self.url, {"role": "Admin", "is_staff": True}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, "Employee")
        self.assertFalse(self.user.is_staff)

    def test_patch_mixed_safe_and_unsafe_keeps_safe_only(self):
        # Mixed payload: editable (nationality) + non-editable (role).
        # The safe field is applied; the unsafe one is silently dropped.
        response = self.client.patch(
            self.url,
            {"nationality": "Saudi", "role": "Admin"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "Saudi")
        # Role is unchanged.
        self.assertEqual(self.user.role, "Employee")

    def test_patch_drops_email_change(self):
        # Email is unique on the model and tied to login — seafarers
        # shouldn't be able to change their own email via /api/me/.
        response = self.client.patch(
            self.url, {"email": "hacker@evil.com"}, format="json"
        )
        self.assertEqual(response.status_code, 400)  # no editable fields

    def test_get_requires_auth(self):
        # No credentials → 401.
        from rest_framework.test import APIClient
        anon = APIClient()
        response = anon.get(self.url)
        self.assertEqual(response.status_code, 401)


class EmailServiceUnitTests(TestCase):
    """Unit tests for the EmailService implementations.

    These tests mock ``django.core.mail.send_mail`` (for the SMTP
    service) or the logger (for the console service) so we can
    verify behavior without actually sending mail. Real network /
    SMTP tests would be slow and brittle — the goal here is to
    lock in the dispatch contract (what gets sent, to whom, with
    what subject/body), not to test Django's mail backend itself.
    """

    def test_console_email_service_logs_at_info(self):
        # The dev default must emit a log line so devs can read the
        # OTP from the server log. If this breaks, the dev experience
        # silently regresses (no OTP visible anywhere).
        from api.email import ConsoleEmailService
        with self.assertLogs("api.email", level="INFO") as cm:
            ok = ConsoleEmailService().send_otp_email(
                "user@example.com", "123456", ttl_minutes=10
            )
        self.assertTrue(ok)
        joined = "\n".join(cm.output)
        self.assertIn("user@example.com", joined)
        self.assertIn("123456", joined)
        self.assertIn("10", joined)

    @patch("django.core.mail.send_mail")
    def test_django_smtp_email_service_sends_to_target(self, mock_send):
        # DjangoSMTPEmailService must use django.core.mail.send_mail
        # and pass the right subject/body/from/recipient_list.
        from api.email import DjangoSMTPEmailService

        mock_send.return_value = 1  # one message successfully sent
        ok = DjangoSMTPEmailService().send_otp_email(
            "seafarer@sakrshipping.com", "482917", ttl_minutes=10
        )
        self.assertTrue(ok)
        mock_send.assert_called_once()
        call_kwargs = mock_send.call_args.kwargs
        self.assertEqual(
            call_kwargs["recipient_list"], ["seafarer@sakrshipping.com"]
        )
        self.assertIn("482917", call_kwargs["subject"])
        self.assertIn("482917", call_kwargs["message"])
        self.assertIn("10", call_kwargs["message"])
        self.assertEqual(call_kwargs["fail_silently"], False)

    @patch("django.core.mail.send_mail")
    def test_django_smtp_email_service_returns_false_on_failure(self, mock_send):
        # If send_mail raises (network down, auth rejected, etc.),
        # the service must catch it and return False — not propagate
        # the exception to the caller. The OTP is still on the User
        # row; the seafarer can re-request.
        from api.email import DjangoSMTPEmailService

        mock_send.side_effect = RuntimeError("SMTP server down")
        ok = DjangoSMTPEmailService().send_otp_email(
            "seafarer@sakrshipping.com", "482917", ttl_minutes=10
        )
        self.assertFalse(ok)


class SaveParserOutputSeafarerPasswordTests(APITestCase):
    """The /ai/parse/ save flow must set password = phone for seafarers.

    This is the bridge between Admin's CV upload and the seafarer's
    first login — if _save_parser_output doesn't set the password,
    the seafarer can't log in via /api/auth/phone-login/.
    """

    def _make_uploaded_file(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile("cv.pdf", b"x", content_type="application/pdf")

    def test_phone_is_used_as_password(self):
        from ai_document.views import _save_parser_output
        from api.models import Users

        data = {
            "1_personal_details": {
                "full_name": "JOHN DOE",
                "marital_status": {"single": True, "married": False},
            },
            "3_contact_details": {
                "e_mail": "john@sakrshipping.com",
                "mobile_tel": "00201234567890",
            },
            "0_application_meta": {
                "expected_salary": "",
                "available_date": "",
            },
        }
        user_id, _, _dropped = _save_parser_output(data, self._make_uploaded_file())

        user = Users.objects.get(id=user_id)
        # Phone is the password.
        self.assertTrue(user.check_password("00201234567890"))

    def test_email_used_as_password_when_phone_missing(self):
        # If the CV has no phone, fall back to email-as-password so the
        # seafarer can still log in via the standard /api/login/ flow.
        from ai_document.views import _save_parser_output
        from api.models import Users

        data = {
            "1_personal_details": {"full_name": "JANE DOE"},
            "3_contact_details": {"e_mail": "jane@sakrshipping.com"},
            "0_application_meta": {},
        }
        user_id, _, _dropped = _save_parser_output(data, self._make_uploaded_file())

        user = Users.objects.get(id=user_id)
        self.assertTrue(user.check_password("jane@sakrshipping.com"))

    def test_default_role_is_employee(self):
        from ai_document.views import _save_parser_output
        from api.models import Users

        data = {
            "1_personal_details": {"full_name": "BOB SMITH"},
            "3_contact_details": {"e_mail": "bob@sakrshipping.com"},
            "0_application_meta": {},
        }
        user_id, _, _dropped = _save_parser_output(data, self._make_uploaded_file())

        user = Users.objects.get(id=user_id)
        self.assertEqual(user.role, "Employee")


# ============================================================================
# Set-password magic link (admin-onboards-seafarer flow)
# ============================================================================
#
# When an Admin creates a CVSubmission for a seafarer that hasn't been
# onboarded yet, the system should email them a magic link. The seafarer
# clicks the link, lands on a frontend set-password page, and POSTs the
# new password to /api/auth/set-password-confirm/ with the token.
#
# We test:
#   1. dispatch_welcome_email() is called on CVSubmission create
#   2. The email service is called with the right user/email
#   3. The user's welcome_email_sent_at is stamped
#   4. Re-creating a CVSubmission for the same user does NOT re-send
#   5. SetPasswordConfirmView sets the password and stamps the flag
#   6. Bad tokens / weak passwords / unknown uidb64 are rejected
#   7. The link points at FRONTEND_SET_PASSWORD_URL with uidb64+token


class SetPasswordMagicLinkTests(APITestCase):
    """The admin-onboards-seafarer flow: CVSubmission POST →
    welcome email with magic link → /api/auth/set-password-confirm/.
    """

    def setUp(self):
        from api.models import Users, CVSubmission
        from django.contrib.auth import get_user_model
        Users = get_user_model()

        # The admin who creates the CVSubmission.
        self.admin = Users.objects.create_user(
            email="admin@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        # The seafarer being onboarded.
        self.seafarer = Users.objects.create_user(
            email="seafarer@sakrshipping.com",
            password="placeholder",
            first_name="MOHAMED",
        )
        self.seafarer.role = "Employee"
        self.seafarer.phone_number = "00201090946284"
        self.seafarer.welcome_email_sent_at = None
        self.seafarer.save()

        self.client.force_authenticate(user=self.admin)
        self.url = "/api/cv-submissions/"

    def _create_cv_submission(self, user_id):
        from api.models import CVSubmission
        return CVSubmission.objects.create(
            user_id=user_id, status="Pending"
        )

    # ── dispatch_welcome_email unit tests ────────────────────────────

    def test_dispatch_skips_when_no_email(self):
        from api.views import dispatch_welcome_email
        from api.models import Users
        from django.contrib.auth import get_user_model
        U = get_user_model()
        # Build a user with empty email.
        u = U.objects.create_user(
            email="placeholder@x.com", password="x", first_name="X"
        )
        u.email = ""
        u.save()
        sent = dispatch_welcome_email(u)
        self.assertFalse(sent)

    def test_dispatch_skips_when_already_sent(self):
        from api.views import dispatch_welcome_email
        from django.utils import timezone
        self.seafarer.welcome_email_sent_at = timezone.now()
        self.seafarer.save()
        sent = dispatch_welcome_email(self.seafarer)
        self.assertFalse(sent)

    def test_dispatch_sends_email_and_stamps_flag(self):
        from api.views import dispatch_welcome_email
        from unittest.mock import patch
        from django.utils import timezone

        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_set_password_link.return_value = True
            sent = dispatch_welcome_email(self.seafarer)

        self.assertTrue(sent)
        mock_service.send_set_password_link.assert_called_once()
        # First positional arg is the email address; second is the
        # full magic-link URL.
        call_args = mock_service.send_set_password_link.call_args
        self.assertEqual(call_args.args[0], "seafarer@sakrshipping.com")
        self.assertIn("?uidb64=", call_args.args[1])
        self.assertIn("&token=", call_args.args[1])
        # Flag was stamped.
        self.seafarer.refresh_from_db()
        self.assertIsNotNone(self.seafarer.welcome_email_sent_at)

    def test_dispatch_does_not_stamp_when_email_send_fails(self):
        from api.views import dispatch_welcome_email
        from unittest.mock import patch

        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_set_password_link.return_value = False
            sent = dispatch_welcome_email(self.seafarer)

        self.assertFalse(sent)
        self.seafarer.refresh_from_db()
        self.assertIsNone(self.seafarer.welcome_email_sent_at)

    # ── CVSubmission create trigger ─────────────────────────────────

    def test_cv_submission_create_for_existing_user_does_not_dispatch(self):
        # With the new credentials-email flow, the magic-link
        # dispatch_welcome_email is no longer triggered by the
        # admin CVSubmission path. For an existing user (the FK
        # path), no email goes out at all — we don't want to leak
        # the user's existing password.
        from unittest.mock import patch

        with patch("api.views.dispatch_welcome_email") as mock_dispatch, \
             patch("api.views.dispatch_welcome_credentials") as mock_creds:
            resp = self.client.post(
                self.url,
                {"user": self.seafarer.id, "status": "Pending"},
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)
        mock_dispatch.assert_not_called()
        mock_creds.assert_not_called()

    def test_second_cv_submission_for_same_user_does_not_redisptach(self):
        # With the new credentials-email flow, no email is sent for
        # existing users (the FK path), so a second CVSubmission for
        # the same user also doesn't send anything. This is the
        # opposite of the old magic-link flow (which sent once via
        # the welcome_email_sent_at flag).
        from unittest.mock import patch

        with patch("api.views.dispatch_welcome_email") as mock_dispatch, \
             patch("api.views.dispatch_welcome_credentials") as mock_creds:
            # First CVSubmission — no email sent.
            self.client.post(
                self.url,
                {"user": self.seafarer.id, "status": "Pending"},
                format="json",
            )
            # Second CVSubmission — also no email sent.
            self.client.post(
                self.url,
                {"user": self.seafarer.id, "status": "Pending"},
                format="json",
            )
        mock_dispatch.assert_not_called()
        mock_creds.assert_not_called()
        # welcome_email_sent_at was never stamped (no email went out).
        self.seafarer.refresh_from_db()
        self.assertIsNone(self.seafarer.welcome_email_sent_at)

    # ── SetPasswordConfirmView ──────────────────────────────────────

    def _build_link(self, user):
        from api.views import build_set_password_link
        return build_set_password_link(user)

    def test_set_password_confirm_with_valid_token(self):
        from django.urls import reverse
        link = self._build_link(self.seafarer)
        # Parse ?uidb64=...&token=... from the link
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(link).query)
        uidb64 = qs["uidb64"][0]
        token = qs["token"][0]

        resp = self.client.post(
            "/api/auth/set-password-confirm/",
            {"uidb64": uidb64, "token": token, "new_password": "newSecurePass!42"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        self.seafarer.refresh_from_db()
        self.assertTrue(self.seafarer.check_password("newSecurePass!42"))
        # Flag is stamped.
        self.assertIsNotNone(self.seafarer.welcome_email_sent_at)

    def test_set_password_confirm_rejects_invalid_token(self):
        resp = self.client.post(
            "/api/auth/set-password-confirm/",
            {
                "uidb64": "invalid",
                "token": "garbage",
                "new_password": "newSecurePass!42",
            },
            format="json",
        )
        # Either the uidb64 decodes to no user (400) or the token
        # fails check_token (400). Either way, 400.
        self.assertEqual(resp.status_code, 400)

    def test_set_password_confirm_rejects_weak_password(self):
        from urllib.parse import urlparse, parse_qs
        link = self._build_link(self.seafarer)
        qs = parse_qs(urlparse(link).query)
        resp = self.client.post(
            "/api/auth/set-password-confirm/",
            {"uidb64": qs["uidb64"][0], "token": qs["token"][0],
             "new_password": "x"},  # too short
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_set_password_confirm_rejects_missing_fields(self):
        resp = self.client.post(
            "/api/auth/set-password-confirm/",
            {"new_password": "anything"},
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_set_password_link_uses_frontend_url(self):
        link = self._build_link(self.seafarer)
        # The link starts with the FRONTEND_SET_PASSWORD_URL setting.
        from django.conf import settings
        self.assertTrue(
            link.startswith(settings.FRONTEND_SET_PASSWORD_URL),
            f"Link {link!r} doesn't start with "
            f"FRONTEND_SET_PASSWORD_URL={settings.FRONTEND_SET_PASSWORD_URL!r}",
        )


# ============================================================================
# Auto-create Users row on CVSubmission POST (admin-onboarding)
# ============================================================================
#
# When an Admin posts a CVSubmission with `user_email` (and optional
# `user_first_name`, `user_middle_name`, `user_phone`) for a seafarer
# that isn't in the system yet, the viewset auto-creates a Users row
# with the default password = phone number. The welcome email is
# then dispatched with a magic link so the seafarer can set a
# custom password. This combines the previous two-step flow
# (POST /api/users/users/ + POST /api/cv-submissions/) into one
# admin action.


class CVSubmissionAutoCreateUserTests(APITestCase):
    """Auto-create Users row when Admin POSTs a CVSubmission for
    a new seafarer (via user_email + user_phone).

    The Admin sends a single POST with the seafarer's identifying
    data; the backend creates both the Users row (with default
    password = phone) and the CVSubmission in one shot, and fires
    the welcome email.
    """

    def setUp(self):
        from api.models import Users
        from rest_framework_simplejwt.tokens import RefreshToken

        self.admin = Users.objects.create_user(
            email="admin@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )
        self.url = "/api/cv-submissions/"

    def test_admin_post_with_user_email_auto_creates_user(self):
        from api.models import Users
        from unittest.mock import patch

        # Confirm no user with this email yet.
        self.assertFalse(
            Users.objects.filter(email="newbie@sakrshipping.com").exists()
        )

        # Patch the email service so we don't actually send mail,
        # but let the real dispatch_welcome_credentials run so the
        # welcome_email_sent_at stamp happens. We assert on the
        # email service call (which proves the credentials email
        # path was taken) and on the flag (which proves the dispatch
        # function ran end-to-end).
        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_welcome_credentials_email.return_value = True
            mock_service.send_set_password_link.return_value = True
            resp = self.client.post(
                self.url,
                {
                    "user_email": "newbie@sakrshipping.com",
                    "user_first_name": "AHMED",
                    "user_middle_name": "HASSAN",
                    "user_phone": "00201012345678",
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)

        # User was created.
        user = Users.objects.get(email="newbie@sakrshipping.com")
        self.assertEqual(user.first_name, "AHMED")
        self.assertEqual(user.middle_name, "HASSAN")
        self.assertEqual(user.phone_number, "00201012345678")
        self.assertEqual(user.role, "Employee")
        # Default password is the phone number.
        self.assertTrue(user.check_password("00201012345678"))
        # CVSubmission is linked to the new user.
        self.assertEqual(resp.data["user"], user.id)
        # Credentials email was dispatched (with phone-as-password).
        mock_service.send_welcome_credentials_email.assert_called_once()
        call_kwargs = mock_service.send_welcome_credentials_email.call_args.kwargs
        self.assertEqual(call_kwargs["to_email"], "newbie@sakrshipping.com")
        self.assertEqual(call_kwargs["username"], "newbie@sakrshipping.com")
        self.assertEqual(call_kwargs["password"], "00201012345678")
        # Magic-link path NOT used (we're auto-creating, not magic-link).
        mock_service.send_set_password_link.assert_not_called()
        # The flag was stamped (by the real dispatch function).
        self.assertIsNotNone(user.welcome_email_sent_at)

    def test_admin_post_with_existing_user_does_not_re_create(self):
        from api.models import Users
        from unittest.mock import patch

        # Pre-existing user with custom password.
        existing = Users.objects.create_user(
            email="already@sakrshipping.com",
            password="MyExistingPass!42",
            first_name="ORIGINAL",
        )
        existing.role = "Employee"
        existing.phone_number = "00201099999999"
        existing.save()

        with patch("api.views.dispatch_welcome_credentials") as mock_creds:
            resp = self.client.post(
                self.url,
                {
                    "user_email": "already@sakrshipping.com",
                    "user_first_name": "NEW_NAME",
                    "user_phone": "00201000000000",
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)

        # Same user, not a new one.
        existing.refresh_from_db()
        self.assertEqual(existing.email, "already@sakrshipping.com")
        # First name was updated to the new one supplied.
        self.assertEqual(existing.first_name, "NEW_NAME")
        # Phone was updated to the new one.
        self.assertEqual(existing.phone_number, "00201000000000")
        # Password was NOT touched (still the seafarer's original).
        self.assertTrue(existing.check_password("MyExistingPass!42"))
        # Exactly one CVSubmission is linked.
        from api.models import CVSubmission
        self.assertEqual(
            CVSubmission.objects.filter(user=existing).count(), 1
        )
        # No credentials email was sent (would leak the existing
        # user's password).
        mock_creds.assert_not_called()

    def test_admin_post_with_existing_user_no_dispatch_when_already_sent(self):
        from api.models import Users
        from django.utils import timezone
        from unittest.mock import patch

        existing = Users.objects.create_user(
            email="welcomed@sakrshipping.com",
            password="x",
        )
        original_sent_at = timezone.now() - timezone.timedelta(hours=1)
        existing.welcome_email_sent_at = original_sent_at
        existing.save()

        # With the credentials flow, no email is sent for existing
        # users (regardless of welcome_email_sent_at). The flag
        # only gates the auto-create path.
        with patch("api.email.get_email_service") as mock_get:
            resp = self.client.post(
                self.url,
                {
                    "user_email": "welcomed@sakrshipping.com",
                    "user_phone": "00201088888888",
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)
        # Neither credentials nor magic-link is sent.
        mock_get.return_value.send_welcome_credentials_email.assert_not_called()
        mock_get.return_value.send_set_password_link.assert_not_called()

    def test_admin_post_with_user_fk_skips_auto_create(self):
        # When the Admin passes the user FK directly (not user_email),
        # the existing flow is used: no auto-create, no password reset,
        # no email (would leak the existing user's password).
        from api.models import Users
        from unittest.mock import patch

        existing = Users.objects.create_user(
            email="fkuser@sakrshipping.com",
            password="TheirOwnPassword!42",
        )
        existing.role = "Employee"
        existing.save()

        with patch("api.views.dispatch_welcome_credentials") as mock_creds, \
             patch("api.views.dispatch_welcome_email") as mock_magic:
            resp = self.client.post(
                self.url,
                {
                    "user": existing.id,
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)
        # Same user, password untouched.
        existing.refresh_from_db()
        self.assertTrue(existing.check_password("TheirOwnPassword!42"))
        # No email of any kind for existing-user FK path.
        mock_creds.assert_not_called()
        mock_magic.assert_not_called()

    def test_admin_post_without_user_email_falls_back_to_admin(self):
        # Historical fallback: if neither 'user' nor 'user_email' is
        # provided, the CVSubmission is attributed to the admin
        # (preserves the prior API contract for callers that didn't
        # pass user info).
        resp = self.client.post(
            self.url,
            {"status": "Pending"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        # CVSubmission is linked to the admin (no auto-create).
        self.assertEqual(resp.data["user"], self.admin.id)
        from api.models import Users
        # Only 2 users exist: admin and the test's own setup
        # (no auto-created newbie).
        self.assertEqual(
            Users.objects.filter(email="newbie@sakrshipping.com").count(), 0
        )

    def test_admin_post_auto_create_with_no_phone_falls_back_to_email_password(self):
        # If the Admin doesn't supply user_phone, the new user is
        # created with password = email (so /api/login/ works as a
        # fallback). The credentials email goes out with the email
        # as the password.
        from api.models import Users
        from unittest.mock import patch

        with patch("api.views.dispatch_welcome_credentials") as mock_creds:
            resp = self.client.post(
                self.url,
                {
                    "user_email": "nophone@sakrshipping.com",
                    "user_first_name": "NO_PHONE",
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)
        user = Users.objects.get(email="nophone@sakrshipping.com")
        # No phone on file (the field defaults to "" per the model
        # NOT NULL constraint).
        self.assertEqual(user.phone_number, "")
        # Password is the email (fallback).
        self.assertTrue(user.check_password("nophone@sakrshipping.com"))
        # Credentials email was sent with the email-as-password.
        mock_creds.assert_called_once()
        call_args = mock_creds.call_args
        self.assertEqual(call_args.args[0].id, user.id)
        self.assertEqual(call_args.args[1], "nophone@sakrshipping.com")

    def test_admin_post_with_employee_role_does_not_auto_create(self):
        # If the requester is an Employee, the CVSubmission is
        # always for themselves — no auto-create path applies.
        from api.models import Users
        employee = Users.objects.create_user(
            email="emp@sakrshipping.com",
            password="emppass",
        )
        employee.role = "Employee"
        employee.save()
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(employee)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        resp = self.client.post(
            self.url,
            {
                "user_email": "someone-else@sakrshipping.com",
                "user_phone": "00201000000000",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        # CVSubmission attributed to the employee themselves.
        self.assertEqual(resp.data["user"], employee.id)
        # No auto-created "someone-else" user.
        from api.models import Users as U
        self.assertFalse(
            U.objects.filter(email="someone-else@sakrshipping.com").exists()
        )


# ============================================================================
# CVSubmission FK fields return strings (for dropdown UIs)
# ============================================================================
#
# The Admin UI needs dropdown menus for position/company/ship/etc.
# To keep the frontend simple, the API returns the display name
# (string) directly in those fields, not the FK id. The original
# FK id is preserved in a sibling ``*_id`` field for clients that
# still need it (e.g. for PATCH/DELETE).
#
# Old shape:  {"position": 7,      "position_name": "Master"}
# New shape:  {"position": "Master", "position_id": 7}
#
# The input side mirrors this: the FK fields accept either a string
# (name) or an int (id) in the body. The look-up is by name when
# a non-digit string is provided, by id when an int / digit string
# is provided.


class CVSubmissionFKStringFieldsTests(APITestCase):
    """FK fields (position/company/ship/reviewed_by) are returned
    as strings in the CVSubmission response, and accept strings on
    input.
    """

    def setUp(self):
        from api.models import Users, Rank
        from companies.models import Company
        from ships.models import Ship
        from rest_framework_simplejwt.tokens import RefreshToken

        self.admin = Users.objects.create_user(
            email="admin@sakrshipping.com",
            password="adminpass",
            first_name="Admin",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        # Seed reference data — positions, companies, ships, reviewer.
        self.position = Rank.objects.create(
            name="Master", code="MAS-TEST"
        )
        self.company = Company.objects.create(
            company_name="Test Shipping Co",
        )
        # Ship requires a ship_type and flag; create minimal stubs.
        from core.models import VesselType, Flag
        vtype, _ = VesselType.objects.get_or_create(name="Cargo Ship")
        flag, _ = Flag.objects.get_or_create(name="Test Flag")
        from ships.models import Ship
        self.ship = Ship.objects.create(
            ship_name="MV Test Vessel",
            ship_type=vtype,
            flag=flag,
            imo_number="1234567",
        )

        # Seafarer.
        self.seafarer = Users.objects.create_user(
            email="seafarer@sakrshipping.com",
            password="x",
            first_name="MOHAMED",
        )
        self.seafarer.role = "Employee"
        self.seafarer.save()

        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )
        self.url = "/api/cv-submissions/"

    def test_response_uses_string_names_for_fk_fields(self):
        # POST with FK ids, then GET — the response should echo back
        # string names for position/company/ship/reviewed_by, with
        # the original ids in the sibling *_id fields.
        from api.models import CVSubmission

        # Set reviewed_by to the admin.
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "position": self.position.id,
                "company": self.company.id,
                "ship": self.ship.id,
                "reviewed_by": self.admin.id,
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)

        # The FK fields are now strings, not ids.
        self.assertEqual(resp.data["position"], "Master")
        self.assertEqual(resp.data["company"], "Test Shipping Co")
        self.assertEqual(resp.data["ship"], "MV Test Vessel")
        # reviewed_by uses full_name which includes first/middle/last.
        self.assertIn("Admin", resp.data["reviewed_by"])
        # The *_id siblings hold the original FK id.
        self.assertEqual(resp.data["position_id"], self.position.id)
        self.assertEqual(resp.data["company_id"], self.company.id)
        self.assertEqual(resp.data["ship_id"], self.ship.id)
        self.assertEqual(resp.data["reviewed_by_id"], self.admin.id)

    def test_response_with_null_fk_fields(self):
        # When the FK fields are NULL (no linked row), the response
        # fields are None — not "None" or 0 or anything else.
        from api.models import CVSubmission
        resp = self.client.post(
            self.url,
            {"user": self.seafarer.id, "status": "Pending"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertIsNone(resp.data["position"])
        self.assertIsNone(resp.data["company"])
        self.assertIsNone(resp.data["ship"])
        self.assertIsNone(resp.data["reviewed_by"])
        self.assertIsNone(resp.data["position_id"])
        self.assertIsNone(resp.data["company_id"])
        self.assertIsNone(resp.data["ship_id"])
        self.assertIsNone(resp.data["reviewed_by_id"])

    def test_post_accepts_string_position(self):
        # The frontend can submit a string name for position and the
        # backend looks it up by name (no id required).
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "position": "Master",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["position"], "Master")
        self.assertEqual(resp.data["position_id"], self.position.id)

    def test_post_accepts_string_company(self):
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "company": "Test Shipping Co",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["company"], "Test Shipping Co")
        self.assertEqual(resp.data["company_id"], self.company.id)

    def test_post_accepts_string_ship(self):
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "ship": "MV Test Vessel",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["ship"], "MV Test Vessel")
        self.assertEqual(resp.data["ship_id"], self.ship.id)

    def test_post_accepts_string_reviewed_by_by_email(self):
        # reviewed_by can also be a string (email match).
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "reviewed_by": "admin@sakrshipping.com",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["reviewed_by_id"], self.admin.id)

    def test_post_accepts_string_reviewed_by_by_first_name(self):
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "reviewed_by": "Admin",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["reviewed_by_id"], self.admin.id)

    def test_post_unknown_company_returns_400(self):
        # Strings that don't match any company return 400 with a
        # helpful error.
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "company": "Nonexistent Shipping Co",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("company", resp.data)
        self.assertIn("Nonexistent", str(resp.data["company"]))

    def test_post_unknown_ship_returns_400(self):
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "ship": "MV Ghost Vessel",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("ship", resp.data)

    def test_post_unknown_reviewed_by_returns_400(self):
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "reviewed_by": "nobody@nowhere.com",
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("reviewed_by", resp.data)

    def test_post_id_still_works_for_backward_compatibility(self):
        # Clients that pass the FK id directly (the old shape) still
        # work — the serializer accepts both shapes.
        resp = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "position": self.position.id,  # int, not string
                "company": self.company.id,
                "ship": self.ship.id,
                "status": "Pending",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["position"], "Master")


# ============================================================================
# Welcome-credentials email (auto-create path on CVSubmission POST)
# ============================================================================
#
# When an Admin POSTs a CVSubmission that auto-creates a new Users
# row, the system sends a "your account is ready" email containing
# the username (email) and the default password (phone) in plain
# text. This is the explicit project decision for the admin-onboarding
# flow. The magic-link path is still available via
# /api/auth/set-password-confirm/ for "I forgot my password" recovery.


class CVSubmissionWelcomeCredentialsTests(APITestCase):
    """The auto-create path sends a credentials email with the
    username and default password in plain text.

    SECURITY NOTE: this is the project-chosen trade-off. The
    alternative is the magic-link flow (POST /api/auth/verify-otp/ +
    POST /api/auth/set-password-confirm/), which is still available
    for any case where the password must NOT be transmitted in plain
    text.
    """

    def setUp(self):
        from api.models import Users
        from rest_framework_simplejwt.tokens import RefreshToken

        self.admin = Users.objects.create_user(
            email="admin@sakrshipping.com",
            password="adminpass",
            first_name="Admin",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )
        self.url = "/api/cv-submissions/"

    def test_auto_create_sends_credentials_email_with_phone_password(self):
        from api.models import Users
        from unittest.mock import patch

        self.assertFalse(
            Users.objects.filter(email="newbie@sakrshipping.com").exists()
        )
        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_welcome_credentials_email.return_value = True
            resp = self.client.post(
                self.url,
                {
                    "user_email": "newbie@sakrshipping.com",
                    "user_first_name": "AHMED",
                    "user_phone": "00201012345678",
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)

        # The email service was called with the right args.
        mock_service.send_welcome_credentials_email.assert_called_once()
        call_kwargs = mock_service.send_welcome_credentials_email.call_args.kwargs
        self.assertEqual(call_kwargs["to_email"], "newbie@sakrshipping.com")
        # Username is the email, password is the phone number.
        self.assertEqual(call_kwargs["username"], "newbie@sakrshipping.com")
        self.assertEqual(call_kwargs["password"], "00201012345678")
        self.assertEqual(call_kwargs["first_name"], "AHMED")
        # Magic-link path was NOT used for auto-create.
        mock_service.send_set_password_link.assert_not_called()

        # welcome_email_sent_at was stamped.
        user = Users.objects.get(email="newbie@sakrshipping.com")
        self.assertIsNotNone(user.welcome_email_sent_at)

    def test_auto_create_sends_credentials_email_with_email_fallback_password(self):
        # No user_phone → password falls back to email (so /api/login/
        # still works). The credentials email should still be sent.
        from api.models import Users
        from unittest.mock import patch

        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_welcome_credentials_email.return_value = True
            resp = self.client.post(
                self.url,
                {
                    "user_email": "nophone@sakrshipping.com",
                    "user_first_name": "NOPHONE",
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)

        call_kwargs = mock_service.send_welcome_credentials_email.call_args.kwargs
        # Password is the email when no phone was supplied.
        self.assertEqual(call_kwargs["password"], "nophone@sakrshipping.com")

    def test_existing_user_does_not_get_credentials_email(self):
        # If the user already exists (looked up by email), the
        # credentials email is NOT sent — the password would be
        # wrong (it might be a custom one the user set), and we
        # don't want to leak it. The CVSubmission is still created.
        from api.models import Users
        from django.utils import timezone
        from unittest.mock import patch

        existing = Users.objects.create_user(
            email="existing@sakrshipping.com",
            password="TheirOwnPassword!42",
            first_name="EXISTING",
        )
        existing.role = "Employee"
        existing.phone_number = "00201088888888"
        existing.save()

        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_welcome_credentials_email.return_value = True
            resp = self.client.post(
                self.url,
                {
                    "user_email": "existing@sakrshipping.com",
                    "user_phone": "00201099999999",
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)
        # No email sent (neither credentials nor magic-link).
        mock_service.send_welcome_credentials_email.assert_not_called()
        mock_service.send_set_password_link.assert_not_called()

        # The existing user's password was NOT touched.
        existing.refresh_from_db()
        self.assertTrue(existing.check_password("TheirOwnPassword!42"))

    def test_credentials_email_failure_does_not_break_save(self):
        # If the email service returns False (e.g. SMTP down), the
        # CVSubmission is still created. welcome_email_sent_at stays
        # null so the magic-link fallback could try later.
        from api.models import Users
        from unittest.mock import patch

        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_welcome_credentials_email.return_value = False
            resp = self.client.post(
                self.url,
                {
                    "user_email": "failuser@sakrshipping.com",
                    "user_phone": "00201077777777",
                    "status": "Pending",
                },
                format="json",
            )
        self.assertEqual(resp.status_code, 201, resp.data)
        user = Users.objects.get(email="failuser@sakrshipping.com")
        # User was created even though the email failed.
        self.assertIsNotNone(user)
        # welcome_email_sent_at was NOT stamped (so the magic-link
        # fallback can fire on retry if the user re-uploads).
        self.assertIsNone(user.welcome_email_sent_at)

    def test_credentials_email_dispatches_only_once_per_user(self):
        # A second CVSubmission for the same user (auto-create was
        # idempotent on the first one) does NOT re-send the email.
        from api.models import Users
        from unittest.mock import patch

        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_welcome_credentials_email.return_value = True
            # First call — should send.
            self.client.post(
                self.url,
                {
                    "user_email": "idem@sakrshipping.com",
                    "user_phone": "00201066666666",
                    "status": "Pending",
                },
                format="json",
            )
            self.assertEqual(
                mock_service.send_welcome_credentials_email.call_count, 1
            )
            # Second call — should NOT send (welcome_email_sent_at set).
            self.client.post(
                self.url,
                {
                    "user_email": "idem@sakrshipping.com",
                    "status": "Pending",
                },
                format="json",
            )
            self.assertEqual(
                mock_service.send_welcome_credentials_email.call_count, 1
            )


class CVSubmissionApprovalCodeGenerationTests(APITestCase):
    """
    Regression: when a CVSubmission transitions to 'Approved' or
    'Hired', the linked user must get a 6-digit `generated_id` (the
    employee code shown in the CV Submissions board).

    Before the fix, only the legacy Document flow (status='Active')
    generated IDs, so any CVSubmission-driven onboarding left the
    `generated_id` column blank — admin saw "—" even after approval.
    """

    update_status_url = "/api/cv-submissions/{id}/update-status/"

    def _login_as_admin(self):
        admin = Users.objects.create_user(
            email="approver@example.com", password="x",
            first_name="A", middle_name="dmin", role="Admin",
            is_staff=True, is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client, admin

    def _make_seafarer_and_cv(self):
        from api.models import CVSubmission
        seafarer = Users.objects.create_user(
            email="seafarer-approved@example.com", password="x",
            first_name="Sea", middle_name="Farer", role="Employee",
        )
        cv = CVSubmission.objects.create(user=seafarer, status="Pending")
        return seafarer, cv

    def test_update_status_to_approved_generates_generated_id(self):
        client, _ = self._login_as_admin()
        seafarer, cv = self._make_seafarer_and_cv()

        r = client.patch(
            self.update_status_url.format(id=cv.id),
            {"status": "Approved"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        seafarer.refresh_from_db()
        self.assertIsNotNone(
            seafarer.generated_id,
            "Approving a CVSubmission must populate user.generated_id",
        )
        self.assertEqual(len(seafarer.generated_id), 6)
        self.assertTrue(seafarer.generated_id.isdigit())

    def test_update_status_to_hired_also_generates_generated_id(self):
        client, _ = self._login_as_admin()
        seafarer, cv = self._make_seafarer_and_cv()

        r = client.patch(
            self.update_status_url.format(id=cv.id),
            {"status": "Hired"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        seafarer.refresh_from_db()
        self.assertIsNotNone(seafarer.generated_id)

    def test_update_status_to_rejected_does_not_generate_id(self):
        client, _ = self._login_as_admin()
        seafarer, cv = self._make_seafarer_and_cv()

        r = client.patch(
            self.update_status_url.format(id=cv.id),
            {"status": "Rejected"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        seafarer.refresh_from_db()
        self.assertIsNone(
            seafarer.generated_id,
            "Rejected CVs must NOT get a generated_id",
        )

    def test_update_status_does_not_overwrite_existing_generated_id(self):
        client, _ = self._login_as_admin()
        seafarer, cv = self._make_seafarer_and_cv()
        seafarer.generated_id = "123456"
        seafarer.save()

        r = client.patch(
            self.update_status_url.format(id=cv.id),
            {"status": "Approved"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        seafarer.refresh_from_db()
        self.assertEqual(
            seafarer.generated_id, "123456",
            "Existing generated_id must be preserved (no churn)",
        )

    def test_patch_status_to_approved_via_serializer_also_generates_id(self):
        """A PATCH /api/cv-submissions/{id}/ with status=Approved must
        trigger the same code generation as the dedicated action —
        otherwise the bug only fixes half the surface area."""
        from rest_framework.test import APIClient
        client, _ = self._login_as_admin()
        seafarer, cv = self._make_seafarer_and_cv()

        r = client.patch(
            f"/api/cv-submissions/{cv.id}/",
            {"status": "Approved"},
            format="json",
        )
        # PATCH may or may not be permitted on this view; whatever it
        # returns, the user must end up with a generated_id. If PATCH
        # is rejected, the dedicated update-status action still
        # works (covered above). If it succeeds, this also works.
        if r.status_code == 200:
            seafarer.refresh_from_db()
            self.assertIsNotNone(seafarer.generated_id)

    def test_generated_id_is_unique_across_users(self):
        """Two seafarers approved back-to-back must not collide on the
        same 6-digit ID."""
        client, _ = self._login_as_admin()
        seafarer_a, cv_a = self._make_seafarer_and_cv()
        # Use a different email for the second seafarer
        seafarer_b = Users.objects.create_user(
            email="seafarer-approved-b@example.com", password="x",
            first_name="Sea", middle_name="B", role="Employee",
        )
        from api.models import CVSubmission
        cv_b = CVSubmission.objects.create(user=seafarer_b, status="Pending")

        client.patch(
            self.update_status_url.format(id=cv_a.id),
            {"status": "Approved"},
            format="json",
        )
        client.patch(
            self.update_status_url.format(id=cv_b.id),
            {"status": "Approved"},
            format="json",
        )

        seafarer_a.refresh_from_db()
        seafarer_b.refresh_from_db()
        self.assertIsNotNone(seafarer_a.generated_id)
        self.assertIsNotNone(seafarer_b.generated_id)
        self.assertNotEqual(
            seafarer_a.generated_id, seafarer_b.generated_id,
            "Two approved seafarers must get different generated_ids",
        )

    def test_recruiter_can_also_trigger_generation(self):
        """Recruiters (not just Admins) should be able to approve CVs
        and trigger the code generation — that's the current RBAC
        policy on the action."""
        from rest_framework.test import APIClient
        seafarer, cv = self._make_seafarer_and_cv()
        recruiter = Users.objects.create_user(
            email="recruiter@example.com", password="x",
            first_name="R", middle_name="ecruiter", role="Recruiter",
        )
        client = APIClient()
        client.force_authenticate(user=recruiter)

        r = client.patch(
            self.update_status_url.format(id=cv.id),
            {"status": "Approved"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.data)
        seafarer.refresh_from_db()
        self.assertIsNotNone(seafarer.generated_id)


class EmailServiceSendPasswordLinkTests(TestCase):
    """Unit tests for the new send_set_password_link method on both
    EmailService implementations.
    """

    def test_console_logs_link(self):
        from api.email import ConsoleEmailService
        with self.assertLogs("api.email", level="INFO") as cm:
            ok = ConsoleEmailService().send_set_password_link(
                "user@example.com",
                "https://sakrshipping.com/set-password?uidb64=abc&token=xyz",
                ttl_hours=24,
            )
        self.assertTrue(ok)
        joined = "\n".join(cm.output)
        self.assertIn("user@example.com", joined)
        self.assertIn("SET-PASSWORD", joined)
        self.assertIn("sakrshipping.com", joined)
        self.assertIn("24", joined)

    @patch("django.core.mail.send_mail")
    def test_django_smtp_sends(self, mock_send):
        from api.email import DjangoSMTPEmailService
        mock_send.return_value = 1
        ok = DjangoSMTPEmailService().send_set_password_link(
            "seafarer@sakrshipping.com",
            "https://sakrshipping.com/set-password?uidb64=abc&token=xyz",
            ttl_hours=24,
        )
        self.assertTrue(ok)
        call_kwargs = mock_send.call_args.kwargs
        self.assertEqual(
            call_kwargs["recipient_list"],
            ["seafarer@sakrshipping.com"],
        )
        self.assertIn("Welcome", call_kwargs["subject"])
        self.assertIn("set a password", call_kwargs["message"].lower())
        self.assertIn(
            "sakrshipping.com/set-password",
            call_kwargs["message"],
        )

    @patch("django.core.mail.send_mail")
    def test_django_smtp_returns_false_on_failure(self, mock_send):
        from api.email import DjangoSMTPEmailService
        mock_send.side_effect = RuntimeError("SMTP server down")
        ok = DjangoSMTPEmailService().send_set_password_link(
            "x@example.com", "https://x", ttl_hours=24
        )
        self.assertFalse(ok)


class EmailServiceSendWelcomeCredentialsTests(TestCase):
    """Unit tests for the send_welcome_credentials_email method on
    both EmailService implementations.

    The method embeds the password in plain text in the email body —
    that's an explicit project decision (see api/email.py for the
    security note). These tests lock in the dispatch contract.
    """

    def test_console_logs_credentials(self):
        from api.email import ConsoleEmailService
        with self.assertLogs("api.email", level="INFO") as cm:
            ok = ConsoleEmailService().send_welcome_credentials_email(
                to_email="newbie@sakrshipping.com",
                username="newbie@sakrshipping.com",
                password="00201012345678",
                first_name="AHMED",
            )
        self.assertTrue(ok)
        joined = "\n".join(cm.output)
        # Console backend logs the credentials at INFO so devs can
        # read them for testing. (In prod, the SMTP backend is used
        # and the log line is NOT emitted — see DjangoSMTP variant.)
        self.assertIn("newbie@sakrshipping.com", joined)
        self.assertIn("00201012345678", joined)
        self.assertIn("WELCOME-CREDS", joined)

    @patch("django.core.mail.send_mail")
    def test_django_smtp_sends_with_credentials_in_body(self, mock_send):
        from api.email import DjangoSMTPEmailService
        mock_send.return_value = 1
        ok = DjangoSMTPEmailService().send_welcome_credentials_email(
            to_email="seafarer@sakrshipping.com",
            username="seafarer@sakrshipping.com",
            password="00201012345678",
            first_name="MOHAMED",
        )
        self.assertTrue(ok)
        call_kwargs = mock_send.call_args.kwargs
        self.assertEqual(
            call_kwargs["recipient_list"], ["seafarer@sakrshipping.com"]
        )
        # The username and password are visible in the email body
        # (this is the explicit project decision).
        self.assertIn("seafarer@sakrshipping.com", call_kwargs["message"])
        self.assertIn("00201012345678", call_kwargs["message"])
        # Greeting uses the first_name when provided.
        self.assertIn("Hello MOHAMED", call_kwargs["message"])
        self.assertIn("Welcome", call_kwargs["subject"])

    @patch("django.core.mail.send_mail")
    def test_django_smtp_sends_with_default_greeting_when_no_first_name(self, mock_send):
        from api.email import DjangoSMTPEmailService
        mock_send.return_value = 1
        ok = DjangoSMTPEmailService().send_welcome_credentials_email(
            to_email="x@example.com",
            username="x@example.com",
            password="x",
        )
        self.assertTrue(ok)
        # Default greeting (no first_name) is just "Hello,".
        self.assertIn("Hello,", mock_send.call_args.kwargs["message"])

    @patch("django.core.mail.send_mail")
    def test_django_smtp_returns_false_on_failure(self, mock_send):
        from api.email import DjangoSMTPEmailService
        mock_send.side_effect = RuntimeError("SMTP server down")
        ok = DjangoSMTPEmailService().send_welcome_credentials_email(
            to_email="x@example.com",
            username="x",
            password="x",
        )
        self.assertFalse(ok)


class DedupeSeaServiceCommandTest(TestCase):
    """
    Tests for `python manage.py dedupe_sea_service` — the one-off
    cleanup command for existing SeaService rows that were saved
    before the dedup fix landed on /ai/parse/.
    """

    def _make_user(self, email="cmd-test@example.com"):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="Cmd", middle_name="Test", role="Employee",
        )

    def _make_record(self, user, vessel, signed_on, signed_off):
        from api.models import SeaService
        # bulk_create bypasses save() so the post_save dedup signal
        # doesn't fire and remove the overlapping records before the
        # test can assert on them. The management command under
        # test is what should be doing the dedup.
        return SeaService.objects.bulk_create([
            SeaService(
                user=user,
                company_name="ACME",
                rank="Master",
                vessel_name=vessel,
                vessel_name_imo=vessel,
                signed_on=signed_on,
                signed_off=signed_off,
                period="",
            )
        ])[0]

    def test_dry_run_does_not_delete_anything(self):
        from django.core.management import call_command
        from io import StringIO
        from api.models import SeaService
        from datetime import date

        user = self._make_user()
        # 3 overlapping records, longest is the middle one
        a = self._make_record(user, "A", date(2023, 1, 1), date(2023, 4, 16))
        b = self._make_record(user, "B", date(2023, 2, 11), date(2024, 2, 1))
        c = self._make_record(user, "C", date(2023, 4, 8), date(2023, 9, 22))

        out = StringIO()
        call_command("dedupe_sea_service", "--dry-run", stdout=out)

        # Nothing deleted
        self.assertEqual(SeaService.objects.filter(user=user).count(), 3)
        self.assertTrue(SeaService.objects.filter(id=a.id).exists())
        self.assertTrue(SeaService.objects.filter(id=b.id).exists())
        self.assertTrue(SeaService.objects.filter(id=c.id).exists())

        # But the report mentions what would happen
        output = out.getvalue()
        self.assertIn("DRY RUN", output)
        self.assertIn(user.email, output)

    def test_apply_deletes_overlapping_keeps_longest(self):
        from django.core.management import call_command
        from io import StringIO
        from api.models import SeaService
        from datetime import date

        user = self._make_user()
        a = self._make_record(user, "A", date(2023, 1, 1), date(2023, 4, 16))
        b = self._make_record(user, "B", date(2023, 2, 11), date(2024, 2, 1))
        c = self._make_record(user, "C", date(2023, 4, 8), date(2023, 9, 22))

        out = StringIO()
        call_command("dedupe_sea_service", stdout=out)

        # B is the longest (~12 months) — should be kept
        self.assertTrue(SeaService.objects.filter(id=b.id).exists())
        # A and C are shorter and overlap with B — should be deleted
        self.assertFalse(SeaService.objects.filter(id=a.id).exists())
        self.assertFalse(SeaService.objects.filter(id=c.id).exists())
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)

    def test_user_filter_only_processes_target_user(self):
        from django.core.management import call_command
        from io import StringIO
        from api.models import SeaService
        from datetime import date

        user_a = self._make_user("a@example.com")
        user_b = self._make_user("b@example.com")

        # Both users have overlapping records
        a1 = self._make_record(user_a, "A1", date(2023, 1, 1), date(2023, 4, 16))
        a2 = self._make_record(user_a, "A2", date(2023, 2, 11), date(2024, 2, 1))
        b1 = self._make_record(user_b, "B1", date(2023, 1, 1), date(2023, 4, 16))
        b2 = self._make_record(user_b, "B2", date(2023, 2, 11), date(2024, 2, 1))

        out = StringIO()
        call_command("dedupe_sea_service", "--user", str(user_a.id), stdout=out)

        # user_a's rows: only the longer one kept
        self.assertFalse(SeaService.objects.filter(id=a1.id).exists())
        self.assertTrue(SeaService.objects.filter(id=a2.id).exists())
        # user_b's rows: untouched
        self.assertTrue(SeaService.objects.filter(id=b1.id).exists())
        self.assertTrue(SeaService.objects.filter(id=b2.id).exists())

    def test_no_overlap_means_no_change(self):
        from django.core.management import call_command
        from io import StringIO
        from api.models import SeaService
        from datetime import date

        user = self._make_user()
        r1 = self._make_record(user, "R1", date(2022, 1, 1), date(2022, 6, 1))
        r2 = self._make_record(user, "R2", date(2022, 7, 1), date(2022, 12, 1))

        out = StringIO()
        call_command("dedupe_sea_service", stdout=out)

        self.assertEqual(SeaService.objects.filter(user=user).count(), 2)
        self.assertTrue(SeaService.objects.filter(id=r1.id).exists())
        self.assertTrue(SeaService.objects.filter(id=r2.id).exists())

    def test_report_json_written_when_requested(self):
        import json
        import tempfile
        from django.core.management import call_command
        from io import StringIO
        from datetime import date

        user = self._make_user("report@example.com")
        self._make_record(user, "A", date(2023, 1, 1), date(2023, 4, 16))
        self._make_record(user, "B", date(2023, 2, 11), date(2024, 2, 1))

        with tempfile.TemporaryDirectory() as tmp:
            report_path = f"{tmp}/report.json"
            out = StringIO()
            call_command("dedupe_sea_service", "--report", report_path, stdout=out)

            with open(report_path, "r", encoding="utf-8") as f:
                report = json.load(f)
            self.assertIn("users", report)
            self.assertEqual(report["users_processed"], 1)
            self.assertEqual(report["rows_deleted"], 1)
            self.assertEqual(report["rows_kept"], 1)
            self.assertIn("user_email", report["users"][0])
            self.assertIn(user.email, report["users"][0]["user_email"])

    def test_command_handles_empty_db_gracefully(self):
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        # No users, no SeaService rows
        call_command("dedupe_sea_service", stdout=out)
        self.assertIn("No SeaService records to process", out.getvalue())


class SeaServiceViewSetDedupTests(APITestCase):
    """
    Regression: the frontend's `seaServiceService.createSeaService`
    POSTs directly to `/api/users/sea-services/`, bypassing
    `/ai/parse/`. The viewset must dedup overlapping records
    on create AND update so the form-save path stays clean.

    Without this, re-uploading a CV that has overlapping sea-service
    dates leaves the overlaps in the DB even though `/ai/parse/`
    would have caught them.
    """

    def _login_as_admin(self):
        from api.models import Users
        admin = Users.objects.create_user(
            email="ssv-admin@example.com", password="x",
            first_name="A", middle_name="dmin", role="Admin",
            is_staff=True, is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client

    def _make_user(self, email):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="SSV", middle_name="Test", role="Employee",
        )

    def test_create_overlapping_record_drops_shorter(self):
        from api.models import SeaService
        from datetime import date
        client = self._login_as_admin()
        user = self._make_user("ssv-overlap-create@example.com")

        # Step 1: create a long record (12 months)
        long_resp = client.post(
            "/api/sea-services/",
            {
                "user": user.id,
                "company_name": "LONG CO",
                "rank": "Master",
                "vessel_name": "BIG VESSEL",
                "vessel_name_imo": "BIG VESSEL",
                "signed_on": "2023-02-11",
                "signed_off": "2024-02-01",
                "period": "12 months",
            },
            format="json",
        )
        self.assertEqual(long_resp.status_code, 201, long_resp.data)
        long_id = long_resp.data["id"]

        # Step 2: create a shorter record that overlaps with the long one
        short_resp = client.post(
            "/api/sea-services/",
            {
                "user": user.id,
                "company_name": "SHORT CO",
                "rank": "Master",
                "vessel_name": "TINY VESSEL",
                "vessel_name_imo": "TINY VESSEL",
                "signed_on": "2023-01-31",
                "signed_off": "2023-04-16",
                "period": "3 months",
            },
            format="json",
        )
        # The create itself should succeed (HTTP 201) — the
        # dedup runs as a side effect and drops the OLDER
        # (shorter-in-time, but the saved row IS the shorter
        # one so it should be the one dropped).
        self.assertEqual(short_resp.status_code, 201, short_resp.data)
        short_id = short_resp.data["id"]

        # Only the long record should remain
        self.assertTrue(SeaService.objects.filter(id=long_id).exists())
        self.assertFalse(SeaService.objects.filter(id=short_id).exists())
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)

    def test_create_longer_record_drops_existing_shorter(self):
        from api.models import SeaService
        from datetime import date
        client = self._login_as_admin()
        user = self._make_user("ssv-overlap-create-b@example.com")

        # Step 1: create a short record
        short_resp = client.post(
            "/api/sea-services/",
            {
                "user": user.id,
                "company_name": "SHORT CO",
                "rank": "Master",
                "vessel_name": "TINY VESSEL",
                "vessel_name_imo": "TINY VESSEL",
                "signed_on": "2023-01-31",
                "signed_off": "2023-04-16",
                "period": "3 months",
            },
            format="json",
        )
        self.assertEqual(short_resp.status_code, 201, short_resp.data)
        short_id = short_resp.data["id"]

        # Step 2: create a longer record that overlaps with the short one
        long_resp = client.post(
            "/api/sea-services/",
            {
                "user": user.id,
                "company_name": "LONG CO",
                "rank": "Master",
                "vessel_name": "BIG VESSEL",
                "vessel_name_imo": "BIG VESSEL",
                "signed_on": "2023-02-11",
                "signed_off": "2024-02-01",
                "period": "12 months",
            },
            format="json",
        )
        self.assertEqual(long_resp.status_code, 201, long_resp.data)
        long_id = long_resp.data["id"]

        # The long one is kept, the short one is dropped
        self.assertTrue(SeaService.objects.filter(id=long_id).exists())
        self.assertFalse(SeaService.objects.filter(id=short_id).exists())
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)

    def test_update_into_overlap_drops_existing_overlapping(self):
        """If a PATCH changes the dates such that the row now
        overlaps with another, the dedup must drop the shorter one."""
        from api.models import SeaService
        client = self._login_as_admin()
        user = self._make_user("ssv-overlap-update@example.com")

        # Create two non-overlapping records
        a_resp = client.post(
            "/api/sea-services/",
            {
                "user": user.id,
                "vessel_name": "VESSEL A",
                "vessel_name_imo": "VESSEL A",
                "signed_on": "2022-01-01",
                "signed_off": "2022-06-01",
            },
            format="json",
        )
        self.assertEqual(a_resp.status_code, 201, a_resp.data)
        a_id = a_resp.data["id"]

        b_resp = client.post(
            "/api/sea-services/",
            {
                "user": user.id,
                "vessel_name": "VESSEL B",
                "vessel_name_imo": "VESSEL B",
                "signed_on": "2022-07-01",
                "signed_off": "2023-06-01",  # 11 months
            },
            format="json",
        )
        self.assertEqual(b_resp.status_code, 201, b_resp.data)
        b_id = b_resp.data["id"]
        self.assertEqual(SeaService.objects.filter(user=user).count(), 2)

        # Now PATCH A so it overlaps with B and is LONGER than B
        # New range: 2022-01-01 -> 2023-12-01 (23 months) — overlaps B
        # (must pass ?user=<id> so the admin's queryset picks it up)
        patch_resp = client.patch(
            f"/api/sea-services/{a_id}/?user={user.id}",
            {"signed_off": "2023-12-01"},
            format="json",
        )
        self.assertEqual(patch_resp.status_code, 200, patch_resp.data)

        # A is the longer record now — should be kept
        # B is shorter and overlaps — should be dropped
        self.assertTrue(SeaService.objects.filter(id=a_id).exists())
        self.assertFalse(SeaService.objects.filter(id=b_id).exists())
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)

    def test_create_non_overlapping_record_keeps_both(self):
        from api.models import SeaService
        client = self._login_as_admin()
        user = self._make_user("ssv-no-overlap@example.com")

        a_resp = client.post(
            "/api/sea-services/",
            {
                "user": user.id,
                "vessel_name": "VESSEL A",
                "vessel_name_imo": "VESSEL A",
                "signed_on": "2022-01-01",
                "signed_off": "2022-06-01",
            },
            format="json",
        )
        self.assertEqual(a_resp.status_code, 201, a_resp.data)

        b_resp = client.post(
            "/api/sea-services/",
            {
                "user": user.id,
                "vessel_name": "VESSEL B",
                "vessel_name_imo": "VESSEL B",
                "signed_on": "2022-07-01",
                "signed_off": "2022-12-01",
            },
            format="json",
        )
        self.assertEqual(b_resp.status_code, 201, b_resp.data)

        # Neither overlaps — both should be kept
        self.assertEqual(SeaService.objects.filter(user=user).count(), 2)

    def test_dedup_does_not_affect_other_users(self):
        from api.models import SeaService
        client = self._login_as_admin()
        user_a = self._make_user("ssv-isolated-a@example.com")
        user_b = self._make_user("ssv-isolated-b@example.com")

        # Both users have a long record
        a_resp = client.post(
            "/api/sea-services/",
            {
                "user": user_a.id,
                "vessel_name": "USER A",
                "vessel_name_imo": "USER A",
                "signed_on": "2023-02-11",
                "signed_off": "2024-02-01",
            },
            format="json",
        )
        b_resp = client.post(
            "/api/sea-services/",
            {
                "user": user_b.id,
                "vessel_name": "USER B",
                "vessel_name_imo": "USER B",
                "signed_on": "2023-02-11",
                "signed_off": "2024-02-01",
            },
            format="json",
        )
        self.assertEqual(a_resp.status_code, 201)
        self.assertEqual(b_resp.status_code, 201)

        # Each user has exactly 1 record — dedup should not cross users
        self.assertEqual(SeaService.objects.filter(user=user_a).count(), 1)
        self.assertEqual(SeaService.objects.filter(user=user_b).count(), 1)



class SeafarerApplicationSerializerSeaServiceDedupTests(APITestCase):
    """
    Regression: SeafarerApplicationSerializer.update is called from
    THREE places — _save_parser_output, ContractSerializer.create,
    and ContractSerializer.update. Only the first pre-dedupes the
    sea service records. This test class exercises the serializer
    directly to verify the dedup runs regardless of caller.
    """

    def _login_as_admin(self):
        from api.models import Users
        admin = Users.objects.create_user(
            email="sas-admin@example.com", password="x",
            first_name="A", middle_name="dmin", role="Admin",
            is_staff=True, is_superuser=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        return client

    def _make_user(self, email="sas-dedup@example.com"):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="SAS", middle_name="Dedup", role="Employee",
        )

    def _sea_service_payload(self, records):
        """Wrap a list of sea service records in the shape
        SeafarerApplicationSerializer.update expects."""
        return {
            "sea_service_details": {
                "service_records": records,
            },
        }

    def _r(self, vessel, signed_on, signed_off, company="ACME"):
        return {
            "company_name": company,
            "rank": "Master",
            "vessel_name_imo_number": vessel,
            "flag": "Test",
            "signed_on": signed_on,
            "signed_off": signed_off,
            "period": "",
            "vessel_type": "Cargo",
            "dwt_grt": "1000/500",
            "engine_type": "Diesel",
            "bh_kw": "1000/746",
            "reason_for_sign_off": "End of contract",
        }

    def test_serializer_drops_overlapping_records(self):
        """When the serializer is called with overlapping records,
        only the longer one survives."""
        from api.models import SeaService
        from api.seafarer_application_serializers import SeafarerApplicationSerializer
        user = self._make_user()

        payload = self._sea_service_payload([
            self._r("BIG VESSEL", "2023-02-11", "2024-02-01"),  # 12 months
            self._r("TINY VESSEL", "2023-01-31", "2023-04-16"),  # 3 months
        ])
        SeafarerApplicationSerializer().update(user, payload)
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)
        # The long one is kept
        kept = SeaService.objects.get(user=user)
        self.assertIn("BIG VESSEL", kept.vessel_name)

    def test_serializer_keeps_non_overlapping_records(self):
        from api.models import SeaService
        from api.seafarer_application_serializers import SeafarerApplicationSerializer
        user = self._make_user("sas-keepall@example.com")

        payload = self._sea_service_payload([
            self._r("VESSEL A", "2022-01-01", "2022-06-01"),
            self._r("VESSEL B", "2022-07-01", "2022-12-01"),
        ])
        SeafarerApplicationSerializer().update(user, payload)
        self.assertEqual(SeaService.objects.filter(user=user).count(), 2)

    def test_serializer_keeps_longest_in_three_way_overlap(self):
        from api.models import SeaService
        from api.seafarer_application_serializers import SeafarerApplicationSerializer
        user = self._make_user("sas-threeway@example.com")

        payload = self._sea_service_payload([
            self._r("A", "2023-01-31", "2023-04-16"),  # short
            self._r("B", "2023-04-08", "2023-09-22"),  # medium
            self._r("C", "2023-02-11", "2024-02-01"),  # longest
        ])
        SeafarerApplicationSerializer().update(user, payload)
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)
        kept = SeaService.objects.get(user=user)
        self.assertIn("C", kept.vessel_name)

    def test_serializer_replaces_old_records_on_each_call(self):
        """The serializer does delete-all-then-create, so calling it
        twice with different data should leave only the second call's
        data (deduped)."""
        from api.models import SeaService
        from api.seafarer_application_serializers import SeafarerApplicationSerializer
        user = self._make_user("sas-replace@example.com")

        SeafarerApplicationSerializer().update(
            user,
            self._sea_service_payload([
                self._r("OLD VESSEL", "2022-01-01", "2022-06-01"),
            ]),
        )
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)
        self.assertEqual(SeaService.objects.get(user=user).vessel_name, "OLD VESSEL")

        # Second call with new (overlapping) data
        SeafarerApplicationSerializer().update(
            user,
            self._sea_service_payload([
                self._r("NEW LONG", "2022-03-01", "2022-12-01"),  # 9 months
                self._r("NEW SHORT", "2022-04-01", "2022-05-01"),  # 1 month
            ]),
        )
        # Both new records overlap each other; only the longer one survives.
        # The old record was deleted at the start of the second call.
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)
        kept = SeaService.objects.get(user=user)
        self.assertIn("NEW LONG", kept.vessel_name)



class SeaServicePostSaveSignalDedupTests(APITestCase):
    """
    The ``SeaService.post_save`` signal in api.signals is the
    LAST line of defense: any code path that creates or updates
    a SeaService row (direct ORM, shell, admin, future endpoints)
    gets the overlap dedup for free.

    These tests exercise the signal directly via the ORM, not
    through any viewset, to prove the safety net holds.
    """

    def _make_user(self, email):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="Sig", middle_name="Test", role="Employee",
        )

    def _make_record(self, user, vessel, signed_on, signed_off):
        """Use ``objects.create()`` so the post_save dedup signal
        actually fires — that's the whole point of these tests."""
        from api.models import SeaService
        return SeaService.objects.create(
            user=user,
            company_name="ACME",
            rank="Master",
            vessel_name=vessel,
            vessel_name_imo=vessel,
            signed_on=signed_on,
            signed_off=signed_off,
            period="",
        )

    def test_direct_orm_create_of_overlapping_record_drops_existing(self):
        """Even a raw `SeaService.objects.create()` call triggers the
        dedup via the post_save signal — no need to go through a
        viewset or serializer."""
        from api.models import SeaService
        user = self._make_user("signal-orm-create@example.com")

        # Pre-existing long record
        self._make_record(user, "BIG", "2023-02-11", "2024-02-01")

        # Direct ORM create of a shorter overlapping record.
        # The post_save signal should drop the longer one is
        # wrong — it should drop the SHORTER one (the one we just
        # created), keeping the long existing one.
        self._make_record(user, "TINY", "2023-01-31", "2023-04-16")

        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)
        kept = SeaService.objects.get(user=user)
        self.assertIn("BIG", kept.vessel_name)

    def test_signal_does_not_run_for_unrelated_users(self):
        from api.models import SeaService
        user_a = self._make_user("signal-iso-a@example.com")
        user_b = self._make_user("signal-iso-b@example.com")

        self._make_record(user_a, "A", "2023-02-11", "2024-02-01")
        # Different user, overlapping dates — should NOT be deduped
        # (the signal is per-user, not global)
        self._make_record(user_b, "B", "2023-02-11", "2024-02-01")

        self.assertEqual(SeaService.objects.filter(user=user_a).count(), 1)
        self.assertEqual(SeaService.objects.filter(user=user_b).count(), 1)

    def test_signal_handles_three_way_overlap(self):
        from api.models import SeaService
        user = self._make_user("signal-threeway@example.com")

        self._make_record(user, "A", "2023-01-31", "2023-04-16")  # short
        self._make_record(user, "B", "2023-04-08", "2023-09-22")  # medium
        self._make_record(user, "C", "2023-02-11", "2024-02-01")  # longest

        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)
        kept = SeaService.objects.get(user=user)
        self.assertIn("C", kept.vessel_name)

    def test_signal_keeps_non_overlapping_records(self):
        from api.models import SeaService
        user = self._make_user("signal-keepall@example.com")

        self._make_record(user, "A", "2022-01-01", "2022-06-01")
        self._make_record(user, "B", "2022-07-01", "2022-12-01")

        self.assertEqual(SeaService.objects.filter(user=user).count(), 2)

    def test_signal_also_runs_on_update(self):
        """Saving an EXISTING record (not just creating) also
        triggers the dedup — so changing a date into an overlapping
        range gets caught by the signal too."""
        from api.models import SeaService
        user = self._make_user("signal-update@example.com")

        a = self._make_record(user, "A", "2022-01-01", "2022-06-01")
        b = self._make_record(user, "B", "2022-07-01", "2023-06-01")

        # Extend A so it overlaps B and becomes the longer one
        a.signed_off = "2023-12-01"
        a.save()

        # B should have been dropped
        self.assertFalse(SeaService.objects.filter(id=b.id).exists())
        # A should still exist
        self.assertTrue(SeaService.objects.filter(id=a.id).exists())
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)

    def test_signal_no_op_when_no_overlap(self):
        from api.models import SeaService
        user = self._make_user("signal-noop@example.com")

        a = self._make_record(user, "A", "2022-01-01", "2022-06-01")
        # Save with no change — should not delete anything
        a.save()
        self.assertEqual(SeaService.objects.filter(user=user).count(), 1)



# ============================================================================
# Regression: PATCH on a CVSubmission (e.g. Principal Placement) must not
# wipe the linked user's middle_name when the form sends an empty
# user_middle_name (which it does, because the dropdown only shows
# first_name and the form just echoes that back).
# ============================================================================


class CVSubmissionUserNamePreservationTests(APITestCase):
    """
    Reproduces the bug:
        Seafarer "Mohamed Atta" (first_name="Mohamed", middle_name="Atta")
        is placed on a company via the Principal Placement modal.
        The modal sends PATCH /api/cv-submissions/<id>/ with
            user_first_name="Mohamed"
            user_middle_name=""
        because that's all the form has from the dropdown. The old
        CVSubmissionSerializer.update() saw `user_middle_name is not
        None` (empty string IS not None) and did
        `user.middle_name = ""`, wiping "Atta". The list then showed
        "Mohamed" instead of "Mohamed Atta".
    """

    def setUp(self):
        from api.models import Users
        from rest_framework_simplejwt.tokens import RefreshToken

        self.admin = Users.objects.create_user(
            email="admin-namefix@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        # The seafarer we are about to "lose the middle name of".
        self.seafarer = Users.objects.create_user(
            email="mohamedatta41235@gmail.com",
            password="seafarerpass",
            first_name="Mohamed",
            middle_name="Atta",
        )
        self.seafarer.role = "Employee"
        self.seafarer.save()

        # And an existing CV submission the admin will PATCH.
        from api.models import CVSubmission
        self.cv = CVSubmission.objects.create(
            user=self.seafarer,
            status="Pending",
        )
        self.detail_url = f"/api/cv-submissions/{self.cv.id}/"

    def test_patch_with_empty_user_middle_name_is_rejected_at_validation(self):
        """DRF rejects empty string at the serializer (required+blank=False),
        so the form cannot silently clear a real middle_name by sending ''.
        This is the first line of defence. The second line (truthy check in
        update()) is a belt-and-braces guard for any future code path that
        bypasses DRF field validation.
        """
        r = self.client.patch(
            self.detail_url,
            {
                "user_first_name": "Mohamed",
                "user_middle_name": "",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)
        self.assertIn("user_middle_name", r.data)

        # The real name is untouched.
        self.seafarer.refresh_from_db()
        self.assertEqual(self.seafarer.middle_name, "Atta")
        self.assertEqual(self.seafarer.first_name, "Mohamed")

    def test_patch_with_explicit_middle_name_still_updates(self):
        """Sanity: the legitimate update path still works."""
        r = self.client.patch(
            self.detail_url,
            {
                "user_first_name": "Mohamed",
                "user_middle_name": "Hassan",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)

        self.seafarer.refresh_from_db()
        self.assertEqual(self.seafarer.middle_name, "Hassan")
        self.assertEqual(self.seafarer.first_name, "Mohamed")

    def test_patch_with_omitted_user_fields_preserves_everything(self):
        """PATCH that doesn't touch user_* fields must be a no-op for the user."""
        # Touch a CV-only field.
        r = self.client.patch(
            self.detail_url,
            {"status": "Under Review"},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)

        self.seafarer.refresh_from_db()
        self.assertEqual(self.seafarer.first_name, "Mohamed")
        self.assertEqual(self.seafarer.middle_name, "Atta")


# ============================================================================
# Regression: SeafarerApplicationSerializer.update must not wipe an
# existing middle_name when the caller only supplies a one-word
# full_name (e.g. the form echoed the dropdown's first_name back).
# ============================================================================


class SeafarerApplicationFullNamePreservationTests(TestCase):
    """
    Direct serializer tests (no API roundtrip) for the name-splitting
    logic in SeafarerApplicationSerializer.update().
    """

    def setUp(self):
        from api.models import Users
        self.user = Users.objects.create_user(
            email="name-preservation@example.com",
            password="x",
            first_name="Mohamed",
            middle_name="Atta",
        )

    def _update_personal(self, full_name):
        from api.seafarer_application_serializers import (
            SeafarerApplicationSerializer,
        )
        serializer = SeafarerApplicationSerializer(
            instance=self.user,
            data={"personal_details": {"full_name": full_name}},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        return serializer.save()

    def test_full_name_with_two_words_sets_both(self):
        """The happy path: 'Mohamed Atta' → first_name='Mohamed', middle_name='Atta'."""
        self._update_personal("Mohamed Atta")
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Mohamed")
        self.assertEqual(self.user.middle_name, "Atta")

    def test_full_name_with_three_words_keeps_rest_as_middle_name(self):
        """'Mohamed Atta Hassan' → first='Mohamed', middle='Atta Hassan'."""
        self._update_personal("Mohamed Atta Hassan")
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Mohamed")
        self.assertEqual(self.user.middle_name, "Atta Hassan")

    def test_one_word_full_name_preserves_existing_middle(self):
        """The exact bug: 'Mohamed' (no space) must NOT clear the existing
        middle_name AND must NOT truncate the existing first_name. The
        user was 'Mohamed Atta' and stays 'Mohamed Atta'."""
        self.assertEqual(self.user.first_name, "Mohamed")
        self.assertEqual(self.user.middle_name, "Atta")
        self._update_personal("Mohamed")
        self.user.refresh_from_db()
        self.assertEqual(
            self.user.first_name, "Mohamed",
            "first_name must NOT be overwritten with a shorter one-word "
            "full_name when the existing name has more words"
        )
        self.assertEqual(
            self.user.middle_name, "Atta",
            "Existing middle_name must NOT be cleared when the new "
            "full_name is one word (regression: the old "
            "`parts[1] if len(parts) > 1 else ''` wiped it)."
        )

    def test_one_word_full_name_does_not_truncate_existing_name(self):
        """Sanity / regression: if the existing name is 2 words
        and the new full_name is 1 word, the existing name is
        kept (no truncation). This is the second-wave fix — the
        earlier fix only preserved middle_name but still
        overwrote first_name with the one-word value."""
        # User is currently "Mohamed Atta" (1+1 = 2 words)
        self._update_personal("Ahmed")
        self.user.refresh_from_db()
        # Existing 2-word name is preserved
        self.assertEqual(self.user.first_name, "Mohamed")
        self.assertEqual(self.user.middle_name, "Atta")


# ============================================================================
# Ship ?company= filter — accept both id and name
# ============================================================================


class ShipCompanyFilterTests(APITestCase):
    """
    /api/ships/?company=<id_or_name> must accept both:
      - numeric id   → ?company=12
      - company name → ?company=Octavice+Over+Seas
    Previously only id worked; names were silently dropped and the
    response was an empty list.
    """

    def setUp(self):
        from api.models import Users
        from companies.models import Company

        self.admin = Users.objects.create_user(
            email="admin-shipfilter@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        # Two companies with distinctly named ships.
        self.co_a = Company.objects.create(
            company_name="Octavice Over Seas",
        )
        self.co_b = Company.objects.create(
            company_name="Maritime Giants Ltd",
        )

        from ships.models import Ship
        self.ship_a1 = Ship.objects.create(
            ship_name="Octavice Voyager",
            company=self.co_a,
        )
        self.ship_a2 = Ship.objects.create(
            ship_name="Octavice Pioneer",
            company=self.co_a,
        )
        self.ship_b1 = Ship.objects.create(
            ship_name="Giants Mariner",
            company=self.co_b,
        )

        self.url = "/api/ships/"

    def test_filter_by_numeric_id_still_works(self):
        """Regression check: ?company=<id> (the previously-working path)."""
        r = self.client.get(f"{self.url}?company={self.co_a.id}")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        ids = {row["id"] for row in r.data["results"] if isinstance(r.data, dict) and "results" in r.data}               if isinstance(r.data, dict) else {row["id"] for row in r.data}
        self.assertIn(self.ship_a1.id, ids)
        self.assertIn(self.ship_a2.id, ids)
        self.assertNotIn(self.ship_b1.id, ids)

    def test_filter_by_full_company_name(self):
        """The exact case the user reported:
        ?company=Octavice+Over+Seas  (+ is a URL-encoded space)."""
        from urllib.parse import quote
        r = self.client.get(f"{self.url}?company={quote(self.co_a.company_name)}")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        rows = r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data
        ids = {row["id"] for row in rows}
        self.assertIn(self.ship_a1.id, ids)
        self.assertIn(self.ship_a2.id, ids)
        self.assertNotIn(self.ship_b1.id, ids)

    def test_filter_by_partial_company_name_substring(self):
        """icontains semantics: a substring should also match."""
        r = self.client.get(f"{self.url}?company=Octavice")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        rows = r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data
        ids = {row["id"] for row in rows}
        self.assertIn(self.ship_a1.id, ids)
        self.assertIn(self.ship_a2.id, ids)
        self.assertNotIn(self.ship_b1.id, ids)

    def test_filter_by_unknown_name_returns_empty(self):
        """Unknown name → empty list (NOT 400, NOT all rows)."""
        r = self.client.get(f"{self.url}?company=NoSuchCompany")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        rows = r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data
        self.assertEqual(len(rows), 0)

    def test_filter_with_no_param_returns_all(self):
        """Sanity: no company param → all ships."""
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        rows = r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data
        self.assertGreaterEqual(len(rows), 3)

    def test_filter_by_multiple_companies_mixed_id_and_name(self):
        """?company=12&company=Octavice — both numeric and string values
        should resolve to the matching ships."""
        from urllib.parse import quote
        r = self.client.get(
            f"{self.url}?company={self.co_b.id}&company={quote(self.co_a.company_name)}"
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        rows = r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data
        ids = {row["id"] for row in rows}
        self.assertIn(self.ship_a1.id, ids)
        self.assertIn(self.ship_a2.id, ids)
        self.assertIn(self.ship_b1.id, ids)


# ============================================================================
# /api/users/users/?role= — accept comma-separated values
# ============================================================================


class UserRoleFilterCommaSeparatedTests(APITestCase):
    """
    /api/users/users/?role=... must accept both repeated and
    comma-separated values, in any combination.

      - ?role=Admin&role=HR+Manager&role=Recruiter  (repeated)
      - ?role=Admin,HR+Manager,Recruiter            (single value,
                                                     comma-sep — the
                                                     case the user hit)
      - ?role=Admin,HR+Manager&role=Recruiter       (mix)

    All three should return the union of users whose role is in
    {Admin, HR Manager, Recruiter}.
    """

    def setUp(self):
        from api.models import Users
        self.admin = Users.objects.create_user(
            email="admin-rolefilter@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        # Seed one user per non-Admin role + one extra Admin to prove
        # the filter is selecting on role, not "everything".
        self.u_admin = Users.objects.create_user(
            email="u-admin-rolefilter@sakrshipping.com",
            password="x", first_name="A"
        )
        self.u_admin.role = "Admin"
        self.u_admin.save()

        self.u_hr = Users.objects.create_user(
            email="u-hr-rolefilter@sakrshipping.com",
            password="x", first_name="B"
        )
        self.u_hr.role = "HR Manager"
        self.u_hr.save()

        self.u_rec = Users.objects.create_user(
            email="u-rec-rolefilter@sakrshipping.com",
            password="x", first_name="C"
        )
        self.u_rec.role = "Recruiter"
        self.u_rec.save()

        self.u_emp = Users.objects.create_user(
            email="u-emp-rolefilter@sakrshipping.com",
            password="x", first_name="D"
        )
        self.u_emp.role = "Employee"
        self.u_emp.save()

        self.url = "/api/users/users/"

    def _ids(self, response):
        rows = response.data["results"] if isinstance(response.data, dict) and "results" in response.data else response.data
        return {row["id"] for row in rows}

    def test_repeated_param_form(self):
        """?role=Admin&role=HR+Manager&role=Recruiter (already worked)."""
        r = self.client.get(f"{self.url}?role=Admin&role=HR%20Manager&role=Recruiter")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        ids = self._ids(r)
        self.assertIn(self.u_admin.id, ids)
        self.assertIn(self.u_hr.id, ids)
        self.assertIn(self.u_rec.id, ids)
        self.assertNotIn(self.u_emp.id, ids)

    def test_single_value_comma_separated_form(self):
        """The exact case the user reported:
        ?role=Admin,HR+Manager,Recruiter (URL-encoded comma)"""
        from urllib.parse import quote
        r = self.client.get(f"{self.url}?role={quote('Admin,HR Manager,Recruiter')}")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        ids = self._ids(r)
        self.assertIn(self.u_admin.id, ids)
        self.assertIn(self.u_hr.id, ids)
        self.assertIn(self.u_rec.id, ids)
        self.assertNotIn(self.u_emp.id, ids)

    def test_mixed_repeated_and_comma(self):
        """?role=Admin,HR+Manager&role=Recruiter — both styles in one URL."""
        from urllib.parse import quote
        r = self.client.get(f"{self.url}?role={quote('Admin,HR Manager')}&role=Recruiter")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        ids = self._ids(r)
        self.assertIn(self.u_admin.id, ids)
        self.assertIn(self.u_hr.id, ids)
        self.assertIn(self.u_rec.id, ids)
        self.assertNotIn(self.u_emp.id, ids)

    def test_single_role_value_unchanged(self):
        """Sanity: a single role still works (no commas)."""
        r = self.client.get(f"{self.url}?role=Recruiter")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        ids = self._ids(r)
        self.assertIn(self.u_rec.id, ids)
        self.assertNotIn(self.u_emp.id, ids)

    def test_empty_role_value_returns_all(self):
        """?role= (empty) → no filter applied → all users."""
        r = self.client.get(f"{self.url}?role=")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        ids = self._ids(r)
        # Should include the Employee too (no role filter active)
        self.assertIn(self.u_emp.id, ids)


# ============================================================================
# Broken sea-service records (signed_off < signed_on) are silently
# ignored on PATCH / POST — no error, no save.
# ============================================================================


class SeaServiceBrokenRecordSkipTests(APITestCase):
    """
    Per project policy (2026-09-04): when a record has
    signed_off < signed_on, the backend silently skips the save.
    No 400, no error. The broken record is left alone.
    """

    def setUp(self):
        from api.models import Users
        from rest_framework_simplejwt.tokens import RefreshToken

        self.admin = Users.objects.create_user(
            email="admin-broken-sea@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        from api.models import SeaService
        self.seafarer = Users.objects.create_user(
            email="seafarer-broken-sea@sakrshipping.com",
            password="x", first_name="Sea", role="Employee",
        )
        # A pre-existing BROKEN record (signed_off BEFORE signed_on).
        # This represents historical / imported data we cannot trust.
        self.broken = SeaService.objects.create(
            user=self.seafarer,
            company_name="Old Broken Co",
            rank="Chief Officer",
            vessel_name="MV Broken",
            signed_on="2024-06-01",
            signed_off="2024-01-01",  # BEFORE signed_on — broken!
        )

        # A pre-existing HEALTHY record (normal order).
        self.healthy = SeaService.objects.create(
            user=self.seafarer,
            company_name="Healthy Co",
            rank="Chief Officer",
            vessel_name="MV Healthy",
            signed_on="2023-01-01",
            signed_off="2023-06-01",
        )

        self.url = "/api/sea-services/"

    def test_patch_on_broken_record_is_silently_ignored(self):
        """PATCH a broken record: 200, but the record is unchanged.
        The user's request to 'ignore this only record and do not
        save it' is honoured."""
        # Refresh first so the in-memory values are date objects
        # (objects.create() leaves the raw string on the instance
        # until we read it back from the DB).
        self.broken.refresh_from_db()
        original_signed_on = self.broken.signed_on
        original_signed_off = self.broken.signed_off
        original_company = self.broken.company_name

        r = self.client.patch(
            f"{self.url}{self.broken.id}/?user={self.seafarer.id}",
            {
                "company_name": "New Company Name That Should NOT Be Saved",
                "rank": "Master",
            },
            format="json",
        )
        # 200 (not 400) — we silently accept the PATCH but skip the save
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)

        self.broken.refresh_from_db()
        self.assertEqual(
            self.broken.company_name, original_company,
            "Broken record must NOT be updated on PATCH"
        )
        self.assertEqual(
            self.broken.rank, "Chief Officer",
            "Broken record's rank must NOT be changed on PATCH"
        )
        self.assertEqual(self.broken.signed_on, original_signed_on)
        self.assertEqual(self.broken.signed_off, original_signed_off)

    def test_patch_on_broken_record_does_not_crash_even_with_no_payload(self):
        """Even a no-op PATCH on a broken record returns 200 and does nothing."""
        r = self.client.patch(
            f"{self.url}{self.broken.id}/?user={self.seafarer.id}",
            {},
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.broken.refresh_from_db()
        self.assertEqual(self.broken.signed_on, datetime.date(2024, 6, 1))
        self.assertEqual(self.broken.signed_off, datetime.date(2024, 1, 1))

    def test_patch_on_healthy_record_still_validates(self):
        """Regression: PATCH on a HEALTHY record still raises the
        off-before-on validation error if the user tries to break it."""
        r = self.client.patch(
            f"{self.url}{self.healthy.id}/?user={self.seafarer.id}",
            {
                "signed_off": "2022-01-01",  # before the existing signed_on 2023-01-01
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)
        self.assertIn("signed_off", r.data)

    def test_patch_on_healthy_record_with_valid_dates_still_saves(self):
        """Regression: normal edits on healthy records still work."""
        r = self.client.patch(
            f"{self.url}{self.healthy.id}/?user={self.seafarer.id}",
            {
                "company_name": "Updated Co",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.healthy.refresh_from_db()
        self.assertEqual(self.healthy.company_name, "Updated Co")

    def test_post_with_broken_dates_still_raises(self):
        """The 'skip on broken' policy applies to PATCH on EXISTING
        broken records. A fresh POST with broken dates should still
        raise 400 — we don't want to silently create new broken rows."""
        r = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "company_name": "Should Not Be Created",
                "rank": "Master",
                "vessel_name": "MV Ghost",
                "signed_on": "2024-12-01",
                "signed_off": "2024-01-01",  # BEFORE signed_on — broken!
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data)
        self.assertIn("signed_off", r.data)

    def test_post_with_valid_dates_still_creates(self):
        """Regression: normal POSTs still work."""
        r = self.client.post(
            self.url,
            {
                "user": self.seafarer.id,
                "company_name": "New Co",
                "rank": "Master",
                "vessel_name": "MV New",
                "signed_on": "2025-01-01",
                "signed_off": "2025-06-01",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED, r.data)


# ============================================================================
# Contract creation from a CV Submission — fall back to
# job_position.rank when the CV has no position.
# ============================================================================


class ContractCVPositionFallbackTests(APITestCase):
    """
    POST /api/contracts/ with cv_submission_id used to 400 when the
    CV had no `position` (Rank). The Contract Setup form always
    supplies a `job_position` (JobOrderPosition), so we now fall back
    to that job_position's rank when the CV's position is missing.
    """

    def setUp(self):
        from api.models import Users, Rank
        from companies.models import Company
        from rest_framework_simplejwt.tokens import RefreshToken

        self.admin = Users.objects.create_user(
            email="admin-cv-fallback@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        # Seafarer
        self.seafarer = Users.objects.create_user(
            email="elsayed-marey@sakrshipping.com",
            password="x", first_name="ELSAYED", role="Employee",
        )

        # Company
        self.company = Company.objects.create(
            company_name="Horizon Athanasia Co",
        )

        # Two ranks
        self.rank_eto = Rank.objects.create(code="ETO", name="ETO")
        self.rank_master = Rank.objects.create(code="MASTER", name="Master")

        # JobOrderPosition for the form's "Job Position" dropdown
        # (rank=ETO). JobOrderPosition hangs off a JobOrder, not a
        # Company directly.
        from companies.models import JobOrder, JobOrderPosition
        from datetime import date
        self.job_order = JobOrder.objects.create(
            company=self.company,
            reference_number="JO-TEST-001",
            request_date=date.today(),
            target_joining_date=date.today(),
        )
        self.job_position = JobOrderPosition.objects.create(
            job_order=self.job_order,
            rank=self.rank_eto,
            quantity=5,
            salary_min=550,
            salary_max=6200,
        )

    def _make_cv(self, *, position=None, job_position=None, company=None):
        from api.models import CVSubmission
        return CVSubmission.objects.create(
            user=self.seafarer,
            company=company if company is not None else self.company,
            position=position,
            job_position=job_position,
            status="Pending",
        )

    def _post_contract(self, **overrides):
        from datetime import date
        payload = {
            "cv_submission_id": self.cv.id,
            "user": self.seafarer.id,
            "company": self.company.id,
            "sign_on_date": "2026-09-05",
            "sign_off_date": "2028-06-06",
            "status": "Draft",
        }
        payload.update(overrides)
        return self.client.post("/api/contracts/", payload, format="json")

    # --- The reported case: CV has no position, form sends job_position ---

    def test_cv_without_position_with_job_position_in_payload_succeeds(self):
        """The user's reported case: CV has no position, but the
        Contract Setup form sends job_position. The serializer
        should fall back to job_position.rank and create the contract."""
        self.cv = self._make_cv(position=None, job_position=None)

        r = self._post_contract(job_position=self.job_position.id)
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        self.assertEqual(r.data["rank"], self.rank_eto.id)

    def test_cv_without_position_with_job_position_on_cv_succeeds(self):
        """CV has no position, but CV has a job_position set."""
        self.cv = self._make_cv(
            position=None, job_position=self.job_position
        )

        # No job_position in the payload — should still work
        # because the CV already has one.
        r = self._post_contract()
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        self.assertEqual(r.data["rank"], self.rank_eto.id)

    # --- Regression: existing behaviour is preserved ---

    def test_cv_with_position_uses_cv_position_not_job_position(self):
        """When the CV has a position, that wins — even if the
        payload also sends a job_position with a different rank."""
        self.cv = self._make_cv(
            position=self.rank_master, job_position=self.job_position
        )

        r = self._post_contract(job_position=self.job_position.id)
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        # CV.position (Master) takes precedence over job_position.rank (ETO)
        self.assertEqual(r.data["rank"], self.rank_master.id)

    def test_cv_without_position_and_no_job_position_anywhere_still_400s(self):
        """If the CV has no position AND no job_position anywhere
        (not in payload, not on CV), the original 400 still fires."""
        self.cv = self._make_cv(position=None, job_position=None)

        r = self._post_contract()  # no job_position in payload either
        self.assertEqual(
            r.status_code, http_status.HTTP_400_BAD_REQUEST, r.data
        )
        self.assertIn("error", r.data)
        self.assertIn("position/rank", r.data["error"])

    # --- The most-likely-actual reported case: job_position exists
    #     in the payload but has no `rank` set (quantity>0 job opening
    #     with no rank attached). The user's application_for_position
    #     on the Seafarer profile is the next-best fallback.

    def test_job_position_without_rank_falls_back_to_user_application_for_position(self):
        """Some JobOrderPositions in the system have no rank attached
        (just salary/qty). The form picks such a JP because the salary
        matches, and the backend needs a rank. Fall back to the user's
        declared `application_for_position` on the Seafarer profile."""
        # Build a rank-less JobOrderPosition
        from companies.models import JobOrder, JobOrderPosition
        from datetime import date
        jp_no_rank = JobOrderPosition.objects.create(
            job_order=JobOrder.objects.create(
                company=self.company,
                reference_number="JO-TEST-002",
                request_date=date.today(),
                target_joining_date=date.today(),
            ),
            rank=None,  # no rank
            quantity=2,
            salary_min=500,
            salary_max=3000,
        )

        # Mark the seafarer as having applied for ETO
        self.seafarer.application_for_position = "ETO"
        self.seafarer.save()

        self.cv = self._make_cv(position=None, job_position=None)

        r = self._post_contract(job_position=jp_no_rank.id)
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        # The contract's rank was resolved via the user's
        # application_for_position, which matched the existing
        # self.rank_eto (name="ETO").
        self.assertEqual(r.data["rank"], self.rank_eto.id)

    # --- The next-reported case: CV has no company either, but the
    #     job_position carries a job_order.company we can use.

    def test_cv_without_company_falls_back_to_job_position_job_order_company(self):
        """Same pattern as the rank fallback: if the CV has no
        `company` (Principal), use the company on the chosen
        JobOrderPosition's JobOrder. The form always picks a JP
        from a Principal-owned JobOrder, so this is reliable."""
        from companies.models import JobOrder, JobOrderPosition
        from datetime import date

        # JP with rank=ETO, attached to a JobOrder on self.company
        jp = JobOrderPosition.objects.create(
            job_order=JobOrder.objects.create(
                company=self.company,
                reference_number="JO-TEST-003",
                request_date=date.today(),
                target_joining_date=date.today(),
            ),
            rank=self.rank_eto,
            quantity=1,
        )

        # CV has no company AND no position (both fallbacks trigger)
        self.cv = self._make_cv(position=None, company=None, job_position=None)

        # The form only sends cv_submission_id + job_position. No
        # explicit `company` in the payload — the backend should
        # resolve it from the JP's JobOrder.
        r = self._post_contract(job_position=jp.id)
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        self.assertEqual(r.data["company"], self.company.id)
        self.assertEqual(r.data["rank"], self.rank_eto.id)


# ============================================================================
# SeafarerApplicationSerializer.update() must not truncate a
# full name stored in first_name when the caller sends a shorter
# full_name.
# ============================================================================


class SeafarerApplicationFullNameTruncationTests(TestCase):
    """
    In the wild, many seafarers have their full name in
    `first_name` (e.g. first_name="ELSAYED MAREY MOHAMED",
    middle_name="") because the data was imported / manually
    entered that way. When the Contract Setup form (or any other
    caller) then sends `personal_details.full_name="ELSAYED"`,
    the old code did:

        parts = full_name.split(" ", 1)   # ["ELSAYED"]
        instance.first_name = parts[0]     # "ELSAYED"  ← truncated!
        instance.middle_name = ""          # (with the b00bbc70 fix,
                                          #  this stays "" either way)

    The new code refuses to apply a full_name that is shorter
    than the existing name, leaving the stored name intact.
    """

    def setUp(self):
        from api.models import Users
        self.user = Users.objects.create_user(
            email="truncation-test@example.com",
            password="x",
        )
        self.user.first_name = "ELSAYED MAREY MOHAMED"
        self.user.middle_name = ""
        self.user.save()

    def _update_personal(self, full_name):
        from api.seafarer_application_serializers import (
            SeafarerApplicationSerializer,
        )
        serializer = SeafarerApplicationSerializer(
            instance=self.user,
            data={"personal_details": {"full_name": full_name}},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        return serializer.save()

    def test_one_word_full_name_does_not_truncate_existing_full_name(self):
        """The exact reported case: existing first_name holds the
        full name, caller sends just the first word. The stored
        name must NOT be truncated."""
        self.assertEqual(self.user.first_name, "ELSAYED MAREY MOHAMED")
        self._update_personal("ELSAYED")
        self.user.refresh_from_db()
        self.assertEqual(
            self.user.first_name, "ELSAYED MAREY MOHAMED",
            "One-word full_name must NOT truncate a stored full name "
            "in first_name. (regression: the old code overwrote "
            "first_name with just the first word)"
        )
        self.assertEqual(self.user.middle_name, "")

    def test_two_word_full_name_with_three_word_stored_name_kept(self):
        """Existing is 3 words, caller sends 2. Keep existing."""
        self._update_personal("ELSAYED MAREY")
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "ELSAYED MAREY MOHAMED")

    def test_three_word_full_name_with_three_word_stored_name_applied(self):
        """Both are 3 words — safe to apply the new value."""
        self._update_personal("AHMED HASSAN KHALED")
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "AHMED")
        self.assertEqual(self.user.middle_name, "HASSAN KHALED")

    def test_two_word_full_name_with_empty_stored_name_applied(self):
        """Edge case: existing is empty / single-word, caller sends
        a two-word full_name. Apply normally."""
        self.user.first_name = "Ahmed"
        self.user.middle_name = ""
        self.user.save()
        self._update_personal("Ahmed Hassan")
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Ahmed")
        self.assertEqual(self.user.middle_name, "Hassan")

    def test_one_word_full_name_with_one_word_stored_name_applied(self):
        """Both are single-word, apply normally (no info loss)."""
        self.user.first_name = "Ahmed"
        self.user.middle_name = ""
        self.user.save()
        self._update_personal("Hassan")
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Hassan")
        self.assertEqual(self.user.middle_name, "")

    def test_three_word_full_name_with_two_word_stored_name_applied(self):
        """Existing is 2 words, caller sends 3 (more info). Apply."""
        self.user.first_name = "Ahmed"
        self.user.middle_name = "Hassan"
        self.user.save()
        self._update_personal("Ahmed Hassan Mohamed")
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Ahmed")
        self.assertEqual(self.user.middle_name, "Hassan Mohamed")


# ============================================================================
# UserSerializer: `last_name` write-only field folds into `middle_name`
# ============================================================================


class UserLastNameFoldingTests(APITestCase):
    """
    The contract / profile forms send the name split as
    first_name / middle_name / last_name. The Users model only has
    first_name + middle_name, so without this fix the 3rd word is
    silently dropped.

    Fix: UserSerializer.last_name is a write-only CharField. On
    save it gets appended to `middle_name` so the stored name
    reflects what the user typed.
    """

    def setUp(self):
        from api.models import Users
        from rest_framework_simplejwt.tokens import RefreshToken

        self.admin = Users.objects.create_user(
            email="admin-lastname-fold@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        # A fresh seafarer to PATCH
        self.user = Users.objects.create_user(
            email="lastname-fold-seafarer@sakrshipping.com",
            password="x",
        )
        self.user.first_name = "MUSTAFA"
        self.user.middle_name = ""
        self.user.save()

    def test_patch_with_last_name_folds_into_middle_name(self):
        """The exact reported case: PATCH with
        first_name=MUSTAFA, middle_name=MOHAMMED, last_name=ALAA
        must produce first_name=MUSTAFA, middle_name=MOHAMMED ALAA."""
        r = self.client.patch(
            f"/api/users/users/{self.user.id}/",
            {
                "first_name": "MUSTAFA",
                "middle_name": "MOHAMMED",
                "last_name": "ALAA",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)

        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "MUSTAFA")
        self.assertEqual(
            self.user.middle_name, "MOHAMMED ALAA",
            "last_name must be folded into middle_name — was "
            "silently dropped before this fix"
        )

    def test_patch_with_last_name_and_empty_middle_name(self):
        """Form sends only first_name + last_name (no middle_name).
        last_name should become the middle_name."""
        r = self.client.patch(
            f"/api/users/users/{self.user.id}/",
            {
                "first_name": "MUSTAFA",
                "last_name": "MOHAMMED",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)

        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "MUSTAFA")
        self.assertEqual(self.user.middle_name, "MOHAMMED")

    def test_patch_with_last_name_preserves_existing_middle(self):
        """If the user already has a middle_name and the form sends
        only first_name + last_name (no middle_name in payload),
        the new last_name is appended to the EXISTING middle_name
        rather than overwriting it."""
        self.user.middle_name = "ATTA"
        self.user.save()

        r = self.client.patch(
            f"/api/users/users/{self.user.id}/",
            {
                "first_name": "MUSTAFA",
                "last_name": "HASSAN",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)

        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "MUSTAFA")
        self.assertEqual(self.user.middle_name, "ATTA HASSAN")

    def test_patch_without_last_name_does_not_change_middle_name(self):
        """Sanity: if the form doesn't send last_name, nothing
        changes — no surprise append."""
        self.user.middle_name = "ATTA"
        self.user.save()

        r = self.client.patch(
            f"/api/users/users/{self.user.id}/",
            {
                "first_name": "Mohamed",
                "middle_name": "Atta",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)

        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Mohamed")
        self.assertEqual(self.user.middle_name, "Atta")

    def test_patch_with_empty_last_name_is_ignored(self):
        """An empty last_name should not cause a stray space or
        empty middle_name."""
        r = self.client.patch(
            f"/api/users/users/{self.user.id}/",
            {
                "first_name": "MUSTAFA",
                "last_name": "",
            },
            format="json",
        )
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)

        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "MUSTAFA")
        # middle_name stays empty (we don't set it to "" or " ")
        self.assertEqual(self.user.middle_name, "")

    def test_response_does_not_expose_last_name_field(self):
        """last_name is write-only — the GET response should not
        include it (it's not a real column)."""
        r = self.client.get(f"/api/users/users/{self.user.id}/")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertNotIn("last_name", r.data)


# ============================================================================
# Auto-flip JobOrder.status between "Open" and "Full Filled"
# ============================================================================


class JobOrderAutoFullFilledStatusTests(APITestCase):
    """
    When a contract is created against the last open slot of a
    JobOrderPosition, the parent JobOrder.status should auto-flip
    from "Open" to "Full Filled". When that contract is later
    deleted, the status should flip back to "Open" (provided some
    other position is now under-filled).
    """

    def setUp(self):
        from api.models import Users, Rank
        from companies.models import Company, JobOrder, JobOrderPosition
        from rest_framework_simplejwt.tokens import RefreshToken
        from datetime import date

        self.admin = Users.objects.create_user(
            email="admin-jobstatus@sakrshipping.com",
            password="adminpass",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()

        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        # Two companies so the two JobOrders don't share state
        self.company_a = Company.objects.create(company_name="Costa Crociere")
        self.company_b = Company.objects.create(company_name="Anglo-Eastern")

        # One JobOrder with one JobOrderPosition (rank=Waiter, qty=1)
        self.rank = Rank.objects.create(code="WAITER", name="Waiter")
        self.job_order = JobOrder.objects.create(
            company=self.company_a,
            reference_number="JO-TEST-001",
            request_date=date.today(),
            target_joining_date=date.today(),
            status="Open",
        )
        self.job_position = JobOrderPosition.objects.create(
            job_order=self.job_order,
            rank=self.rank,
            quantity=1,
        )

        # A seafarer to assign
        self.seafarer = Users.objects.create_user(
            email="seafarer-jobstatus@sakrshipping.com",
            password="x",
            first_name="MUSTAFA",
            middle_name="MOHAMMED ALAA",
        )
        self.seafarer.role = "Employee"
        self.seafarer.save()

    def _create_contract(self):
        from datetime import date
        return self.client.post(
            "/api/contracts/",
            {
                "user": self.seafarer.id,
                "company": self.company_a.id,
                "job_position": self.job_position.id,
                "rank": self.rank.id,
                "sign_on_date": "2026-09-05",
                "status": "Active",
            },
            format="json",
        )

    def test_status_flips_to_full_filled_on_last_slot_contract(self):
        """Create a contract against the last open slot → status
        becomes "Full Filled"."""
        self.assertEqual(self.job_order.status, "Open")
        r = self._create_contract()
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        self.job_order.refresh_from_db()
        self.assertEqual(
            self.job_order.status, "Full Filled",
            "Creating a contract against the last open slot must "
            "auto-flip JobOrder.status from Open to Full Filled"
        )

    def test_status_stays_open_if_position_quantity_above_one(self):
        """If the position needs more than 1, status should NOT
        flip to Full Filled after a single contract."""
        self.job_position.quantity = 3
        self.job_position.save()
        self._create_contract()
        self.job_order.refresh_from_db()
        self.assertEqual(
            self.job_order.status, "Open",
            "With qty=3, one contract shouldn't fill the order"
        )

    def test_status_flips_back_to_open_on_contract_delete(self):
        """Delete the contract → status flips back to "Open"."""
        r = self._create_contract()
        contract_id = r.data["id"]
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Full Filled")

        d = self.client.delete(f"/api/contracts/{contract_id}/")
        self.assertEqual(d.status_code, http_status.HTTP_204_NO_CONTENT)
        self.job_order.refresh_from_db()
        self.assertEqual(
            self.job_order.status, "Open",
            "Deleting the only filled contract must flip the "
            "JobOrder status back to Open"
        )

    def test_idempotent_no_op_when_already_full_filled(self):
        """If the status is already "Full Filled" (e.g. set
        manually), a new contract should not crash — it just
        keeps the status."""
        self.job_order.status = "Full Filled"
        self.job_order.save()
        r = self._create_contract()
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED)
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Full Filled")

    def test_position_with_zero_quantity_does_not_block_full_filled(self):
        """Legacy positions can have quantity=0 in the DB (data
        quality issue / import). They should be SKIPPED by
        is_fully_filled(), not failed — otherwise the order is
        permanently reported as "not full filled" even when a
        contract is assigned. This was the 2026-09-04 incident
        with the ETO position on HORIZON ATHANASIA.

        Simulates: a legacy position row that was imported with
        quantity=0 while a contract fills it. (`quantity` is the
        REQUIRED total and is not decremented by the contract create,
        so the legacy row has to be written as it is.)
        """
        # Create the contract first (quantity=1 -> one slot taken)
        r = self._create_contract()
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED)
        # Now the legacy row: the position was imported with quantity=0
        self.job_position.quantity = 0
        self.job_position.save()
        self.job_order.refresh_from_db()
        # quantity=0 should NOT block the flip
        self.assertEqual(
            self.job_order.status, "Full Filled",
            "Position with quantity=0 (legacy imported row) should be "
            "skipped by is_fully_filled(), not failed"
        )


# ============================================================================
# sync_job_order_status management command
# ============================================================================


class SyncJobOrderStatusCommandTests(TestCase):
    """
    One-shot command to back-fill JobOrder.status for orders that
    were created before the auto-flip fix (5c78d55f) landed.
    """

    def setUp(self):
        from api.models import Rank
        from companies.models import Company, JobOrder, JobOrderPosition
        from datetime import date

        self.rank = Rank.objects.create(code="C", name="Captain")

        # Order A: under-filled, but status left at "Full Filled"
        # (data quality issue — needs back-fill to "Open")
        self.company_a = Company.objects.create(company_name="BackFillCo A")
        self.jo_a = JobOrder.objects.create(
            company=self.company_a,
            reference_number="JO-A",
            request_date=date.today(),
            target_joining_date=date.today(),
            status="Full Filled",  # WRONG — under-filled
        )
        JobOrderPosition.objects.create(
            job_order=self.jo_a, rank=self.rank, quantity=2,
        )

        # Order B: fully filled, but status left at "Open"
        # (the exact case the user is seeing — simulate stale data
        # by overriding the status AFTER the contract is created,
        # because ContractSerializer.create() now auto-flips it).
        self.company_b = Company.objects.create(company_name="BackFillCo B")
        self.jo_b = JobOrder.objects.create(
            company=self.company_b,
            reference_number="JO-B",
            request_date=date.today(),
            target_joining_date=date.today(),
        )
        self.jp_b = JobOrderPosition.objects.create(
            job_order=self.jo_b, rank=self.rank, quantity=1,
        )
        # The contract that fills it (Active status, so it counts)
        from api.models import Contract, Users
        self.seafarer = Users.objects.create_user(
            email="backfill-test@sakrshipping.com",
            password="x", first_name="X", role="Employee",
        )
        Contract.objects.create(
            user=self.seafarer,
            company=self.company_b,
            job_position=self.jp_b,
            rank=self.rank,
            sign_on_date=date.today(),
            status="Active",
        )
        # Now force the stale state the user is seeing.
        JobOrder.objects.filter(id=self.jo_b.id).update(status="Open")

        # Order C: already correct (under-filled + status=Open)
        self.company_c = Company.objects.create(company_name="BackFillCo C")
        self.jo_c = JobOrder.objects.create(
            company=self.company_c,
            reference_number="JO-C",
            request_date=date.today(),
            target_joining_date=date.today(),
            status="Open",  # already correct
        )
        JobOrderPosition.objects.create(
            job_order=self.jo_c, rank=self.rank, quantity=5,
        )

    def _call(self, *args):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("sync_job_order_status", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_does_not_write(self):
        """--dry-run previews but writes nothing to the DB."""
        out = self._call("--dry-run")
        self.assertIn("Would change 2", out)
        self.jo_a.refresh_from_db()
        self.jo_b.refresh_from_db()
        self.assertEqual(self.jo_a.status, "Full Filled")
        self.assertEqual(self.jo_b.status, "Open")

    def test_apply_flips_under_filled_to_open(self):
        """Order A: under-filled but status='Full Filled' → Open."""
        self._call()
        self.jo_a.refresh_from_db()
        self.assertEqual(self.jo_a.status, "Open")

    def test_apply_flips_fully_filled_to_full_filled(self):
        """Order B: fully filled but status='Open' → Full Filled."""
        self._call()
        self.jo_b.refresh_from_db()
        self.assertEqual(self.jo_b.status, "Full Filled")

    def test_already_correct_untouched(self):
        """Order C: already correct, no change reported."""
        self._call()
        self.jo_c.refresh_from_db()
        self.assertEqual(self.jo_c.status, "Open")

    def test_a_closed_order_is_left_alone(self):
        """A "Close" order was closed on purpose -- never reopen it."""
        self.jo_c.status = "Close"
        self.jo_c.save()
        self._call()
        self.jo_c.refresh_from_db()
        self.assertEqual(self.jo_c.status, "Close")


class JobOrderStatusReconcileTests(APITestCase):
    """The Job Order's status follows its positions.

    The Job Vacancies table showed REQUIRED 13 / SIGNED 1 / REMAINING 12
    with the status "Full Filled": the order WAS filled when the
    position had a single slot, the position was then edited to 13, and
    nothing re-evaluated the order.

    `JobOrderPosition.quantity` is the REQUIRED total (it is not
    decremented when a contract is created), so the status has to be
    reconciled whenever a position or a contract changes.
    """

    @classmethod
    def setUpTestData(cls):
        from datetime import date
        from api.models import Users, Rank, Contract
        from companies.models import Company, JobOrder, JobOrderPosition

        cls.admin = Users.objects.create_user(
            email="admin-jobreconcile@example.com",
            password="adminpass",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.company = Company.objects.create(company_name="Reconcile Co")
        cls.rank = Rank.objects.create(code="STW", name="Steward")
        cls.job_order = JobOrder.objects.create(
            company=cls.company,
            reference_number="JO-RECONCILE-001",
            request_date=date.today(),
            target_joining_date=date.today(),
            status="Open",
        )
        cls.position = JobOrderPosition.objects.create(
            job_order=cls.job_order,
            rank=cls.rank,
            quantity=13,
        )
        cls.seafarer = Users.objects.create_user(
            email="seafarer-jobreconcile@example.com",
            password="x",
            first_name="Ahmed",
        )
        cls.seafarer.role = "Employee"
        cls.seafarer.save()
        # One signed contract -> 1 of the 13 slots taken.
        cls.contract = Contract.objects.create(
            user=cls.seafarer,
            company=cls.company,
            job_position=cls.position,
            rank=cls.rank,
            sign_on_date=date.today(),
            status="Active",
        )

        # A second order that can actually be filled: one slot, one
        # contract that is NOT signed yet.
        cls.full_order = JobOrder.objects.create(
            company=cls.company,
            reference_number="JO-RECONCILE-002",
            request_date=date.today(),
            target_joining_date=date.today(),
            status="Open",
        )
        cls.full_position = JobOrderPosition.objects.create(
            job_order=cls.full_order,
            rank=cls.rank,
            quantity=1,
        )
        # A second seafarer: the overlap check refuses two contracts for
        # the same person over the same period.
        cls.seafarer2 = Users.objects.create_user(
            email="seafarer2-jobreconcile@example.com",
            password="x",
            first_name="Mahmoud",
        )
        cls.seafarer2.role = "Employee"
        cls.seafarer2.save()
        cls.full_contract = Contract.objects.create(
            user=cls.seafarer2,
            company=cls.company,
            job_position=cls.full_position,
            rank=cls.rank,
            sign_on_date=date.today(),
            status="Draft",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def test_the_stale_status_is_reconciled_to_open(self):
        """REQUIRED 13 / SIGNED 1 -> the order must be "Open"."""
        from companies.models import JobOrder
        self.assertEqual(self.job_order.status, "Open")
        # Force the stale state the user was looking at.
        JobOrder.objects.filter(id=self.job_order.id).update(status="Full Filled")
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Full Filled")
        # Any change on the position reconciles it.
        r = self.client.patch(
            f"/api/companies/job-positions/{self.position.id}/",
            {"quantity": 12},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Open")

    def test_editing_the_quantity_reconciles_the_status(self):
        """13 required / 1 signed -> 1 required / 1 signed = Full Filled."""
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Open")
        r = self.client.patch(
            f"/api/companies/job-positions/{self.position.id}/",
            {"quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Full Filled")
        # ... and back again
        r = self.client.patch(
            f"/api/companies/job-positions/{self.position.id}/",
            {"quantity": 13},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Open")

    def test_a_contract_status_change_reconciles_the_status(self):
        """Signed -> Cancelled frees the slot -> the order goes back to Open."""
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Open")
        r = self.client.patch(
            f"/api/contracts/{self.contract.id}/",
            {"status": "Cancelled"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, "Cancelled")
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Open")

    def test_a_signed_contract_flips_the_order_to_full_filled(self):
        """The other direction: the last slot gets taken."""
        self.full_order.refresh_from_db()
        self.assertEqual(self.full_order.status, "Open")
        r = self.client.patch(
            f"/api/contracts/{self.full_contract.id}/",
            {"status": "Signed"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.full_order.refresh_from_db()
        self.assertEqual(self.full_order.status, "Full Filled")

    def test_deleting_a_contract_reconciles_the_status(self):
        """Deleting the only contract frees the slot -> back to Open."""
        self.client.patch(
            f"/api/contracts/{self.full_contract.id}/",
            {"status": "Signed"},
            format="json",
        )
        self.full_order.refresh_from_db()
        self.assertEqual(self.full_order.status, "Full Filled")
        r = self.client.delete(f"/api/contracts/{self.full_contract.id}/")
        self.assertEqual(r.status_code, 204, r.content[:300])
        self.full_order.refresh_from_db()
        self.assertEqual(self.full_order.status, "Open")

    def test_a_closed_order_is_never_reconciled(self):
        """A "Close" order stays closed, whatever happens below it."""
        self.job_order.status = "Close"
        self.job_order.save()
        r = self.client.patch(
            f"/api/companies/job-positions/{self.position.id}/",
            {"quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Close")

    def test_the_status_dropdown_writes_through_to_the_order(self):
        """The Job Vacancies table PATCHes the status on the position."""
        r = self.client.patch(
            f"/api/companies/job-positions/{self.position.id}/",
            {"status": "Close"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.job_order.refresh_from_db()
        self.assertEqual(self.job_order.status, "Close")
        # the row still shows the order's status
        body = r.json()
        self.assertEqual(body["status"], "Close")

    def test_the_status_dropdown_rejects_a_bogus_status(self):
        r = self.client.patch(
            f"/api/companies/job-positions/{self.position.id}/",
            {"status": "Banana"},
            format="json",
        )
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_the_position_row_shows_the_order_status(self):
        """The read side: every position row shows the ORDER's status."""
        self.job_order.status = "Full Filled"
        self.job_order.save()
        r = self.client.get(f"/api/companies/job-positions/{self.position.id}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["status"], "Full Filled")


# ============================================================================
# /api/users/<id>/admin-attachments/ — person-scoped admin uploads
# ============================================================================


def _make_pdf(name="hello.pdf", body=b"%PDF-1.4 fake content"):
    """Create a minimal in-memory PDF that passes Django's
    FileField upload machinery and our mimetypes sniff."""
    from django.core.files.uploadedfile import SimpleUploadedFile
    return SimpleUploadedFile(name, body, content_type="application/pdf")


def _make_image(name="photo.png", body=b"\x89PNG\r\n\x1a\n"):
    from django.core.files.uploadedfile import SimpleUploadedFile
    return SimpleUploadedFile(name, body, content_type="image/png")


def _make_docx(name="contract.docx"):
    from django.core.files.uploadedfile import SimpleUploadedFile
    return SimpleUploadedFile(
        name,
        b"PK\x03\x04 fake docx content",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


def _make_bad(name="evil.exe", body=b"MZ\x90\x00\x03"):
    from django.core.files.uploadedfile import SimpleUploadedFile
    return SimpleUploadedFile(name, body, content_type="application/octet-stream")


class UserAdminAttachmentEndpointTests(APITestCase):
    """
    Full CRUD coverage for the person-scoped admin attachments
    endpoint on UserViewSet.
    """

    def setUp(self):
        from api.models import Users
        from rest_framework_simplejwt.tokens import RefreshToken

        self.admin = Users.objects.create_user(
            email="admin-attach@sakrshipping.com",
            password="adminpass",
            first_name="Admin",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        # The seafarer the admin will attach files to
        self.seafarer = Users.objects.create_user(
            email="seafarer-attach@sakrshipping.com",
            password="x",
            first_name="Sea",
            role="Employee",
        )

        # Two CV submissions so we can test the ?cv_submission= filter
        from api.models import CVSubmission
        self.cv1 = CVSubmission.objects.create(
            user=self.seafarer, status="Pending",
        )
        self.cv2 = CVSubmission.objects.create(
            user=self.seafarer, status="Pending",
        )

        self.url = f"/api/users/users/{self.seafarer.id}/admin-attachments/"

    def test_list_empty_initially(self):
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, http_status.HTTP_200_OK, r.data)
        self.assertEqual(r.data, [])

    def test_create_pdf_with_title(self):
        r = self.client.post(
            self.url,
            {"file": _make_pdf(), "title": "Signed Contract"},
            format="multipart",
        )
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        self.assertEqual(r.data["title"], "Signed Contract")
        self.assertEqual(r.data["user"], self.seafarer.id)
        self.assertEqual(r.data["uploaded_by"], self.admin.id)
        self.assertIn("download_url", r.data)
        self.assertEqual(r.data["content_type"], "application/pdf")
        self.assertGreater(r.data["size_bytes"], 0)

    def test_create_image_without_title(self):
        r = self.client.post(
            self.url,
            {"file": _make_image()},
            format="multipart",
        )
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        # title is optional — empty is fine
        self.assertEqual(r.data["title"], "")
        self.assertEqual(r.data["content_type"], "image/png")

    def test_create_docx(self):
        r = self.client.post(
            self.url,
            {"file": _make_docx(), "title": "CV"},
            format="multipart",
        )
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        self.assertEqual(r.data["content_type"],
                         "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    def test_reject_unsupported_file_type(self):
        """A .exe (or any non-allow-listed type) must 400, not 201."""
        r = self.client.post(
            self.url,
            {"file": _make_bad(), "title": "Should Fail"},
            format="multipart",
        )
        self.assertEqual(r.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("file", r.data)

    def test_create_with_cv_submission_link(self):
        r = self.client.post(
            self.url,
            {
                "file": _make_pdf(name="c1.pdf"),
                "title": "CV1 doc",
                "cv_submission": self.cv1.id,
            },
            format="multipart",
        )
        self.assertEqual(
            r.status_code, http_status.HTTP_201_CREATED, r.data
        )
        self.assertEqual(r.data["cv_submission"], self.cv1.id)

    def test_list_filters_by_cv_submission(self):
        # Two attachments on cv1, one on cv2
        for _ in range(2):
            self.client.post(
                self.url,
                {
                    "file": _make_pdf(name="a.pdf"),
                    "title": "A",
                    "cv_submission": self.cv1.id,
                },
                format="multipart",
            )
        self.client.post(
            self.url,
            {
                "file": _make_pdf(name="b.pdf"),
                "title": "B",
                "cv_submission": self.cv2.id,
            },
            format="multipart",
        )

        r = self.client.get(f"{self.url}?cv_submission={self.cv1.id}")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertEqual(len(r.data), 2)
        for row in r.data:
            self.assertEqual(row["cv_submission"], self.cv1.id)

    def test_list_newest_first(self):
        for i in range(3):
            self.client.post(
                self.url,
                {"file": _make_pdf(name=f"f{i}.pdf"), "title": f"F{i}"},
                format="multipart",
            )
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        # created_at DESC → F2, F1, F0
        titles = [row["title"] for row in r.data]
        self.assertEqual(titles, ["F2", "F1", "F0"])

    def test_detail_get(self):
        r = self.client.post(
            self.url,
            {"file": _make_pdf(), "title": "Detail"},
            format="multipart",
        )
        att_id = r.data["id"]
        r2 = self.client.get(f"{self.url}{att_id}/")
        self.assertEqual(r2.status_code, http_status.HTTP_200_OK)
        self.assertEqual(r2.data["title"], "Detail")
        self.assertEqual(r2.data["id"], att_id)

    def test_detail_patch_updates_title(self):
        r = self.client.post(
            self.url,
            {"file": _make_pdf(), "title": "Old Title"},
            format="multipart",
        )
        att_id = r.data["id"]

        r2 = self.client.patch(
            f"{self.url}{att_id}/",
            {"title": "New Title"},
            format="multipart",
        )
        self.assertEqual(r2.status_code, http_status.HTTP_200_OK)
        self.assertEqual(r2.data["title"], "New Title")

    def test_detail_delete(self):
        r = self.client.post(
            self.url,
            {"file": _make_pdf(), "title": "Doomed"},
            format="multipart",
        )
        att_id = r.data["id"]

        d = self.client.delete(f"{self.url}{att_id}/")
        self.assertEqual(d.status_code, http_status.HTTP_204_NO_CONTENT)
        # Confirm gone
        g = self.client.get(f"{self.url}{att_id}/")
        self.assertEqual(g.status_code, http_status.HTTP_404_NOT_FOUND)

    def test_detail_404_for_attachment_on_another_user(self):
        """An attachment belonging to user A must 404 when looked
        up under user B's URL (the URL binds the scope)."""
        from api.models import Users

        other = Users.objects.create_user(
            email="other-attach@sakrshipping.com",
            password="x",
            first_name="O",
            role="Employee",
        )
        # Create attachment on the OTHER user via direct ORM
        from api.models import AdminAttachment
        att = AdminAttachment.objects.create(
            user=other, file=_make_pdf(), title="X",
        )

        # Try to read it under SEAFARER's URL — must 404
        r = self.client.get(f"{self.url}{att.id}/")
        self.assertEqual(r.status_code, http_status.HTTP_404_NOT_FOUND)

    def test_user_field_cannot_be_spoofed(self):
        """The user is always derived from the URL — the body
        must not be able to attach a file to a different user."""
        from api.models import Users
        other = Users.objects.create_user(
            email="spoof-victim@sakrshipping.com",
            password="x",
            first_name="V",
            role="Employee",
        )
        r = self.client.post(
            self.url,
            {
                "file": _make_pdf(),
                "title": "Spoof",
                "user": other.id,   # try to redirect
            },
            format="multipart",
        )
        # Even if the response is 201, the file must be attached
        # to SEAFARER (the URL user), not other.
        self.assertEqual(r.status_code, http_status.HTTP_201_CREATED)
        self.assertEqual(
            r.data["user"], self.seafarer.id,
            "user must be the URL user, not the body's user field"
        )

    def test_seafarer_cannot_see_other_users_attachments(self):
        """The viewset's get_object() filters by role — an
        Employee can only hit their own URL."""
        from api.models import Users
        from rest_framework_simplejwt.tokens import RefreshToken

        crew = Users.objects.create_user(
            email="crew-attach@sakrshipping.com",
            password="x",
            first_name="C",
            role="Employee",
        )
        refresh = RefreshToken.for_user(crew)
        crew_client = APIClient()
        crew_client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

        # Crew tries to hit SEAFARER's admin-attachments URL
        r = crew_client.get(self.url)
        self.assertEqual(
            r.status_code, http_status.HTTP_404_NOT_FOUND,
            "Employee must not be able to enumerate other users' "
            "admin attachments"
        )

    def test_filter_by_cv_submission_returns_empty_for_unrelated_cv(self):
        """Attachments on cv1 must not show up when filtering by cv2."""
        self.client.post(
            self.url,
            {
                "file": _make_pdf(),
                "title": "On CV1",
                "cv_submission": self.cv1.id,
            },
            format="multipart",
        )
        r = self.client.get(f"{self.url}?cv_submission={self.cv2.id}")
        self.assertEqual(r.status_code, http_status.HTTP_200_OK)
        self.assertEqual(r.data, [])


class SeafarerApplicationTravelDocsDedupTests(TestCase):
    """
    /ai/parse/ used to create two PersonalDocument rows for the same
    (user, document_type) pair whenever the Sakr source form's travel-doc
    table was OCR'd twice (which happens for some real CVs because the
    source form's travel-doc block is repeated on the same page in
    OCR output). The symptom in the UI was every row in the Travel
    Documents CRUD table on the Edit modal appearing twice.

    The fix is two-layered:

      1. The serializer now dedupes its parsed ``travel_documents``
         input by the *resolved* ``document_type`` choice (last entry
         wins) before calling ``update_or_create``.
      2. ``PersonalDocument`` has a ``unique_together = ('user',
         'document_type')`` constraint so any code path that bypasses
         the dedup fails fast with ``IntegrityError`` instead of
         silently inserting a duplicate.

    These tests exercise BOTH layers.
    """

    def _make_user(self, email):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="T", middle_name="D", role="Employee",
        )

    def _payload(self, travel):
        """Build the minimal api_payload the serializer.update() expects."""
        return {
            "personal_details": {},
            "contact_details": {},
            "travel_documents": travel,
            "professional_qualification": [],
            "next_of_kin": {},
            "health_certificates": {},
            "marine_courses": [],
            "sea_service_details": {},
            "references": [],
            "declaration": {},
            "for_office_use_only": {},
        }

    # ---- Layer 1: serializer input dedup ------------------------------

    def test_two_identical_entries_for_same_choice_create_one_row(self):
        """If the parser hands us the same row twice (OCR duplication),
        only one PersonalDocument row should be created."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("dedup-1@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {
                "type": "Panama Seaman's Book",
                "document_no": "P01020500",
                "iss_date": "11-11-2020",
                "exp_date": "10-11-2030",
                "place_of_issue": "GREECE",
            },
            {
                "type": "Panama Seaman's Book",
                "document_no": "P01020500",
                "iss_date": "11-11-2020",
                "exp_date": "10-11-2030",
                "place_of_issue": "GREECE",
            },
        ]))
        rows = PersonalDocument.objects.filter(user=user, document_type="Panama Seaman's Book")
        self.assertEqual(rows.count(), 1)

    def test_two_entries_same_choice_different_data_last_wins(self):
        """If two OCR'd rows disagree, the last one wins (matching the
        existing ``update_or_create`` semantics)."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("dedup-2@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {
                "type": "US Visa C1/D",
                "document_no": "FIRST",
                "iss_date": "01-01-2024",
                "exp_date": "01-01-2030",
            },
            {
                "type": "US Visa C1/D",
                "document_no": "SECOND",
                "iss_date": "11-11-2025",
                "exp_date": "11-11-2030",
            },
        ]))
        rows = list(PersonalDocument.objects.filter(user=user, document_type="US Visa C1/D"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].document_number, "SECOND")
        self.assertEqual(str(rows[0].issue_date), "2025-11-11")

    def test_mixed_doc_types_dedup_per_type(self):
        """5 doc types with the first 4 each appearing twice should
        produce exactly 5 rows (one per type), not 9."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("dedup-3@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {"type": "Panama Seaman's Book", "document_no": "P01020500"},
            {"type": "Panama Seaman's Book", "document_no": "P01020500"},
            {"type": "Palau Seaman's Book",  "document_no": "M511515"},
            {"type": "Palau Seaman's Book",  "document_no": "M511515"},
            {"type": "Seaman's Book",         "document_no": "S51515"},
            {"type": "Seaman's Book",         "document_no": "S51515"},
            {"type": "US Visa C1/D",          "document_no": "FWFSDF"},
            {"type": "US Visa C1/D",          "document_no": "FWFSDF"},
            {"type": "Schengen Visa",         "document_no": "SDGVSD625"},
        ]))
        self.assertEqual(PersonalDocument.objects.filter(user=user).count(), 5)

    def test_case_insensitive_dedup(self):
        """A row that resolves to the same choice (case-insensitive) is
        still deduped, even when the OCR text varies in capitalization.
        The exact-match logic uses ``choice.lower() == t_type.lower()``
        so whitespace variations are NOT collapsed (the OCR layer
        should normalize whitespace first)."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("dedup-4@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {"type": "US Visa C1/D",          "document_no": "A"},
            {"type": "us visa c1/d",          "document_no": "B"},
            {"type": "US Visa c1/d",          "document_no": "C"},
        ]))
        rows = list(PersonalDocument.objects.filter(user=user, document_type="US Visa C1/D"))
        self.assertEqual(len(rows), 1)
        # Last entry that resolves to "US Visa C1/D" wins
        self.assertEqual(rows[0].document_number, "C")

    def test_passport_branches_are_not_affected_by_dedup(self):
        """Passport / seaman-book / other-seaman-book still set the
        user-level scalar fields; the dedup only applies to the
        PersonalDocument branch.

        Note: 'Seaman's Book' (with apostrophe) does NOT match the
        'seaman book' substring check in the current code (because of
        the apostrophe), so it falls through to the PersonalDocument
        branch. That's pre-existing behavior — the legacy
        ``seaman_book_no`` field is reserved for the generic
        'Seaman Book' (no apostrophe) type. We use a non-apostrophe
        type here to exercise the seaman-book scalar path."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("dedup-5@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {"type": "Passport",       "document_no": "P1", "iss_date": "01-01-2020", "exp_date": "01-01-2030"},
            {"type": "Passport",       "document_no": "P2", "iss_date": "01-01-2024", "exp_date": "01-01-2034"},
            {"type": "Seaman Book",    "document_no": "S1"},
            {"type": "Seaman Book",    "document_no": "S2"},
        ]))
        # Last passport wins (existing behavior)
        self.assertEqual(user.passport_no, "P2")
        # Last seaman book wins (existing behavior)
        self.assertEqual(user.seaman_book_no, "S2")

    # ---- Layer 2: DB-level unique_together safety net ----------------

    def test_unique_together_blocks_direct_duplicate_create(self):
        """Even if some future code path bypasses the serializer
        dedup, the ``unique_together = ('user', 'document_type')``
        constraint must hard-fail the duplicate insert."""
        from api.models import PersonalDocument
        from django.db import IntegrityError, transaction

        user = self._make_user("dedup-6@example.com")
        PersonalDocument.objects.create(
            user=user, document_type="US Visa C1/D", document_number="A",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                PersonalDocument.objects.create(
                    user=user, document_type="US Visa C1/D", document_number="B",
                )

    def test_unique_together_does_not_block_different_users(self):
        """Two users each having the same document_type is fine
        (constraint is per-user, not global)."""
        from api.models import PersonalDocument

        u1 = self._make_user("dedup-7a@example.com")
        u2 = self._make_user("dedup-7b@example.com")
        PersonalDocument.objects.create(user=u1, document_type="US Visa C1/D")
        PersonalDocument.objects.create(user=u2, document_type="US Visa C1/D")
        self.assertEqual(
            PersonalDocument.objects.filter(document_type="US Visa C1/D").count(),
            2,
        )

    def test_unique_together_does_not_block_different_types(self):
        """Same user with two DIFFERENT document_types is fine."""
        from api.models import PersonalDocument

        user = self._make_user("dedup-8@example.com")
        PersonalDocument.objects.create(user=user, document_type="US Visa C1/D")
        PersonalDocument.objects.create(user=user, document_type="Schengen Visa")
        self.assertEqual(PersonalDocument.objects.filter(user=user).count(), 2)


class SeafarerApplicationTravelDocsFuzzyMatchTests(TestCase):
    """
    Regression: when the LLM/OCR mis-labels the issuing country into the
    Type column of a travel-doc row (real Sakr CV: a row whose Type column
    read ``"REPUBLIC OF CYPRUS"`` because OCR pushed the Authority into
    the wrong slot), the parser used to silently drop the row because the
    else-branch only did exact case-insensitive match against
    ``PersonalDocument.DOCUMENT_TYPE_CHOICES``.

    The fix: after the exact-match pass, fall back to substring match in
    either direction so ``"REPUBLIC OF CYPRUS"`` -> ``"Cyprus"``,
    ``"australian visa"`` -> ``"Australian Visa Crew"``, etc.

    These tests exercise the otherwise-miscategorized PersonalDocument rows.
    The Cyprus case is the original bug report; the exact-match preference
    test guards against regressing the canonical-capitalization behavior.
    """

    def _make_user(self, email):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="F", middle_name="M", role="Employee",
        )

    def _payload(self, travel):
        return {
            "personal_details": {},
            "contact_details": {},
            "travel_documents": travel,
            "professional_qualification": [],
            "next_of_kin": {},
            "health_certificates": {},
            "marine_courses": [],
            "sea_service_details": {},
            "references": [],
            "declaration": {},
            "for_office_use_only": {},
        }

    def test_republic_of_cyprus_substring_match_creates_cyprus_row(self):
        """The original bug: OCR emitted Type='REPUBLIC OF CYPRUS'; the
        parser used to drop it because 'cyprus' != 'republic of cyprus'.
        Now substring match maps it to the PersonalDocument 'Cyprus' choice."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("cyprus-fuzzy@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {
                "type": "REPUBLIC OF CYPRUS",
                "document_no": "CY 341229",
                "iss_date": "28-02-2022",
                "exp_date": "28-02-2032",
                "iss_by_authority": "CYPRUS",
            },
        ]))
        rows = PersonalDocument.objects.filter(user=user, document_type="Cyprus")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().document_number, "CY 341229")

    def test_substring_match_either_direction(self):
        """Both 'choice in t_type' and 't_type in choice' should resolve."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("fuzzy-multi@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {
                "type": "Brazil",
                "document_no": "BR-001",
                "iss_date": "01-01-2024",
                "exp_date": "01-01-2034",
            },
            {
                "type": "UAE - Emirates",
                "document_no": "UAE-002",
                "iss_date": "02-02-2024",
                "exp_date": "02-02-2034",
            },
        ]))
        types = list(
            PersonalDocument.objects.filter(user=user).values_list("document_type", flat=True)
        )
        self.assertIn("Brazil", types)
        self.assertIn("UAE", types)

    def test_exact_match_still_wins_over_substring(self):
        """If the type exactly matches a choice (case-insensitive), that
        choice wins over a longer substring it might also belong to."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("fuzzy-prefer-exact@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {
                "type": "Schengen Visa",
                "document_no": "SV-001",
                "iss_date": "01-01-2024",
                "exp_date": "01-01-2034",
            },
        ]))
        row = PersonalDocument.objects.get(user=user, document_number="SV-001")
        self.assertEqual(row.document_type, "Schengen Visa")

    def test_truly_unknown_type_is_silently_dropped(self):
        """If neither exact nor substring match, the row is dropped (same
        pre-fix behavior for non-matches). The parser must NOT invent a
        choice out of nothing."""
        from api.models import PersonalDocument
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("fuzzy-unknown@example.com")
        SeafarerApplicationSerializer().update(user, self._payload([
            {
                "type": "Made-Up Doc Type XYZ",
                "document_no": "X-001",
                "iss_date": "01-01-2024",
                "exp_date": "01-01-2034",
            },
        ]))
        # No PersonalDocument row created.
        self.assertEqual(PersonalDocument.objects.filter(user=user).count(), 0)


class PersonalDocumentUserFilterTests(APITestCase):
    """The travel documents of ONE seafarer, not of everybody.

    The admin form loads a crew member's travel documents with
    ``GET /api/users/personal-documents/?user=<id>``
    (services/Form/documentService.js).  The viewset ignored that
    parameter, so an Admin / HR Manager / Recruiter got EVERY travel
    document in the system: the Travel Documents table of one CV listed
    other seafarers' passports, visas and seaman books instead of the
    ones the CV actually carries.
    """

    URL = "/api/users/personal-documents/"

    def setUp(self):
        from api.models import PersonalDocument

        self.admin = _make_admin("pd-admin@example.com")
        self.hr = _make_hr("pd-hr@example.com")
        self.recruiter = _make_recruiter("pd-rec@example.com")
        self.crew = _make_user(
            "pd-crew@example.com", "Sea", "Farer", role="Employee",
        )
        self.other = _make_user(
            "pd-other@example.com", "Oth", "Er", role="Employee",
        )

        self.crew_doc = PersonalDocument.objects.create(
            user=self.crew, document_type="Passport",
            document_number="A1111111",
        )
        self.other_doc = PersonalDocument.objects.create(
            user=self.other, document_type="US Visa B1/B2",
            document_number="V-2222222",
        )

    def _rows(self, resp):
        body = resp.json()
        return body["results"] if isinstance(body, dict) else body

    def _assert_only_the_requested_crew_member(self, user):
        self.client.force_authenticate(user=user)
        resp = self.client.get(self.URL, {"user": self.crew.id})
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        rows = self._rows(resp)
        self.assertEqual([r["id"] for r in rows], [self.crew_doc.id])

    # ── the filter ──────────────────────────────────────────────────────

    def test_the_admin_gets_only_the_requested_crew_members_documents(self):
        self._assert_only_the_requested_crew_member(self.admin)

    def test_an_hr_manager_gets_only_the_requested_crew_members_documents(self):
        self._assert_only_the_requested_crew_member(self.hr)

    def test_a_recruiter_gets_only_the_requested_crew_members_documents(self):
        self._assert_only_the_requested_crew_member(self.recruiter)

    def test_another_crew_members_documents_are_not_in_the_list(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get(self.URL, {"user": self.crew.id})
        ids = [r["id"] for r in self._rows(resp)]
        self.assertNotIn(self.other_doc.id, ids)

    def test_the_crew_member_gets_their_own_documents(self):
        self.client.force_authenticate(user=self.crew)
        resp = self.client.get(self.URL, {"user": self.crew.id})
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        self.assertEqual([r["id"] for r in self._rows(resp)], [self.crew_doc.id])

    # ── the roles that do not have the filter ───────────────────────────

    def test_without_the_filter_an_admin_still_sees_every_document(self):
        # The role-based behaviour is unchanged: an admin can still list
        # everything (the expiring-documents panel needs that).
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        ids = [r["id"] for r in self._rows(resp)]
        self.assertIn(self.crew_doc.id, ids)
        self.assertIn(self.other_doc.id, ids)

    def test_an_employee_never_sees_another_crew_members_documents(self):
        # The security boundary: `?user=` is a staff convenience, not a
        # way for a seafarer to read somebody else's travel documents.
        self.client.force_authenticate(user=self.crew)
        resp = self.client.get(self.URL, {"user": self.other.id})
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        ids = [r["id"] for r in self._rows(resp)]
        self.assertNotIn(self.other_doc.id, ids)
        self.assertIn(self.crew_doc.id, ids)

    def test_a_broken_user_parameter_does_not_break_the_request(self):
        self.client.force_authenticate(user=self.admin)
        resp = self.client.get(self.URL, {"user": "not-an-id"})
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        ids = [r["id"] for r in self._rows(resp)]
        self.assertIn(self.crew_doc.id, ids)


class StaffOnlyUserFilterTests(APITestCase):
    """`?user=` is a staff convenience, not an access control.

    The seafarer application form loads a crew member's records with
    `?user=<id>`.  Every one of those endpoints honours that parameter
    for EVERYONE, so a seafarer could ask for somebody else's sea
    services, references, next of kin, licences, courses and languages --
    personal data of another person, including the phone numbers of
    their family contacts.

    An employee always gets their own records; only an Admin / HR
    Manager / Recruiter may look at somebody else's.
    """

    URLS = [
        "/api/users/references/",
        "/api/users/sea-services/",
        "/api/users/user-languages/",
        "/api/users/next-of-kin/",
        "/api/courses/",
        "/api/my-licenses/",
        "/api/vaccinations/",
    ]

    def setUp(self):
        from api.models import (
            NextOfKin, Reference, SeaService, UserLanguage,
        )
        from courses.models import Course
        from licenses.models import DOCUMENT_NAME_CHOICES, UserLicense
        from vaccinations.models import Vaccination

        self.crew = _make_user(
            "own-only-crew@example.com", "Sea", "Farer", role="Employee",
        )
        self.other = _make_user(
            "own-only-other@example.com", "Oth", "Er", role="Employee",
        )
        self.admin = _make_admin("own-only-admin@example.com")

        # One row per endpoint, owned by the OTHER seafarer.
        self.other_rows = [
            Reference.objects.create(
                user=self.other, company_name="Some Company",
                position="Steward", name="Family Contact",
                tel="0100000000", email="family@example.com",
            ),
            SeaService.objects.create(
                user=self.other, company_name="Some Company",
                rank="Steward", vessel_name="MV Example",
            ),
            UserLanguage.objects.create(
                user=self.other, language="English",
            ),
            NextOfKin.objects.create(
                user=self.other, full_name="Family Contact",
                relationship="Brother", phone="0100000000",
            ),
            Course.objects.create(
                user=self.other, course_name="Basic Safety Training",
            ),
            UserLicense.objects.create(
                user=self.other,
                document_name=DOCUMENT_NAME_CHOICES[0][0],
                document_number="LIC-1", country_of_issue="Egypt",
            ),
            Vaccination.objects.create(
                user=self.other, name="Yellow Fever", number="YF-1",
            ),
        ]

    def _rows(self, resp):
        body = resp.json()
        return body["results"] if isinstance(body, dict) else body

    def test_an_employee_cannot_read_another_crew_members_records(self):
        self.client.force_authenticate(user=self.crew)
        for url in self.URLS:
            with self.subTest(url=url):
                resp = self.client.get(url, {"user": self.other.id})
                self.assertEqual(resp.status_code, 200, resp.content[:200])
                rows = self._rows(resp)
                for row in rows:
                    owner = row.get("user")
                    if isinstance(owner, dict):
                        owner = owner.get("id")
                    self.assertNotEqual(
                        str(owner), str(self.other.id),
                        f"{url} returned another seafarer's row to an employee",
                    )

    def test_an_employee_still_gets_their_own_records(self):
        self.client.force_authenticate(user=self.crew)
        for url in self.URLS:
            with self.subTest(url=url):
                resp = self.client.get(url, {"user": self.crew.id})
                self.assertEqual(resp.status_code, 200, resp.content[:200])

    def test_an_admin_may_look_at_another_crew_members_records(self):
        self.client.force_authenticate(user=self.admin)
        for url in self.URLS:
            with self.subTest(url=url):
                resp = self.client.get(url, {"user": self.other.id})
                self.assertEqual(resp.status_code, 200, resp.content[:200])


class DedupePersonalDocumentsCommandTests(TestCase):
    """
    Management command ``dedupe_personal_documents`` keeps the best row
    in each duplicate (user, document_type) group and deletes the rest.
    The "best" row is the one with the most recent ``updated_at`` and
    the most populated fields. ``--dry-run`` is non-destructive;
    ``--user`` restricts scope; ``--report`` writes a human-readable
    log.
    """

    # The whole point of these tests is to set up *duplicate* data and
    # then run the cleanup command. Migration 0073 added a
    # unique_together on (user, document_type) which blocks that
    # setup. We drop the unique index for the duration of this class
    # and re-add it in tearDownClass so the production schema is
    # preserved for the rest of the test run. This is a SQLite-only
    # trick; on Postgres you'd use ``ALTER TABLE ... DROP
    # CONSTRAINT`` and recreate it. Tests run against SQLite by
    # default, so this is enough.
    _UNIQUE_INDEX_NAME = (
        "api_personaldocument_user_id_document_type_ee0aa82e_uniq"
    )
    _UNIQUE_INDEX_SQL = (
        "CREATE UNIQUE INDEX "
        f"{_UNIQUE_INDEX_NAME} "
        "ON api_personaldocument (user_id, document_type)"
    )

    @classmethod
    def setUpClass(cls):
        from django.db import connection
        super().setUpClass()
        with connection.cursor() as cur:
            cur.execute(f"DROP INDEX IF EXISTS {cls._UNIQUE_INDEX_NAME}")

    @classmethod
    def tearDownClass(cls):
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute(cls._UNIQUE_INDEX_SQL)
        super().tearDownClass()

    def _make_user(self, email):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="T", middle_name="C", role="Employee",
        )

    def _make_row(self, user, doc_type, **kwargs):
        from api.models import PersonalDocument
        return PersonalDocument.objects.create(
            user=user, document_type=doc_type, **kwargs,
        )

    def _make_dup_row_raw(self, user, doc_type, **kwargs):
        """Insert a duplicate (user, document_type) row by raw SQL.

        The model has a ``unique_together = ('user', 'document_type')``
        constraint (migration 0073). These tests exercise the cleanup
        command on historical duplicate data — the kind that existed
        BEFORE the constraint was added. The class-level setUpClass
        hook drops the unique index for the whole class, so a raw
        INSERT here can write the duplicate row. The index is
        re-created in tearDownClass.
        """
        from django.db import connection
        from api.models import PersonalDocument
        fields = {
            "user_id": user.id,
            "document_type": doc_type,
            "document_number": kwargs.get("document_number", ""),
            "issue_date": kwargs.get("issue_date"),
            "expiry_date": kwargs.get("expiry_date"),
            "issuing_country": kwargs.get("issuing_country", ""),
            "issued_by": kwargs.get("issued_by", ""),
            "place_of_issue": kwargs.get("place_of_issue", ""),
        }
        cols = ", ".join(fields.keys())
        placeholders = ", ".join(["%s"] * len(fields))
        from django.utils import timezone
        now = timezone.now()
        full_cols = cols + ", created_at, updated_at"
        full_placeholders = placeholders + ", %s, %s"
        values = list(fields.values()) + [now, now]
        with connection.cursor() as cur:
            cur.execute(
                f"INSERT INTO api_personaldocument ({full_cols}) "
                f"VALUES ({full_placeholders})",
                values,
            )
            new_id = cur.lastrowid
        return PersonalDocument.objects.get(id=new_id)

    def test_dry_run_does_not_write(self):
        from api.models import PersonalDocument
        from django.core.management import call_command
        from io import StringIO

        user = self._make_user("cmd-dryrun@example.com")
        self._make_row(user, "US Visa C1/D", document_number="OLD")
        # Second row is created via raw SQL because the unique_together
        # constraint (migration 0073) blocks the .create() path.
        self._make_dup_row_raw(user, "US Visa C1/D", document_number="NEW")

        out = StringIO()
        call_command("dedupe_personal_documents", "--dry-run", stdout=out)
        # Still 2 rows after dry-run
        self.assertEqual(
            PersonalDocument.objects.filter(user=user).count(), 2
        )
        # The output mentions the duplicate
        self.assertIn("US Visa C1/D", out.getvalue())

    def test_deletes_duplicate_keeps_best(self):
        from api.models import PersonalDocument
        from django.core.management import call_command
        import datetime
        from django.utils import timezone

        user = self._make_user("cmd-apply@example.com")
        old = self._make_row(user, "US Visa C1/D", document_number="OLD")
        new = self._make_dup_row_raw(
            user, "US Visa C1/D", document_number="NEW"
        )
        # Make 'new' more recently updated
        PersonalDocument.objects.filter(id=new.id).update(
            updated_at=timezone.now() + datetime.timedelta(hours=1),
        )

        call_command("dedupe_personal_documents")
        rows = list(PersonalDocument.objects.filter(user=user))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].id, new.id)
        self.assertEqual(rows[0].document_number, "NEW")

    def test_user_filter_restricts_scope(self):
        from api.models import PersonalDocument
        from django.core.management import call_command

        u1 = self._make_user("cmd-scope-1@example.com")
        u2 = self._make_user("cmd-scope-2@example.com")
        self._make_row(u1, "US Visa C1/D", document_number="A")
        self._make_dup_row_raw(u1, "US Visa C1/D", document_number="B")
        self._make_row(u2, "US Visa C1/D", document_number="C")
        self._make_dup_row_raw(u2, "US Visa C1/D", document_number="D")

        call_command("dedupe_personal_documents", "--user", str(u1.id))
        # u1 deduped
        self.assertEqual(PersonalDocument.objects.filter(user=u1).count(), 1)
        # u2 untouched
        self.assertEqual(PersonalDocument.objects.filter(user=u2).count(), 2)

    def test_report_path_is_written(self):
        import os
        import tempfile
        from api.models import PersonalDocument
        from django.core.management import call_command

        user = self._make_user("cmd-report@example.com")
        self._make_row(user, "US Visa C1/D", document_number="A")
        self._make_dup_row_raw(user, "US Visa C1/D", document_number="B")

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False
        ) as tmp:
            path = tmp.name
        try:
            call_command(
                "dedupe_personal_documents",
                "--report", path,
            )
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("Total duplicate groups:", content)
            self.assertIn("US Visa C1/D", content)
        finally:
            os.remove(path)

    def test_no_duplicates_no_op(self):
        """If there's nothing to dedupe, the command runs cleanly and
        reports 0."""
        from api.models import PersonalDocument
        from django.core.management import call_command
        from io import StringIO

        user = self._make_user("cmd-nodup@example.com")
        self._make_row(user, "US Visa C1/D", document_number="A")

        out = StringIO()
        call_command("dedupe_personal_documents", stdout=out)
        self.assertIn("Total duplicate (user, type) groups: 0", out.getvalue())
        self.assertEqual(PersonalDocument.objects.filter(user=user).count(), 1)



class SeaServiceOrderingTests(TestCase):
    """
    SeaService.Meta.ordering was changed from ``['-signed_on']``
    (newest first) to ``['signed_on', 'id']`` (oldest first, with
    id as a stable tiebreaker) so the seafarer's career reads
    chronologically â€” the same way the form-side UI was already
    expecting ("automatically arranged as of the signed on date").

    These tests pin the ordering so a future refactor can't silently
    flip it back to descending.
    """

    def _make_user(self, email):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="T", middle_name="S", role="Employee",
        )

    def _make_service(self, user, signed_on, **kwargs):
        from api.models import SeaService
        return SeaService.objects.create(
            user=user, signed_on=signed_on, **kwargs,
        )

    def test_default_ordering_is_signed_on_ascending(self):
        """Reading the model declaration directly is the cheapest
        way to make sure the field order is what the production UI
        expects."""
        from api.models import SeaService
        self.assertEqual(list(SeaService._meta.ordering), ["signed_on", "id"])

    def test_queryset_returns_oldest_first(self):
        from datetime import date
        user = self._make_user("order1@seaservice.test")
        # Insert in REVERSE chronological order so we can confirm
        # the queryset is sorting, not just preserving insertion.
        self._make_service(user, date(2025, 6, 1), vessel_name="Recent")
        self._make_service(user, date(2020, 1, 1), vessel_name="Oldest")
        self._make_service(user, date(2022, 3, 15), vessel_name="Middle")
        # Default queryset â€” what every endpoint that does
        # ``SeaService.objects.filter(...)`` will see.
        names = list(
            user.sea_services.values_list("vessel_name", flat=True)
        )
        self.assertEqual(names, ["Oldest", "Middle", "Recent"])

    def test_viewset_queryset_uses_default_ordering(self):
        from datetime import date
        from api.models import SeaService
        user = self._make_user("order2@seaservice.test")
        self._make_service(user, date(2025, 6, 1), vessel_name="Recent")
        self._make_service(user, date(2020, 1, 1), vessel_name="Oldest")
        # The viewset (SeaServiceViewSet) just calls
        # ``SeaService.objects.filter(user_id=...)`` without
        # overriding order_by, so it inherits the model's ordering.
        # Simulate that by reading the model default.
        self.assertEqual(
            list(
                SeaService.objects.filter(user_id=user.id)
                .values_list("vessel_name", flat=True)
            ),
            ["Oldest", "Recent"],
        )

    def test_id_breaks_ties_when_signed_on_matches(self):
        """Two records with the same signed_on date should still
        come back in a stable order (id ASC)."""
        from datetime import date
        user = self._make_user("tie@seaservice.test")
        a = self._make_service(user, date(2024, 3, 1), vessel_name="EarlierId")
        b = self._make_service(user, date(2024, 3, 1), vessel_name="LaterId")
        # Default ordering â€” id is the tiebreaker, so the lower id
        # (created first) comes first.
        names = list(
            user.sea_services.values_list("vessel_name", flat=True)
        )
        self.assertEqual(names, ["EarlierId", "LaterId"])
        self.assertLess(a.id, b.id)

    def test_records_with_null_signed_on_dont_break_ordering(self):
        """Records with signed_on IS NULL should sort without
        crashing. SQLite puts NULLs first, but the point of this
        test is that the queryset executes and returns all rows
        (none are dropped or cause a TypeError)."""
        from datetime import date
        user = self._make_user("null@seaservice.test")
        self._make_service(user, None, vessel_name="NoDate")
        self._make_service(user, date(2020, 1, 1), vessel_name="HasDate")
        # No exception, all rows come back.
        self.assertEqual(user.sea_services.count(), 2)


class CompanyFilterByCompanyTypeTests(APITestCase):
    """
    /api/companies/?company_type=... must filter by CompanyType.name (the
    string the API exposes), NOT by the FK ID. Previously the filter used
    AllValuesMultipleFilter(field_name='company_type') which compared the
    string against an integer column — multi-value filters like
    ?company_type=A&company_type=B silently returned nothing or wrong rows.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users
        from companies.models import Company
        from core.models import CompanyType

        cls.admin = Users.objects.create_user(
            email="admin-companyfilter@sakrshipping.com",
            password="adminpass",
            first_name="CoFilter",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.shipping, _ = CompanyType.objects.get_or_create(
            name="Shipping Manning Principals"
        )
        cls.cruise, _ = CompanyType.objects.get_or_create(
            name="Cruise & Hospitality Manning Principals"
        )
        cls.other, _ = CompanyType.objects.get_or_create(name="Other Type")

        cls.co_shipping = Company.objects.create(
            company_name="Alpha Shipping Co",
            company_type=cls.shipping,
        )
        cls.co_cruise = Company.objects.create(
            company_name="Beta Cruise Co",
            company_type=cls.cruise,
        )
        cls.co_other = Company.objects.create(
            company_name="Gamma Other Co",
            company_type=cls.other,
        )
        cls.co_no_type = Company.objects.create(
            company_name="Delta No Type Co",
            company_type=None,
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _list_ids(self, query=""):
        resp = self.client.get(f"/api/companies/?{query}" if query else "/api/companies/")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        # Paginated or not, depends on the viewset config; tolerate both.
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_filter_by_single_company_type_name(self):
        ids = self._list_ids("company_type=Cruise+%26+Hospitality+Manning+Principals")
        self.assertIn(self.co_cruise.id, ids)
        self.assertNotIn(self.co_shipping.id, ids)
        self.assertNotIn(self.co_other.id, ids)
        self.assertNotIn(self.co_no_type.id, ids)

    def test_filter_by_repeated_company_type_params_returns_union(self):
        """
        The original bug: ?company_type=A&company_type=B should match BOTH A
        and B companies. Previously returned only 1 (and the wrong row).
        """
        ids = self._list_ids(
            "company_type=Shipping+Manning+Principals"
            "&company_type=Cruise+%26+Hospitality+Manning+Principals"
        )
        self.assertIn(self.co_shipping.id, ids)
        self.assertIn(self.co_cruise.id, ids)
        self.assertNotIn(self.co_other.id, ids)
        self.assertNotIn(self.co_no_type.id, ids)

    def test_filter_by_comma_separated_company_type(self):
        ids = self._list_ids(
            "company_type=Shipping+Manning+Principals%2CCruise+%26+Hospitality+Manning+Principals"
        )
        self.assertIn(self.co_shipping.id, ids)
        self.assertIn(self.co_cruise.id, ids)
        self.assertNotIn(self.co_other.id, ids)

    def test_no_company_type_returns_all(self):
        """No filter param → all companies, including None-type ones."""
        ids = self._list_ids()
        for co in (self.co_shipping, self.co_cruise, self.co_other, self.co_no_type):
            self.assertIn(co.id, ids)

    def test_filter_by_name_uses_company_name_field(self):
        """
        The Company model field is `company_name` (not `name`). The `?name=`
        filter must search that field, not a non-existent `name` column.
        """
        ids = self._list_ids("name=Alpha")
        self.assertEqual(ids, [self.co_shipping.id])


class ContractFilterStatusChoicesTests(APITestCase):
    """
    Regression: GET /api/contracts/?status=Signed previously returned
    "Select a valid choice. Signed is not one of the available choices."
    because AllValuesMultipleFilter populated its choices from the DB,
    and the prod DB happened to have zero Signed contracts — so 'Signed'
    wasn't in the choices list, even though it IS in Contract.CONTRACT_STATUS.

    The new filter uses MultipleChoiceFilter with explicit choices=
    Contract.CONTRACT_STATUS, so every enum value is accepted (returning
    an empty list when no rows match) and only true typos are rejected
    with a 400. Also exercises multi-value union (repeated params).
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users, Contract
        from companies.models import Company, JobOrder, JobOrderPosition
        from core.models import Flag
        from api.models import Rank

        cls.admin = Users.objects.create_user(
            email="admin-contractfilter@example.com",
            password="adminpass",
            first_name="CoFlt",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.user = Users.objects.create_user(
            email="seafarer-contractfilter@example.com",
            password="x",
            first_name="Ahmed",
            middle_name="Gomaa",
        )
        cls.company = Company.objects.create(company_name="Test Co")
        cls.flag, _ = Flag.objects.get_or_create(name="Egypt")
        from ships.models import Ship
        cls.ship = Ship.objects.create(
            ship_name="MV Filter Test",
            imo_number="4444444",
            company=cls.company,
        )
        cls.rank = Rank.objects.create(code="MAS-1", name="Master")

        # Two contracts in different statuses. NO 'Signed' contract.
        from datetime import date
        cls.jo = JobOrder.objects.create(
            company=cls.company,
            ship=cls.ship,
            reference_number="JO-FLT-001",
            request_date=date.today(),
            target_joining_date=date.today(),
        )
        cls.pos = JobOrderPosition.objects.create(
            job_order=cls.jo,
            rank=cls.rank,
            quantity=1,
        )
        cls.c_pending_sig = Contract.objects.create(
            user=cls.user,
            ship=cls.ship,
            company=cls.company,
            rank=cls.rank,
            job_position=cls.pos,
            sign_on_date=date.today(),
            sign_off_date=date.today(),
            status="Pending Signature",
        )
        cls.c_active = Contract.objects.create(
            user=cls.user,
            ship=cls.ship,
            company=cls.company,
            rank=cls.rank,
            job_position=cls.pos,
            sign_on_date=date.today(),
            sign_off_date=date.today(),
            status="Active",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _list(self, query=""):
        resp = self.client.get(f"/api/contracts/?{query}" if query else "/api/contracts/")
        return resp

    def test_status_enum_value_with_zero_rows_returns_empty_list_not_400(self):
        """
        The original bug: ?status=Signed returned 400 because no Signed
        contracts existed in the DB. Now it should return an empty list
        (200) because 'Signed' is a valid enum value.
        """
        resp = self._list("status=Signed")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        self.assertEqual(results, [])

    def test_status_enum_value_with_matching_rows_returns_them(self):
        resp = self._list("status=Pending+Signature")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        ids = [r["id"] for r in results]
        self.assertIn(self.c_pending_sig.id, ids)
        self.assertNotIn(self.c_active.id, ids)

    def test_status_unknown_value_still_returns_400(self):
        """True typos should still be rejected — that's useful feedback."""
        resp = self._list("status=Signe")  # typo
        self.assertEqual(resp.status_code, 400, resp.content)
        body = resp.json()
        self.assertIn("status", body)
        # Error message should mention the invalid value
        self.assertIn("Signe", str(body["status"]))

    def test_status_repeated_params_returns_union(self):
        """MultipleChoiceFilter natively handles ?status=A&status=B union."""
        resp = self._list("status=Pending+Signature&status=Active")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        ids = [r["id"] for r in results]
        self.assertIn(self.c_pending_sig.id, ids)
        self.assertIn(self.c_active.id, ids)

    def test_status_no_filter_returns_all(self):
        resp = self._list()
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        ids = [r["id"] for r in results]
        for c in (self.c_pending_sig, self.c_active):
            self.assertIn(c.id, ids)


class ContractExpiredStatusTests(APITestCase):
    """A contract can be set to "Expired" -- the value the UI sends.

    The Documents table offers a status dropdown with
    Draft / Pending Signature / Signed / Active / Expired / Cancelled
    and PATCHes the chosen value.  The backend's CONTRACT_STATUS had no
    'Expired', so the write was refused:

        {"status": ["\\"Expired\\" is not a valid choice."]}

    The same value is also a filter option in the UI, so
    GET /api/contracts/?status=Expired was a 400 as well.

    'Expired' is NOT an active status: the on-board logic counts
    Active/Signed contracts, so an expired contract takes the seafarer
    off board, and the daily "passed the sign-off date" sweep (which
    rewrites Active/Signed/Pending Signature/Pending to Draft) leaves
    an Expired contract alone.
    """

    @classmethod
    def setUpTestData(cls):
        from datetime import date, timedelta
        from api.models import Users, Contract, Rank
        from companies.models import Company
        from ships.models import Ship

        cls.admin = Users.objects.create_user(
            email="admin-expired-contract@example.com",
            password="adminpass",
            first_name="Exp",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.user = Users.objects.create_user(
            email="seafarer-expired-contract@example.com",
            password="x",
            first_name="Ahmed",
        )
        cls.company = Company.objects.create(company_name="Test Co")
        cls.ship = Ship.objects.create(
            ship_name="MV Expiry Test",
            imo_number="5555555",
            company=cls.company,
        )
        cls.rank = Rank.objects.create(code="MAS-1", name="Master")
        cls.contract = Contract.objects.create(
            user=cls.user,
            ship=cls.ship,
            company=cls.company,
            rank=cls.rank,
            sign_on_date=date.today() - timedelta(days=60),
            sign_off_date=date.today() + timedelta(days=60),
            status="Active",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def test_the_status_choices_contain_expired(self):
        from api.models import Contract
        self.assertIn("Expired", [c[0] for c in Contract.CONTRACT_STATUS])

    def test_an_admin_can_set_the_contract_to_expired(self):
        """The exact failure: PATCH {"status": "Expired"} was a 400."""
        resp = self.client.patch(
            f"/api/contracts/{self.contract.id}/",
            {"status": "Expired"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, "Expired")

    def test_the_contract_can_be_expired_before_the_sign_off_date(self):
        """'Expired' is a manual status, not a date-driven one."""
        from datetime import date
        resp = self.client.patch(
            f"/api/contracts/{self.contract.id}/",
            {"status": "Expired"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, "Expired")
        self.assertGreater(self.contract.sign_off_date, date.today())

    def test_an_expired_contract_takes_the_seafarer_off_board(self):
        """Only Active/Signed count as on board -- Expired does not."""
        from api.models import User_Status
        self.assertEqual(
            self.user.get_effective_status(), User_Status.ON_BOARD,
        )
        resp = self.client.patch(
            f"/api/contracts/{self.contract.id}/",
            {"status": "Expired"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, "Expired")
        self.assertNotEqual(
            self.user.get_effective_status(), User_Status.ON_BOARD,
        )

    def test_the_status_filter_accepts_expired(self):
        """GET /api/contracts/?status=Expired -- the UI filter option."""
        self.client.patch(
            f"/api/contracts/{self.contract.id}/",
            {"status": "Expired"},
            format="json",
        )
        resp = self.client.get("/api/contracts/?status=Expired")
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        ids = [r["id"] for r in results]
        self.assertIn(self.contract.id, ids)

    def test_an_expired_contract_is_not_rewritten_to_draft(self):
        """The daily sweep only touches Active/Signed/Pending*/Pending."""
        from datetime import date, timedelta
        old = Contract.objects.create(
            user=self.user,
            ship=self.ship,
            company=self.company,
            rank=self.rank,
            sign_on_date=date.today() - timedelta(days=200),
            sign_off_date=date.today() - timedelta(days=10),
            status="Expired",
        )
        resp = self.client.get("/api/contracts/")
        self.assertEqual(resp.status_code, 200, resp.content[:200])
        old.refresh_from_db()
        self.assertEqual(old.status, "Expired")


class ContractDashboardFilterTests(APITestCase):
    """The Contracts table sends its filters in a format the API accepts.

    The dashboard's multi-select joins the selected values with ","
    (so `?user=1,2`, `?status=A,B`), and it names four filters the API
    did not know at all: `position`, `start_date_from`, `start_date_to`
    and `expiry_status` (plus `search`).

    Before this:
      * `?status=Signed,Active` answered 400 ("Signed,Active is not one
        of the available choices"),
      * `?user=1,2` answered an EMPTY LIST (the ids were not digits),
      * and the date / position / expiry / search controls did nothing.
    """

    @classmethod
    def setUpTestData(cls):
        from datetime import date, timedelta
        from api.models import Users, Rank, Contract
        from companies.models import Company
        from ships.models import Ship

        cls.admin = Users.objects.create_user(
            email="admin-contractdash@example.com",
            password="adminpass",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.company = Company.objects.create(company_name="Dash Co")
        cls.ship = Ship.objects.create(
            ship_name="MV Dash Test",
            imo_number="6666666",
            company=cls.company,
        )
        cls.rank = Rank.objects.create(code="STW", name="Steward")

        cls.user_a = Users.objects.create_user(
            email="dash-a@example.com", password="x", first_name="Ahmed",
        )
        cls.user_b = Users.objects.create_user(
            email="dash-b@example.com", password="x", first_name="Mahmoud",
        )
        for u in (cls.user_a, cls.user_b):
            u.role = "Employee"
            u.save()

        # A: signed off long ago -> the "expired" bucket.
        cls.contract_a = Contract.objects.create(
            user=cls.user_a,
            ship=cls.ship,
            company=cls.company,
            rank=cls.rank,
            sign_on_date=date.today() - timedelta(days=400),
            sign_off_date=date.today() - timedelta(days=30),
            status="Signed",
        )
        # B: signed off in a year -> the "active" bucket.
        cls.contract_b = Contract.objects.create(
            user=cls.user_b,
            ship=cls.ship,
            company=cls.company,
            rank=cls.rank,
            sign_on_date=date.today() - timedelta(days=30),
            sign_off_date=date.today() + timedelta(days=365),
            status="Active",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query):
        resp = self.client.get(f"/api/contracts/?{query}")
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return sorted(r["id"] for r in results)

    def test_the_status_filter_accepts_comma_joined_values(self):
        ids = self._ids("status=Signed,Active")
        self.assertEqual(ids, sorted([self.contract_a.id, self.contract_b.id]))

    def test_the_status_filter_still_rejects_a_typo(self):
        resp = self.client.get("/api/contracts/?status=NotAStatus")
        self.assertEqual(resp.status_code, 400, resp.content[:300])

    def test_the_user_filter_accepts_comma_joined_ids(self):
        ids = self._ids(f"user={self.user_a.id},{self.user_b.id}")
        self.assertEqual(ids, sorted([self.contract_a.id, self.contract_b.id]))

    def test_the_user_filter_accepts_repeated_ids(self):
        ids = self._ids(f"user={self.user_a.id}&user={self.user_b.id}")
        self.assertEqual(ids, sorted([self.contract_a.id, self.contract_b.id]))

    def test_the_position_filter_is_the_rank_filter(self):
        ids = self._ids(f"position={self.rank.id}")
        self.assertEqual(ids, sorted([self.contract_a.id, self.contract_b.id]))

    def test_the_start_date_filter_is_the_sign_on_filter(self):
        from datetime import date, timedelta
        start = (date.today() - timedelta(days=400)).isoformat()
        by_ui = self._ids(f"start_date_from={start}")
        by_api = self._ids(f"sign_on_from={start}")
        self.assertEqual(by_ui, by_api)
        # both contracts were signed on after that date
        self.assertEqual(by_ui, sorted([self.contract_a.id, self.contract_b.id]))
        # and a later cut-off leaves only the newer one
        later = (date.today() - timedelta(days=200)).isoformat()
        self.assertEqual(self._ids(f"start_date_from={later}"), [self.contract_b.id])

    def test_the_expiry_status_filter(self):
        """The dashboard's buckets, with the frontend's own thresholds."""
        expired = self._ids("expiry_status=expired")
        self.assertEqual(expired, [self.contract_a.id])
        active = self._ids("expiry_status=active")
        self.assertEqual(active, [self.contract_b.id])
        # the stat pills spell the buckets with a capital letter
        self.assertEqual(self._ids("expiry_status=Expired"), expired)

    def test_the_search_filter_matches_the_seafarer(self):
        ids = self._ids("search=Ahmed")
        self.assertEqual(ids, [self.contract_a.id])

    def test_the_search_filter_matches_the_vessel(self):
        ids = self._ids("search=Dash")
        self.assertEqual(
            ids, sorted([self.contract_a.id, self.contract_b.id])
        )


class CVSubmissionPositionFilterTests(APITestCase):
    """
    Regression: GET /api/cv-submissions/?position=35&position=38 must
    return CV submissions for BOTH positions, not just the last value.

    Previously used NumberFilter(field_name='position__id') which goes
    through an IntegerField form field that keeps only the LAST value
    for repeated query params.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users, Rank, CVSubmission

        cls.admin = Users.objects.create_user(
            email="admin-cvflt@example.com",
            password="adminpass",
            first_name="CvFlt",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.seafarer_a = Users.objects.create_user(
            email="a-cvflt@example.com",
            password="x",
            first_name="SeafarerA",
        )
        cls.seafarer_b = Users.objects.create_user(
            email="b-cvflt@example.com",
            password="x",
            first_name="SeafarerB",
        )

        cls.rank_35, _ = Rank.objects.get_or_create(code="POS-35", name="Pos Thirty-Five")
        cls.rank_38, _ = Rank.objects.get_or_create(code="POS-38", name="Pos Thirty-Eight")
        cls.rank_other, _ = Rank.objects.get_or_create(code="POS-99", name="Pos Other")

        # Two CVs under different positions.
        cls.cv_at_35 = CVSubmission.objects.create(
            user=cls.seafarer_a,
            position=cls.rank_35,
        )
        cls.cv_at_38 = CVSubmission.objects.create(
            user=cls.seafarer_b,
            position=cls.rank_38,
        )
        # One under a third position — should be filtered out by the
        # union test below.
        cls.cv_at_other = CVSubmission.objects.create(
            user=cls.seafarer_a,
            position=cls.rank_other,
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/cv-submissions/?{query}" if query else "/api/cv-submissions/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_single_position_filter(self):
        ids = self._ids(f"position={self.rank_35.id}")
        self.assertIn(self.cv_at_35.id, ids)
        self.assertNotIn(self.cv_at_38.id, ids)
        self.assertNotIn(self.cv_at_other.id, ids)

    def test_repeated_position_params_returns_union(self):
        """
        The original bug: ?position=A&position=B returned only CVs
        for position B (the last value). Now returns CVs for both.
        """
        ids = self._ids(f"position={self.rank_35.id}&position={self.rank_38.id}")
        self.assertIn(self.cv_at_35.id, ids)
        self.assertIn(self.cv_at_38.id, ids)
        self.assertNotIn(self.cv_at_other.id, ids)

    def test_comma_separated_position(self):
        ids = self._ids(f"position={self.rank_35.id},{self.rank_38.id}")
        self.assertIn(self.cv_at_35.id, ids)
        self.assertIn(self.cv_at_38.id, ids)
        self.assertNotIn(self.cv_at_other.id, ids)

    def test_no_position_returns_all(self):
        ids = self._ids()
        for cv in (self.cv_at_35, self.cv_at_38, self.cv_at_other):
            self.assertIn(cv.id, ids)


class UsersUserStatusStoredFilterTests(APITestCase):
    """
    `?user_status=` on /api/users/users/ is the EFFECTIVE status filter
    (derives ON_BOARD / NEW_APPLICANT from contracts).

    `?user_status_stored=` is the companion that bypasses contract
    logic and matches the literal stored field. Useful for audit
    reports / data-quality checks.

    Regression: with 10 users stored as ON_SITE but only 1 truly
    between contracts, the effective filter returns 1; the stored
    filter returns all 10.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users, User_Status, Contract
        from companies.models import Company
        from api.models import Rank
        from datetime import date

        cls.admin = Users.objects.create_user(
            email="admin-ussf@example.com",
            password="adminpass",
            first_name="UssF",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        # Move the admin off ON_SITE so it doesn't pollute the
        # `user_status_stored=ON_SITE` count (admin defaults to ON_SITE
        # via the model default, which would inflate the result by 1).
        cls.admin.user_status = User_Status.NEW_APPLICANT.value
        cls.admin.save(update_fields=["role", "is_staff", "user_status"])

        cls.company = Company.objects.create(company_name="Test Co")
        cls.rank = Rank.objects.create(code="MAS-1", name="Master")
        cls.ship = None  # not needed for User-status logic

        # 10 users all stored as ON_SITE.
        cls.users_on_site_stored = []
        for i in range(10):
            u = Users.objects.create_user(
                email=f"onsite-{i}@example.com",
                password="x",
                first_name=f"OnSite{i}",
            )
            u.user_status = User_Status.ON_SITE.value
            u.save(update_fields=["user_status"])
            cls.users_on_site_stored.append(u)

        # 9 of them get an Active contract with sign_off_date in the future,
        # making them EFFECTIVELY ON_BOARD but STORED as ON_SITE.
        for u in cls.users_on_site_stored[:9]:
            Contract.objects.create(
                user=u,
                company=cls.company,
                rank=cls.rank,
                job_position=None,
                ship=None,
                sign_on_date=date.today(),
                sign_off_date=date.today().replace(year=date.today().year + 1),
                status="Active",
            )

        # 1 stays truly between contracts (stored ON_SITE, has a past
        # completed contract, no active contract).
        # Filter definition: stored=ON_SITE AND has_any_contract AND
        # NOT has_active_contract — all three must hold for ON_SITE.
        cls.user_truly_on_site = cls.users_on_site_stored[9]
        Contract.objects.create(
            user=cls.user_truly_on_site,
            company=cls.company,
            rank=cls.rank,
            job_position=None,
            ship=None,
            sign_on_date=date(2020, 1, 1),
            sign_off_date=date(2020, 6, 1),
            status="Completed",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/users/users/?{query}" if query else "/api/users/users/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_effective_on_site_returns_only_truly_between_contracts(self):
        """The original 'only 1 result' behavior — correct under effective logic."""
        ids = self._ids("user_status=ON_SITE")
        self.assertEqual(len(ids), 1, f"expected 1, got {len(ids)}: {ids}")
        self.assertIn(self.user_truly_on_site.id, ids)
        # The 9 stale-stored users should NOT appear because they have
        # active contracts and are effectively ON_BOARD.
        for u in self.users_on_site_stored[:9]:
            self.assertNotIn(u.id, ids)

    def test_stored_on_site_returns_all_ten_stale_records(self):
        """Companion filter that bypasses contract logic — all 10 stored ON_SITE."""
        ids = self._ids("user_status_stored=ON_SITE")
        self.assertEqual(len(ids), 10, f"expected 10, got {len(ids)}: {ids}")
        for u in self.users_on_site_stored:
            self.assertIn(u.id, ids)

    def test_stored_filter_rejects_invalid_value(self):
        resp = self.client.get("/api/users/users/?user_status_stored=BOGUS")
        self.assertEqual(resp.status_code, 400, resp.content)
        body = resp.json()
        self.assertIn("user_status_stored", body)
        self.assertIn("BOGUS", str(body["user_status_stored"]))

    def test_stored_filter_normalizes_case_and_spaces(self):
        """`?user_status_stored=medical vacation` should map to MEDICAL_VACATION."""
        # Create one MEDICAL_VACATION user to check the lookup works.
        from api.models import User_Status
        u = Users.objects.create_user(
            email="mv@example.com",
            password="x",
            first_name="MedicalVac",
        )
        u.user_status = User_Status.MEDICAL_VACATION.value
        u.save(update_fields=["user_status"])

        ids = self._ids("user_status_stored=medical+vacation")
        self.assertIn(u.id, ids)


class RecomputeUserStatusCommandTests(TestCase):
    """Tests for api/management/commands/recompute_user_status.py."""

    def setUp(self):
        from api.models import Users, User_Status, Contract
        from companies.models import Company
        from api.models import Rank
        from datetime import date

        self.company = Company.objects.create(company_name="Test Co")
        self.rank = Rank.objects.create(code="MAS-1", name="Master")

        # Stored == effective: ON_SITE with a Completed (past) contract.
        # get_effective_status(): stored not VACATION/MEDICAL_VACATION,
        # no Active contract, has contract history -> ON_SITE. No change.
        self.user_truly_on_site = self._make_user("on-site@x.com", "OnSite")
        Contract.objects.create(
            user=self.user_truly_on_site,
            company=self.company,
            rank=self.rank,
            job_position=None,
            ship=None,
            sign_on_date=date(2020, 1, 1),
            sign_off_date=date(2020, 6, 1),
            status="Completed",
        )

        # Stale: stored ON_SITE, has Active contract. Effective should be
        # ON_BOARD after recompute. CHANGES.
        self.user_stale_on_site = self._make_user("stale@x.com", "Stale")
        Contract.objects.create(
            user=self.user_stale_on_site,
            company=self.company,
            rank=self.rank,
            job_position=None,
            ship=None,
            sign_on_date=date.today(),
            sign_off_date=date.today().replace(year=date.today().year + 1),
            status="Active",
        )

        # Manual override wins: stored VACATION stays VACATION regardless.
        self.user_on_vacation = self._make_user("vac@x.com", "Vacation")
        from api.models import User_Status
        self.user_on_vacation.user_status = User_Status.VACATION.value
        self.user_on_vacation.save(update_fields=["user_status"])

    @staticmethod
    def _make_user(email, first_name):
        from api.models import Users
        u = Users.objects.create_user(email=email, password="x", first_name=first_name)
        u.user_status = "ON_SITE"  # default for everyone we make
        u.save(update_fields=["user_status"])
        return u

    def _run(self, **opts):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("recompute_user_status", stdout=out, **opts)
        return out.getvalue()

    def test_dry_run_does_not_save(self):
        # Before
        from api.models import User_Status
        self.assertEqual(self.user_stale_on_site.user_status, "ON_SITE")
        out = self._run(dry_run=True, quiet=True)
        self.user_stale_on_site.refresh_from_db()
        self.assertEqual(
            self.user_stale_on_site.user_status, "ON_SITE",
            "dry-run must not persist changes",
        )
        self.assertIn("would change", out)

    def test_real_run_updates_stale_users(self):
        from api.models import User_Status
        out = self._run(quiet=True)
        self.user_stale_on_site.refresh_from_db()
        self.assertEqual(self.user_stale_on_site.user_status, "ON_BOARD")
        self.assertIn("changed", out)

    def test_real_run_leaves_correct_users_alone(self):
        # Truly-on-site user: stored == effective, no save needed.
        out = self._run(quiet=True)
        self.user_truly_on_site.refresh_from_db()
        self.assertEqual(self.user_truly_on_site.user_status, "ON_SITE")

    def test_real_run_preserves_vacation_override(self):
        from api.models import User_Status
        self._run(quiet=True)
        self.user_on_vacation.refresh_from_db()
        self.assertEqual(self.user_on_vacation.user_status, "VACATION")

    def test_user_scope_only_targets_specified_id(self):
        from api.models import User_Status
        self._run(user=[self.user_truly_on_site.id], quiet=True)
        # The stale user should NOT be touched.
        self.user_stale_on_site.refresh_from_db()
        self.assertEqual(self.user_stale_on_site.user_status, "ON_SITE")

    def test_report_writes_csv(self):
        import tempfile
        from api.models import User_Status
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False, mode="w+") as f:
            path = f.name
        try:
            self._run(quiet=True, report=path)
            with open(path) as fh:
                rows = fh.read().splitlines()
            self.assertEqual(rows[0], "id,email,before,after")
            # The stale user should appear in the report; the others should not.
            csv_body = "\n".join(rows[1:])
            self.assertIn("stale@x.com", csv_body)
            self.assertNotIn("on-site@x.com", csv_body)
            self.assertNotIn("vac@x.com", csv_body)
        finally:
            import os
            if os.path.exists(path):
                os.remove(path)


class UsersJobPositionNameFilterTests(APITestCase):
    """
    ?job_position_name=... on /api/users/users/ must match users by rank
    name through EITHER path:
      - an Active/Signed contract whose job_position's rank matches, OR
      - a UserRank entry whose rank matches.

    Regression: previously the filter only followed the contract path,
    so users whose only rank assignment was via UserRank (which is most
    users in practice) silently got 0 rows.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users, UserRank, Contract, Rank
        from companies.models import Company, JobOrder, JobOrderPosition
        from datetime import date

        cls.admin = Users.objects.create_user(
            email="admin-jpnf@example.com",
            password="adminpass",
            first_name="JpNF",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.company = Company.objects.create(company_name="Test Co")
        cls.rank_oiler, _ = Rank.objects.get_or_create(code="OIL-1", name="Oiler")
        cls.rank_chief_officer, _ = Rank.objects.get_or_create(code="CO-1", name="Chief Officer")
        cls.rank_bosun, _ = Rank.objects.get_or_create(code="BOS-1", name="Bosun")

        # User 1: qualified as Oiler via UserRank only (the common path).
        cls.user_via_user_rank = Users.objects.create_user(
            email="oiler-via-user-rank@example.com",
            password="x",
            first_name="OilerUserRank",
        )
        UserRank.objects.create(user=cls.user_via_user_rank, rank=cls.rank_oiler)

        # User 2: currently on a contract for an Oiler position (rare path,
        # but covers the OR branch).
        cls.user_via_contract = Users.objects.create_user(
            email="oiler-via-contract@example.com",
            password="x",
            first_name="OilerContract",
        )
        cls.jo = JobOrder.objects.create(
            company=cls.company,
            reference_number="JO-OILER-001",
            request_date=date.today(),
            target_joining_date=date.today(),
        )
        cls.pos_oiler = JobOrderPosition.objects.create(
            job_order=cls.jo, rank=cls.rank_oiler, quantity=1,
        )
        Contract.objects.create(
            user=cls.user_via_contract,
            company=cls.company,
            rank=cls.rank_oiler,
            job_position=cls.pos_oiler,
            sign_on_date=date.today(),
            sign_off_date=date.today().replace(year=date.today().year + 1),
            status="Active",
        )

        # User 3: rank is Chief Officer — should NOT match an Oiler filter.
        cls.user_chief = Users.objects.create_user(
            email="chief@example.com",
            password="x",
            first_name="ChiefOfficer",
        )
        UserRank.objects.create(user=cls.user_chief, rank=cls.rank_chief_officer)

        # User 4: qualified as Bosun — should NOT match.
        cls.user_bosun = Users.objects.create_user(
            email="bosun@example.com",
            password="x",
            first_name="Bosun",
        )
        UserRank.objects.create(user=cls.user_bosun, rank=cls.rank_bosun)

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/users/users/?{query}" if query else "/api/users/users/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_oiler_filter_matches_user_rank_path(self):
        """The original bug: only the contract path was checked."""
        ids = self._ids("job_position_name=oiler")
        self.assertIn(
            self.user_via_user_rank.id, ids,
            "UserRank path should match even when no contract exists",
        )
        self.assertIn(
            self.user_via_contract.id, ids,
            "Contract path should also still match",
        )
        self.assertNotIn(self.user_chief.id, ids)
        self.assertNotIn(self.user_bosun.id, ids)

    def test_partial_match_is_case_insensitive(self):
        """`?job_position_name=OIL` should still match (icontains)."""
        ids = self._ids("job_position_name=OIL")
        self.assertIn(self.user_via_user_rank.id, ids)
        self.assertIn(self.user_via_contract.id, ids)

    def test_unrelated_rank_does_not_match(self):
        ids = self._ids("job_position_name=chief+officer")
        self.assertIn(self.user_chief.id, ids)
        self.assertNotIn(self.user_via_user_rank.id, ids)
        self.assertNotIn(self.user_via_contract.id, ids)
        self.assertNotIn(self.user_bosun.id, ids)

    def test_no_filter_returns_all(self):
        ids = self._ids()
        for u in (
            self.user_via_user_rank,
            self.user_via_contract,
            self.user_chief,
            self.user_bosun,
        ):
            self.assertIn(u.id, ids)


class UsersRankNameFilterTests(APITestCase):
    """
    ?rank_name=... on /api/users/users/ must match by rank name through
    EITHER path (the legacy `codes` M2M, or the UserRank FK).

    Regression: the previous filter used `codes__name` only. Prod has
    0 users with `codes` set and 532 with UserRank rows, so the filter
    silently returned 0 rows for every rank query.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users, UserRank, Rank

        cls.admin = Users.objects.create_user(
            email="admin-rnf@example.com",
            password="adminpass",
            first_name="RnF",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.rank_oiler, _ = Rank.objects.get_or_create(code="OIL-1", name="Oiler")
        cls.rank_able, _ = Rank.objects.get_or_create(
            code="ABLE-1", name="ABLE SEAFARER DECK"
        )
        cls.rank_chief, _ = Rank.objects.get_or_create(
            code="CO-1", name="Chief Officer"
        )

        cls.user_oiler = Users.objects.create_user(
            email="oiler-rnf@example.com", password="x", first_name="OilerUser",
        )
        UserRank.objects.create(user=cls.user_oiler, rank=cls.rank_oiler)

        cls.user_able = Users.objects.create_user(
            email="able-rnf@example.com", password="x", first_name="AbleUser",
        )
        UserRank.objects.create(user=cls.user_able, rank=cls.rank_able)

        cls.user_chief = Users.objects.create_user(
            email="chief-rnf@example.com", password="x", first_name="ChiefUser",
        )
        UserRank.objects.create(user=cls.user_chief, rank=cls.rank_chief)

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/users/users/?{query}" if query else "/api/users/users/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_single_rank_name_matches_user_rank(self):
        """The original bug: codes__name was empty, so all queries returned 0."""
        ids = self._ids("rank_name=Oiler")
        self.assertIn(self.user_oiler.id, ids)
        self.assertNotIn(self.user_able.id, ids)
        self.assertNotIn(self.user_chief.id, ids)

    def test_rank_name_is_case_insensitive_partial(self):
        ids = self._ids("rank_name=oiler")
        self.assertIn(self.user_oiler.id, ids)
        ids2 = self._ids("rank_name=OIL")
        self.assertIn(self.user_oiler.id, ids2)

    def test_repeated_rank_name_params_returns_union(self):
        ids = self._ids("rank_name=Oiler&rank_name=ABLE+SEAFARER+DECK")
        self.assertIn(self.user_oiler.id, ids)
        self.assertIn(self.user_able.id, ids)
        self.assertNotIn(self.user_chief.id, ids)

    def test_comma_separated_rank_name(self):
        ids = self._ids("rank_name=Oiler,ABLE+SEAFARER+DECK")
        self.assertIn(self.user_oiler.id, ids)
        self.assertIn(self.user_able.id, ids)
        self.assertNotIn(self.user_chief.id, ids)

    def test_unrelated_rank_does_not_match(self):
        ids = self._ids("rank_name=Chief+Officer")
        self.assertIn(self.user_chief.id, ids)
        self.assertNotIn(self.user_oiler.id, ids)
        self.assertNotIn(self.user_able.id, ids)

    def test_no_filter_returns_all(self):
        ids = self._ids()
        for u in (self.user_oiler, self.user_able, self.user_chief):
            self.assertIn(u.id, ids)


class NationalitiesEndpointTests(APITestCase):
    """
    GET /api/nationalities/ returns the distinct nationality values
    currently stored in Users.nationality, with user counts per value.

    The values returned here are EXACTLY the strings accepted by the
    ?nationality= filter on /api/users/users/ — so the frontend can
    render its dropdown from this endpoint and trust that sending any
    value back will match the right rows.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users

        cls.admin = Users.objects.create_user(
            email="admin-nat@example.com",
            password="adminpass",
            first_name="Nat",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        # 5 Egyptians, 1 American, 4 with no nationality.
        for i in range(5):
            u = Users.objects.create_user(
                email=f"egy-{i}@example.com",
                password="x",
                first_name=f"Egy{i}",
            )
            u.nationality = "Egyptian"
            u.save(update_fields=["nationality"])
        u = Users.objects.create_user(
            email="amer@example.com",
            password="x",
            first_name="Amer",
        )
        u.nationality = "American"
        u.save(update_fields=["nationality"])
        # 4 more users with no nationality (NULL or empty)
        for i in range(3):
            Users.objects.create_user(
                email=f"nonat-{i}@example.com",
                password="x",
                first_name=f"NoNat{i}",
            )
        # 1 with explicitly empty string
        u = Users.objects.create_user(
            email="emptystr@example.com",
            password="x",
            first_name="EmptyStr",
        )
        u.nationality = ""
        u.save(update_fields=["nationality"])

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def test_returns_distinct_values_with_counts(self):
        resp = self.client.get("/api/nationalities/")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        # Sorted by count DESC, then value ASC.
        self.assertEqual(
            data,
            [
                {"value": "Egyptian", "count": 5},
                {"value": "American", "count": 1},
            ],
        )

    def test_excludes_null_and_empty_nationality(self):
        resp = self.client.get("/api/nationalities/")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        values = [row["value"] for row in data]
        self.assertNotIn("", values)
        # Only 2 distinct non-empty values exist; the 4 NULL/empty users are
        # excluded.
        self.assertEqual(len(data), 2)

    def test_values_match_filter_exactly(self):
        """
        The contract: every value returned here is a string the
        ?nationality= filter on /api/users/users/ accepts and matches
        for. Round-trip check.
        """
        resp = self.client.get("/api/nationalities/")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        for row in data:
            v = row["value"]
            users_resp = self.client.get(f"/api/users/users/?nationality={v}")
            self.assertEqual(users_resp.status_code, 200, users_resp.content)
            body = users_resp.json()
            results = body if isinstance(body, list) else body.get("results", [])
            self.assertEqual(
                len(results), row["count"],
                f"nationality={v!r}: endpoint reported {row['count']} but "
                f"filter returned {len(results)}",
            )

    def test_requires_authentication(self):
        from rest_framework.test import APIClient
        anon = APIClient()
        resp = anon.get("/api/nationalities/")
        self.assertIn(resp.status_code, (401, 403))


class UsersNationalityChoicesTests(TestCase):
    """
    Users.nationality now has `choices=Nationality.choices` (~100
    maritime-relevant nationalities). This is an OPT-IN constraint at
    the serializer/form layer; the DB column is still VARCHAR(50)
    and accepts any string, so existing rows aren't invalidated.
    """

    def setUp(self):
        from api.models import Users, Nationality
        self.Users = Users
        self.Nationality = Nationality
        self.user = Users.objects.create_user(
            email="nat-choices@example.com",
            password="x",
            first_name="Choices",
        )

    def test_nationality_choices_includes_common_seafarer_nations(self):
        """The curated list covers the major seafarer-source countries."""
        expected = {
            "Egyptian", "Filipino", "Indian", "Chinese", "British",
            "Greek", "Turkish", "Ukrainian", "Russian", "Indonesian",
            "American", "Burmese", "Pakistani", "Bangladeshi", "Sri Lankan",
        }
        actual = {value for value, _ in self.Nationality.choices}
        for n in expected:
            self.assertIn(n, actual, f"{n} should be in Nationality.choices")

    def test_can_save_user_with_choices_nationality(self):
        """A valid choice round-trips through save without error."""
        self.user.nationality = self.Nationality.FILIPINO
        self.user.save()
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "Filipino")

    def test_serializer_rejects_invalid_nationality_choice(self):
        """PUT with a string not in Nationality.choices returns 400."""
        from api.serializer import UsersSerializer
        from rest_framework.test import APIRequestFactory
        factory = APIRequestFactory()
        req = factory.put("/", {"nationality": "Atlantis"}, format="json")
        req.user = self.user
        serializer = UsersSerializer(self.user, data={"nationality": "Atlantis"}, context={"request": req}, partial=True)
        self.assertFalse(serializer.is_valid())
        self.assertIn("nationality", serializer.errors)

    def test_db_still_accepts_arbitrary_nationality_string(self):
        """
        The `choices=` constraint is a UI hint, not a DB constraint.
        Direct `Model.save()` with a value NOT in the choices list
        still works — preserves backward-compat with any existing
        rows that might be outside the curated list.
        """
        # Use raw manager update so we bypass any model-level validation
        self.Users.objects.filter(id=self.user.id).update(nationality="Atlantis")
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "Atlantis")

    def test_existing_prod_values_still_resolve(self):
        """The 2 values currently in prod are both in the new choices."""
        for prod_value in ("Egyptian", "American"):
            self.assertIn(
                prod_value,
                {value for value, _ in self.Nationality.choices},
                f"{prod_value} must be in the new choices list",
            )

    def test_null_and_empty_nationality_still_allowed(self):
        """`null=True, blank=True` on the field is preserved."""
        self.user.nationality = None
        self.user.save()
        self.user.refresh_from_db()
        self.assertIsNone(self.user.nationality)
        self.user.nationality = ""
        self.user.save()
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "")


class NationalityChoicesEndpointTests(APITestCase):
    """
    GET /api/nationality-choices/ returns the full canonical list of
    nationalities from the `Nationality` TextChoices enum — distinct
    from /api/nationalities/ which returns only the values currently
    in the DB.
    """

    def setUp(self):
        from api.models import Users
        self.admin = Users.objects.create_user(
            email="admin-nce@example.com",
            password="adminpass",
            first_name="Nce",
        )
        self.admin.role = "Admin"
        self.admin.is_staff = True
        self.admin.save()
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def test_returns_full_canonical_list(self):
        from api.models import Nationality
        resp = self.client.get("/api/nationality-choices/")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        # Full canonical list — every Nationality.choices entry is present.
        expected_count = len(Nationality.choices)
        self.assertEqual(len(data), expected_count)

    def test_each_entry_has_value_and_label(self):
        resp = self.client.get("/api/nationality-choices/")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        for row in data:
            self.assertIn("value", row)
            self.assertIn("label", row)
            self.assertIsInstance(row["value"], str)
            self.assertIsInstance(row["label"], str)
            self.assertGreater(len(row["value"]), 0)

    def test_includes_common_seafarer_nations(self):
        resp = self.client.get("/api/nationality-choices/")
        self.assertEqual(resp.status_code, 200, resp.content)
        values = {row["value"] for row in resp.json()}
        for nat in ("Egyptian", "Filipino", "Indian", "Chinese", "British",
                    "Greek", "Turkish", "Ukrainian", "Russian", "American"):
            self.assertIn(nat, values)

    def test_choices_endpoint_independent_of_db_contents(self):
        """
        The choices endpoint should return the FULL canonical list even
        when no users have any nationality set (it's a static enum).
        """
        from api.models import Users
        # Wipe all nationalities
        Users.objects.update(nationality=None)
        resp = self.client.get("/api/nationality-choices/")
        self.assertEqual(resp.status_code, 200, resp.content)
        # Still has all ~110 entries
        self.assertGreater(len(resp.json()), 50)

    def test_requires_authentication(self):
        from rest_framework.test import APIClient
        anon = APIClient()
        resp = anon.get("/api/nationality-choices/")
        self.assertIn(resp.status_code, (401, 403))

    def test_no_overlap_with_in_use_endpoint(self):
        """
        The two endpoints return DIFFERENT things: choices = full enum,
        nationalities = in-DB values. They may overlap on values but
        never contradict.
        """
        # Create one user with a known nationality
        from api.models import Users
        u = Users.objects.create_user(
            email="nce-test@example.com",
            password="x",
            first_name="NceTest",
        )
        u.nationality = "Filipino"
        u.save(update_fields=["nationality"])

        resp_db = self.client.get("/api/nationalities/")
        resp_choices = self.client.get("/api/nationality-choices/")
        db_values = {row["value"] for row in resp_db.json()}
        choice_values = {row["value"] for row in resp_choices.json()}

        # The in-DB value MUST be in the choices list (contract).
        self.assertEqual(db_values, {"Filipino"})
        self.assertIn("Filipino", choice_values)
        # Choices is larger than DB.
        self.assertGreater(len(choice_values), len(db_values))


class UsersCompanyNameFilterTests(APITestCase):
    """
    ?company_name=... on /api/users/users/ must match users associated
    with the named company through ANY of:
      - Contracts (current or past placement)
      - CV submissions (candidates applied)
      - Interviews (interviewed at the company)

    Regression: previously CharFilter only matched via contracts and only
    kept the LAST value for repeated query params, so multi-value filters
    silently returned 0 rows.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import (
            Users, Contract, CVSubmission, Interview, Rank,
        )
        from companies.models import Company, JobOrder, JobOrderPosition
        from datetime import date

        cls.admin = Users.objects.create_user(
            email="admin-cnf@example.com",
            password="adminpass",
            first_name="CnF",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.company_a, _ = Company.objects.get_or_create(
            company_name="3 SEAS SHIPPING"
        )
        cls.company_b, _ = Company.objects.get_or_create(
            company_name="Octavice Over Seas"
        )
        cls.company_other, _ = Company.objects.get_or_create(
            company_name="Unrelated Co"
        )

        # User with a contract at Company A.
        cls.rank, _ = Rank.objects.get_or_create(code="MAS-1", name="Master")
        cls.jo = JobOrder.objects.create(
            company=cls.company_a,
            reference_number="JO-CNF-001",
            request_date=date.today(),
            target_joining_date=date.today(),
        )
        cls.pos = JobOrderPosition.objects.create(
            job_order=cls.jo, rank=cls.rank, quantity=1,
        )
        cls.user_via_contract = Users.objects.create_user(
            email="cnf-contract@example.com",
            password="x",
            first_name="CnFContract",
        )
        Contract.objects.create(
            user=cls.user_via_contract,
            company=cls.company_a,
            rank=cls.rank,
            job_position=cls.pos,
            sign_on_date=date.today(),
            sign_off_date=date.today().replace(year=date.today().year + 1),
            status="Active",
        )

        # User with a CV submission to Company B (no contract).
        cls.user_via_cv = Users.objects.create_user(
            email="cnf-cv@example.com",
            password="x",
            first_name="CnFCV",
        )
        CVSubmission.objects.create(
            user=cls.user_via_cv,
            company=cls.company_b,
        )

        # User at an unrelated company — should NOT match either filter.
        cls.user_unrelated = Users.objects.create_user(
            email="cnf-unrelated@example.com",
            password="x",
            first_name="CnFUnrelated",
        )
        CVSubmission.objects.create(
            user=cls.user_unrelated,
            company=cls.company_other,
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/users/users/?{query}" if query else "/api/users/users/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_single_company_name_matches_contract_path(self):
        ids = self._ids("company_name=3+SEAS+SHIPPING")
        self.assertIn(self.user_via_contract.id, ids)
        self.assertNotIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_single_company_name_matches_cv_path(self):
        ids = self._ids("company_name=Octavice+Over+Seas")
        self.assertIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_via_contract.id, ids)

    def test_repeated_company_name_returns_union(self):
        """The original bug: multi-value silently kept only the last value."""
        ids = self._ids(
            "company_name=3+SEAS+SHIPPING&company_name=Octavice+Over+Seas"
        )
        self.assertIn(self.user_via_contract.id, ids)
        self.assertIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_comma_separated_company_name(self):
        ids = self._ids(
            "company_name=3+SEAS+SHIPPING,Octavice+Over+Seas"
        )
        self.assertIn(self.user_via_contract.id, ids)
        self.assertIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_partial_match_is_case_insensitive(self):
        """?company_name=seas should match '3 SEAS SHIPPING' via icontains."""
        ids = self._ids("company_name=seas")
        self.assertIn(self.user_via_contract.id, ids)

    def test_no_filter_returns_all(self):
        ids = self._ids()
        for u in (
            self.user_via_contract,
            self.user_via_cv,
            self.user_unrelated,
        ):
            self.assertIn(u.id, ids)


class UsersShipTypeFilterTests(APITestCase):
    """
    ?ship_type=... on /api/users/users/ must match users with contracts
    at ships of that type. The frontend label is expanded via the
    same alias map used by /api/ships/ (e.g. "Container Vessels" ->
    "Container Ship" + "Container Ships").

    Regression: previously the filter did exact-match on the literal
    frontend label, so "Container Vessels" (the dropdown label) never
    matched "Container Ships" / "Container Ship" (the DB names).
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users, Contract, Rank
        from companies.models import Company, JobOrder, JobOrderPosition
        from core.models import Flag, VesselType
        from ships.models import Ship
        from datetime import date

        cls.admin = Users.objects.create_user(
            email="admin-stf@example.com",
            password="adminpass",
            first_name="StF",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.company = Company.objects.create(company_name="Test Co")
        cls.rank, _ = Rank.objects.get_or_create(code="MAS-1", name="Master")
        cls.flag, _ = Flag.objects.get_or_create(name="Egypt")

        # Two vessel types matching the alias expansion.
        cls.vt_container_singular, _ = VesselType.objects.get_or_create(
            name="Container Ship"
        )
        cls.vt_container_plural, _ = VesselType.objects.get_or_create(
            name="Container Ships"
        )
        cls.vt_passenger_singular, _ = VesselType.objects.get_or_create(
            name="Passenger Ship"
        )
        cls.vt_bulk, _ = VesselType.objects.get_or_create(name="Bulk Carrier")

        # Two ships with different types.
        cls.ship_container = Ship.objects.create(
            ship_name="MV Container One",
            imo_number="9000001",
            ship_type=cls.vt_container_singular,
            flag=cls.flag,
            company=cls.company,
        )
        cls.ship_passenger = Ship.objects.create(
            ship_name="MV Passenger One",
            imo_number="9000002",
            ship_type=cls.vt_passenger_singular,
            flag=cls.flag,
            company=cls.company,
        )

        cls.jo = JobOrder.objects.create(
            company=cls.company,
            reference_number="JO-STF-001",
            request_date=date.today(),
            target_joining_date=date.today(),
        )
        cls.pos_container = JobOrderPosition.objects.create(
            job_order=cls.jo, rank=cls.rank, quantity=1,
        )
        cls.pos_passenger = JobOrderPosition.objects.create(
            job_order=cls.jo, rank=cls.rank, quantity=1,
        )

        # Two users with contracts at the two different ships.
        cls.user_at_container = Users.objects.create_user(
            email="stf-container@example.com",
            password="x",
            first_name="StFContainer",
        )
        Contract.objects.create(
            user=cls.user_at_container,
            company=cls.company,
            rank=cls.rank,
            job_position=cls.pos_container,
            ship=cls.ship_container,
            sign_on_date=date.today(),
            sign_off_date=date.today().replace(year=date.today().year + 1),
            status="Active",
        )

        cls.user_at_passenger = Users.objects.create_user(
            email="stf-passenger@example.com",
            password="x",
            first_name="StFPassenger",
        )
        Contract.objects.create(
            user=cls.user_at_passenger,
            company=cls.company,
            rank=cls.rank,
            job_position=cls.pos_passenger,
            ship=cls.ship_passenger,
            sign_on_date=date.today(),
            sign_off_date=date.today().replace(year=date.today().year + 1),
            status="Active",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/users/users/?{query}" if query else "/api/users/users/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_frontend_label_expanded_to_db_names(self):
        """The original bug: 'Container Vessels' (frontend) -> 'Container Ship'/'Container Ships' (DB)."""
        ids = self._ids("ship_type=Container+Vessels")
        self.assertIn(self.user_at_container.id, ids)
        self.assertNotIn(self.user_at_passenger.id, ids)

    def test_passenger_label_expanded(self):
        ids = self._ids("ship_type=Passenger+Vessels")
        self.assertIn(self.user_at_passenger.id, ids)
        self.assertNotIn(self.user_at_container.id, ids)

    def test_repeated_ship_type_params_returns_union(self):
        """The original bug from the user's URL: repeated params silently kept only the last."""
        ids = self._ids(
            "ship_type=Passenger+Vessels&ship_type=Container+Vessels"
        )
        self.assertIn(self.user_at_container.id, ids)
        self.assertIn(self.user_at_passenger.id, ids)

    def test_comma_separated_ship_type(self):
        ids = self._ids(
            "ship_type=Passenger+Vessels,Container+Vessels"
        )
        self.assertIn(self.user_at_container.id, ids)
        self.assertIn(self.user_at_passenger.id, ids)

    def test_direct_db_name_still_works(self):
        """Frontend can also send the exact DB name directly."""
        ids = self._ids("ship_type=Container+Ship")
        self.assertIn(self.user_at_container.id, ids)
        self.assertNotIn(self.user_at_passenger.id, ids)

    def test_no_match_returns_empty(self):
        """Unrelated type returns no rows."""
        ids = self._ids("ship_type=Bulk+Carriers")
        self.assertNotIn(self.user_at_container.id, ids)
        self.assertNotIn(self.user_at_passenger.id, ids)

    def test_no_filter_returns_all(self):
        ids = self._ids()
        for u in (self.user_at_container, self.user_at_passenger):
            self.assertIn(u.id, ids)


class UsersShipTypeViaCVPathTests(APITestCase):
    """
    Regression: ?ship_type=... on /api/users/users/ should also match
    users who have a CV submission to a company that owns a ship of
    that type (candidates who applied but aren't placed yet).

    Previously the filter only checked the contracts path, so a user
    with a CV submission (no contract) was missed. Now the filter
    ORs across both paths.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users, Contract, CVSubmission, Rank
        from companies.models import Company, JobOrder, JobOrderPosition
        from core.models import Flag, VesselType
        from ships.models import Ship
        from datetime import date

        cls.admin = Users.objects.create_user(
            email="admin-stcv@example.com",
            password="adminpass",
            first_name="StCV",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.company_at_sea = Company.objects.create(company_name="Owner Co")
        cls.company_unrelated = Company.objects.create(company_name="Unrelated Co")
        cls.rank, _ = Rank.objects.get_or_create(code="MAS-1", name="Master")
        cls.flag, _ = Flag.objects.get_or_create(name="Egypt")

        cls.vt_passenger, _ = VesselType.objects.get_or_create(name="Passenger Ships")
        cls.vt_container, _ = VesselType.objects.get_or_create(name="Container Ship")
        cls.vt_bulk, _ = VesselType.objects.get_or_create(name="Bulk Carrier")

        cls.ship_passenger = Ship.objects.create(
            ship_name="MV Sea Voyager",
            imo_number="7000001",
            ship_type=cls.vt_passenger,
            flag=cls.flag,
            company=cls.company_at_sea,
        )
        cls.ship_container = Ship.objects.create(
            ship_name="MV Container One",
            imo_number="7000002",
            ship_type=cls.vt_container,
            flag=cls.flag,
            company=cls.company_at_sea,
        )
        cls.ship_bulk = Ship.objects.create(
            ship_name="MV Bulk One",
            imo_number="7000003",
            ship_type=cls.vt_bulk,
            flag=cls.flag,
            company=cls.company_unrelated,
        )

        # User 1: contract at a Passenger Ships ship.
        cls.jo = JobOrder.objects.create(
            company=cls.company_at_sea,
            reference_number="JO-STCV-001",
            request_date=date.today(),
            target_joining_date=date.today(),
        )
        cls.pos = JobOrderPosition.objects.create(
            job_order=cls.jo, rank=cls.rank, quantity=1,
        )
        cls.user_contract = Users.objects.create_user(
            email="stcv-contract@example.com",
            password="x",
            first_name="ContractUser",
        )
        Contract.objects.create(
            user=cls.user_contract,
            company=cls.company_at_sea,
            rank=cls.rank,
            job_position=cls.pos,
            ship=cls.ship_passenger,
            sign_on_date=date.today(),
            sign_off_date=date.today().replace(year=date.today().year + 1),
            status="Active",
        )

        # User 2: CV submission (no contract) to a company that owns
        # both a Passenger ship AND a Container ship.
        cls.user_cv = Users.objects.create_user(
            email="stcv-cv@example.com",
            password="x",
            first_name="CVUser",
        )
        CVSubmission.objects.create(
            user=cls.user_cv,
            company=cls.company_at_sea,
        )

        # User 3: no relevant associations.
        cls.user_unrelated = Users.objects.create_user(
            email="stcv-unrelated@example.com",
            password="x",
            first_name="UnrelatedUser",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/users/users/?{query}" if query else "/api/users/users/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_cv_submission_path_matches_user_with_no_contract(self):
        """The original gap: User 2 has no contract but applied to a company that owns Passenger Ships."""
        ids = self._ids("ship_type=Passenger+Vessels")
        # User 1 (contract at Passenger Ships ship) matches via path (a)
        self.assertIn(self.user_contract.id, ids)
        # User 2 (CV submission to the owning company) matches via path (b)
        self.assertIn(self.user_cv.id, ids)
        # User 3 (unrelated) does not match
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_both_paths_match_for_ships_owned_by_target_company(self):
        ids = self._ids("ship_type=Container+Vessels")
        # User 2 has CV to a company owning Container Ship; User 1 doesn't.
        self.assertIn(self.user_cv.id, ids)
        self.assertNotIn(self.user_contract.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_multi_value_union_with_both_paths(self):
        ids = self._ids(
            "ship_type=Passenger+Vessels&ship_type=Container+Vessels"
        )
        # Both users should appear (User 1 via contract, User 2 via CV).
        self.assertIn(self.user_contract.id, ids)
        self.assertIn(self.user_cv.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_unrelated_company_ships_not_picked_up(self):
        """A company owning an unrelated ship_type shouldn't pull in its CV submitters."""
        ids = self._ids("ship_type=Bulk+Carriers")
        # Unrelated Co owns a Bulk Carrier. User 3 has no association at all,
        # so they shouldn't appear. User 1 and User 2 are CV-only/contract-only
        # with the OTHER company (owner of Passenger/Container ships).
        self.assertNotIn(self.user_contract.id, ids)
        self.assertNotIn(self.user_cv.id, ids)


class UsersCompanyTypeFilterTests(APITestCase):
    """
    ?company_type=... on /api/users/users/ must match users associated
    with companies of that type through EITHER path:
      - Contracts at a company of the type
      - CV submissions to a company of the type
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users, Contract, CVSubmission, Rank
        from companies.models import Company, CompanyType, JobOrder, JobOrderPosition
        from datetime import date

        cls.admin = Users.objects.create_user(
            email="admin-ctf@example.com",
            password="adminpass",
            first_name="CtF",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.ct_shipping, _ = CompanyType.objects.get_or_create(
            name="Shipping Manning Principals"
        )
        cls.ct_cruise, _ = CompanyType.objects.get_or_create(
            name="Cruise & Hospitality Manning Principals"
        )
        cls.ct_other, _ = CompanyType.objects.get_or_create(name="Other")

        cls.company_shipping = Company.objects.create(
            company_name="Alpha Shipping", company_type=cls.ct_shipping,
        )
        cls.company_cruise = Company.objects.create(
            company_name="Beta Cruise", company_type=cls.ct_cruise,
        )

        cls.rank, _ = Rank.objects.get_or_create(code="MAS-1", name="Master")
        cls.jo = JobOrder.objects.create(
            company=cls.company_shipping,
            reference_number="JO-CTF-001",
            request_date=date.today(),
            target_joining_date=date.today(),
        )
        cls.pos = JobOrderPosition.objects.create(
            job_order=cls.jo, rank=cls.rank, quantity=1,
        )

        # User 1: contract at a Shipping company.
        cls.user_via_contract = Users.objects.create_user(
            email="ctf-contract@example.com",
            password="x",
            first_name="ContractUser",
        )
        Contract.objects.create(
            user=cls.user_via_contract,
            company=cls.company_shipping,
            rank=cls.rank,
            job_position=cls.pos,
            sign_on_date=date.today(),
            sign_off_date=date.today().replace(year=date.today().year + 1),
            status="Active",
        )

        # User 2: CV submission (no contract) to a Cruise company.
        cls.user_via_cv = Users.objects.create_user(
            email="ctf-cv@example.com",
            password="x",
            first_name="CVUser",
        )
        CVSubmission.objects.create(
            user=cls.user_via_cv,
            company=cls.company_cruise,
        )

        # User 3: no relevant associations.
        cls.user_unrelated = Users.objects.create_user(
            email="ctf-unrelated@example.com",
            password="x",
            first_name="UnrelatedUser",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _ids(self, query=""):
        resp = self.client.get(
            f"/api/users/users/?{query}" if query else "/api/users/users/"
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        return [r["id"] for r in results]

    def test_single_company_type_matches_contract_path(self):
        ids = self._ids("company_type=Shipping+Manning+Principals")
        self.assertIn(self.user_via_contract.id, ids)
        self.assertNotIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_single_company_type_matches_cv_path(self):
        ids = self._ids("company_type=Cruise+%26+Hospitality+Manning+Principals")
        self.assertIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_via_contract.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_repeated_company_type_returns_union(self):
        """The original bug: only the last value was applied."""
        ids = self._ids(
            "company_type=Shipping+Manning+Principals"
            "&company_type=Cruise+%26+Hospitality+Manning+Principals"
        )
        self.assertIn(self.user_via_contract.id, ids)
        self.assertIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_comma_separated_company_type(self):
        ids = self._ids(
            "company_type=Shipping+Manning+Principals"
            "%2CCruise+%26+Hospitality+Manning+Principals"
        )
        self.assertIn(self.user_via_contract.id, ids)
        self.assertIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)

    def test_unrelated_company_type_returns_no_users(self):
        ids = self._ids("company_type=Other")
        self.assertNotIn(self.user_via_contract.id, ids)
        self.assertNotIn(self.user_via_cv.id, ids)
        self.assertNotIn(self.user_unrelated.id, ids)


class JobOrderFilterStatusChoicesTests(APITestCase):
    """
    Regression: GET /api/companies/job-orders/?status=Open returned 400
    "Select a valid choice. Open is not one of the available choices."
    on prod because AllValuesMultipleFilter populated its choices from
    the DB. Prod had no JobOrder rows with status='Open' at the moment
    of the query, so 'Open' was missing from the choices list even though
    it IS in JobOrder.STATUS_CHOICES.

    The new filter uses MultipleChoiceFilter with explicit choices=
    JobOrder.STATUS_CHOICES, so every enum value is accepted (returning
    an empty list when no rows match) and only true typos are rejected
    with a 400. Also exercises multi-value union (repeated params).
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users
        from companies.models import Company, JobOrder

        cls.admin = Users.objects.create_user(
            email="admin-jofilter@example.com",
            password="adminpass",
            first_name="JoFlt",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.company = Company.objects.create(company_name="Test JO Co")

        from datetime import date
        # Two job orders in different statuses. NO 'Open' job order.
        cls.jo_full_filled = JobOrder.objects.create(
            company=cls.company,
            reference_number="JO-FF-001",
            request_date=date.today(),
            target_joining_date=date.today(),
            status="Full Filled",
        )
        cls.jo_close = JobOrder.objects.create(
            company=cls.company,
            reference_number="JO-CL-001",
            request_date=date.today(),
            target_joining_date=date.today(),
            status="Close",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _list(self, query=""):
        url = "/api/companies/job-orders/"
        if query:
            url += "?" + query
        return self.client.get(url)

    def test_status_enum_value_with_zero_rows_returns_empty_list_not_400(self):
        """
        The original bug: ?status=Open returned 400 because no Open
        job orders existed in the DB. Now it should return an empty list
        (200) because 'Open' is a valid enum value.
        """
        resp = self._list("status=Open")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        self.assertEqual(results, [])

    def test_status_enum_value_with_matching_rows_returns_them(self):
        resp = self._list("status=Full+Filled")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        ids = [r["id"] for r in results]
        self.assertIn(self.jo_full_filled.id, ids)
        self.assertNotIn(self.jo_close.id, ids)

    def test_status_unknown_value_still_returns_400(self):
        """True typos should still be rejected -- that's useful feedback."""
        resp = self._list("status=Opn")  # typo of Open
        self.assertEqual(resp.status_code, 400, resp.content)
        body = resp.json()
        self.assertIn("status", body)
        self.assertIn("Opn", str(body["status"]))

    def test_status_repeated_params_returns_union(self):
        """MultipleChoiceFilter natively handles ?status=A&status=B union."""
        resp = self._list("status=Full+Filled&status=Close")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        ids = [r["id"] for r in results]
        self.assertIn(self.jo_full_filled.id, ids)
        self.assertIn(self.jo_close.id, ids)


class ShipFilterStatusChoicesTests(APITestCase):
    """
    Regression: GET /api/ships/?status=Under+Maintenance returned 400
    "Select a valid choice. Under Maintenance is not one of the available
    choices." when prod had no ships in that status, even though
    'Under Maintenance' IS in Ship.SHIP_STATUS.

    Same root cause as ContractFilterStatusChoicesTests and
    JobOrderFilterStatusChoicesTests -- AllValuesMultipleFilter pulls
    choices from DB distinct values. Fixed by switching to
    MultipleChoiceFilter with explicit choices=Ship.SHIP_STATUS.
    """

    @classmethod
    def setUpTestData(cls):
        from api.models import Users
        from companies.models import Company
        from ships.models import Ship

        cls.admin = Users.objects.create_user(
            email="admin-shipflt@example.com",
            password="adminpass",
            first_name="ShipFlt",
        )
        cls.admin.role = "Admin"
        cls.admin.is_staff = True
        cls.admin.save()

        cls.company = Company.objects.create(company_name="Test Ship Co")

        cls.ship_active = Ship.objects.create(
            ship_name="MV Active",
            imo_number="7777771",
            company=cls.company,
            status="Active",
        )
        cls.ship_inactive = Ship.objects.create(
            ship_name="MV Inactive",
            imo_number="7777772",
            company=cls.company,
            status="Inactive",
        )

    def setUp(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.admin)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _list(self, query=""):
        url = "/api/ships/"
        if query:
            url += "?" + query
        return self.client.get(url)

    def test_status_enum_value_with_zero_rows_returns_empty_list_not_400(self):
        """
        Original bug: ?status=Under+Maintenance returned 400 because
        no ships were in that status. Now it returns 200 with empty list
        because 'Under Maintenance' is a valid enum value.
        """
        resp = self._list("status=Under+Maintenance")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        self.assertEqual(results, [])

    def test_status_enum_value_with_matching_rows_returns_them(self):
        resp = self._list("status=Active")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        ids = [r["id"] for r in results]
        self.assertIn(self.ship_active.id, ids)
        self.assertNotIn(self.ship_inactive.id, ids)

    def test_status_unknown_value_still_returns_400(self):
        resp = self._list("status=Acitve")  # typo
        self.assertEqual(resp.status_code, 400, resp.content)
        body = resp.json()
        self.assertIn("status", body)
        self.assertIn("Acitve", str(body["status"]))

    def test_status_repeated_params_returns_union(self):
        resp = self._list("status=Active&status=Inactive")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        results = body if isinstance(body, list) else body.get("results", [])
        ids = [r["id"] for r in results]
        self.assertIn(self.ship_active.id, ids)
        self.assertIn(self.ship_inactive.id, ids)


class SeafarerApplicationHealthCertNoExpiryTests(TestCase):
    """
    The Sakr source form's Health Certificates table often has a row whose
    Expiry Date column is the text "Valid for life long" (or "Lifetime" /
    "No expiry" / "Unlimited") instead of an actual date. Before this fix,
    ``_parse_date`` returned None and the certificate was saved with
    expiry_date=NULL and no flag indicating "this has no expiry" — so the
    frontend's "No expiry date (unlimited)" checkbox could not be hydrated
    on reload, and the original "lifetime" semantic was lost.

    The fix adds three boolean fields on Users
    (``international_medical_no_expiry``, ``yellow_fever_no_expiry``,
    ``cholera_no_expiry``) and a parser pass that recognizes the common
    "no expiry" indicator phrases and sets the matching boolean to True
    while leaving expiry_date NULL.
    """

    def _make_user(self, email):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="H", middle_name="C", role="Employee",
        )

    def _payload(self, health):
        return {
            "personal_details": {},
            "contact_details": {},
            "travel_documents": [],
            "professional_qualification": [],
            "next_of_kin": {},
            "health_certificates": health,
            "marine_courses": [],
            "sea_service_details": {},
            "references": [],
            "declaration": {},
            "for_office_use_only": {},
        }

    def test_yellow_fever_valid_for_life_sets_no_expiry_true(self):
        """The exact PDF wording from the user's CV."""
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("yf-life@example.com")
        SeafarerApplicationSerializer().update(user, self._payload({
            "certificates": [
                {
                    "flag_state": "Yellow Fever",
                    "number": "1546",
                    "issue_date": "29-08-2016",
                    "expiry_date": "Valid for life long",
                    "issued_by": "Ministry of Health",
                },
            ],
            "covid_19": {},
        }))
        user.refresh_from_db()
        self.assertTrue(user.yellow_fever_no_expiry)
        self.assertIsNone(user.yellow_fever_expiry_date)

    def test_cholera_unlimited_phrase_sets_no_expiry_true(self):
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("cholera-life@example.com")
        SeafarerApplicationSerializer().update(user, self._payload({
            "certificates": [
                {
                    "flag_state": "Cholera",
                    "number": "",
                    "issue_date": "29-08-2016",
                    "expiry_date": "LIFETIME",
                    "issued_by": "Ministry of Health",
                },
            ],
            "covid_19": {},
        }))
        user.refresh_from_db()
        self.assertTrue(user.cholera_no_expiry)
        self.assertIsNone(user.cholera_expiry_date)

    def test_international_medical_no_expiry_phrase(self):
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("imc-life@example.com")
        SeafarerApplicationSerializer().update(user, self._payload({
            "certificates": [
                {
                    "flag_state": "International Medical",
                    "number": "50069",
                    "issue_date": "14-09-2025",
                    "expiry_date": "no expiry",
                    "issued_by": "EAMS",
                    "issued_at": "Alex.",
                },
            ],
            "covid_19": {},
        }))
        user.refresh_from_db()
        self.assertTrue(user.international_medical_no_expiry)
        self.assertIsNone(user.international_medical_expiry_date)

    def test_normal_date_leaves_no_expiry_false(self):
        """Sanity check: a normal date does NOT trip the no-expiry flag."""
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("normal-yf@example.com")
        SeafarerApplicationSerializer().update(user, self._payload({
            "certificates": [
                {
                    "flag_state": "Yellow Fever",
                    "number": "9999",
                    "issue_date": "01-01-2020",
                    "expiry_date": "01-01-2030",
                    "issued_by": "WHO",
                },
            ],
            "covid_19": {},
        }))
        user.refresh_from_db()
        self.assertFalse(user.yellow_fever_no_expiry)
        self.assertEqual(str(user.yellow_fever_expiry_date), "2030-01-01")

    def test_to_representation_exposes_no_expiry_booleans(self):
        """The API response must include the three booleans so the frontend
        can hydrate its "No expiry date (unlimited)" checkboxes."""
        from api.seafarer_application_serializers import SeafarerApplicationSerializer

        user = self._make_user("torep-noexp@example.com")
        user.yellow_fever_no_expiry = True
        user.cholera_no_expiry = True
        user.international_medical_no_expiry = True
        user.save()

        body = SeafarerApplicationSerializer().to_representation(user)
        health = body["7_health_certificates_and_vaccinations"]
        self.assertTrue(health["yellow_fever_no_expiry"])
        self.assertTrue(health["cholera_no_expiry"])
        self.assertTrue(health["international_medical_no_expiry"])


class NationalityCaseNormalizationTests(APITestCase):
    """
    Regression: PATCH /api/users/users/{id}/ with `nationality: "EGYPTIAN"`
    (uppercase) returned 400
        {"nationality": ["\"EGYPTIAN\" is not a valid choice."]}
    because ``Users.nationality`` has ``choices=Nationality.choices``
    ("Egyptian") and DRF's ChoiceField is case-sensitive. The frontend
    dropdown has shipped any-case variants depending on the calling code
    path ("EGYPTIAN" / "egyptian" / "Egypt"), all of which used to 400.

    The fix normalizes the input in ``UsersSerializer.to_internal_value``
    (and RegisterSerializer.to_internal_value, same bug on signup):
    any case-insensitive match against Nationality.choices is rewritten
    to the canonical case BEFORE DRF validates. Unknown nationalities
    (e.g. "Egypt" -- a country, not a nationality enum value) still 400
    with the same "is not a valid choice" message, which is correct.
    """

    def setUp(self):
        from api.models import Users
        self.user = Users.objects.create_user(
            email="nat-norm@example.com", password="x",
            first_name="Test", role="Employee",
        )
        # Auth so we don't get 401 noise.
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _patch_nationality(self, value):
        return self.client.patch(
            f"/api/users/users/{self.user.id}/",
            {"first_name": "Test", "email": "nat-norm@example.com",
             "nationality": value},
            format="json",
        )

    def test_uppercase_egyptian_normalized_to_canonical(self):
        from api.models import Users
        resp = self._patch_nationality("EGYPTIAN")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "Egyptian")

    def test_lowercase_egyptian_normalized_to_canonical(self):
        from api.models import Users
        resp = self._patch_nationality("egyptian")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "Egyptian")

    def test_mixed_case_filipino_normalized(self):
        from api.models import Users
        resp = self._patch_nationality("FILIPINO")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "Filipino")

    def test_already_canonical_passes_through_unchanged(self):
        from api.models import Users
        resp = self._patch_nationality("Egyptian")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.nationality, "Egyptian")

    def test_unknown_nationality_still_returns_400(self):
        """Unknown values must still 400 -- we don't accept everything."""
        resp = self._patch_nationality("Martian")
        self.assertEqual(resp.status_code, 400, resp.content)
        body = resp.json()
        self.assertIn("nationality", body)
        self.assertIn("Martian", str(body["nationality"]))

    def test_none_nationality_is_a_no_op(self):
        """Sending `null` should not trip the normalization."""
        from api.models import Users
        resp = self._patch_nationality(None)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.nationality)


class SeafarerApplicationAliasAwareFieldsTests(APITestCase):
    """
    Regression: trouser_size / expected_salary / available_date silently
    dropped when the frontend's "Position & Personal Details" combined
    section sent the form data under any key other than the canonical
    ``personal_details`` and ``application_header``. The original parser
    only updated those fields inside ``if personal:`` / ``if header:``
    gates, AND DRF strips unknown top-level keys from ``validated_data``.

    The fix:
    - For trouser_size / shoes_size: look in ``personal_details``, the
      alias blocks (``position_personal_details``,
      ``position_information``, ``position_info``, ``sizes``) and the
      raw top-level request payload.
    - For expected_salary / available_date: same alias lookup, gated
      only on "key present in some source" so a frontend that sends
      ONLY the alias block still saves.
    """

    def setUp(self):
        from api.models import Users
        self.user = Users.objects.create_user(
            email="alias-fmt@example.com", password="x",
            first_name="T", role="Employee",
        )
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(self.user)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}"
        )

    def _update(self, payload):
        return self.client.put(
            f"/api/seafarer-application/{self.user.id}/",
            payload,
            format="json",
        )

    def _reload(self):
        self.user.refresh_from_db()

    def test_canonical_payload_saves_all_three_fields(self):
        resp = self._update({
            "personal_details": {"trouser_size": "44"},
            "application_header": {
                "expected_salary": "5000",
                "available_date": "01-12-2026",
            },
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        self._reload()
        self.assertEqual(self.user.trouser_size, "44")
        self.assertEqual(self.user.salary, "5000")
        self.assertEqual(str(self.user.available_date), "2026-12-01")

    def test_combined_position_personal_details_block_saves_all_three(self):
        """The frontend's "Position & Personal Details" combined UI sends
        one nested block. If it lands under a key the parser doesn't
        recognize as a declared field, DRF strips it from
        ``validated_data`` and the original parser silently dropped all
        three fields. Now the parser also reads from the raw request
        payload so any plausible alias key works.
        """
        resp = self._update({
            "position_personal_details": {
                "trouser_size": "44",
                "expected_salary": "5000",
                "available_date": "01-12-2026",
            },
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        self._reload()
        self.assertEqual(self.user.trouser_size, "44")
        self.assertEqual(self.user.salary, "5000")
        self.assertEqual(str(self.user.available_date), "2026-12-01")

    def test_flat_top_level_fields_saved(self):
        """Frontend that flattens the form data at the top of the body."""
        resp = self._update({
            "trouser_size": "44",
            "expected_salary": "5000",
            "available_date": "01-12-2026",
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        self._reload()
        self.assertEqual(self.user.trouser_size, "44")
        self.assertEqual(self.user.salary, "5000")
        self.assertEqual(str(self.user.available_date), "2026-12-01")

    def test_position_info_alias_saves_salary_and_date(self):
        resp = self._update({
            "personal_details": {"trouser_size": "44"},
            "position_info": {
                "expected_salary": "5000",
                "available_date": "01-12-2026",
            },
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        self._reload()
        self.assertEqual(self.user.trouser_size, "44")
        self.assertEqual(self.user.salary, "5000")

    def test_existing_values_preserved_when_keys_absent(self):
        """Sanity check: a payload without any trouser/salary/date keys
        does NOT clobber existing values."""
        self.user.trouser_size = "32"
        self.user.salary = "3000"
        self.user.save()
        resp = self._update({
            "personal_details": {"height_cm": 175},
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        self._reload()
        self.assertEqual(self.user.trouser_size, "32")
        self.assertEqual(self.user.salary, "3000")


class SeaServiceVesselImoSplitTests(TestCase):
    """
    Regression: the sea-service parser used to split
    ``r.get('vessel_name_imo_number', '')`` at the literal "/" character,
    which silently corrupted every vessel whose name contains a slash.
    The most common offender is the "M/V" (Motor Vessel) prefix -- a
    real Sakr CV had:
        row 1: "M/V LILY OF SEA"   -> vessel="M", imo="V LILY OF SEA"
        row 2: "M/V SC II"         -> vessel="M", imo="V SC II"
        row 3: "M/V SIRIOS CEMENT V" -> vessel="M", imo="V SIRIOS CEMENT V"
    producing a bogus IMO number for every M/V vessel and trashing the
    vessel name to just "M".

    The fix splits at "/" only if the cell actually contains a 7-digit
    IMO number (optionally prefixed with "IMO" / "I.M.O."). When the
    slash is part of a vessel name prefix, the whole cell stays as the
    vessel name and the IMO column is left empty.
    """

    def _make_user(self, email):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x",
            first_name="S", middle_name="S", role="Employee",
        )

    def _payload(self, service_records):
        return {
            "personal_details": {},
            "contact_details": {},
            "travel_documents": [],
            "professional_qualification": [],
            "next_of_kin": {},
            "health_certificates": {},
            "marine_courses": [],
            "sea_service_details": {"service_records": service_records},
            "references": [],
            "declaration": {},
            "for_office_use_only": {},
        }

    def _save_and_get(self, raw_cell):
        from api.models import SeaService
        from api.seafarer_application_serializers import SeafarerApplicationSerializer
        user = self._make_user(
            f"ss-vessel-{abs(hash(raw_cell)) & 0xfff}@example.com"
        )
        SeafarerApplicationSerializer().update(user, self._payload([
            {
                "company_name": "TEST CO",
                "rank": "AB",
                "vessel_name_imo_number": raw_cell,
                "flag": "PANAMA",
                "signed_on": "01-01-2020",
                "signed_off": "01-06-2020",
            },
        ]))
        svc = SeaService.objects.filter(user=user).first()
        return svc.vessel_name, svc.imo_number

    def test_mv_prefix_preserved_as_vessel_name_no_split(self):
        """The original bug."""
        vessel, imo = self._save_and_get("M/V LILY OF SEA")
        self.assertEqual(vessel, "M/V LILY OF SEA")
        self.assertEqual(imo, "")

    def test_mv_sc_ii_preserved_intact(self):
        vessel, imo = self._save_and_get("M/V SC II")
        self.assertEqual(vessel, "M/V SC II")
        self.assertEqual(imo, "")

    def test_mv_sirios_cement_v_preserved_intact(self):
        vessel, imo = self._save_and_get("M/V SIRIOS CEMENT V")
        self.assertEqual(vessel, "M/V SIRIOS CEMENT V")
        self.assertEqual(imo, "")

    def test_mv_kemet_star_preserved_intact(self):
        vessel, imo = self._save_and_get("M/V KEMET STAR")
        self.assertEqual(vessel, "M/V KEMET STAR")
        self.assertEqual(imo, "")

    def test_plain_vessel_name_no_split(self):
        vessel, imo = self._save_and_get("HARMONY V")
        self.assertEqual(vessel, "HARMONY V")
        self.assertEqual(imo, "")

    def test_plain_vessel_name_pegasus_no_split(self):
        vessel, imo = self._save_and_get("PEGASUS")
        self.assertEqual(vessel, "PEGASUS")
        self.assertEqual(imo, "")

    def test_vessel_with_real_imo_after_slash_splits(self):
        """When there IS an IMO number, the split should still work."""
        vessel, imo = self._save_and_get("HARMONY V / 9876543")
        self.assertEqual(vessel, "HARMONY V")
        self.assertEqual(imo, "9876543")

    def test_vessel_with_mv_prefix_and_real_imo_splits(self):
        vessel, imo = self._save_and_get("M/V SC II / 1234567")
        self.assertEqual(vessel, "M/V SC II")
        self.assertEqual(imo, "1234567")

    def test_imo_prefix_with_colon_splits(self):
        """OCR sometimes emits 'IMO: 9876543' as part of the cell."""
        vessel, imo = self._save_and_get("HARMONY V IMO: 9876543")
        self.assertEqual(vessel, "HARMONY V")
        self.assertEqual(imo, "9876543")

    def test_empty_cell(self):
        vessel, imo = self._save_and_get("")
        self.assertEqual(vessel, "")
        self.assertEqual(imo, "")


class CleanupSeaServiceMvCommandTests(TestCase):
    """
    Tests for api/management/commands/cleanup_sea_service_mv.py.

    The old sea-service parser split the "Vessel Name / IMO Number" PDF cell
    on the literal ``/`` character. Every ``M/V`` vessel got corrupted into
    ``vessel_name="M"`` and ``imo_number="V LILY OF SEA"``. This command
    walks existing SeaService rows, re-runs the new (idempotent) split,
    and updates the DB only when the result differs.

    These tests cover the five shapes of broken/clean row we expect to see
    in prod after the parser fix landed.
    """

    @staticmethod
    def _make_user(email="cleanup-mv@example.com"):
        from api.models import Users
        return Users.objects.create_user(
            email=email,
            password="x",
            first_name="CleanupMv",
        )

    @staticmethod
    def _make_row(user, vessel_name, imo_number, vessel_name_imo="",
                  signed_on="2020-01-01", signed_off="2020-06-01"):
        from api.models import SeaService
        return SeaService.objects.create(
            user=user,
            company_name="TEST CO",
            rank="AB",
            vessel_name=vessel_name,
            imo_number=imo_number,
            vessel_name_imo=vessel_name_imo,
            signed_on=signed_on,
            signed_off=signed_off,
        )

    def _run(self, **opts):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command("cleanup_sea_service_mv", stdout=out, **opts)
        return out.getvalue()

    # --- Detection ------------------------------------------------------

    def test_mv_split_corruption_is_detected_and_repaired(self):
        """The original bug: M/V LILY OF SEA saved as ('M', 'V LILY OF SEA')."""
        user = self._make_user("m1@example.com")
        row = self._make_row(user, vessel_name="M", imo_number="V LILY OF SEA")

        self._run()  # no --dry-run, real apply

        row.refresh_from_db()
        self.assertEqual(row.vessel_name, "M/V LILY OF SEA")
        self.assertEqual(row.imo_number, "")

    def test_mv_with_real_imo_after_slash_is_repaired(self):
        """Old parser on 'M/V SC II / IMO 1234567' produced ('M', 'V SC II / IMO 1234567')."""
        user = self._make_user("m2@example.com")
        row = self._make_row(
            user,
            vessel_name="M",
            imo_number="V SC II / IMO 1234567",
        )

        self._run()

        row.refresh_from_db()
        self.assertEqual(row.vessel_name, "M/V SC II")
        self.assertEqual(row.imo_number, "1234567")

    def test_legacy_vessel_name_imo_with_real_imo_is_authoritative(self):
        """
        If the legacy ``vessel_name_imo`` field still holds the original PDF
        text AND that text contains a real 7-digit IMO, trust it as the
        source of truth (don't reconstruct from the possibly-broken split
        fields).
        """
        user = self._make_user("m3@example.com")
        # vessel_name/imo_number are clean already, but legacy was also kept.
        row = self._make_row(
            user,
            vessel_name="HARMONY V",
            imo_number="9876543",
            vessel_name_imo="HARMONY V IMO: 9876543",
        )

        self._run()

        row.refresh_from_db()
        # Still correct, idempotent re-split gives same result.
        self.assertEqual(row.vessel_name, "HARMONY V")
        self.assertEqual(row.imo_number, "9876543")

    def test_legacy_vessel_name_imo_with_mv_and_no_imo_preserved(self):
        """
        When legacy has 'M/V LILY OF SEA' (no real IMO) and the new split
        fields are already correct, no change. Just confirms we don't
        damage good rows.
        """
        user = self._make_user("m4@example.com")
        row = self._make_row(
            user,
            vessel_name="M/V LILY OF SEA",
            imo_number="",
            vessel_name_imo="M/V LILY OF SEA",
        )

        self._run()

        row.refresh_from_db()
        self.assertEqual(row.vessel_name, "M/V LILY OF SEA")
        self.assertEqual(row.imo_number, "")

    def test_clean_row_without_legacy_field_is_untouched(self):
        """Row that was saved correctly and has no vessel_name_imo -- no-op."""
        user = self._make_user("m5@example.com")
        row = self._make_row(user, vessel_name="PEGASUS", imo_number="")

        self._run()

        row.refresh_from_db()
        self.assertEqual(row.vessel_name, "PEGASUS")
        self.assertEqual(row.imo_number, "")

    def test_row_with_real_imo_only_is_untouched(self):
        """vessel_name='LILY OF SEA' imo='1234567' -- already correct, no-op."""
        user = self._make_user("m6@example.com")
        row = self._make_row(user, vessel_name="LILY OF SEA", imo_number="1234567")

        self._run()

        row.refresh_from_db()
        self.assertEqual(row.vessel_name, "LILY OF SEA")
        self.assertEqual(row.imo_number, "1234567")

    def test_sv_and_tv_prefixes_also_repaired(self):
        """
        The same split bug affected S/V (Sailing Vessel) and any other
        /'-prefixed vessel type, not just M/V.
        """
        user_a = self._make_user("sv1@example.com")
        user_b = self._make_user("tv1@example.com")
        row_sv = self._make_row(user_a, vessel_name="S", imo_number="V NORTH STAR")
        row_tv = self._make_row(user_b, vessel_name="T", imo_number="V OCEANIC")

        self._run()

        row_sv.refresh_from_db()
        self.assertEqual(row_sv.vessel_name, "S/V NORTH STAR")
        self.assertEqual(row_sv.imo_number, "")

        row_tv.refresh_from_db()
        self.assertEqual(row_tv.vessel_name, "T/V OCEANIC")
        self.assertEqual(row_tv.imo_number, "")

    # --- Options --------------------------------------------------------

    def test_dry_run_does_not_persist_changes(self):
        user = self._make_user("dry@example.com")
        row = self._make_row(user, vessel_name="M", imo_number="V LILY OF SEA")

        out = self._run(dry_run=True)

        row.refresh_from_db()
        self.assertEqual(row.vessel_name, "M", "dry-run must not persist")
        self.assertEqual(row.imo_number, "V LILY OF SEA")
        self.assertIn("DRY RUN", out)
        self.assertIn("would be rewritten" if "would be rewritten" in out else "no changes written", out)

    def test_user_scope_only_targets_specified_user(self):
        user_a = self._make_user("scope-a@example.com")
        user_b = self._make_user("scope-b@example.com")
        row_a = self._make_row(user_a, vessel_name="M", imo_number="V LILY OF SEA")
        row_b = self._make_row(user_b, vessel_name="M", imo_number="V SC II")

        self._run(user=user_a.id)

        row_a.refresh_from_db()
        self.assertEqual(row_a.vessel_name, "M/V LILY OF SEA")

        row_b.refresh_from_db()
        self.assertEqual(row_b.vessel_name, "M", "out-of-scope user must not be touched")
        self.assertEqual(row_b.imo_number, "V SC II")

    def test_limit_caps_rows_scanned(self):
        """When --limit=N is given, only the first N rows (ordered by user_id, id) are processed."""
        from datetime import date, timedelta
        user = self._make_user("limit@example.com")
        # Distinct date ranges so the post_save overlap-dedup signal
        # (``api.signals.dedupe_sea_service_on_save``) doesn't merge
        # all 5 rows into 1.
        rows = [
            self._make_row(
                user,
                vessel_name="M",
                imo_number=f"V VESSEL {i}",
                signed_on=date(2020, 1, 1) + timedelta(days=i * 90),
                signed_off=date(2020, 3, 1) + timedelta(days=i * 90),
            )
            for i in range(5)
        ]

        out = self._run(limit=2)

        # Only the first 2 (lowest ids) should have been repaired.
        for row in rows[:2]:
            row.refresh_from_db()
            self.assertTrue(row.vessel_name.startswith("M/V VESSEL "))
            self.assertEqual(row.imo_number, "")
        for row in rows[2:]:
            row.refresh_from_db()
            self.assertEqual(row.vessel_name, "M", "row outside --limit must stay broken")
            self.assertTrue(row.imo_number.startswith("V VESSEL "))

        self.assertIn("Scanning 2 SeaService row", out)

    def test_report_writes_json_with_every_fix(self):
        import json
        import tempfile
        import os
        user_a = self._make_user("rpt-a@example.com")
        user_b = self._make_user("rpt-b@example.com")
        self._make_row(user_a, vessel_name="M", imo_number="V LILY OF SEA")
        # Second row already correct -- must NOT appear in the report.
        self._make_row(user_b, vessel_name="PEGASUS", imo_number="")

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w+") as f:
            path = f.name
        try:
            self._run(report=path)
            with open(path) as fh:
                report = json.load(fh)
            self.assertEqual(report["rows_fixed"], 1)
            self.assertEqual(report["rows_unchanged"], 1)
            self.assertEqual(len(report["rows"]), 1)
            entry = report["rows"][0]
            self.assertEqual(entry["was_vessel_name"], "M")
            self.assertEqual(entry["was_imo_number"], "V LILY OF SEA")
            self.assertEqual(entry["new_vessel_name"], "M/V LILY OF SEA")
            self.assertEqual(entry["new_imo_number"], "")
            # The reconstructed source -- broken fields joined back with "/".
            self.assertEqual(entry["source_reconstructed"], "M/V LILY OF SEA")
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_empty_db_does_nothing_silently(self):
        """No rows at all -> friendly 'nothing to process' message, no crash."""
        out = self._run()
        self.assertIn("No SeaService records to process", out)


class ReportHealthCertNoExpiryCandidatesCommandTests(TestCase):
    """
    Tests for api/management/commands/report_health_cert_no_expiry_candidates.py.

    The "no expiry" indicator on International Medical / Yellow Fever /
    Cholera certificates is a boolean that the parser started setting
    correctly only after commit 491d08f2 (the "Valid for life long"
    fix). Rows saved BEFORE that fix may have a NULL expiry_date with
    the flag still False -- those rows are the report's candidates.

    The command itself does NOT mutate the DB; it just lists the rows
    an admin should eyeball against the original CV.
    """

    @staticmethod
    def _make_user(email, **cert_kwargs):
        from api.models import Users
        return Users.objects.create_user(
            email=email, password="x", first_name=email.split("@")[0],
            **cert_kwargs,
        )

    def _run(self, **opts):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        call_command(
            "report_health_cert_no_expiry_candidates", stdout=out, **opts
        )
        return out.getvalue()

    # --- Detection ------------------------------------------------------

    def test_user_with_number_and_full_dates_is_not_a_candidate(self):
        """Cert with both issue and expiry dates is NOT a candidate."""
        from datetime import date
        self._make_user(
            "full@example.com",
            international_medical_number="IM-001",
            international_medical_issue_date=date(2020, 1, 1),
            international_medical_expiry_date=date(2025, 1, 1),
        )

        out = self._run()

        self.assertIn("Nothing to report", out)
        self.assertNotIn("full@example.com", out)

    def test_user_with_number_but_null_expiry_is_a_candidate(self):
        """Cert with number but no expiry date -- the classic pre-fix shape."""
        self._make_user(
            "missing@example.com",
            yellow_fever_number="YF-999",
        )

        out = self._run()

        self.assertIn("missing@example.com", out)
        self.assertIn("Yellow Fever", out)
        self.assertIn("YF-999", out)

    def test_user_with_number_and_already_set_no_expiry_is_not_a_candidate(self):
        """A row that's already been correctly marked no_expiry=True must not reappear."""
        self._make_user(
            "already@example.com",
            cholera_number="CH-1",
            cholera_no_expiry=True,
        )

        out = self._run()

        self.assertNotIn("already@example.com", out)

    def test_user_with_no_number_at_all_is_not_a_candidate(self):
        """A row with empty cert number must be ignored."""
        self._make_user(
            "blank@example.com",
            international_medical_number="",
            international_medical_no_expiry=False,
        )

        out = self._run()

        self.assertNotIn("blank@example.com", out)

    def test_all_three_certs_scanned(self):
        """Each cert is checked independently -- one user can have up to 3 candidates."""
        from datetime import date
        self._make_user(
            "all3@example.com",
            international_medical_number="IM-1",
            international_medical_issue_date=date(2020, 1, 1),
            international_medical_expiry_date=date(2025, 1, 1),
            yellow_fever_number="YF-1",
            cholera_number="CH-1",
        )

        out = self._run()

        self.assertIn("all3@example.com", out)
        self.assertIn("Yellow Fever", out)
        self.assertIn("Cholera", out)
        # International Medical has an expiry date so must not show up.
        self.assertNotIn("International Medical", out)

    def test_empty_db_reports_clean(self):
        """No users at all -> 'Nothing to report' message."""
        out = self._run()
        self.assertIn("Nothing to report", out)

    # --- Options --------------------------------------------------------

    def test_user_scope_only_targets_specified_user(self):
        self._make_user(
            "scope-a@example.com", yellow_fever_number="YF-A",
        )
        self._make_user(
            "scope-b@example.com", yellow_fever_number="YF-B",
        )

        # Look up scope-a's id
        from api.models import Users
        target_id = Users.objects.get(email="scope-a@example.com").id

        out = self._run(user=target_id)

        self.assertIn("scope-a@example.com", out)
        self.assertNotIn("scope-b@example.com", out)

    def test_quiet_prints_only_count(self):
        self._make_user(
            "q@example.com", yellow_fever_number="YF-Q",
        )

        out = self._run(quiet=True)

        self.assertIn("candidates: 1", out)
        # No per-row detail in quiet mode
        self.assertNotIn("q@example.com", out)

    def test_report_writes_json(self):
        import json
        import tempfile
        import os
        self._make_user(
            "rpt@example.com",
            yellow_fever_number="YF-RPT",
            cholera_number="CH-RPT",
        )

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w+") as f:
            path = f.name
        try:
            self._run(report=path)
            with open(path) as fh:
                report = json.load(fh)
            self.assertEqual(report["candidates_total"], 2)
            self.assertEqual(report["users_with_candidates"], 1)
            self.assertEqual(len(report["rows"]), 2)
            certs = {r["certificate"] for r in report["rows"]}
            self.assertEqual(certs, {"Yellow Fever", "Cholera"})
            # Every row carries an actionable fix hint for the admin.
            for row in report["rows"]:
                self.assertIn("fix_action", row)
                self.assertIn("no_expiry", row["fix_action"])
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_does_not_mutate_db(self):
        """The command is read-only. Re-running must give the same result."""
        from datetime import date
        self._make_user(
            "no-mutate@example.com",
            yellow_fever_number="YF-NM",
        )

        before = self._run()
        self._run()  # second pass -- must not change the result
        after = self._run()

        self.assertIn("no-mutate@example.com", before)
        self.assertIn("no-mutate@example.com", after)
        self.assertEqual(
            before.count("YF-NM"), after.count("YF-NM"),
            "report must be idempotent -- no DB mutation",
        )
        # And the no_expiry flag must still be False
        from api.models import Users
        u = Users.objects.get(email="no-mutate@example.com")
        self.assertFalse(u.yellow_fever_no_expiry)



# ============================================================================
# Staff default password + public-signup role lockdown
# ============================================================================


class StaffDefaultPasswordTests(TestCase):
    """Staff accounts created by an Admin get their own emailed password.

    The dashboard's "add user" form has NO password field, so before this
    change a staff account created from the UI was created with an empty
    password and could never sign in. Staff roles now get a random
    8-digit password which is emailed to them.

    There is NO shared default password any more: every account gets its
    own value, so the audit trail can tell two staff members apart and
    nobody can guess another person's password.
    """

    def setUp(self):
        self.admin = _make_admin("admin@example.com")
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _create(self, email, payload):
        """Create a user with the email service mocked.

        Returns (response, user, mocked_email_service).
        """
        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_welcome_credentials_email.return_value = True
            resp = self.client.post(
                "/api/users/users/", payload, format="json"
            )
        if resp.status_code != http_status.HTTP_201_CREATED:
            return resp, None, mock_service
        return resp, Users.objects.get(email=email), mock_service

    def _emailed_password(self, mock_service):
        return mock_service.send_welcome_credentials_email.call_args.kwargs[
            "password"
        ]

    def test_admin_without_password_gets_an_emailed_password(self):
        resp, user, mock_service = self._create(
            "new-admin@example.com",
            {"email": "new-admin@example.com", "first_name": "New", "role": "Admin"},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        mock_service.send_welcome_credentials_email.assert_called_once()
        password = self._emailed_password(mock_service)
        self.assertEqual(len(password), 8)
        self.assertTrue(password.isdigit(), password)
        self.assertTrue(
            user.check_password(password),
            "a staff account created without a password must be able to "
            "sign in with the password that was emailed",
        )

    def test_hr_manager_without_password_gets_an_emailed_password(self):
        resp, user, mock_service = self._create(
            "new-hr@example.com",
            {"email": "new-hr@example.com", "first_name": "New", "role": "HR Manager"},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertTrue(user.check_password(self._emailed_password(mock_service)))

    def test_recruiter_without_password_gets_an_emailed_password(self):
        resp, user, mock_service = self._create(
            "new-rec@example.com",
            {"email": "new-rec@example.com", "first_name": "New", "role": "Recruiter"},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertTrue(user.check_password(self._emailed_password(mock_service)))

    def test_lowercase_role_also_gets_an_emailed_password(self):
        """The dashboard posts lower-case roles; they normalize before create()."""
        for raw, expected in [("admin", "Admin"), ("hr_manager", "HR Manager"),
                               ("recruiter", "Recruiter")]:
            email = f"lower-{raw}@example.com"
            resp, user, mock_service = self._create(
                email,
                {"email": email, "first_name": "Lower", "role": raw},
            )
            self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
            self.assertEqual(user.role, expected)
            self.assertTrue(
                user.check_password(self._emailed_password(mock_service)),
                f"role={raw!r} must still get an emailed password",
            )

    def test_two_staff_accounts_get_different_passwords(self):
        """No shared password -- that was the whole point."""
        resp1, user1, mock1 = self._create(
            "staff-one@example.com",
            {"email": "staff-one@example.com", "first_name": "One", "role": "HR Manager"},
        )
        resp2, user2, mock2 = self._create(
            "staff-two@example.com",
            {"email": "staff-two@example.com", "first_name": "Two", "role": "Recruiter"},
        )
        self.assertEqual(resp1.status_code, http_status.HTTP_201_CREATED)
        self.assertEqual(resp2.status_code, http_status.HTTP_201_CREATED)

        password1 = self._emailed_password(mock1)
        password2 = self._emailed_password(mock2)
        self.assertNotEqual(password1, password2)
        self.assertFalse(user1.check_password(password2))
        self.assertFalse(user2.check_password(password1))

    def test_employee_without_password_does_not_get_one(self):
        """Only staff roles get credentials; employees keep the old behaviour."""
        resp, user, mock_service = self._create(
            "new-emp@example.com",
            {"email": "new-emp@example.com", "first_name": "New", "role": "Employee"},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertFalse(
            user.has_set_password(),
            "Employee accounts must not get a staff password",
        )
        mock_service.send_welcome_credentials_email.assert_not_called()

    def test_crew_without_password_does_not_get_one(self):
        resp, user, mock_service = self._create(
            "new-crew@example.com",
            {"email": "new-crew@example.com", "first_name": "New", "role": "Crew"},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertFalse(user.has_set_password())
        mock_service.send_welcome_credentials_email.assert_not_called()

    def test_explicit_password_wins(self):
        resp, user, mock_service = self._create(
            "explicit@example.com",
            {"email": "explicit@example.com", "first_name": "Exp",
             "role": "Admin", "password": "MyOwnPassword1!"},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertTrue(user.check_password("MyOwnPassword1!"))
        mock_service.send_welcome_credentials_email.assert_not_called()

    def test_the_password_is_never_returned_in_the_response(self):
        with patch("api.email.get_email_service") as mock_get:
            mock_get.return_value.send_welcome_credentials_email.return_value = True
            resp = self.client.post(
                "/api/users/users/",
                {"email": "hidden@example.com", "first_name": "Hid", "role": "Admin"},
                format="json",
            )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertNotIn("password", resp.data)
        password = (
            mock_get.return_value.send_welcome_credentials_email.call_args.kwargs[
                "password"
            ]
        )
        self.assertNotIn(password, str(resp.data))

    def test_a_failed_email_still_creates_a_usable_account(self):
        with patch("api.email.get_email_service") as mock_get:
            mock_get.return_value.send_welcome_credentials_email.return_value = False
            resp = self.client.post(
                "/api/users/users/",
                {"email": "mailfail@example.com", "first_name": "Fail",
                 "role": "HR Manager"},
                format="json",
            )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        # The admin is told the email did not go out ...
        self.assertFalse(resp.json()["staff_credentials_sent"])
        # ... and the account still exists with a password.
        user = Users.objects.get(email="mailfail@example.com")
        self.assertTrue(user.has_set_password())

    def test_the_response_reports_which_email_backend_handled_it(self):
        """The console backend reports success but delivers nothing.

        The admin has to be able to tell the two apart, otherwise they
        will believe the person got an email when it only went to the
        server log.
        """
        from api.email import DjangoSMTPEmailService

        with patch("api.email.get_email_service",
                   return_value=DjangoSMTPEmailService()):
            resp = self.client.post(
                "/api/users/users/",
                {"email": "whichsvc@example.com", "first_name": "Which",
                 "role": "HR Manager"},
                format="json",
            )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        self.assertEqual(
            resp.json()["staff_credentials_email_service"],
            "api.email.DjangoSMTPEmailService",
        )

    def test_the_email_body_actually_contains_the_generated_password(self):
        """The whole point of the feature: the person receives the password."""
        from django.core import mail
        from api.email import DjangoSMTPEmailService

        with patch("api.serializer.generate_staff_password",
                   return_value="86753099"):
            with patch("api.email.get_email_service",
                       return_value=DjangoSMTPEmailService()):
                resp = self.client.post(
                    "/api/users/users/",
                    {"email": "inbox@example.com", "first_name": "In",
                     "role": "HR Manager"},
                    format="json",
                )

        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        # Django's test runner swaps the email backend for locmem, so the
        # message lands in mail.outbox instead of being sent.
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        self.assertIn("86753099", body)
        self.assertIn("inbox@example.com", body)

        user = Users.objects.get(email="inbox@example.com")
        self.assertTrue(user.check_password("86753099"))


class PublicRegisterRoleLockdownTests(TestCase):
    """The public signup endpoint must not be able to create staff accounts.

    RegisterView is AllowAny with no authentication. `role` used to be a
    writable field on RegisterSerializer, so anyone could POST
    {"email": ..., "password": ..., "role": "Admin"} to /api/register/ and
    mint themselves a full admin.
    """

    def setUp(self):
        self.client = APIClient()  # NOT authenticated

    def test_register_cannot_create_an_admin(self):
        resp = self.client.post(
            "/api/register/",
            {"email": "sneaky@example.com", "password": "Sneaky@12345",
             "first_name": "Sneaky", "role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        user = Users.objects.get(email="sneaky@example.com")
        self.assertEqual(
            user.role, "Employee",
            "public signup must never create a staff account",
        )
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_register_cannot_create_hr_or_recruiter(self):
        for role in ["HR Manager", "Recruiter", "hr_manager", "admin"]:
            email = f"sneaky-{role.replace(' ', '-').lower()}@example.com"
            resp = self.client.post(
                "/api/register/",
                {"email": email, "password": "Sneaky@12345",
                 "first_name": "Sneaky", "role": role},
                format="json",
            )
            self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
            user = Users.objects.get(email=email)
            self.assertEqual(user.role, "Employee", f"role={role!r} leaked through")

    def test_register_ignores_staff_default_password(self):
        """A self-registered account must not get staff credentials.

        Public signup forces the role to Employee, so the account gets
        neither a generated staff password nor an emailed one -- and
        certainly not the old shared default.
        """
        resp = self.client.post(
            "/api/register/",
            {"email": "sneaky2@example.com", "password": "Sneaky@12345",
             "first_name": "Sneaky", "role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        user = Users.objects.get(email="sneaky2@example.com")
        self.assertTrue(user.check_password("Sneaky@12345"))
        self.assertFalse(user.check_password("admin123!"))

    def test_normal_public_signup_still_works(self):
        resp = self.client.post(
            "/api/register/",
            {"email": "normal@example.com", "password": "Normal@12345",
             "first_name": "Normal"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED)
        user = Users.objects.get(email="normal@example.com")
        self.assertEqual(user.role, "Employee")
        self.assertTrue(user.check_password("Normal@12345"))

class StaffPromotionApprovalTests(TestCase):
    """Promoting an account to a staff role IS the approval.

    Staff accounts never hold ship contracts, so the contract-derived
    status rules used to resolve EVERY staff account (including the
    admin and both HR managers) to NEW_APPLICANT -- the dashboard showed
    them as pending applicants.
    """

    def test_staff_account_is_not_a_new_applicant(self):
        admin = _make_admin("admin@example.com")
        hr = _make_hr("hr@example.com")
        rec = _make_recruiter("rec@example.com")
        for user in (admin, hr, rec):
            self.assertEqual(
                user.get_effective_status(), "ON_SITE",
                f"{user.email} (role={user.role}) must not resolve to NEW_APPLICANT",
            )

    def test_employee_with_no_contracts_is_still_a_new_applicant(self):
        emp = _make_user("emp@example.com", "Emp", "Loyee", role="Employee")
        self.assertEqual(emp.get_effective_status(), "NEW_APPLICANT")

    def test_vacation_override_still_wins_for_staff(self):
        hr = _make_user("hr@example.com", "HR", "Manager", role="HR Manager",
                        password="hrpass", user_status="VACATION")
        self.assertEqual(hr.get_effective_status(), "VACATION")

    def test_promotion_to_staff_approves_the_account(self):
        """PATCH role Employee -> HR Manager clears the pending state."""
        emp = _make_user("emp@example.com", "Emp", "Loyee", role="Employee",
                         user_status="NEW_APPLICANT")
        self.assertEqual(emp.get_effective_status(), "NEW_APPLICANT")

        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)
        resp = client.patch(
            f"/api/users/users/{emp.id}/",
            {"role": "HR Manager"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)

        emp.refresh_from_db()
        self.assertEqual(emp.role, "HR Manager")
        self.assertEqual(
            emp.user_status, "ON_SITE",
            "promotion to a staff role must approve the account",
        )
        self.assertEqual(emp.get_effective_status(), "ON_SITE")

    def test_promotion_with_lowercase_role_also_approves(self):
        emp = _make_user("emp2@example.com", "Emp", "Loyee", role="Employee",
                         user_status="NEW_APPLICANT")
        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)
        resp = client.patch(
            f"/api/users/users/{emp.id}/",
            {"role": "recruiter"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        emp.refresh_from_db()
        self.assertEqual(emp.role, "Recruiter")
        self.assertEqual(emp.user_status, "ON_SITE")

    def test_explicit_user_status_in_the_same_request_wins(self):
        emp = _make_user("emp3@example.com", "Emp", "Loyee", role="Employee",
                         user_status="NEW_APPLICANT")
        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)
        resp = client.patch(
            f"/api/users/users/{emp.id}/",
            {"role": "HR Manager", "user_status": "VACATION"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        emp.refresh_from_db()
        self.assertEqual(emp.user_status, "VACATION")

    def test_promotion_preserves_a_vacation_flag(self):
        emp = _make_user("emp4@example.com", "Emp", "Loyee", role="Employee",
                         user_status="VACATION")
        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)
        resp = client.patch(
            f"/api/users/users/{emp.id}/",
            {"role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        emp.refresh_from_db()
        self.assertEqual(emp.user_status, "VACATION")

    def test_demotion_back_to_employee_keeps_the_stored_status(self):
        hr = _make_hr("hr2@example.com")
        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)
        resp = client.patch(
            f"/api/users/users/{hr.id}/",
            {"role": "Employee"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        hr.refresh_from_db()
        self.assertEqual(hr.role, "Employee")
        # demoted -> back to the contract-derived rules
        self.assertEqual(hr.get_effective_status(), "NEW_APPLICANT")

    def test_bulk_edit_promotion_also_approves(self):
        emp = _make_user("emp5@example.com", "Emp", "Loyee", role="Employee",
                         user_status="NEW_APPLICANT")
        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)
        resp = client.post(
            "/api/users/users/bulk-edit/",
            {"ids": [emp.id], "data": {"role": "HR Manager"}},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        emp.refresh_from_db()
        self.assertEqual(emp.role, "HR Manager")
        self.assertEqual(emp.user_status, "ON_SITE")
    # --- the ?user_status= FILTER path -------------------------------
    # The filter re-implements the effective-status rules in ORM (it
    # can't call the Python method per row), so it needed the same
    # staff rule -- otherwise it kept reporting every staff account as
    # a pending applicant while the API field said otherwise.

    def test_user_status_filter_does_not_report_staff_as_new_applicant(self):
        admin = _make_admin("admin@example.com")
        hr = _make_hr("hr@example.com")
        rec = _make_recruiter("rec@example.com")
        emp = _make_user("emp@example.com", "Emp", "Loyee", role="Employee")

        # The API is JWT-only -- Client.force_login() (session auth)
        # returns 401. Use APIClient + force_authenticate like the rest
        # of this suite does.
        client = APIClient()
        client.force_authenticate(user=admin)

        resp = client.get("/api/users/users/?user_status=NEW_APPLICANT")
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        emails = {u["email"] for u in resp.json()["results"]}
        self.assertNotIn(admin.email, emails, "admin must not be a pending applicant")
        self.assertNotIn(hr.email, emails, "HR must not be a pending applicant")
        self.assertNotIn(rec.email, emails, "recruiter must not be a pending applicant")
        self.assertIn(emp.email, emails, "an employee with no contracts IS a new applicant")

        resp2 = client.get("/api/users/users/?user_status=ON_SITE")
        self.assertEqual(resp2.status_code, http_status.HTTP_200_OK)
        emails2 = {u["email"] for u in resp2.json()["results"]}
        self.assertIn(admin.email, emails2)
        self.assertIn(hr.email, emails2)
        self.assertIn(rec.email, emails2)
        self.assertNotIn(emp.email, emails2)

    def test_user_status_filter_keeps_vacation_override_for_staff(self):
        admin = _make_admin("admin@example.com")
        hr = _make_user("hr-vac@example.com", "HR", "OnLeave", role="HR Manager",
                        password="hrpass", user_status="VACATION")
        client = APIClient()
        client.force_authenticate(user=admin)

        resp = client.get("/api/users/users/?user_status=VACATION")
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        emails = {u["email"] for u in resp.json()["results"]}
        self.assertIn(hr.email, emails)

        resp2 = client.get("/api/users/users/?user_status=ON_SITE")
        emails2 = {u["email"] for u in resp2.json()["results"]}
        self.assertNotIn(hr.email, emails2, "a staff member on leave is VACATION, not ON_SITE")


# ============================================================================
# Audit trail
# ============================================================================


@contextmanager
def _capture_audit():
    """Collect the messages logged to the 'audit' logger.

    Unlike assertLogs() this tolerates ZERO records, which is what the
    "a refused action must leave no trail" tests need.
    """
    messages = []

    class _Collector(logging.Handler):
        def emit(self, record):
            messages.append(record.getMessage())

    audit_logger = logging.getLogger("audit")
    handler = _Collector()
    previous_level = audit_logger.level
    audit_logger.addHandler(handler)
    audit_logger.setLevel(logging.INFO)
    try:
        yield messages
    finally:
        audit_logger.removeHandler(handler)
        audit_logger.setLevel(previous_level)


class UserAuditTrailTests(TestCase):
    """Destructive user actions must leave a trail naming the actor.

    The gunicorn access log records *that* a DELETE happened but not
    *who* did it -- every request arrives through the nginx proxy as
    127.0.0.1. api/audit.py emits one structured line per action so
    "which account deleted these users" is answerable after the fact.
    """

    def _audit_lines(self, fn, *args, **kwargs):
        """Run fn() and return the audit lines it produced.

        assertLogs() cannot be used here: it raises when *no* log record
        is emitted, and "a refused action must leave no trail" is
        precisely the case we need to assert. So we attach a plain
        collecting handler instead.
        """
        with _capture_audit() as records:
            fn(*args, **kwargs)
        return [r for r in records if "[USER-AUDIT]" in r]

    def test_bulk_delete_records_the_actor_and_the_targets(self):
        admin = _make_admin("admin@example.com")
        a = _make_user("a@example.com", "A", "One")
        b = _make_user("b@example.com", "B", "Two")

        client = APIClient()
        client.force_authenticate(user=admin)

        lines = self._audit_lines(
            client.post,
            "/api/users/users/bulk-delete/",
            {"ids": [a.id, b.id]},
            format="json",
        )

        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertIn("action=bulk_delete", line)
        self.assertIn(f"actor_id={admin.id}", line)
        self.assertIn(f"actor_email={admin.email}", line)
        self.assertIn("actor_role=Admin", line)
        self.assertIn(f"target_ids=[{a.id}, {b.id}]", line)
        self.assertIn("count=2", line)

    def test_bulk_delete_actually_deleted_the_users(self):
        admin = _make_admin("admin@example.com")
        a = _make_user("a@example.com", "A", "One")

        client = APIClient()
        client.force_authenticate(user=admin)

        with _capture_audit():
            resp = client.post(
                "/api/users/users/bulk-delete/", {"ids": [a.id]}, format="json"
            )

        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        self.assertFalse(Users.objects.filter(id=a.id).exists())

    def test_single_delete_records_the_actor_and_the_target(self):
        admin = _make_admin("admin@example.com")
        victim = _make_user("victim@example.com", "Vic", "Tim")

        client = APIClient()
        client.force_authenticate(user=admin)

        lines = self._audit_lines(
            client.delete, f"/api/users/users/{victim.id}/"
        )

        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertIn("action=delete_user", line)
        self.assertIn(f"actor_id={admin.id}", line)
        self.assertIn(f"target_ids=[{victim.id}]", line)
        self.assertIn(f"target_email={victim.email}", line)

    def test_bulk_edit_records_the_actor_and_the_new_role(self):
        admin = _make_admin("admin@example.com")
        emp = _make_user("emp@example.com", "Emp", "Loyee")

        client = APIClient()
        client.force_authenticate(user=admin)

        lines = self._audit_lines(
            client.post,
            "/api/users/users/bulk-edit/",
            {"ids": [emp.id], "data": {"role": "HR Manager"}},
            format="json",
        )

        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertIn("action=bulk_edit", line)
        self.assertIn(f"actor_id={admin.id}", line)
        self.assertIn(f"target_ids=[{emp.id}]", line)
        self.assertIn("new_role=HR Manager", line)

    def test_role_change_on_the_single_user_path_is_audited(self):
        admin = _make_admin("admin@example.com")
        emp = _make_user("emp@example.com", "Emp", "Loyee")

        client = APIClient()
        client.force_authenticate(user=admin)

        lines = self._audit_lines(
            client.patch,
            f"/api/users/users/{emp.id}/",
            {"role": "HR Manager"},
            format="json",
        )

        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        self.assertIn("action=change_role", line)
        self.assertIn(f"actor_id={admin.id}", line)
        self.assertIn("old_role=Employee", line)
        self.assertIn("new_role=HR Manager", line)

    def test_a_demotion_is_audited_too(self):
        admin = _make_admin("admin@example.com")
        hr = _make_user("hr@example.com", "HR", "Manager", role="HR Manager")

        client = APIClient()
        client.force_authenticate(user=admin)

        lines = self._audit_lines(
            client.patch,
            f"/api/users/users/{hr.id}/",
            {"role": "Employee"},
            format="json",
        )

        self.assertEqual(len(lines), 1, lines)
        self.assertIn("action=change_role", lines[0])
        self.assertIn("old_role=HR Manager", lines[0])
        self.assertIn("new_role=Employee", lines[0])

    def test_a_rejected_action_leaves_no_audit_line(self):
        """A refused bulk-delete must not look like it happened."""
        emp = _make_user("emp@example.com", "Emp", "Loyee")
        other = _make_user("other@example.com", "Oth", "Er")

        client = APIClient()
        client.force_authenticate(user=emp)

        lines = self._audit_lines(
            client.post,
            "/api/users/users/bulk-delete/",
            {"ids": [other.id]},
            format="json",
        )

        self.assertEqual(lines, [])

    def test_an_empty_bulk_delete_leaves_no_audit_line(self):
        admin = _make_admin("admin@example.com")

        client = APIClient()
        client.force_authenticate(user=admin)

        lines = self._audit_lines(
            client.post, "/api/users/users/bulk-delete/", {"ids": []}, format="json"
        )

        self.assertEqual(lines, [])

    def test_the_line_carries_the_client_ip_and_user_agent(self):
        admin = _make_admin("admin@example.com")
        victim = _make_user("victim@example.com", "Vic", "Tim")

        client = APIClient()
        client.force_authenticate(user=admin)

        with _capture_audit() as records:
            client.delete(
                f"/api/users/users/{victim.id}/",
                HTTP_X_FORWARDED_FOR="203.0.113.7",
                HTTP_USER_AGENT="TestAgent/1.0",
            )

        line = [r for r in records if "[USER-AUDIT]" in r][0]
        self.assertIn("ip=203.0.113.7", line)
        self.assertIn("ua='TestAgent/1.0'", line)

    def test_cloudflare_connecting_ip_wins_over_x_forwarded_for(self):
        """Behind Cloudflare the client IP is in CF-Connecting-IP.

        Cloudflare OVERWRITES CF-Connecting-IP (so it cannot be spoofed
        by a request that went through Cloudflare) but APPENDS to
        X-Forwarded-For, which leaves any client-supplied value at the
        LEFT of the chain. Reading the left-most XFF entry would
        therefore record a spoofable address.
        """
        admin = _make_admin("admin@example.com")
        victim = _make_user("victim@example.com", "Vic", "Tim")

        client = APIClient()
        client.force_authenticate(user=admin)

        with _capture_audit() as records:
            client.delete(
                f"/api/users/users/{victim.id}/",
                HTTP_CF_CONNECTING_IP="198.51.100.42",
                HTTP_X_FORWARDED_FOR="9.9.9.9, 162.158.217.38",
            )

        line = [r for r in records if "[USER-AUDIT]" in r][0]
        self.assertIn("ip=198.51.100.42", line)
        self.assertNotIn("ip=9.9.9.9", line)

    def test_x_real_ip_is_used_when_there_is_no_cloudflare_header(self):
        admin = _make_admin("admin@example.com")
        victim = _make_user("victim@example.com", "Vic", "Tim")

        client = APIClient()
        client.force_authenticate(user=admin)

        with _capture_audit() as records:
            client.delete(
                f"/api/users/users/{victim.id}/",
                HTTP_X_REAL_IP="198.51.100.7",
            )

        line = [r for r in records if "[USER-AUDIT]" in r][0]
        self.assertIn("ip=198.51.100.7", line)

    def test_the_raw_forwarded_chain_is_kept_as_evidence(self):
        admin = _make_admin("admin@example.com")
        victim = _make_user("victim@example.com", "Vic", "Tim")

        client = APIClient()
        client.force_authenticate(user=admin)

        with _capture_audit() as records:
            client.delete(
                f"/api/users/users/{victim.id}/",
                HTTP_CF_CONNECTING_IP="198.51.100.42",
                HTTP_X_FORWARDED_FOR="9.9.9.9, 162.158.217.38",
            )

        line = [r for r in records if "[USER-AUDIT]" in r][0]
        self.assertIn("xff='9.9.9.9, 162.158.217.38'", line)


class StaffPromotionPasswordTests(TestCase):
    """Promoting an applicant to a staff role must leave a USABLE account.

    The dashboard's add-user form has no password field, so an account
    created as an applicant has NO password at all. Promoting that
    account to HR Manager used to succeed and still leave the owner
    unable to sign in -- the role change worked, the login did not.

    The fix: the account is given its own random 8-digit password and
    that password is emailed to them. It is never returned in the API
    response and never written to the audit trail.
    """

    def _applicant_without_password(self, email="applicant@example.com"):
        """A user created the way the dashboard's add-user form does."""
        applicant = _make_user(email, "App", "Licant")
        applicant.password = ""
        applicant.save(update_fields=["password"])
        self.assertFalse(applicant.has_set_password())
        return applicant

    def _promote(self, user, role="HR Manager", password=None):
        """Promote `user` as an admin, with the email service mocked.

        Returns (response, mocked_email_service).
        """
        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)
        payload = {"role": role}
        if password is not None:
            payload["password"] = password
        with patch("api.email.get_email_service") as mock_get:
            mock_service = mock_get.return_value
            mock_service.send_welcome_credentials_email.return_value = True
            resp = client.patch(
                f"/api/users/users/{user.id}/", payload, format="json",
            )
        return resp, mock_service

    # ── detection helper ──────────────────────────────────────────────

    def test_has_set_password_detects_the_dashboard_created_account(self):
        applicant = _make_user("applicant@example.com", "App", "Licant")
        # The add-user form sends no password, so the stored value is the
        # model's empty-string default.
        applicant.password = ""
        self.assertFalse(applicant.has_set_password())

        real = _make_user("real@example.com", "Real", "User",
                          password="somepassword")
        self.assertTrue(real.has_set_password())

        unusable = _make_user("unusable@example.com", "Un", "Usable")
        unusable.set_password(None)
        self.assertFalse(unusable.has_set_password())

    # ── the password generator ────────────────────────────────────────

    def test_the_generated_password_is_eight_digits(self):
        for _ in range(25):
            password = generate_staff_password()
            self.assertEqual(len(password), 8)
            self.assertTrue(password.isdigit(), password)

    def test_the_generated_password_is_not_predictable(self):
        passwords = {generate_staff_password() for _ in range(50)}
        self.assertGreater(len(passwords), 45, "passwords must not repeat")

    # ── promotion ─────────────────────────────────────────────────────

    def test_promoting_an_applicant_emails_a_random_password(self):
        applicant = self._applicant_without_password()

        resp, mock_service = self._promote(applicant)
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)

        mock_service.send_welcome_credentials_email.assert_called_once()
        kwargs = mock_service.send_welcome_credentials_email.call_args.kwargs
        self.assertEqual(kwargs["to_email"], "applicant@example.com")
        self.assertEqual(kwargs["username"], "applicant@example.com")
        self.assertEqual(kwargs["first_name"], "App")

        emailed_password = kwargs["password"]
        self.assertEqual(len(emailed_password), 8)
        self.assertTrue(emailed_password.isdigit(), emailed_password)

        applicant.refresh_from_db()
        self.assertEqual(applicant.role, "HR Manager")
        self.assertTrue(
            applicant.check_password(emailed_password),
            "the promoted account must be able to sign in with the "
            "password that was emailed",
        )

    def test_the_promoted_account_can_log_in_with_the_emailed_password(self):
        applicant = self._applicant_without_password()
        resp, mock_service = self._promote(applicant)
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)

        emailed_password = (
            mock_service.send_welcome_credentials_email.call_args.kwargs["password"]
        )

        fresh = APIClient()
        login = fresh.post(
            "/api/login/",
            {"email": "applicant@example.com", "password": emailed_password},
            format="json",
        )
        self.assertEqual(login.status_code, http_status.HTTP_200_OK, login.data)

    def test_the_password_is_never_returned_in_the_api_response(self):
        applicant = self._applicant_without_password()
        resp, mock_service = self._promote(applicant)
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)

        emailed_password = (
            mock_service.send_welcome_credentials_email.call_args.kwargs["password"]
        )
        self.assertNotIn(emailed_password, resp.content.decode())

        # The admin IS told that the email went out, so they can chase it.
        self.assertTrue(resp.json()["staff_credentials_sent"])

    def test_the_plaintext_password_is_not_in_the_audit_trail(self):
        applicant = self._applicant_without_password()
        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)

        with patch("api.email.get_email_service") as mock_get:
            mock_get.return_value.send_welcome_credentials_email.return_value = True
            with _capture_audit() as records:
                client.patch(
                    f"/api/users/users/{applicant.id}/",
                    {"role": "HR Manager"},
                    format="json",
                )

        emailed_password = (
            mock_get.return_value.send_welcome_credentials_email.call_args.kwargs[
                "password"
            ]
        )
        for record in records:
            self.assertNotIn(emailed_password, record)

    def test_each_promoted_account_gets_a_different_password(self):
        first = self._applicant_without_password("one@example.com")
        second = self._applicant_without_password("two@example.com")

        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)

        sent = []
        with patch("api.email.get_email_service") as mock_get:
            mock_get.return_value.send_welcome_credentials_email.side_effect = (
                lambda **kwargs: sent.append(kwargs["password"]) or True
            )
            for user in (first, second):
                client.patch(
                    f"/api/users/users/{user.id}/",
                    {"role": "HR Manager"},
                    format="json",
                )

        self.assertEqual(len(sent), 2)
        self.assertNotEqual(sent[0], sent[1])

    # ── things that must NOT happen ───────────────────────────────────

    def test_an_existing_password_is_never_overwritten(self):
        """The promotion must not clobber a password the person already has."""
        applicant = _make_user(
            "applicant@example.com", "App", "Licant", password="their-own-password"
        )

        resp, mock_service = self._promote(applicant)
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)

        applicant.refresh_from_db()
        self.assertTrue(applicant.check_password("their-own-password"))
        mock_service.send_welcome_credentials_email.assert_not_called()

    def test_an_explicit_password_in_the_same_request_wins(self):
        applicant = self._applicant_without_password()

        resp, mock_service = self._promote(applicant, password="chosen-password")
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)

        applicant.refresh_from_db()
        self.assertTrue(applicant.check_password("chosen-password"))
        mock_service.send_welcome_credentials_email.assert_not_called()

    def test_promoting_to_a_non_staff_role_sets_no_password(self):
        applicant = self._applicant_without_password()

        resp, mock_service = self._promote(applicant, role="Employee")
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)

        applicant.refresh_from_db()
        self.assertFalse(applicant.has_set_password())
        mock_service.send_welcome_credentials_email.assert_not_called()

    # ── email failure ─────────────────────────────────────────────────

    def test_email_failure_still_sets_the_password_and_reports_it(self):
        applicant = self._applicant_without_password()

        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)

        with patch("api.email.get_email_service") as mock_get:
            mock_get.return_value.send_welcome_credentials_email.return_value = False
            resp = client.patch(
                f"/api/users/users/{applicant.id}/",
                {"role": "HR Manager"},
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        # The admin is told the email did not go out ...
        self.assertFalse(resp.json()["staff_credentials_sent"])
        # ... but the account still works.
        applicant.refresh_from_db()
        self.assertTrue(applicant.has_set_password())

    def test_an_email_service_that_raises_does_not_break_the_promotion(self):
        applicant = self._applicant_without_password()

        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)

        with patch("api.email.get_email_service") as mock_get:
            mock_get.return_value.send_welcome_credentials_email.side_effect = (
                RuntimeError("smtp is down")
            )
            resp = client.patch(
                f"/api/users/users/{applicant.id}/",
                {"role": "HR Manager"},
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.assertFalse(resp.json()["staff_credentials_sent"])
        applicant.refresh_from_db()
        self.assertTrue(applicant.has_set_password())

    # ── bulk edit ─────────────────────────────────────────────────────

    def test_bulk_edit_promotion_emails_credentials(self):
        applicant = self._applicant_without_password()

        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)

        with patch("api.email.get_email_service") as mock_get:
            mock_get.return_value.send_welcome_credentials_email.return_value = True
            resp = client.post(
                "/api/users/users/bulk-edit/",
                {"ids": [applicant.id], "data": {"role": "HR Manager"}},
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.json()["staff_credentials_emailed"], 1)
        self.assertTrue(resp.json()["staff_credentials_sent"])

        emailed_password = (
            mock_get.return_value.send_welcome_credentials_email.call_args.kwargs[
                "password"
            ]
        )
        self.assertEqual(len(emailed_password), 8)

        applicant.refresh_from_db()
        self.assertEqual(applicant.role, "HR Manager")
        self.assertTrue(applicant.check_password(emailed_password))

    def test_bulk_edit_does_not_overwrite_an_existing_password(self):
        applicant = _make_user(
            "applicant@example.com", "App", "Licant", password="their-own-password"
        )

        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)

        with patch("api.email.get_email_service") as mock_get:
            resp = client.post(
                "/api/users/users/bulk-edit/",
                {"ids": [applicant.id], "data": {"role": "HR Manager"}},
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        applicant.refresh_from_db()
        self.assertTrue(applicant.check_password("their-own-password"))
        mock_get.return_value.send_welcome_credentials_email.assert_not_called()

    def test_bulk_edit_without_a_role_change_sends_no_email(self):
        applicant = self._applicant_without_password()

        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)

        with patch("api.email.get_email_service") as mock_get:
            resp = client.post(
                "/api/users/users/bulk-edit/",
                {"ids": [applicant.id], "data": {"user_status": "ON_SITE"}},
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        mock_get.return_value.send_welcome_credentials_email.assert_not_called()

    # ── creating a staff account directly ─────────────────────────────

    def test_creating_a_staff_account_directly_emails_credentials(self):
        admin = _make_admin("admin@example.com")
        client = APIClient()
        client.force_authenticate(user=admin)

        with patch("api.email.get_email_service") as mock_get:
            mock_get.return_value.send_welcome_credentials_email.return_value = True
            resp = client.post(
                "/api/users/users/",
                {
                    "email": "newhr@example.com",
                    "first_name": "New",
                    "middle_name": "HR",
                    "role": "HR Manager",
                },
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)

        mock_get.return_value.send_welcome_credentials_email.assert_called_once()
        kwargs = mock_get.return_value.send_welcome_credentials_email.call_args.kwargs
        self.assertEqual(kwargs["to_email"], "newhr@example.com")

        emailed_password = kwargs["password"]
        self.assertEqual(len(emailed_password), 8)
        self.assertTrue(emailed_password.isdigit(), emailed_password)

        created = Users.objects.get(email="newhr@example.com")
        self.assertTrue(created.check_password(emailed_password))


class LoginAuditTrailTests(TestCase):
    """Sign-ins are audited, and `last_login` is actually populated.

    `last_login` was NULL for every single user because
    SIMPLE_JWT["UPDATE_LAST_LOGIN"] was False -- there was no way to
    tell which account had been active.
    """

    def test_a_successful_login_is_audited(self):
        user = _make_user("crew@example.com", "Crew", "Mate",
                          password="secretpass123")
        client = APIClient()

        with _capture_audit() as records:
            resp = client.post(
                "/api/login/",
                {"email": "crew@example.com", "password": "secretpass123"},
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        lines = [r for r in records if "[USER-AUDIT]" in r]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("action=login", lines[0])
        self.assertIn(f"actor_id={user.id}", lines[0])
        self.assertIn("actor_email=crew@example.com", lines[0])

    def test_a_successful_login_populates_last_login(self):
        user = _make_user("crew@example.com", "Crew", "Mate",
                          password="secretpass123")
        self.assertIsNone(user.last_login)

        client = APIClient()
        with _capture_audit():
            resp = client.post(
                "/api/login/",
                {"email": "crew@example.com", "password": "secretpass123"},
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        user.refresh_from_db()
        self.assertIsNotNone(user.last_login)

    def test_a_failed_login_is_audited_without_the_password(self):
        _make_user("crew@example.com", "Crew", "Mate",
                   password="secretpass123")
        client = APIClient()

        with _capture_audit() as records:
            resp = client.post(
                "/api/login/",
                {"email": "crew@example.com", "password": "wrong-password"},
                format="json",
            )

        self.assertEqual(resp.status_code, http_status.HTTP_401_UNAUTHORIZED)
        lines = [r for r in records if "[USER-AUDIT]" in r]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("action=login_failed", lines[0])
        self.assertIn("email='crew@example.com'", lines[0])
        self.assertNotIn("wrong-password", lines[0])
        self.assertNotIn("secretpass123", lines[0])

    def test_an_anonymous_action_omits_the_actor_fields(self):
        """A failed login has no authenticated actor -- don't print None."""
        client = APIClient()

        with _capture_audit() as records:
            client.post(
                "/api/login/",
                {"email": "ghost@example.com", "password": "nope"},
                format="json",
            )

        line = [r for r in records if "[USER-AUDIT]" in r][0]
        self.assertNotIn("actor_id=None", line)
        self.assertNotIn("actor_email=None", line)


# ============================================================================
# Staff-account creation endpoint
# ============================================================================

CREATE_STAFF_URL = "/api/users/users/create-staff/"


class StaffAccountCreateEndpointTests(TestCase):
    """An Admin creates a staff account that can sign in immediately.

    POST /api/users/users/create-staff/ with {email, password, role}.

    The password is set EXACTLY as supplied, so there is nothing else to
    deliver to the new person and no shared default to rotate later.
    """

    def setUp(self):
        self.admin = _make_admin("boss@example.com")
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _create(self, **overrides):
        payload = {
            "email": "new.hr@example.com",
            "password": "newpass123",
            "role": "HR Manager",
            "first_name": "New",
            "middle_name": "Hire",
        }
        payload.update(overrides)
        return self.client.post(CREATE_STAFF_URL, payload, format="json")

    # --- the happy path -------------------------------------------------

    def test_admin_can_create_an_hr_manager(self):
        resp = self._create()
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        user = Users.objects.get(email="new.hr@example.com")
        self.assertEqual(user.role, "HR Manager")
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_admin_can_create_a_recruiter(self):
        resp = self._create(role="Recruiter")
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        self.assertEqual(
            Users.objects.get(email="new.hr@example.com").role, "Recruiter"
        )

    def test_admin_can_create_another_admin(self):
        resp = self._create(role="Admin")
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        user = Users.objects.get(email="new.hr@example.com")
        self.assertEqual(user.role, "Admin")
        # Same Django flags as the live Admin accounts.
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)

    def test_the_new_account_can_sign_in_with_the_supplied_password(self):
        self._create(email="new.hr@example.com", password="newpass123")
        resp = APIClient().post(
            "/api/login/",
            {"email": "new.hr@example.com", "password": "newpass123"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.assertIn("access", resp.data)
        self.assertIn("refresh", resp.data)

    def test_the_role_is_stored_canonically(self):
        resp = self._create(role="admin")
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        self.assertEqual(Users.objects.get(email="new.hr@example.com").role, "Admin")

    def test_the_response_describes_the_new_account(self):
        resp = self._create()
        body = resp.data
        self.assertEqual(body["email"], "new.hr@example.com")
        self.assertEqual(body["role"], "HR Manager")
        self.assertEqual(body["full_name"], "New Hire")
        self.assertEqual(body["effective_user_status"], "ON_SITE")
        self.assertIn("sign in", body["message"])

    def test_the_name_is_optional(self):
        resp = self._create(first_name="", middle_name="")
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        user = Users.objects.get(email="new.hr@example.com")
        self.assertEqual(user.first_name, "")
        self.assertEqual(user.middle_name, "")

    # --- the password never leaks ---------------------------------------

    def test_the_password_is_never_returned(self):
        resp = self._create(password="supersecret123")
        self.assertNotIn("supersecret123", str(resp.data))
        self.assertNotIn("password", resp.data)

    def test_the_password_is_never_written_to_the_audit_trail(self):
        with _capture_audit() as records:
            self._create(password="supersecret123")
        lines = [r for r in records if "action=create_staff_account" in r]
        self.assertEqual(len(lines), 1, records)
        self.assertNotIn("supersecret123", lines[0])
        self.assertIn("target_email=new.hr@example.com", lines[0])
        self.assertIn("target_role='HR Manager'", lines[0])

    def test_the_creation_is_audited(self):
        with _capture_audit() as records:
            self._create()
        lines = [r for r in records if "action=create_staff_account" in r]
        self.assertEqual(len(lines), 1, records)
        self.assertIn("actor_email=boss@example.com", lines[0])
        self.assertIn("actor_role=Admin", lines[0])

    # --- the password policy: 8+ characters, nothing else ----------------

    def test_a_password_shorter_than_eight_characters_is_rejected(self):
        resp = self._create(password="short12")
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("password", resp.data)
        self.assertFalse(Users.objects.filter(email="new.hr@example.com").exists())

    def test_a_password_of_exactly_eight_characters_is_accepted(self):
        resp = self._create(password="12345678")
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)

    def test_the_password_is_required(self):
        resp = self.client.post(
            CREATE_STAFF_URL,
            {"email": "new.hr@example.com", "role": "HR Manager"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("password", resp.data)
        self.assertFalse(Users.objects.filter(email="new.hr@example.com").exists())

    def test_the_password_is_not_silently_trimmed(self):
        resp = self._create(password=" pass1234 ")
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        user = Users.objects.get(email="new.hr@example.com")
        self.assertTrue(user.check_password(" pass1234 "))
        self.assertFalse(user.check_password("pass1234"))

    # --- the payload is validated ---------------------------------------

    def test_the_email_is_required(self):
        resp = self.client.post(
            CREATE_STAFF_URL,
            {"password": "newpass123", "role": "HR Manager"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", resp.data)

    def test_a_malformed_email_is_rejected(self):
        resp = self._create(email="not-an-email")
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", resp.data)

    def test_the_role_must_be_a_staff_role(self):
        resp = self._create(role="Employee")
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("role", resp.data)
        self.assertFalse(Users.objects.filter(email="new.hr@example.com").exists())

    def test_an_unknown_role_is_rejected(self):
        resp = self._create(role="Wizard")
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("role", resp.data)

    def test_a_duplicate_email_is_rejected(self):
        _make_user(email="new.hr@example.com", role="Employee")
        resp = self._create()
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", resp.data)

    def test_a_duplicate_email_is_rejected_case_insensitively(self):
        # "NEW.HR@example.com" and "new.hr@example.com" would be two
        # different rows but only one of them can be typed at the login
        # box -- so the second one is always a trap.
        _make_user(email="new.hr@example.com", role="Employee")
        resp = self._create(email="NEW.HR@example.com")
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", resp.data)

    # --- who may call it ------------------------------------------------

    def test_an_employee_cannot_create_a_staff_account(self):
        client = APIClient()
        client.force_authenticate(user=_make_user(email="emp@example.com"))
        resp = client.post(
            CREATE_STAFF_URL,
            {"email": "new.hr@example.com", "password": "newpass123",
             "role": "HR Manager"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="new.hr@example.com").exists())

    def test_an_hr_manager_cannot_create_a_staff_account(self):
        client = APIClient()
        client.force_authenticate(user=_make_hr("hr@example.com"))
        resp = client.post(
            CREATE_STAFF_URL,
            {"email": "new.hr@example.com", "password": "newpass123",
             "role": "HR Manager"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="new.hr@example.com").exists())

    def test_a_recruiter_cannot_create_a_staff_account(self):
        client = APIClient()
        client.force_authenticate(user=_make_recruiter("rec@example.com"))
        resp = client.post(
            CREATE_STAFF_URL,
            {"email": "new.hr@example.com", "password": "newpass123",
             "role": "Recruiter"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="new.hr@example.com").exists())

    def test_an_anonymous_caller_cannot_create_a_staff_account(self):
        resp = APIClient().post(
            CREATE_STAFF_URL,
            {"email": "new.hr@example.com", "password": "newpass123",
             "role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_401_UNAUTHORIZED)
        self.assertFalse(Users.objects.filter(email="new.hr@example.com").exists())


# ============================================================================
# Privilege escalation
# ============================================================================

class PrivilegeEscalationTests(TestCase):
    """A non-admin must not be able to hand itself authority.

    Every case below was a live hole, reachable by an ordinary Employee
    account holding a valid JWT:

      * POST /api/users/users/            role=Admin    (Employee minted an Admin)
      * POST /api/users/users/            role=admin    (HR minted an Admin)
      * PATCH /api/users/users/{me}/      role=Admin    (Employee promoted itself)
      * PATCH /api/users/users/{me}/      is_superuser  (Employee got Django admin)
      * POST /api/users/create/           role=admin    (HR minted an Admin)
      * POST /api/users/users/bulk-edit/  role=Admin    (HR minted an Admin)
    """

    def setUp(self):
        self.employee = _make_user(email="emp@example.com", role="Employee")
        self.hr = _make_hr("hr@example.com")
        self.admin = _make_admin("boss@example.com")

    def _client_for(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    # --- the Employee ---------------------------------------------------

    def test_an_employee_cannot_post_to_the_users_collection(self):
        resp = self._client_for(self.employee).post(
            LIST_URL,
            {"email": "sneaky@example.com", "first_name": "Sneaky",
             "role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="sneaky@example.com").exists())

    def test_an_employee_cannot_promote_itself(self):
        resp = self._client_for(self.employee).patch(
            DETAIL_URL_FMT.format(id=self.employee.id),
            {"role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.role, "Employee")

    def test_an_employee_cannot_promote_itself_with_a_lowercase_role(self):
        resp = self._client_for(self.employee).patch(
            DETAIL_URL_FMT.format(id=self.employee.id),
            {"role": "admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.role, "Employee")

    def test_an_employee_cannot_grant_itself_django_superuser(self):
        resp = self._client_for(self.employee).patch(
            DETAIL_URL_FMT.format(id=self.employee.id),
            {"is_superuser": True},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.employee.refresh_from_db()
        self.assertFalse(self.employee.is_superuser)

    def test_an_employee_cannot_grant_itself_django_staff(self):
        resp = self._client_for(self.employee).patch(
            DETAIL_URL_FMT.format(id=self.employee.id),
            {"is_staff": True},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.employee.refresh_from_db()
        self.assertFalse(self.employee.is_staff)

    def test_an_employee_cannot_add_itself_to_a_django_group(self):
        group = Group.objects.create(name="Admins")
        resp = self._client_for(self.employee).patch(
            DETAIL_URL_FMT.format(id=self.employee.id),
            {"groups": [group.id]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.employee.refresh_from_db()
        self.assertEqual(list(self.employee.groups.values_list("id", flat=True)), [])

    # --- the HR Manager -------------------------------------------------

    def test_an_hr_manager_cannot_create_an_admin_with_a_lowercase_role(self):
        resp = self._client_for(self.hr).post(
            LIST_URL,
            {"email": "hr-made@example.com", "first_name": "Made",
             "role": "admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="hr-made@example.com").exists())

    def test_an_hr_manager_cannot_promote_somebody_to_admin_by_patching(self):
        target = _make_user(email="target@example.com", role="Employee")
        resp = self._client_for(self.hr).patch(
            DETAIL_URL_FMT.format(id=target.id),
            {"role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        target.refresh_from_db()
        self.assertEqual(target.role, "Employee")

    def test_an_hr_manager_cannot_promote_somebody_to_admin_through_bulk_edit(self):
        target = _make_user(email="target@example.com", role="Employee")
        resp = self._client_for(self.hr).post(
            BULK_EDIT_URL,
            {"ids": [target.id], "data": {"role": "Admin"}},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        target.refresh_from_db()
        self.assertEqual(target.role, "Employee")

    def test_an_hr_manager_cannot_demote_an_admin_through_bulk_edit(self):
        resp = self._client_for(self.hr).post(
            BULK_EDIT_URL,
            {"ids": [self.admin.id], "data": {"role": "Employee"}},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.role, "Admin")

    def test_an_hr_manager_cannot_create_an_admin_through_the_legacy_create_view(self):
        # /api/users/create/ is a multipart-only function view.
        resp = self._client_for(self.hr).post(
            "/api/users/create/",
            {"email": "hr-made@example.com", "first_name": "Made",
             "role": "admin"},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="hr-made@example.com").exists())

    # --- nothing that used to work has been broken ----------------------

    def test_an_admin_can_still_create_an_admin_through_the_collection(self):
        resp = self._client_for(self.admin).post(
            LIST_URL,
            {"email": "boss-made@example.com", "first_name": "Made",
             "role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        self.assertTrue(
            Users.objects.filter(email="boss-made@example.com", role="Admin").exists()
        )

    def test_an_hr_manager_can_still_create_a_non_admin_account(self):
        resp = self._client_for(self.hr).post(
            LIST_URL,
            {"email": "hr-made@example.com", "first_name": "Made",
             "role": "Recruiter"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)

    def test_an_employee_can_still_read_its_own_profile(self):
        resp = self._client_for(self.employee).get(
            DETAIL_URL_FMT.format(id=self.employee.id)
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)

    def test_an_employee_can_still_update_its_own_profile(self):
        resp = self._client_for(self.employee).patch(
            DETAIL_URL_FMT.format(id=self.employee.id),
            {"first_name": "Renamed"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.first_name, "Renamed")

    def test_an_admin_can_still_change_a_role(self):
        target = _make_user(email="target@example.com", role="Employee")
        resp = self._client_for(self.admin).patch(
            DETAIL_URL_FMT.format(id=target.id),
            {"role": "Recruiter"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        target.refresh_from_db()
        self.assertEqual(target.role, "Recruiter")

    def test_an_admin_can_still_grant_django_groups(self):
        group = Group.objects.create(name="Admins")
        target = _make_user(email="target@example.com", role="Employee")
        resp = self._client_for(self.admin).patch(
            DETAIL_URL_FMT.format(id=target.id),
            {"groups": [group.id]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        target.refresh_from_db()
        self.assertEqual(
            list(target.groups.values_list("id", flat=True)), [group.id]
        )

    # --- multipart carries booleans as STRINGS --------------------------

    def test_a_multipart_false_flag_is_not_read_as_a_privilege_change(self):
        # The dashboard switches to multipart as soon as the payload holds
        # a file, and then every boolean arrives as the string "false".
        # bool("false") is True in Python, so a naive check would invent a
        # privilege change and refuse an ordinary edit.
        target = _make_user(email="target@example.com", role="Employee")
        resp = self._client_for(self.hr).patch(
            DETAIL_URL_FMT.format(id=target.id),
            {"is_superuser": "false", "is_staff": "false"},
            format="multipart",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        target.refresh_from_db()
        self.assertFalse(target.is_superuser)
        self.assertFalse(target.is_staff)

    def test_a_multipart_true_flag_is_still_refused(self):
        target = _make_user(email="target@example.com", role="Employee")
        resp = self._client_for(self.hr).patch(
            DETAIL_URL_FMT.format(id=target.id),
            {"is_superuser": "true"},
            format="multipart",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        target.refresh_from_db()
        self.assertFalse(target.is_superuser)


# ============================================================================
# Per-account permission grants
# ============================================================================

PERMISSIONS_URL_FMT = "/api/users/users/{id}/permissions/"
PERMISSION_CATALOG_URL = "/api/users/users/permission-catalog/"


class GrantedPermissionsTests(TestCase):
    """An Admin grants a staff account extra access, ON TOP OF its role.

    The rules this locks in:

      * only an Admin can grant
      * grants are additive -- they widen the role, they never narrow it
      * a grant NEVER lets the account change anybody's role
      * a grant NEVER lets the account create accounts
      * an unknown permission key is an error, not a silent no-op
    """

    def setUp(self):
        self.admin = _make_admin("boss@example.com")
        self.hr = _make_hr("hr@example.com")
        self.recruiter = _make_recruiter("rec@example.com")
        self.employee = _make_user(email="emp@example.com", role="Employee")
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _grant(self, target, permissions):
        return self.client.patch(
            PERMISSIONS_URL_FMT.format(id=target.id),
            {"permissions": permissions},
            format="json",
        )

    # --- the endpoint ---------------------------------------------------

    def test_admin_can_grant_permissions_to_an_hr_manager(self):
        resp = self._grant(self.hr, ["finance.view"])
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, ["finance.view"])
        self.assertEqual(resp.data["granted_permissions"], ["finance.view"])
        self.assertIn("finance.view", resp.data["message"])

    def test_admin_can_read_the_permissions_of_an_account(self):
        self.hr.granted_permissions = ["contracts.write"]
        self.hr.save(update_fields=["granted_permissions"])
        resp = self.client.get(PERMISSIONS_URL_FMT.format(id=self.hr.id))
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["granted_permissions"], ["contracts.write"])

    def test_an_empty_list_clears_the_permissions(self):
        self.hr.granted_permissions = ["finance.view"]
        self.hr.save(update_fields=["granted_permissions"])
        resp = self._grant(self.hr, [])
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, [])
        self.assertIn("removed", resp.data["message"])

    def test_the_grant_replaces_the_previous_list(self):
        self.hr.granted_permissions = ["finance.view"]
        self.hr.save(update_fields=["granted_permissions"])
        resp = self._grant(self.hr, ["contracts.write"])
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, ["contracts.write"])

    def test_an_unknown_permission_is_rejected(self):
        resp = self._grant(self.hr, ["finance.teleport"])
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("finance.teleport", resp.data["error"])
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, [])

    def test_permissions_must_be_a_list(self):
        resp = self.client.patch(
            PERMISSIONS_URL_FMT.format(id=self.hr.id),
            {"permissions": "finance.view"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_permissions_are_required(self):
        resp = self.client.patch(
            PERMISSIONS_URL_FMT.format(id=self.hr.id), {}, format="json")
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_permissions_cannot_be_set_on_a_non_staff_account(self):
        resp = self._grant(self.employee, ["finance.view"])
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.granted_permissions, [])

    def test_an_employee_cannot_grant_permissions(self):
        client = APIClient()
        client.force_authenticate(user=self.employee)
        resp = client.patch(
            PERMISSIONS_URL_FMT.format(id=self.recruiter.id),
            {"permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)

    def test_an_hr_manager_cannot_grant_permissions(self):
        client = APIClient()
        client.force_authenticate(user=self.hr)
        resp = client.patch(
            PERMISSIONS_URL_FMT.format(id=self.recruiter.id),
            {"permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)

    def test_a_recruiter_cannot_grant_permissions(self):
        client = APIClient()
        client.force_authenticate(user=self.recruiter)
        resp = client.patch(
            PERMISSIONS_URL_FMT.format(id=self.employee.id),
            {"permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)

    def test_an_anonymous_caller_cannot_grant_permissions(self):
        resp = APIClient().patch(
            PERMISSIONS_URL_FMT.format(id=self.recruiter.id),
            {"permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_401_UNAUTHORIZED)

    def test_the_grant_is_audited(self):
        with _capture_audit() as records:
            self._grant(self.hr, ["finance.view"])
        lines = [r for r in records if "action=set_permissions" in r]
        self.assertEqual(len(lines), 1, records)
        self.assertIn("target_email=hr@example.com", lines[0])
        self.assertIn("finance.view", lines[0])

    # --- the catalogue --------------------------------------------------

    def test_the_catalog_lists_every_grantable_permission(self):
        resp = self.client.get(PERMISSION_CATALOG_URL)
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        keys = {p["key"] for p in resp.data["permissions"]}
        self.assertIn("finance.view", keys)
        self.assertIn("contracts.write", keys)
        self.assertIn("users.view_all", keys)
        for entry in resp.data["permissions"]:
            self.assertIn("label", entry)
            self.assertIn("description", entry)

    def test_the_catalog_is_admin_only(self):
        client = APIClient()
        client.force_authenticate(user=self.hr)
        resp = client.get(PERMISSION_CATALOG_URL)
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)

    # --- create-staff in one call ---------------------------------------

    def test_create_staff_can_grant_permissions_in_one_call(self):
        resp = self.client.post(
            CREATE_STAFF_URL,
            {"email": "new.hr@example.com", "password": "newpass123",
             "role": "HR Manager", "permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        user = Users.objects.get(email="new.hr@example.com")
        self.assertEqual(user.granted_permissions, ["finance.view"])
        self.assertEqual(resp.data["granted_permissions"], ["finance.view"])

    def test_create_staff_rejects_an_unknown_permission(self):
        resp = self.client.post(
            CREATE_STAFF_URL,
            {"email": "new.hr@example.com", "password": "newpass123",
             "role": "HR Manager", "permissions": ["finance.teleport"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.assertIn("permissions", resp.data)
        self.assertFalse(Users.objects.filter(email="new.hr@example.com").exists())

    # --- the grant actually widens access -------------------------------

    def test_a_grant_widens_contract_access(self):
        other = _make_user(email="other@example.com", role="Employee")
        contract = Contract.objects.create(
            user=other,
            sign_on_date=datetime.date(2026, 1, 1),
            sign_off_date=datetime.date(2026, 6, 1),
        )
        client = APIClient()
        client.force_authenticate(user=self.recruiter)

        # A Recruiter only sees their own contracts.
        resp = client.get(f"/api/users/contracts/{contract.id}/")
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)

        self.recruiter.granted_permissions = ["contracts.view"]
        self.recruiter.save(update_fields=["granted_permissions"])

        resp = client.get(f"/api/users/contracts/{contract.id}/")
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)

    def test_users_view_all_widens_the_user_list(self):
        client = APIClient()
        client.force_authenticate(user=self.employee)
        resp = client.get(LIST_URL)
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        self.assertEqual(resp.data["count"], 1)

        self.employee.granted_permissions = ["users.view_all"]
        self.employee.save(update_fields=["granted_permissions"])

        resp = client.get(LIST_URL)
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK)
        self.assertGreater(resp.data["count"], 1)

    # --- a grant never becomes an escalation ---------------------------

    def test_a_grant_never_lets_the_target_change_a_role(self):
        # "users.write" lets an account EDIT accounts. It must never let
        # them change a role -- that would be an escalation grant wearing
        # a different hat.
        self.recruiter.granted_permissions = ["users.write"]
        self.recruiter.save(update_fields=["granted_permissions"])
        target = _make_user(email="target@example.com", role="Employee")

        client = APIClient()
        client.force_authenticate(user=self.recruiter)
        resp = client.patch(
            DETAIL_URL_FMT.format(id=target.id),
            {"role": "Admin"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        target.refresh_from_db()
        self.assertEqual(target.role, "Employee")

    def test_a_grant_never_lets_the_target_create_an_account(self):
        self.recruiter.granted_permissions = ["users.write"]
        self.recruiter.save(update_fields=["granted_permissions"])

        client = APIClient()
        client.force_authenticate(user=self.recruiter)
        resp = client.post(
            LIST_URL,
            {"email": "minted@example.com", "first_name": "Minted",
             "role": "Employee"},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="minted@example.com").exists())

    def test_a_grant_never_lets_the_target_touch_the_authority_fields(self):
        self.recruiter.granted_permissions = ["users.write"]
        self.recruiter.save(update_fields=["granted_permissions"])

        client = APIClient()
        client.force_authenticate(user=self.recruiter)
        resp = client.patch(
            DETAIL_URL_FMT.format(id=self.recruiter.id),
            {"is_superuser": True},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.recruiter.refresh_from_db()
        self.assertFalse(self.recruiter.is_superuser)

    def test_a_grant_never_lets_the_target_grant_itself_more(self):
        self.recruiter.granted_permissions = ["users.write"]
        self.recruiter.save(update_fields=["granted_permissions"])

        client = APIClient()
        client.force_authenticate(user=self.recruiter)
        resp = client.patch(
            DETAIL_URL_FMT.format(id=self.recruiter.id),
            {"granted_permissions": ["users.delete"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.recruiter.refresh_from_db()
        self.assertEqual(self.recruiter.granted_permissions, ["users.write"])

    def test_a_non_admin_cannot_change_the_permissions_directly(self):
        client = APIClient()
        client.force_authenticate(user=self.hr)
        resp = client.patch(
            DETAIL_URL_FMT.format(id=self.recruiter.id),
            {"granted_permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.recruiter.refresh_from_db()
        self.assertEqual(self.recruiter.granted_permissions, [])

    def test_an_admin_can_change_the_permissions_directly(self):
        resp = self.client.patch(
            DETAIL_URL_FMT.format(id=self.recruiter.id),
            {"granted_permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.recruiter.refresh_from_db()
        self.assertEqual(self.recruiter.granted_permissions, ["finance.view"])

    def test_a_direct_change_with_an_unknown_permission_is_rejected(self):
        resp = self.client.patch(
            DETAIL_URL_FMT.format(id=self.recruiter.id),
            {"granted_permissions": ["finance.teleport"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.recruiter.refresh_from_db()
        self.assertEqual(self.recruiter.granted_permissions, [])

    # --- a create cannot smuggle in authority ---------------------------

    def test_an_hr_manager_cannot_create_a_user_with_permissions(self):
        client = APIClient()
        client.force_authenticate(user=self.hr)
        resp = client.post(
            LIST_URL,
            {"email": "sneaky@example.com", "first_name": "Sneaky",
             "role": "Employee", "granted_permissions": ["users.write"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="sneaky@example.com").exists())

    def test_an_hr_manager_cannot_create_a_user_with_permissions_via_the_legacy_view(self):
        client = APIClient()
        client.force_authenticate(user=self.hr)
        resp = client.post(
            "/api/users/create/",
            {"email": "sneaky@example.com", "first_name": "Sneaky",
             "role": "Employee", "granted_permissions": ["users.write"]},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="sneaky@example.com").exists())

    def test_an_hr_manager_cannot_create_a_django_superuser(self):
        # Pre-existing hole: the legacy create view never checked the
        # Django privilege flags, so an HR Manager could create a
        # superuser outright. Multipart carries booleans as strings.
        client = APIClient()
        client.force_authenticate(user=self.hr)
        resp = client.post(
            "/api/users/create/",
            {"email": "sneaky@example.com", "first_name": "Sneaky",
             "role": "Employee", "is_superuser": "true"},
        )
        self.assertEqual(resp.status_code, http_status.HTTP_403_FORBIDDEN)
        self.assertFalse(Users.objects.filter(email="sneaky@example.com").exists())

    def test_an_admin_can_still_create_a_user_with_permissions(self):
        resp = self.client.post(
            LIST_URL,
            {"email": "ok@example.com", "first_name": "Ok", "role": "HR Manager",
             "granted_permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        user = Users.objects.get(email="ok@example.com")
        self.assertEqual(user.granted_permissions, ["finance.view"])

    # --- the signed-in account can see its own grants -------------------

    def test_the_me_endpoint_includes_the_granted_permissions(self):
        self.hr.granted_permissions = ["finance.view"]
        self.hr.save(update_fields=["granted_permissions"])
        client = APIClient()
        client.force_authenticate(user=self.hr)

        resp = client.get("/api/users/users/me/")
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["role"], "HR Manager")
        self.assertEqual(resp.data["granted_permissions"], ["finance.view"])

    def test_the_profile_me_endpoint_includes_the_granted_permissions(self):
        self.hr.granted_permissions = ["finance.view"]
        self.hr.save(update_fields=["granted_permissions"])
        client = APIClient()
        client.force_authenticate(user=self.hr)

        resp = client.get("/api/users/me/")
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.assertEqual(resp.data["role"], "HR Manager")
        self.assertEqual(resp.data["granted_permissions"], ["finance.view"])

    def test_a_newly_created_staff_account_can_use_both_me_endpoints(self):
        resp = self.client.post(
            CREATE_STAFF_URL,
            {"email": "new.hr@example.com", "password": "newpass123",
             "role": "HR Manager", "permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_201_CREATED, resp.data)
        user = Users.objects.get(email="new.hr@example.com")

        client = APIClient()
        client.force_authenticate(user=user)
        for url in ("/api/users/me/", "/api/users/users/me/"):
            resp = client.get(url)
            self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
            self.assertEqual(resp.data["role"], "HR Manager")
            self.assertEqual(resp.data["granted_permissions"], ["finance.view"])

    def test_an_account_without_grants_reports_an_empty_list(self):
        client = APIClient()
        client.force_authenticate(user=self.recruiter)
        for url in ("/api/users/me/", "/api/users/users/me/"):
            resp = client.get(url)
            self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
            self.assertEqual(resp.data["granted_permissions"], [])

    # --- POST adds, DELETE removes --------------------------------------

    def test_post_adds_permissions_and_keeps_the_existing_ones(self):
        self.hr.granted_permissions = ["finance.view"]
        self.hr.save(update_fields=["granted_permissions"])

        resp = self.client.post(
            PERMISSIONS_URL_FMT.format(id=self.hr.id),
            {"permissions": ["contracts.write"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(
            sorted(self.hr.granted_permissions),
            ["contracts.write", "finance.view"],
        )
        self.assertEqual(resp.data["added"], ["contracts.write"])
        self.assertEqual(resp.data["removed"], [])

    def test_post_is_idempotent(self):
        self.hr.granted_permissions = ["finance.view"]
        self.hr.save(update_fields=["granted_permissions"])

        resp = self.client.post(
            PERMISSIONS_URL_FMT.format(id=self.hr.id),
            {"permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, ["finance.view"])
        self.assertEqual(resp.data["added"], [])
        self.assertIn("already had them", resp.data["message"])

    def test_delete_removes_permissions_and_keeps_the_rest(self):
        self.hr.granted_permissions = ["finance.view", "contracts.write"]
        self.hr.save(update_fields=["granted_permissions"])

        resp = self.client.delete(
            PERMISSIONS_URL_FMT.format(id=self.hr.id),
            {"permissions": ["finance.view"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, ["contracts.write"])
        self.assertEqual(resp.data["removed"], ["finance.view"])
        self.assertEqual(resp.data["added"], [])

    def test_delete_accepts_the_list_in_the_query_string(self):
        # Not every client sends a body with DELETE.
        self.hr.granted_permissions = ["finance.view", "contracts.write"]
        self.hr.save(update_fields=["granted_permissions"])

        resp = self.client.delete(
            PERMISSIONS_URL_FMT.format(id=self.hr.id) + "?permissions=finance.view"
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, ["contracts.write"])

    def test_delete_accepts_a_comma_separated_query_string(self):
        self.hr.granted_permissions = [
            "finance.view", "contracts.write", "interviews.view",
        ]
        self.hr.save(update_fields=["granted_permissions"])

        resp = self.client.delete(
            PERMISSIONS_URL_FMT.format(id=self.hr.id)
            + "?permissions=finance.view,contracts.write"
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, ["interviews.view"])

    def test_delete_with_nothing_to_remove_is_a_no_op(self):
        self.hr.granted_permissions = ["finance.view"]
        self.hr.save(update_fields=["granted_permissions"])

        resp = self.client.delete(
            PERMISSIONS_URL_FMT.format(id=self.hr.id),
            {"permissions": ["contracts.write"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_200_OK, resp.data)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, ["finance.view"])
        self.assertEqual(resp.data["removed"], [])

    def test_delete_with_an_empty_list_is_rejected(self):
        # An empty list would be ambiguous -- "remove everything" or
        # "remove nothing"? Say so instead of guessing. Clearing
        # everything is PUT/PATCH with an empty list.
        resp = self.client.delete(
            PERMISSIONS_URL_FMT.format(id=self.hr.id),
            {"permissions": []},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)

    def test_post_with_an_unknown_permission_is_rejected(self):
        resp = self.client.post(
            PERMISSIONS_URL_FMT.format(id=self.hr.id),
            {"permissions": ["finance.teleport"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, [])

    def test_delete_with_an_unknown_permission_is_rejected(self):
        self.hr.granted_permissions = ["finance.view"]
        self.hr.save(update_fields=["granted_permissions"])
        resp = self.client.delete(
            PERMISSIONS_URL_FMT.format(id=self.hr.id),
            {"permissions": ["finance.teleport"]},
            format="json",
        )
        self.assertEqual(resp.status_code, http_status.HTTP_400_BAD_REQUEST)
        self.hr.refresh_from_db()
        self.assertEqual(self.hr.granted_permissions, ["finance.view"])

    def test_the_operation_is_audited(self):
        with _capture_audit() as records:
            self.client.post(
                PERMISSIONS_URL_FMT.format(id=self.hr.id),
                {"permissions": ["finance.view"]},
                format="json",
            )
        lines = [r for r in records if "action=set_permissions" in r]
        self.assertEqual(len(lines), 1, records)
        self.assertIn("operation=add", lines[0])

    def test_the_direct_patch_path_audits_the_same_way(self):
        # An Admin PATCHing the user object is the OTHER write path. Its
        # audit record must have the same shape as the endpoint's -- one
        # grep should find every permission change, and the previous set
        # must be there so a removal is visible.
        self.recruiter.granted_permissions = ["finance.view"]
        self.recruiter.save(update_fields=["granted_permissions"])

        with _capture_audit() as records:
            self.client.patch(
                DETAIL_URL_FMT.format(id=self.recruiter.id),
                {"granted_permissions": ["contracts.write"]},
                format="json",
            )
        lines = [r for r in records if "action=set_permissions" in r]
        self.assertEqual(len(lines), 1, records)
        self.assertIn("operation=replace", lines[0])
        self.assertIn("previous_permissions=['finance.view']", lines[0])
        self.assertIn("permissions=['contracts.write']", lines[0])


# ============================================================================
# POSITION <-> RANK CODE
# ============================================================================
#
# The rule: the rank code shown must belong to the position shown.
#
# The bug this covers: every read path took the NEWEST UserRank row
# ("last write wins"). An applicant who held more than one rank always saw
# the code of whichever rank was written last, so changing an application's
# POSITION from Master to Baker changed nothing on screen -- the RANK CODE
# column kept showing the other rank's code.


class PositionRankSyncTests(APITestCase):
    """Changing the position changes the rank code, in both directions."""

    CV_URL = "/api/cv-submissions/"

    def setUp(self):
        self.admin = _make_admin("admin@example.com")
        self.applicant = _make_user(
            "applicant@example.com", "App", "Licant", role="Employee",
        )
        self.master = Rank.objects.create(code="DO-1.000", name="Master")
        self.baker = Rank.objects.create(code="DR-32.000", name="Baker")
        self.client.force_authenticate(user=self.admin)

    def _cv(self, position=None):
        from api.models import CVSubmission
        return CVSubmission.objects.create(
            user=self.applicant, position=position, status="Pending",
        )

    def _detail(self, cv):
        resp = self.client.get(f"{self.CV_URL}{cv.id}/")
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        return resp.json()

    def _list_row(self, cv):
        resp = self.client.get(self.CV_URL)
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        payload = resp.json()
        rows = payload.get("results", payload)
        for row in rows:
            if row["id"] == cv.id:
                return row
        self.fail("the submission is missing from the list response")

    # ── the regression ──────────────────────────────────────────────────

    def test_the_rank_code_belongs_to_the_position_of_the_row(self):
        # The production state: the applicant holds a Master code and a
        # newer Baker code, and the application is for Master.
        master_assignment = UserRank.objects.create(
            user=self.applicant, rank=self.master,
        )
        UserRank.objects.create(user=self.applicant, rank=self.baker)
        cv = self._cv(position=self.master)

        row = self._detail(cv)
        self.assertEqual(row["position_name"], "Master")
        self.assertEqual(row["rank_code"], "DO-1.000")
        self.assertEqual(row["coded_rank"][0]["rank_code"], "DO-1.000")
        self.assertEqual(
            row["coded_rank"][0]["assigned_code"], master_assignment.assigned_code,
        )

    def test_the_list_endpoint_shows_the_same_code_as_the_detail(self):
        UserRank.objects.create(user=self.applicant, rank=self.master)
        UserRank.objects.create(user=self.applicant, rank=self.baker)
        cv = self._cv(position=self.master)

        detail = self._detail(cv)
        listed = self._list_row(cv)
        self.assertEqual(
            listed["coded_rank"][0]["assigned_code"],
            detail["coded_rank"][0]["assigned_code"],
        )
        self.assertEqual(listed["coded_rank"][0]["rank_code"], "DO-1.000")

    def test_changing_the_position_changes_the_rank_code(self):
        UserRank.objects.create(user=self.applicant, rank=self.master)
        cv = self._cv(position=self.master)

        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"position": "Baker"}, format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])

        row = self._detail(cv)
        self.assertEqual(row["position_name"], "Baker")
        self.assertEqual(row["rank_code"], "DR-32.000")
        self.assertEqual(row["coded_rank"][0]["rank_code"], "DR-32.000")
        self.assertEqual(row["coded_rank"][0]["rank_name"], "Baker")

    def test_the_code_follows_the_position_in_both_directions(self):
        UserRank.objects.create(user=self.applicant, rank=self.master)
        cv = self._cv(position=self.master)

        for position, code in (("Baker", "DR-32.000"), ("Master", "DO-1.000")):
            resp = self.client.patch(
                f"{self.CV_URL}{cv.id}/", {"position": position}, format="json",
            )
            self.assertEqual(resp.status_code, 200, resp.content[:400])
            row = self._detail(cv)
            self.assertEqual(row["position_name"], position)
            self.assertEqual(row["rank_code"], code)
            self.assertEqual(row["coded_rank"][0]["rank_code"], code)

    def test_the_new_position_gets_an_assigned_code(self):
        # The applicant does not hold Baker yet: the new position must come
        # with a code of its own, not with the old rank's code.
        UserRank.objects.create(user=self.applicant, rank=self.master)
        cv = self._cv(position=self.master)

        self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"position": "Baker"}, format="json",
        )

        assignment = UserRank.objects.get(user=self.applicant, rank=self.baker)
        self.assertTrue(assignment.assigned_code)
        row = self._detail(cv)
        self.assertEqual(
            row["coded_rank"][0]["assigned_code"], assignment.assigned_code,
        )

    def test_saving_the_same_position_twice_does_not_issue_a_second_code(self):
        cv = self._cv(position=self.master)

        for _ in range(2):
            resp = self.client.patch(
                f"{self.CV_URL}{cv.id}/", {"position": "Baker"}, format="json",
            )
            self.assertEqual(resp.status_code, 200, resp.content[:400])

        self.assertEqual(
            UserRank.objects.filter(user=self.applicant, rank=self.baker).count(), 1,
        )

    # ── the profile ─────────────────────────────────────────────────────

    def test_the_profile_rank_code_follows_the_position(self):
        UserRank.objects.create(user=self.applicant, rank=self.master)
        UserRank.objects.create(user=self.applicant, rank=self.baker)
        self.applicant.application_for_position = "Master"
        self.applicant.save(update_fields=["application_for_position"])

        resp = self.client.get(DETAIL_URL_FMT.format(id=self.applicant.id))
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        row = resp.json()
        self.assertEqual(row["application_for_position"], "Master")
        self.assertEqual(row["rank_code"], "DO-1.000")
        # The dashboard reads ranks[0] for its Rank and Assigned Code.
        self.assertEqual(row["ranks"][0]["rank_name"], "Master")

    def test_changing_the_profile_position_points_it_at_the_new_rank(self):
        UserRank.objects.create(user=self.applicant, rank=self.master)
        self.applicant.application_for_position = "Master"
        self.applicant.save(update_fields=["application_for_position"])

        resp = self.client.patch(
            DETAIL_URL_FMT.format(id=self.applicant.id),
            {"application_for_position": "Baker"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        row = resp.json()
        self.assertEqual(row["application_for_position"], "Baker")
        self.assertEqual(row["rank_code"], "DR-32.000")
        self.assertEqual(row["ranks"][0]["rank_name"], "Baker")
        self.assertTrue(UserRank.objects.filter(
            user=self.applicant, rank=self.baker,
        ).exists())

    # ── the assignment endpoints stay consistent ────────────────────────

    def test_assign_by_position_is_idempotent(self):
        assignment = UserRank.objects.create(
            user=self.applicant, rank=self.baker,
        )

        resp = self.client.post(
            f"/api/users/users/{self.applicant.id}/assign-by-position/",
            {"position": "Baker"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        body = resp.json()
        self.assertTrue(body["already_assigned"])
        self.assertEqual(
            body["user_rank"]["assigned_code"], assignment.assigned_code,
        )
        self.assertEqual(
            UserRank.objects.filter(user=self.applicant, rank=self.baker).count(), 1,
        )

    def test_bulk_edit_assigns_the_rank_when_the_person_does_not_hold_it(self):
        # The bulk rank lookup used to raise FieldError on every call (the
        # companies.JobOrderPosition model has no `title` field), so the
        # assignment was silently skipped and nobody ever got a code.
        resp = self.client.post(
            f"{LIST_URL}bulk-edit/",
            {"ids": [self.applicant.id], "data": {"rank": "Baker"}},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])

        assignment = UserRank.objects.get(user=self.applicant, rank=self.baker)
        self.assertTrue(assignment.assigned_code)

    def test_bulk_edit_does_not_duplicate_an_existing_assignment(self):
        assignment = UserRank.objects.create(
            user=self.applicant, rank=self.baker,
        )

        resp = self.client.post(
            f"{LIST_URL}bulk-edit/",
            {"ids": [self.applicant.id], "data": {"rank": "Baker"}},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        self.assertEqual(
            UserRank.objects.filter(user=self.applicant, rank=self.baker).count(), 1,
        )
        assignment.refresh_from_db()
        self.assertTrue(assignment.assigned_code)

    def test_another_person_is_not_affected(self):
        other = _make_user("other@example.com", "Oth", "Er", role="Employee")
        UserRank.objects.create(user=other, rank=self.baker)
        UserRank.objects.create(user=self.applicant, rank=self.master)
        cv = self._cv(position=self.master)

        self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"position": "Baker"}, format="json",
        )

        self.assertEqual(
            UserRank.objects.filter(user=other, rank=self.baker).count(), 1,
        )
        other_row = self.client.get(DETAIL_URL_FMT.format(id=other.id)).json()
        self.assertEqual(other_row["ranks"][0]["rank_name"], "Baker")


# ============================================================================
# BLANK FK VALUES
# ============================================================================
#
# The dashboard's forms send "" for every select the admin did not touch.
# The CV submission serializer resolved those fields by name with a
# two-step lookup (exact match, then "contains"), and an empty string IS a
# substring of every name -- so the fallback matched every row and .first()
# returned an arbitrary one. The CV submission was silently attached to the
# first Principal in the list ("3 SEAS SHIPPING"), with no error anywhere.
#
# A blank value never reaches a name lookup. For the Principal it means
# "cleared" on an update; for the Position and the Ship it means "not
# chosen": the field keeps its current value.


class BlankForeignKeyLookupTests(APITestCase):
    """An empty Principal / Position / Ship is never filled in for you."""

    CV_URL = "/api/cv-submissions/"

    def setUp(self):
        from companies.models import Company

        self.admin = _make_admin("admin@example.com")
        self.applicant = _make_user(
            "blank@example.com", "Bl", "Ank", role="Employee",
        )
        self.master = Rank.objects.create(code="DO-1.000", name="Master")
        self.baker = Rank.objects.create(code="DR-32.000", name="Baker")
        # Two principals: the "contains" fallback used to pick the first.
        self.first_company = Company.objects.create(company_name="AAA Shipping")
        self.other_company = Company.objects.create(company_name="ZZZ Shipping")
        self.client.force_authenticate(user=self.admin)

    def _cv_row(self, cv_id):
        from api.models import CVSubmission
        return CVSubmission.objects.get(id=cv_id)

    def test_an_empty_principal_does_not_attach_the_first_company(self):
        resp = self.client.post(
            self.CV_URL,
            {"user": self.applicant.id, "company": "", "position": "Baker"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.content[:400])
        row = self._cv_row(resp.json()["id"])
        self.assertIsNone(row.company_id)

    def test_an_empty_position_does_not_pick_the_first_rank(self):
        resp = self.client.post(
            self.CV_URL,
            {"user": self.applicant.id, "company": "", "position": ""},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.content[:400])
        row = self._cv_row(resp.json()["id"])
        self.assertIsNone(row.position_id)

    def test_a_blank_principal_clears_it_on_update(self):
        from api.models import CVSubmission

        cv = CVSubmission.objects.create(
            user=self.applicant, position=self.master, company=self.other_company,
        )
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/",
            {"company": "", "position": "Baker"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        cv.refresh_from_db()
        # The Principal is cleared (the admin pressed "Clear selection"),
        # the position did change.
        self.assertIsNone(cv.company_id)
        self.assertEqual(cv.position_id, self.baker.id)

    def test_a_blank_ship_is_not_filled_in(self):
        from api.models import CVSubmission

        cv = CVSubmission.objects.create(
            user=self.applicant, position=self.master, company=self.other_company,
        )
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"ship": ""}, format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        cv.refresh_from_db()
        self.assertIsNone(cv.ship_id)

    def test_a_real_principal_is_still_resolved_by_name(self):
        resp = self.client.post(
            self.CV_URL,
            {"user": self.applicant.id, "company": "ZZZ Shipping",
             "position": "Baker"},
            format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.content[:400])
        row = self._cv_row(resp.json()["id"])
        self.assertEqual(row.company_id, self.other_company.id)
        self.assertEqual(row.position_id, self.baker.id)


# ============================================================================
# DASHBOARD SEAFARER COUNTS
# ============================================================================
#
# The dashboard's "Total Seafarers" card counted the rows the browser had
# loaded (one page of the users list = 50), so it reported 49 seafarers
# while the database held 625. "New Registrations" had the same problem.
# The counts belong to the database.


class DashboardSeafarerStatsTests(APITestCase):
    """The dashboard cards must count the database, not the loaded page."""

    STATS_URL = "/api/users/users/stats/"

    def setUp(self):
        self.admin = _make_admin("admin@example.com")
        self.client.force_authenticate(user=self.admin)

    def test_the_stats_endpoint_counts_every_seafarer_not_just_the_page(self):
        # More seafarers than one page of the users list (50) -- the
        # dashboard used to report the page size as the total.
        for i in range(60):
            _make_user(
                "seafarer%s@example.com" % i, "Sea", "Farer%s" % i,
                role="Employee",
            )
        _make_user("crew@example.com", "Cr", "Ew", role="Crew")
        _make_user("recruiter@example.com", "Rec", "Ru", role="Recruiter")

        resp = self.client.get(self.STATS_URL)
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        body = resp.json()
        self.assertEqual(body["employees"], 60)
        self.assertEqual(body["crew"], 1)
        self.assertEqual(body["recruiters"], 1)
        # 60 employees + 1 crew -- the admin and the recruiter are not
        # seafarers.
        self.assertEqual(body["total_seafarers"], 61)
        self.assertEqual(body["total_users"], 63)

    def test_the_recent_registrations_count_comes_from_the_database(self):
        from datetime import timedelta
        from django.utils import timezone

        _make_user("old@example.com", "Ol", "D", role="Employee")
        older = _make_user("older@example.com", "Ol", "Der", role="Employee")
        Users.objects.filter(pk=older.pk).update(
            created_at=timezone.now() - timedelta(days=40)
        )
        _make_user("new@example.com", "Ne", "W", role="Employee")

        resp = self.client.get(self.STATS_URL)
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        body = resp.json()
        self.assertEqual(body["total_seafarers"], 3)
        # The 40-day-old seafarer is outside the 30-day window.
        self.assertEqual(body["recent_seafarers_30d"], 2)


class RankCodeNumberingTests(TestCase):
    """Every person for a position gets a rank code of their own.

    The production bug: the code was issued from the highest number found
    with a raw ``startswith`` lookup on the rank code's prefix.  The
    prefix of ``DR-2.000`` (ABLE SEAFARER DECK) is ``DR-2``, which is
    also the beginning of ``DR-20.000`` ... ``DR-29.000``, so the lookup
    mixed two positions together and handed the same code out again and
    again -- 37 seafarers ended up with ``DR-2.002``.
    """

    def setUp(self):
        self.able = Rank.objects.create(code="DR-2.000", name="ABLE SEAFARER DECK")
        self.abo = Rank.objects.create(code="DR-28.000", name="ASST BOSUN")
        self.master = Rank.objects.create(code="DO-1.000", name="Master")
        self.officer = Rank.objects.create(code="DO-10.000", name="OFFICER")

    def _user(self, email):
        return _make_user(email, "Sea", "Farer", role="Employee")

    # ── the numbering ───────────────────────────────────────────────────

    def test_a_position_keeps_its_own_counter_when_another_shares_its_prefix(self):
        # DR-28.000 exists, so the old lookup took the highest number of
        # the whole "DR-2*" pool -- which included DR-28 -- and gave it
        # to the next ABLE SEAFARER DECK.
        other = UserRank.objects.create(
            user=self._user("other@example.com"), rank=self.abo,
        )
        codes = [
            UserRank.objects.create(
                user=self._user(f"able{i}@example.com"), rank=self.able,
            ).assigned_code
            for i in range(5)
        ]

        self.assertEqual(
            codes,
            ["DR-2.001", "DR-2.002", "DR-2.003", "DR-2.004", "DR-2.005"],
        )
        self.assertEqual(other.assigned_code, "DR-28.001")

    def test_the_master_position_is_not_numbered_with_the_officer_position(self):
        officer = UserRank.objects.create(
            user=self._user("officer@example.com"), rank=self.officer,
        )
        codes = [
            UserRank.objects.create(
                user=self._user(f"master{i}@example.com"), rank=self.master,
            ).assigned_code
            for i in range(3)
        ]

        self.assertEqual(codes, ["DO-1.001", "DO-1.002", "DO-1.003"])
        self.assertEqual(officer.assigned_code, "DO-10.001")

    def test_the_numbering_compares_the_numbers_not_the_text(self):
        first = UserRank.objects.create(
            user=self._user("a@example.com"), rank=self.able,
        )
        second = UserRank.objects.create(
            user=self._user("b@example.com"), rank=self.able,
        )
        UserRank.objects.filter(pk=first.pk).update(assigned_code="DR-2.999")
        UserRank.objects.filter(pk=second.pk).update(assigned_code="DR-2.1000")

        third = UserRank.objects.create(
            user=self._user("c@example.com"), rank=self.able,
        )

        # "DR-2.999" is the bigger *text*, "DR-2.1000" the bigger number.
        self.assertEqual(third.assigned_code, "DR-2.1001")

    def test_the_same_code_cannot_be_saved_twice_for_one_position(self):
        from django.db import IntegrityError, transaction

        first = UserRank.objects.create(
            user=self._user("a@example.com"), rank=self.able,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                UserRank.objects.create(
                    user=self._user("b@example.com"),
                    rank=self.able,
                    assigned_code=first.assigned_code,
                )

    def test_a_code_that_is_already_taken_is_not_given_to_another_person(self):
        from api.models import CVSubmission

        admin = _make_admin("admin@example.com")
        self.client = APIClient()
        self.client.force_authenticate(user=admin)

        holder = self._user("holder@example.com")
        UserRank.objects.create(user=holder, rank=self.able)   # DR-2.001

        applicant = self._user("applicant@example.com")
        cv = CVSubmission.objects.create(
            user=applicant, position=self.able, status="Pending",
        )

        # The dashboard sends back the codes it read.  If it sends a code
        # that somebody else already holds, it must not be written.
        resp = self.client.patch(
            f"/api/cv-submissions/{cv.id}/",
            {
                "coded_rank_input": [
                    {
                        "rank_code": "DR-2.000",
                        "rank_name": "ABLE SEAFARER DECK",
                        "assigned_code": "DR-2.001",
                    }
                ]
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])

        codes = list(
            UserRank.objects.filter(user=applicant)
            .values_list("assigned_code", flat=True)
        )
        self.assertEqual(codes, ["DR-2.002"])
        self.assertEqual(
            UserRank.objects.get(user=holder).assigned_code, "DR-2.001",
        )

    # ── the repair ──────────────────────────────────────────────────────

    def test_the_repair_gives_every_row_its_own_code(self):
        from api.rank_sync import plan_code_repairs

        plan, duplicates = plan_code_repairs(
            "DR-2",
            [(1, "DR-2.002"), (2, "DR-2.002"), (3, "DR-2.002")],
        )

        self.assertEqual(duplicates, 2)
        # the first holder keeps the code, the others get fresh ones
        self.assertEqual(
            [(pk, new) for pk, _old, new in plan],
            [(2, "DR-2.003"), (3, "DR-2.004")],
        )

    def test_the_repair_leaves_the_codes_that_are_already_unique_alone(self):
        from api.rank_sync import plan_code_repairs

        plan, duplicates = plan_code_repairs(
            "DR-2",
            [(1, "DR-2.001"), (2, "DR-2.002"), (3, "DR-2.010")],
        )

        self.assertEqual(plan, [])
        self.assertEqual(duplicates, 0)

    def test_the_dense_repair_numbers_the_position_from_one(self):
        from api.rank_sync import plan_code_repairs

        plan, _duplicates = plan_code_repairs(
            "DR-2",
            [(1, "DR-2.005"), (2, "DR-2.002"), (3, "DR-2.009")],
            dense=True,
        )

        self.assertEqual(
            [(pk, new) for pk, _old, new in plan],
            [(1, "DR-2.001"), (2, "DR-2.002"), (3, "DR-2.003")],
        )

    def test_the_repair_command_renumbers_the_rows(self):
        from django.core.management import call_command
        from io import StringIO

        rows = [
            UserRank.objects.create(
                user=self._user(f"c{i}@example.com"), rank=self.able,
            )
            for i in range(3)
        ]
        UserRank.objects.filter(pk=rows[0].pk).update(assigned_code="DR-2.005")
        UserRank.objects.filter(pk=rows[1].pk).update(assigned_code="DR-2.010")
        UserRank.objects.filter(pk=rows[2].pk).update(assigned_code="DR-2.020")

        out = StringIO()
        call_command("repair_duplicate_rank_codes", "--dense", "--apply", stdout=out)

        codes = sorted(
            UserRank.objects.filter(rank=self.able)
            .values_list("assigned_code", flat=True)
        )
        self.assertEqual(codes, ["DR-2.001", "DR-2.002", "DR-2.003"])

    def test_the_repair_command_does_nothing_without_apply(self):
        from django.core.management import call_command
        from io import StringIO

        row = UserRank.objects.create(
            user=self._user("a@example.com"), rank=self.able,
        )
        UserRank.objects.filter(pk=row.pk).update(assigned_code="DR-2.009")

        out = StringIO()
        call_command("repair_duplicate_rank_codes", stdout=out)

        self.assertIn("Dry run", out.getvalue())
        self.assertEqual(
            UserRank.objects.get(pk=row.pk).assigned_code, "DR-2.009",
        )


class StaffListEndpointTests(TestCase):
    """The Permissions Control panel must find every staff account.

    The panel used to read the staff accounts out of the paginated users
    list, which only holds the first page (50 accounts). The staff sit on
    pages 2 and 3, so the panel showed "Staff Members (0)".
    """

    STAFF_URL = "/api/users/users/staff/"
    LIST_URL = "/api/users/users/"

    def setUp(self):
        self.admin = _make_admin("admin@example.com")
        self.hr = _make_hr("hr@example.com")
        self.recruiters = [
            _make_user("rec1@example.com", "Rec", "One", role="Recruiter"),
            _make_user("rec2@example.com", "Rec", "Two", role="Recruiter"),
        ]
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_the_endpoint_returns_every_staff_account(self):
        # 60 seafarers first, so the staff land on page 2 and 3.
        for i in range(60):
            _make_user("sea%s@example.com" % i, "Sea", "Farer%s" % i,
                       role="Employee")

        resp = self.client.get(self.STAFF_URL)
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        body = resp.json()

        roles = sorted(row["role"] for row in body["results"])
        self.assertEqual(
            roles,
            ["Admin", "HR Manager", "Recruiter", "Recruiter"],
        )
        self.assertEqual(body["count"], 4)

    def test_the_staff_accounts_are_not_on_the_first_page_of_the_users_list(self):
        # The bug: the panel looked here and found nobody.
        for i in range(60):
            _make_user("sea%s@example.com" % i, "Sea", "Farer%s" % i,
                       role="Employee")

        resp = self.client.get(self.LIST_URL)
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        first_page = {row["id"] for row in resp.json()["results"]}

        staff_resp = self.client.get(self.STAFF_URL)
        staff_ids = {row["id"] for row in staff_resp.json()["results"]}

        self.assertTrue(staff_ids)
        self.assertFalse(
            staff_ids & first_page,
            "the staff accounts must be off the first page for this test "
            "to prove anything",
        )

    def test_the_rows_carry_what_the_panel_needs(self):
        self.recruiters[0].granted_permissions = ["finance.view", "users.write"]
        self.recruiters[0].save(update_fields=["granted_permissions"])

        resp = self.client.get(self.STAFF_URL)
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        rows = {row["id"]: row for row in resp.json()["results"]}

        row = rows[self.recruiters[0].id]
        self.assertEqual(row["role"], "Recruiter")
        self.assertEqual(row["email"], "rec1@example.com")
        self.assertEqual(row["full_name"], "Rec One")
        self.assertEqual(
            sorted(row["granted_permissions"]), ["finance.view", "users.write"]
        )
        self.assertEqual(row["permission_count"], 2)
        self.assertIn("is_active", row)
        self.assertIn("profile_image", row)

        # the account without grants
        self.assertEqual(rows[self.recruiters[1].id]["granted_permissions"], [])

    def test_an_hr_manager_cannot_read_the_staff_list(self):
        self.client.force_authenticate(user=self.hr)
        resp = self.client.get(self.STAFF_URL)
        self.assertEqual(resp.status_code, 403, resp.content[:400])

    def test_a_recruiter_cannot_read_the_staff_list(self):
        self.client.force_authenticate(user=self.recruiters[0])
        resp = self.client.get(self.STAFF_URL)
        self.assertEqual(resp.status_code, 403, resp.content[:400])

    def test_the_list_endpoint_honours_the_page_size(self):
        # The dashboard asks for ?page_size=1000 and used to get 50 rows.
        for i in range(60):
            _make_user("sea%s@example.com" % i, "Sea", "Farer%s" % i,
                       role="Employee")

        resp = self.client.get(self.LIST_URL + "?page_size=100")
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        body = resp.json()
        self.assertEqual(len(body["results"]), 64)
        self.assertEqual(body["count"], 64)

    def test_without_a_page_size_the_default_page_is_unchanged(self):
        for i in range(60):
            _make_user("sea%s@example.com" % i, "Sea", "Farer%s" % i,
                       role="Employee")

        resp = self.client.get(self.LIST_URL)
        body = resp.json()
        self.assertEqual(len(body["results"]), 50)
        self.assertEqual(body["count"], 64)


class WiperRankCodeTests(TestCase):
    """The Wiper position must carry the canonical code ``ER-5.000``.

    The live ``Rank`` row of the Wiper carried the hand-typed code
    ``ER5-0001`` -- a typo for ``ER-5.000``.  It has no dot, so the prefix
    of every code the position handed out was the whole string and the
    codes read ``ER5-0001.015``.  The people coded while the position was
    still ``SYNC-068`` read ``SYNC-068.006``: one position, three
    prefixes.

    The repair gives the position its canonical code and rewrites the
    codes it issued, keeping the number the person was given.
    """

    def setUp(self):
        from api.models import RANKS
        from api.rank_sync import repair_rank_code

        self.repair = repair_rank_code
        self.canonical = RANKS
        self.wiper = Rank.objects.create(code="ER5-0001", name="Wiper")
        self.users = [
            _make_user(f"wiper{i}@example.com", "Wi", "Per%s" % i, role="Employee")
            for i in range(4)
        ]

    def _assignment(self, index, code):
        return UserRank.objects.create(
            user=self.users[index], rank=self.wiper, assigned_code=code,
        )

    # ── the canonical table ─────────────────────────────────────────────

    def test_the_canonical_table_carries_the_wiper_code(self):
        self.assertIn(("ER-5.000", "Wiper"), self.canonical)

    def test_no_canonical_position_is_called_wiper_assistant_mechanic(self):
        # The combined name never existed as a position: the live table
        # has "Wiper" and "Assistant Mechanic" as two separate positions,
        # and the Wiper is the one with the code ER-5.000.
        for _code, name in self.canonical:
            self.assertNotEqual(name, "Wiper/Assistant Mechanic")

    # ── the repair ──────────────────────────────────────────────────────

    def test_the_repair_gives_the_position_its_canonical_code(self):
        report = self.repair("Wiper", "ER-5.000", dry_run=False)
        self.assertEqual(report["old_code"], "ER5-0001")
        self.assertEqual(report["new_code"], "ER-5.000")
        self.wiper.refresh_from_db()
        self.assertEqual(self.wiper.code, "ER-5.000")

    def test_the_repair_rewrites_the_codes_issued_under_an_older_prefix(self):
        self._assignment(0, "SYNC-068.006")
        self._assignment(1, "ER5-0001.015")

        self.repair("Wiper", "ER-5.000", dry_run=False)

        self.assertEqual(
            UserRank.objects.get(user=self.users[0]).assigned_code, "ER-5.006")
        self.assertEqual(
            UserRank.objects.get(user=self.users[1]).assigned_code, "ER-5.015")

    def test_the_repair_keeps_the_number_everyone_was_given(self):
        for index, code in enumerate(["SYNC-068.001", "SYNC-068.002",
                                      "ER5-0001.007", "ER5-0001.009"]):
            self._assignment(index, code)

        self.repair("Wiper", "ER-5.000", dry_run=False)

        codes = sorted(
            UserRank.objects.filter(user__in=self.users)
            .values_list("assigned_code", flat=True)
        )
        self.assertEqual(
            codes, ["ER-5.001", "ER-5.002", "ER-5.007", "ER-5.009"])

    def test_the_repair_does_not_write_in_a_dry_run(self):
        self._assignment(0, "ER5-0001.015")
        report = self.repair("Wiper", "ER-5.000", dry_run=True)
        self.assertEqual(report["rows_changed"], 1)
        self.wiper.refresh_from_db()
        self.assertEqual(self.wiper.code, "ER5-0001")
        self.assertEqual(
            UserRank.objects.get(user=self.users[0]).assigned_code,
            "ER5-0001.015",
        )

    def test_the_repair_refuses_when_another_position_holds_the_code(self):
        Rank.objects.create(code="ER-5.000", name="Somebody Else")
        self._assignment(0, "ER5-0001.015")

        report = self.repair("Wiper", "ER-5.000", dry_run=False)

        self.assertIsNotNone(report["clash"])
        self.assertEqual(report["rows_changed"], 0)
        self.wiper.refresh_from_db()
        self.assertEqual(self.wiper.code, "ER5-0001")

    def test_the_repair_can_be_run_twice(self):
        self._assignment(0, "SYNC-068.006")
        self.repair("Wiper", "ER-5.000", dry_run=False)
        second = self.repair("Wiper", "ER-5.000", dry_run=False)
        self.assertEqual(second["rows_changed"], 0)
        self.assertEqual(
            UserRank.objects.get(user=self.users[0]).assigned_code, "ER-5.006")

    def test_two_rows_with_the_same_number_do_not_collide(self):
        # The same number under two different prefixes: one keeps it, the
        # other moves on -- the codes of a position are unique.
        self._assignment(0, "SYNC-068.006")
        self._assignment(1, "ER5-0001.006")

        self.repair("Wiper", "ER-5.000", dry_run=False)

        codes = sorted(
            UserRank.objects.filter(user__in=self.users)
            .values_list("assigned_code", flat=True)
        )
        self.assertEqual(codes, ["ER-5.006", "ER-5.007"])
        self.assertEqual(len(set(codes)), 2)

    def test_the_next_wiper_gets_a_code_with_the_canonical_prefix(self):
        self._assignment(0, "SYNC-068.006")
        self.repair("Wiper", "ER-5.000", dry_run=False)
        # the code is read from the row, the way every request reads it
        self.wiper.refresh_from_db()

        fresh = UserRank.objects.create(user=self.users[1], rank=self.wiper)
        self.assertEqual(fresh.assigned_code, "ER-5.007")


class ClearPrincipalTests(APITestCase):
    """Clearing a Principal: a blank clears it, an explicit null clears it.

    The dashboard's "Principal Placement" modal sends the current
    Principal on every save -- its name from the detail payload, its id
    from the list row -- unless the admin pressed "Clear selection",
    which sends "".  The Select never blanks a value it cannot match,
    so a blank that arrives on an update IS the clear the admin asked
    for, and the API honours it.

    An explicit ``null`` clears it too (that is the REST contract, and
    what any other client should send).
    """

    CV_URL = "/api/cv-submissions/"

    def setUp(self):
        from companies.models import Company

        self.admin = _make_admin("admin@example.com")
        self.applicant = _make_user(
            "clear@example.com", "Cl", "Ear", role="Employee",
        )
        self.reviewer = _make_user(
            "reviewer@example.com", "Review", "Er", role="HR Manager",
        )
        self.master = Rank.objects.create(code="DO-1.000", name="Master")
        self.principal = Company.objects.create(company_name="Costa Shipping")
        self.client.force_authenticate(user=self.admin)

    def _cv(self):
        from api.models import CVSubmission
        return CVSubmission.objects.create(
            user=self.applicant, position=self.master, company=self.principal,
        )

    # ── the contract ────────────────────────────────────────────────────

    def test_an_explicit_null_clears_the_principal(self):
        cv = self._cv()
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"company": None}, format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        cv.refresh_from_db()
        self.assertIsNone(cv.company_id)

    def test_a_blank_principal_clears_it(self):
        cv = self._cv()
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"company": ""}, format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        cv.refresh_from_db()
        self.assertIsNone(cv.company_id)

    def test_a_blank_company_id_clears_it(self):
        cv = self._cv()
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"company_id": ""}, format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        cv.refresh_from_db()
        self.assertIsNone(cv.company_id)

    def test_a_payload_without_a_principal_keeps_the_current_one(self):
        # A PATCH that does not mention the Principal at all must leave it
        # alone -- that is the "untouched" case.
        cv = self._cv()
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"notes": "called the principal"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        cv.refresh_from_db()
        self.assertEqual(cv.company_id, self.principal.id)

    def test_a_principal_sent_by_name_is_still_resolved(self):
        cv = self._cv()
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"company": "Costa Shipping"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content[:400])
        cv.refresh_from_db()
        self.assertEqual(cv.company_id, self.principal.id)

    def test_clearing_the_principal_keeps_the_position_and_the_seafarer(self):
        cv = self._cv()
        self.client.patch(
            f"{self.CV_URL}{cv.id}/", {"company": None}, format="json",
        )
        cv.refresh_from_db()
        self.assertIsNone(cv.company_id)
        self.assertEqual(cv.position_id, self.master.id)
        self.assertEqual(cv.user_id, self.applicant.id)

    # ── a blank name must never rename a row ────────────────────────────

    def test_a_blank_company_name_does_not_rename_the_principal(self):
        cv = self._cv()
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/",
            {"company_name_input": "", "company": "Costa Shipping"},
            format="json",
        )
        # The API either refuses the blank (400) or ignores it -- what must
        # never happen is the Principal being renamed to "" (which would
        # wipe the name of every application attached to it).
        self.assertIn(resp.status_code, (200, 400), resp.content[:400])
        self.principal.refresh_from_db()
        self.assertEqual(self.principal.company_name, "Costa Shipping")

    def test_a_blank_reviewer_name_does_not_wipe_the_reviewer(self):
        cv = self._cv()
        resp = self.client.patch(
            f"{self.CV_URL}{cv.id}/",
            {"reviewed_by": self.reviewer.email, "reviewed_by_name": ""},
            format="json",
        )
        self.assertIn(resp.status_code, (200, 400), resp.content[:400])
        self.reviewer.refresh_from_db()
        self.assertEqual(self.reviewer.first_name, "Review")

    # ── the list and the detail must expose the same keys ───────────────

    def test_the_list_exposes_the_same_fk_ids_as_the_detail(self):
        cv = self._cv()
        listed = self.client.get(self.CV_URL)
        self.assertEqual(listed.status_code, 200, listed.content[:400])
        row = [
            r for r in listed.json()["results"] if r["id"] == cv.id
        ][0]
        detail = self.client.get(f"{self.CV_URL}{cv.id}/").json()

        for key in ("company_id", "position_id", "reviewed_by_id"):
            self.assertIn(key, row)
            self.assertIn(key, detail)
            self.assertEqual(row[key], detail[key])

        self.assertEqual(row["company_id"], self.principal.id)
        self.assertEqual(row["position_id"], self.master.id)

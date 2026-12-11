# import django_filters
# from .models import Users

# class UsersFilter(django_filters.FilterSet):
#     name = django_filters.CharFilter(field_name="first_name", lookup_expr="icontains")
#     age = django_filters.NumberFilter(field_name="age")
#     marital_status = django_filters.CharFilter(field_name="marital_status", lookup_expr="iexact")
#     user_status = django_filters.CharFilter(field_name="user_status", lookup_expr="iexact")
#     nationality = django_filters.CharFilter(field_name="nationality", lookup_expr="icontains")
#     Nearest_Port = django_filters.CharFilter(field_name="Nearest_Port", lookup_expr="icontains")
#     codes = django_filters.CharFilter(field_name="codes__name", lookup_expr="icontains")  

#     class Meta:
#         model = Users
#         fields = ["name", "age", "marital_status", "user_status", "nationality", "Nearest_Port", "assigned_code"]


# api/filters.py
# import django_filters
# from .models import Users

# class UsersFilter(django_filters.FilterSet):
#     # Filter by first_name or last_name containing the value
#     name = django_filters.CharFilter(field_name="first_name", lookup_expr="icontains")
    
#     # Filter by exact age
#     age = django_filters.NumberFilter(field_name="age", lookup_expr="exact")
    
#     # Filter by exact marital status (case-insensitive)
#     marital_status = django_filters.CharFilter(field_name="marital_status", lookup_expr="iexact")
    
#     # Filter by exact user status (case-insensitive)
#     user_status = django_filters.CharFilter(field_name="user_status", lookup_expr="iexact")
    
#     # Filter by nationality containing the value
#     nationality = django_filters.CharFilter(field_name="nationality", lookup_expr="icontains")
    
#     # Filter by nearest port containing the value
#     nearest_port = django_filters.CharFilter(field_name="Nearest_Port", lookup_expr="icontains")
    
#     # Filter by the name of the assigned rank (via the 'codes' M2M relationship)
#     rank_name = django_filters.CharFilter(field_name="codes__name", lookup_expr="icontains")
    
#     # Filter by the assigned_code from the UserRank model (via the 'user_ranks' relationship)
#     assigned_code = django_filters.CharFilter(field_name="user_ranks__assigned_code", lookup_expr="icontains")

#     class Meta:
#         model = Users
#         # The 'fields' list should only contain fields that are directly on the Users model
#         # or filters that you want to be auto-generated.
#         # Since we defined all our filters above, we can even make this list empty.
#         # However, it's good practice to list the model fields you are filtering on.
#         fields = [
#             "name", 
#             "age", 
#             "marital_status", 
#             "user_status", 
#             "nationality", 
#             "nearest_port",
#             # 'rank_name' and 'assigned_code' are removed from here because they are not
#             # direct fields on the Users model. The filter still works because they are
#             # defined explicitly above.
#         ]





import django_filters
from django.db.models import Q
from .models import Users, Company, Interview, CVSubmission, Contract
from finance.models import FinanceRecord
from companies.models import JobOrder
from logistics.models import FlightBooking, VisaApplication, JoiningInstruction
from compliance.models import Audit, IncidentReport
from ships.models import Ship


class CharInFilter(django_filters.BaseInFilter, django_filters.CharFilter):
    pass


class NumberInFilter(django_filters.BaseInFilter, django_filters.NumberFilter):
    pass


class UsersFilter(django_filters.FilterSet):
    name = django_filters.CharFilter(method='filter_by_name')
    age = django_filters.NumberFilter(field_name="age", lookup_expr="exact")
    marital_status = django_filters.CharFilter(method="filter_marital_status")
    # `user_status` is the EFFECTIVE status filter (derives ON_BOARD /
    # NEW_APPLICANT from contract history). For raw stored-field filtering
    # (e.g. audit reports, "show me everyone stored as ON_SITE regardless
    # of contracts"), use `user_status_stored` instead.
    user_status = django_filters.CharFilter(method="filter_user_status")
    user_status_stored = django_filters.CharFilter(method="filter_user_status_stored")
    nationality = django_filters.CharFilter(method="filter_nationality")
    nearest_port = django_filters.CharFilter(field_name="nearest_port", lookup_expr="icontains")

    def filter_by_name(self, queryset, name, value):
        if not value:
            return queryset

        terms = value.split(',')
        query = Q()

        for term in terms:
            term = term.strip()
            if not term:
                continue

            term_query = Q(first_name__icontains=term) | Q(middle_name__icontains=term) | Q(email__icontains=term)

            parts = term.split()
            if len(parts) >= 2:
                term_query |= (Q(first_name__icontains=parts[0]) & Q(middle_name__icontains=parts[-1]))

            query |= term_query

        return queryset.filter(query).distinct()

    def _strings_for(self, param_name):
        """
        Pull repeated ?key=1&key=2 values from the request as strings.

        Also splits each raw value on commas, so callers can pass either
        of these forms (both must work because the frontend + Postman
        users mix them):
          - ?role=Admin&role=HR+Manager&role=Recruiter  (repeated)
          - ?role=Admin,HR+Manager,Recruiter            (single, comma-separated)
        Returns None when the param is missing entirely, [] when it
        was present but every value was empty (so callers can decide
        between "no filter" vs "filter that matches nothing").
        """
        raw = self.request.GET.getlist(param_name)
        if not raw:
            return None
        cleaned = []
        for v in raw:
            if v is None:
                continue
            for piece in str(v).split(","):
                piece = piece.strip()
                if piece:
                    cleaned.append(piece)
        return cleaned if cleaned else []

    def filter_marital_status(self, queryset, name, value):
        vals = self._strings_for("marital_status")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()
        return queryset.filter(marital_status__in=vals)

    def filter_user_status(self, queryset, name, value):
        """
        Filter by effective user status.

        Accepts any of the 5 values defined in api.models.User_Status:
          ON_SITE, ON_BOARD, VACATION, MEDICAL_VACATION, NEW_APPLICANT

        ON_SITE / VACATION / MEDICAL_VACATION filter on the stored
        field. ON_BOARD and NEW_APPLICANT are derived from contracts:
          ON_BOARD       = stored != VACATION/MEDICAL_VACATION
                           AND has Active/Signed contract (no sign-off
                           or sign-off in the future)
          NEW_APPLICANT  = stored != VACATION/MEDICAL_VACATION
                           AND has no contracts at all

        Staff accounts (Admin / HR Manager / Recruiter) are always
        effectively ON_SITE (unless the admin put them on leave) and
        are never NEW_APPLICANT -- they never hold ship contracts.
        Mirrors Users.get_effective_status().
        """
        from django.utils import timezone
        from django.db.models import Exists, OuterRef
        from api.models import User_Status
        from api.models import Contract

        vals = self._strings_for("user_status")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()

        # Normalize: accept case-insensitive input, and translate
        # "MEDICAL VACATION" (the human label) to the stored value
        # "MEDICAL_VACATION".
        norm = []
        for v in vals:
            up = v.strip().upper().replace(" ", "_")
            norm.append(up)
        # Manual overrides (always-on, no contracts logic)
        manual = {
            User_Status.ON_SITE.value,
            User_Status.VACATION.value,
            User_Status.MEDICAL_VACATION.value,
        }
        # Computed values
        computed = {
            User_Status.ON_BOARD.value,
            User_Status.NEW_APPLICANT.value,
        }
        invalid = [v for v in norm if v not in manual and v not in computed]
        if invalid:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({
                "user_status": (
                    f"Invalid value(s): {invalid}. "
                    f"Allowed: {sorted(manual | computed)}"
                )
            })

        stored_vals = [v for v in norm if v in manual]
        wants_on_board = User_Status.ON_BOARD.value in norm
        wants_new_applicant = User_Status.NEW_APPLICANT.value in norm

        # Subqueries for "has any contract" and "has an active contract".
        # We always need these for the manual stored values too:
        # ON_SITE only matches users with NO active contract AND with
        # AT LEAST ONE past contract (otherwise they're NEW_APPLICANT).
        has_any_contract = Exists(
            Contract.objects.filter(user=OuterRef("pk"))
        )
        today = timezone.localdate()
        has_active_contract = Exists(
            Contract.objects.filter(
                user=OuterRef("pk"),
                status__in=("Active", "Signed"),
            ).filter(
                Q(sign_off_date__isnull=True)
                | Q(sign_off_date__gte=today)
            )
        )

        # Build a single OR'd Q so the values combine into "match any
        # of these effective statuses" semantics.
        effective_q = Q()

        manual_block = (
            Q(user_status=User_Status.VACATION.value)
            | Q(user_status=User_Status.MEDICAL_VACATION.value)
        )

        # Staff accounts (Admin / HR Manager / Recruiter) are never
        # applicants. They never hold ship contracts, so the
        # contract-derived rules below would file every one of them
        # under NEW_APPLICANT -- which is exactly what happened to
        # admin@ and both of the HR managers. This mirrors
        # Users.get_effective_status(), which is the source of truth.
        from api.models import STAFF_ROLES
        staff_q = Q(role__in=STAFF_ROLES)

        if "ON_SITE" in stored_vals:
            # Effective ON_SITE = stored is ON_SITE, AND user has at
            # least one contract (so they're not NEW_APPLICANT), AND
            # has no active contract (so they're not ON_BOARD).
            effective_q |= Q(user_status=User_Status.ON_SITE.value) & Q(
                pk__in=queryset.model.objects.filter(has_any_contract).values("pk")
            ) & ~Q(
                pk__in=queryset.model.objects.filter(has_active_contract).values("pk")
            )
            # Staff are effectively ON_SITE regardless of contract
            # state (they have none) -- unless the admin put them on
            # leave, which the manual_block still wins over.
            effective_q |= staff_q & ~manual_block
        for v in stored_vals:
            if v == User_Status.ON_SITE.value:
                continue
            # VACATION and MEDICAL_VACATION are admin overrides;
            # they apply regardless of contract state.
            effective_q |= Q(user_status=v)

        if wants_on_board:
            # Has an Active/Signed contract that hasn't been signed off.
            today = timezone.localdate()
            contract_q = (
                Q(contracts__status__in=("Active", "Signed"))
                & (Q(contracts__sign_off_date__isnull=True)
                   | Q(contracts__sign_off_date__gte=today))
            )
            effective_q |= (~manual_block & contract_q)
        if wants_new_applicant:
            # "No contracts at all" — Django's contracts__isnull=True
            # checks the FK on the related row, not the absence of
            # related rows, so we need a subquery.
            no_contracts = ~Exists(
                Contract.objects.filter(user=OuterRef("pk"))
            )
            # Run the subquery against the queryset's model so this
            # works for any model the filter is mounted on (Users
            # today, possibly others later).
            effective_q |= (~manual_block & ~staff_q & Q(
                pk__in=queryset.model.objects.filter(no_contracts).values("pk")
            ))

        return queryset.filter(effective_q).distinct()

    def filter_user_status_stored(self, queryset, name, value):
        """
        Filter on the literal stored `user_status` field only (no contract
        derivation). Use this for audit reports / data-quality checks when
        you want to see what the DB has on file, independent of whether
        the user is currently ON_BOARD or NEW_APPLICANT by contract logic.
        """
        from rest_framework.exceptions import ValidationError
        from api.models import User_Status

        vals = self._strings_for("user_status_stored")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()
        # Normalize: case-insensitive + replace spaces with underscores
        # so "MEDICAL VACATION" (the human label) works.
        norm = [v.strip().upper().replace(" ", "_") for v in vals]
        allowed = {s.value for s in User_Status}
        invalid = [v for v in norm if v not in allowed]
        if invalid:
            raise ValidationError({
                "user_status_stored": (
                    f"Invalid value(s): {invalid}. "
                    f"Allowed: {sorted(allowed)}"
                )
            })
        return queryset.filter(user_status__in=norm).distinct()

    def filter_nationality(self, queryset, name, value):
        vals = self._strings_for("nationality")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()
        return queryset.filter(nationality__in=vals)

    # Match by rank name through EITHER path:
    #   (a) the legacy `codes` M2M (empty in prod but kept for back-compat), OR
    #   (b) the UserRank FK (the actual source of rank assignments today).
    # The previous filter only followed path (a), which silently returned
    # 0 rows because prod has 0 users with `codes` set.
    rank_name = django_filters.CharFilter(method="filter_rank_name")
    assigned_code = django_filters.CharFilter(field_name="user_ranks__assigned_code", lookup_expr="icontains")

    role = django_filters.CharFilter(method="filter_role")
    is_blacklisted = django_filters.BooleanFilter(field_name="is_blacklisted")

    def filter_role(self, queryset, name, value):
        vals = self._strings_for("role")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()
        return queryset.filter(role__in=vals)

    company = django_filters.CharFilter(method="filter_company")
    # Match by company name through MULTIPLE paths (the same user may be
    # associated with a company via different relations):
    #   - Contracts (current or past placement)
    #   - CV submissions (candidates applied to a company)
    #   - Interviews (interviewed at a company)
    # Also accepts repeated query params (?company_name=A&company_name=B)
    # and comma-separated (?company_name=A,B), returning the union via
    # .distinct(). The previous CharFilter only kept the LAST value.
    company_name = django_filters.CharFilter(method="filter_company_name")

    def filter_company(self, queryset, name, value):
        # `_strings_for` splits the comma-joined form the dashboard
        # sends (`?company=1,2`) as well as the repeated form.
        ids = [int(v) for v in (self._strings_for("company") or [])
               if str(v).strip().isdigit()]
        if not ids:
            return queryset
        return queryset.filter(contracts__company__id__in=ids).distinct()

    def filter_company_name(self, queryset, name, value):
        """
        Match users by company name through multiple paths:
          (a) Contracts (current or past placement)
          (b) CV submissions (candidates applied)
          (c) Interviews (interviewed at the company)
        Each user is matched if their company_name (case-insensitive partial)
        appears in any of those relations.

        Accepts repeated query params (?company_name=A&company_name=B) and
        comma-separated (?company_name=A,B) — both return the union.
        """
        terms = self._strings_for("company_name")
        if terms is None:
            return queryset
        if not terms:
            return queryset.none()
        q = Q()
        for t in terms:
            term = t.strip()
            if not term:
                continue
            q |= (
                Q(contracts__company__company_name__icontains=term)
                | Q(cv_submissions__company__company_name__icontains=term)
                | Q(interviews__company__company_name__icontains=term)
            )
        return queryset.filter(q).distinct()

    ship = django_filters.CharFilter(method="filter_ship")
    ship_name = django_filters.CharFilter(field_name="contracts__ship__ship_name", lookup_expr="icontains")

    # Match by either (a) an active contract whose job_position's rank name
    # contains the term, OR (b) a UserRank entry for a rank whose name
    # contains the term. The OR matters because in practice most users
    # get their rank via UserRank (assigned_code), not via a contract's
    # job_position — and in dev environments the JobOrderPosition table
    # is often empty. A single field_name lookup on
    # contracts__job_position__rank__name silently misses all UserRank
    # users.
    job_position_name = django_filters.CharFilter(method="filter_job_position_name")

    def filter_job_position_name(self, queryset, name, value):
        """
        Match users by rank name through EITHER of two paths:
          (a) an Active/Signed contract whose job_position's rank name
              contains the term (current placement), or
          (b) a UserRank entry whose rank name contains the term
              (assigned qualification, regardless of placement).
        """
        if not value:
            return queryset
        term = value.strip()
        if not term:
            return queryset
        return queryset.filter(
            Q(contracts__job_position__rank__name__icontains=term)
            | Q(user_ranks__rank__name__icontains=term)
        ).distinct()

    def filter_rank_name(self, queryset, name, value):
        """
        Match users by rank name through EITHER path:
          (a) the legacy `codes` M2M (empty in prod, kept for back-compat), OR
          (b) a UserRank entry whose rank name contains the term.

        Accepts repeated query params (?rank_name=A&rank_name=B) and
        comma-separated (?rank_name=A,B) — both return the union.
        """
        terms = self._strings_for("rank_name")
        if terms is None:
            return queryset
        if not terms:
            return queryset.none()
        q = Q()
        for term in terms:
            t = term.strip()
            if not t:
                continue
            q |= (
                Q(codes__name__icontains=t)
                | Q(user_ranks__rank__name__icontains=t)
            )
        return queryset.filter(q).distinct()

    def filter_ship(self, queryset, name, value):
        # `_strings_for` splits the comma-joined form the dashboard
        # sends (`?ship=1,2`) as well as the repeated form.
        ids = [int(v) for v in (self._strings_for("ship") or [])
               if str(v).strip().isdigit()]
        if not ids:
            return queryset
        return queryset.filter(contracts__ship__id__in=ids).distinct()

    # Filter by Language - Search in both LanguageProficiency and UserLanguage models
    language = django_filters.CharFilter(method='filter_by_language')

    def filter_by_language(self, queryset, name, value):
        if not value:
            return queryset
        return queryset.filter(
            Q(languages__language__icontains=value) | 
            Q(user_languages__language__icontains=value) |
            Q(english_language_level__icontains=value) |
            Q(other_language__icontains=value)
        ).distinct()
    
    contract_status = CharInFilter(field_name="contracts__status", lookup_expr="in")
    
    signed_on_from = django_filters.DateFilter(field_name="contracts__sign_on_date", lookup_expr="gte")
    signed_on_to = django_filters.DateFilter(field_name="contracts__sign_on_date", lookup_expr="lte")
    signed_off_from = django_filters.DateFilter(field_name="contracts__sign_off_date", lookup_expr="gte")
    signed_off_to = django_filters.DateFilter(field_name="contracts__sign_off_date", lookup_expr="lte")

    contract_status = django_filters.CharFilter(method="filter_contract_status")
    company_type = django_filters.CharFilter(method="filter_company_type")
    ship_type = django_filters.CharFilter(method="filter_ship_type")

    def filter_contract_status(self, queryset, name, value):
        vals = self._strings_for("contract_status")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()
        return queryset.filter(contracts__status__in=vals).distinct()

    def filter_company_type(self, queryset, name, value):
        vals = self._strings_for("company_type")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()
        # Match by EITHER path:
        #   (a) Contracts at a company of the given type
        #   (b) CV submissions to a company of the given type (candidates)
        return queryset.filter(
            Q(contracts__company__company_type__name__in=vals)
            | Q(cv_submissions__company__company_type__name__in=vals)
        ).distinct()

    def filter_ship_type(self, queryset, name, value):
        # Same multi-value + alias expansion as ShipFilter.ship_type
        # (companies.filters and api.filters both reuse the same
        # _SHIP_TYPE_ALIASES map and expand_ship_type_aliases helper so
        # the contract is consistent across endpoints).
        #
        # Match by EITHER path:
        #   (a) Contracts: user has a contract at a ship of this type
        #   (b) CV submissions: user has applied to a company that owns
        #       a ship of this type (candidates not yet placed)
        vals = self._strings_for("ship_type")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()
        expanded = ShipFilter.expand_ship_type_aliases(vals)
        return queryset.filter(
            Q(contracts__ship__ship_type__name__in=expanded)
            | Q(cv_submissions__company__ships__ship_type__name__in=expanded)
        ).distinct()

    passport_no = django_filters.CharFilter(field_name="passport_no", lookup_expr="icontains")
    passport_type = django_filters.CharFilter(field_name="personal_documents__document_type", lookup_expr="icontains")
    passport_expiry_from = django_filters.DateFilter(field_name="passport_expiry_date", lookup_expr="gte")
    passport_expiry_to = django_filters.DateFilter(field_name="passport_expiry_date", lookup_expr="lte")
    
    seaman_book_no = django_filters.CharFilter(field_name="seaman_book_no", lookup_expr="icontains")
    seaman_book_type = django_filters.CharFilter(field_name="personal_documents__document_type", lookup_expr="icontains")
    seaman_book_expiry_from = django_filters.DateFilter(field_name="seaman_book_expiry_date", lookup_expr="gte")
    seaman_book_expiry_to = django_filters.DateFilter(field_name="seaman_book_expiry_date", lookup_expr="lte")
    
    document_type = django_filters.CharFilter(method="filter_document_type")

    def filter_document_type(self, queryset, name, value):
        vals = self._strings_for("document_type")
        if vals is None:
            return queryset
        if not vals:
            return queryset.none()
        return queryset.filter(personal_documents__document_type__in=vals).distinct()
    
    medical_no = django_filters.CharFilter(field_name="health_number", lookup_expr="icontains")
    medical_expiry_from = django_filters.DateFilter(field_name="health_expiry_date", lookup_expr="gte")
    medical_expiry_to = django_filters.DateFilter(field_name="health_expiry_date", lookup_expr="lte")
    
    course_name = django_filters.CharFilter(field_name="courses__course_name", lookup_expr="icontains")

    document_status = django_filters.CharFilter(field_name="documents__status", lookup_expr="iexact")
    document_title = django_filters.CharFilter(field_name="documents__title", lookup_expr="icontains")

    position = django_filters.CharFilter(method='filter_by_position')
    
    def filter_by_position(self, queryset, name, value):
        if not value:
            return queryset
        return queryset.filter(
            Q(codes__name__icontains=value) | 
            Q(application_for_position__icontains=value)
        ).distinct()

    class Meta:
        model = Users
        fields = [
            "name", "age", "marital_status", "user_status", "nationality", 
            "nearest_port", "role", "is_blacklisted", "company", "ship",
            "language", "contract_status", "position", "document_status", "document_title",
            "passport_no", "seaman_book_no", "medical_no", "course_name"
        ]


class CompanyFilter(django_filters.FilterSet):
    # NOTE: this filter is dead code — the actual CompanyViewSet that serves
    # /api/companies/ lives in companies.views and uses
    # `companies.filters.CompanyFilter`, not this one. Kept here only because
    # it was previously referenced from api.views (which itself is dead
    # code). The real fix for `?company_type=` multi-value filtering lives in
    # companies/filters.py.
    name = django_filters.CharFilter(field_name="name", lookup_expr="icontains")
    company_type = django_filters.AllValuesMultipleFilter(field_name="company_type")
    status = django_filters.AllValuesMultipleFilter(field_name="status")

    class Meta:
        model = Company
        fields = ["name", "company_type", "status"]


class InterviewFilter(django_filters.FilterSet):
    candidate = django_filters.NumberFilter(field_name="candidate__id")
    company = django_filters.NumberFilter(field_name="company__id")
    status = django_filters.CharFilter(field_name="status", lookup_expr="iexact")
    scheduled_date = django_filters.DateFilter(field_name="scheduled_date")
    scheduled_date_from = django_filters.DateFilter(field_name="scheduled_date", lookup_expr="gte")
    scheduled_date_to = django_filters.DateFilter(field_name="scheduled_date", lookup_expr="lte")

    class Meta:
        model = Interview
        fields = ["candidate", "company", "status", "scheduled_date"]


class FinanceRecordFilter(django_filters.FilterSet):
    user = django_filters.NumberFilter(field_name="user__id")
    company = django_filters.NumberFilter(field_name="company__id")
    record_type = django_filters.CharFilter(field_name="record_type", lookup_expr="iexact")
    status = django_filters.CharFilter(field_name="status", lookup_expr="iexact")
    start_date_from = django_filters.DateFilter(field_name="start_date", lookup_expr="gte")
    start_date_to = django_filters.DateFilter(field_name="start_date", lookup_expr="lte")

    class Meta:
        model = FinanceRecord
        fields = ["user", "company", "record_type", "status"]


class CVSubmissionFilter(django_filters.FilterSet):
    user = django_filters.NumberFilter(field_name="user__id")
    # Use a method-based Filter (not NumberFilter) so the form-field
    # validation (IntegerField) doesn't run. Repeated ?position=A&position=B
    # then returns the union via getlist() instead of silently dropping
    # all but the last value.
    position = django_filters.Filter(method="filter_position")
    status = django_filters.CharFilter(field_name="status", lookup_expr="iexact")
    submitted_date_from = django_filters.DateFilter(field_name="submitted_date", lookup_expr="gte")
    submitted_date_to = django_filters.DateFilter(field_name="submitted_date", lookup_expr="lte")

    class Meta:
        model = CVSubmission
        fields = ["user", "position", "status"]

    def _split_int_values(self, param_name):
        """
        Read repeated (?key=1&key=2) and/or comma-separated (?key=1,2)
        values from the query string and parse each as an int.
        Returns an empty list if absent.
        """
        raw = self.request.GET.getlist(param_name)
        cleaned = []
        for v in raw:
            if v is None:
                continue
            for piece in str(v).split(","):
                piece = piece.strip()
                if piece.isdigit():
                    cleaned.append(int(piece))
        return cleaned

    def filter_position(self, queryset, name, value):
        ids = self._split_int_values("position")
        if not ids:
            return queryset
        return queryset.filter(position_id__in=ids).distinct()


class JobOrderFilter(django_filters.FilterSet):
    company = django_filters.NumberFilter(field_name="company__id")
    ship = django_filters.NumberFilter(field_name="ship__id")
    # Use MultipleChoiceFilter with explicit enum choices instead of
    # AllValuesMultipleFilter. Same regression as ContractFilter.status:
    # AllValuesMultipleFilter populated its choices from the DB and rejected
    # enum values with zero rows in prod (e.g. ?status=Open returned
    # "Select a valid choice. Open is not one of the available choices."
    # because prod had no Open job orders at the moment of the query).
    status = django_filters.MultipleChoiceFilter(
        field_name="status",
        choices=JobOrder.STATUS_CHOICES,
    )
    reference_number = django_filters.CharFilter(field_name="reference_number", lookup_expr="icontains")
    request_date_from = django_filters.DateFilter(field_name="request_date", lookup_expr="gte")
    request_date_to = django_filters.DateFilter(field_name="request_date", lookup_expr="lte")

    class Meta:
        model = JobOrder
        fields = ["company", "ship", "status", "reference_number"]


class FlightBookingFilter(django_filters.FilterSet):
    user = django_filters.NumberFilter(field_name="user__id")
    status = django_filters.CharFilter(field_name="status", lookup_expr="iexact")
    airline = django_filters.CharFilter(field_name="airline", lookup_expr="icontains")
    departure_date = django_filters.DateFilter(field_name="departure_time", lookup_expr="date")

    class Meta:
        model = FlightBooking
        fields = ["user", "status", "airline"]


class VisaApplicationFilter(django_filters.FilterSet):
    user = django_filters.NumberFilter(field_name="user__id")
    country = django_filters.CharFilter(field_name="country", lookup_expr="icontains")
    status = django_filters.CharFilter(field_name="status", lookup_expr="iexact")
    visa_type = django_filters.CharFilter(field_name="visa_type", lookup_expr="iexact")

    class Meta:
        model = VisaApplication
        fields = ["user", "country", "status", "visa_type"]


class AuditFilter(django_filters.FilterSet):
    company = django_filters.NumberFilter(field_name="company__id")
    ship = django_filters.NumberFilter(field_name="ship__id")
    audit_type = django_filters.CharFilter(field_name="audit_type", lookup_expr="iexact")
    status = django_filters.CharFilter(field_name="status", lookup_expr="iexact")
    audit_date_from = django_filters.DateFilter(field_name="audit_date", lookup_expr="gte")
    audit_date_to = django_filters.DateFilter(field_name="audit_date", lookup_expr="lte")

    class Meta:
        model = Audit
        fields = ["company", "ship", "audit_type", "status"]


class IncidentReportFilter(django_filters.FilterSet):
    ship = django_filters.NumberFilter(field_name="ship__id")
    incident_type = django_filters.CharFilter(field_name="incident_type", lookup_expr="iexact")
    severity = django_filters.CharFilter(field_name="severity", lookup_expr="iexact")
    is_closed = django_filters.BooleanFilter(field_name="is_closed")

# ---------------------------------------------------------------------------
# Frontend-compatibility alias map for ship_type filter values.
#
# The frontend renders VesselType filter checkboxes using labels that DON'T
# always match the exact `name` stored in the DB. Example: the frontend
# shows "Container Vessels", but the DB has two rows — "Container Ship"
# (id 14) and "Container Ships" (id 1) — with ships split between them.
# When the frontend sends `?ship_type=Container+Vessels` against an exact
# name lookup, the result is zero.
#
# This alias map lets the frontend keep its current labels while the
# backend expands them to the actual DB names. Keys are matched
# case-insensitively. Values are the list of DB names the key should
# expand to.
#
# NOTE: this is a TEMPORARY compatibility layer. The proper long-term fix
# is for the frontend to fetch the live VesselType list and render
# checkboxes from `name` (no aliases needed). When the frontend is
# updated, this map can be deleted.
# ---------------------------------------------------------------------------
_SHIP_TYPE_ALIASES = {
    "container vessels": ["Container Ship", "Container Ships"],
    "bulk carriers": ["Bulk Carrier", "Bulk Carriers"],
    "tankers": ["Tanker", "Tankers"],
    "ro-ro vessels": ["Ro-Ro Ship", "Ro-Ro Ships", "RORO SHIP"],
    "passenger vessels": ["Passenger Ship", "Passenger Ships"],
    # Add more aliases here as the frontend surfaces new labels that don't
    # exactly match a DB name.
}


class ShipFilter(django_filters.FilterSet):
    name = django_filters.CharFilter(field_name="ship_name", lookup_expr="icontains")
    imo_number = django_filters.CharFilter(field_name="imo_number", lookup_expr="icontains")
    company = django_filters.CharFilter(method="filter_company")
    # Use MultipleChoiceFilter with explicit enum choices instead of
    # AllValuesMultipleFilter (same regression as ContractFilter.status and
    # JobOrderFilter.status): enum values with zero rows in prod used to
    # return 400 "Select a valid choice. <X> is not one of the available
    # choices." even though <X> IS in Ship.SHIP_STATUS.
    status = django_filters.MultipleChoiceFilter(
        field_name="status",
        choices=Ship.SHIP_STATUS,
    )
    # `flag` and `ship_type` are ForeignKeys to Flag/VesselType; filter on the
    # related `name` (the string the API exposes), not the FK ID.
    # CharInFilter only splits a single comma-separated value — it does NOT
    # respect repeated query params (BaseInFilter reads through a CharField
    # form field that returns the LAST value). Use a method-based filter
    # that calls request.GET.getlist() so ?ship_type=A&ship_type=B returns
    # the union, not just B.
    flag = django_filters.CharFilter(method="filter_flag")
    ship_type = django_filters.CharFilter(method="filter_ship_type")

    class Meta:
        model = Ship
        fields = ["name", "imo_number", "company", "status", "flag", "ship_type"]

    def _split_values(self, param_name):
        """
        Read repeated (?key=A&key=B) and/or comma-separated (?key=A,B)
        values from the query string. Returns an empty list if the param
        is absent, or a list of stripped non-empty strings otherwise.
        """
        raw = self.request.GET.getlist(param_name)
        cleaned = []
        for v in raw:
            if v is None:
                continue
            for piece in str(v).split(","):
                piece = piece.strip()
                if piece:
                    cleaned.append(piece)
        return cleaned

    @classmethod
    def expand_ship_type_aliases(cls, values):
        """
        Expand a list of frontend ship_type labels into the DB names they
        stand for. Values that don't match an alias pass through unchanged
        (so direct DB-name lookups still work).

        Exposed at class level so other code (tests, admin tools) can
        inspect / reuse the alias map without instantiating a FilterSet.
        """
        expanded = []
        for v in values:
            alias = _SHIP_TYPE_ALIASES.get(v.lower())
            if alias:
                expanded.extend(alias)
            else:
                expanded.append(v)
        return expanded

    def filter_flag(self, queryset, name, value):
        cleaned = self._split_values("flag")
        if not cleaned:
            return queryset
        return queryset.filter(flag__name__in=cleaned).distinct()

    def filter_ship_type(self, queryset, name, value):
        cleaned = self._split_values("ship_type")
        if not cleaned:
            return queryset
        expanded = self.expand_ship_type_aliases(cleaned)
        return queryset.filter(ship_type__name__in=expanded).distinct()

    def filter_company(self, queryset, name, value):
        """
        Handle ?company=2&company=10 (multi-select) and ?company=2 (single),
        as well as ?company=Octavice+Over+Seas (name match).

        Each value is classified:
          - numeric  → filter by Company.id
          - non-empty string → filter by Company.company_name (icontains)

        IMPORTANT: `name` in django-filter method callbacks is the FIELD
        name, which in older versions can resolve to the DB lookup
        ('company__id') rather than the URL param ('company'). To stay
        safe we hardcode the URL param name here.
        """
        # Always read the raw repeated values from the request.
        # Hardcoded 'company' — the URL param name, NOT the DB lookup.
        all_values = self.request.GET.getlist("company")

        if not all_values:
            return queryset

        numeric_ids = []
        name_terms = []
        for v in all_values:
            s = str(v).strip()
            if not s:
                continue
            if s.isdigit():
                numeric_ids.append(int(s))
            else:
                name_terms.append(s)

        # If the caller passed only numbers, use the fast id__in path.
        if numeric_ids and not name_terms:
            return queryset.filter(company__id__in=numeric_ids)

        # If the caller passed only names, OR a mix, fall back to a
        # name icontains match. Numbers in a mixed request are converted
        # to their string form so "12" still finds a company with
        # company_name containing "12" (unusual but harmless).
        if name_terms:
            from django.db.models import Q
            q = Q()
            for term in name_terms:
                q |= Q(company__company_name__icontains=term)
            if numeric_ids:
                q |= Q(company__id__in=numeric_ids)
            return queryset.filter(q)

        # Edge case: every value was a non-numeric empty string.
        return queryset.none()


class CommaMultipleChoiceField(django_filters.fields.MultipleChoiceField):
    """A MultipleChoiceField that also accepts comma-joined values.

    The dashboard's multi-select joins the selected values with ","
    (`params.append(key, ["a","b"].join(","))`), so the request is
    `?status=Signed,Active` -- one raw value, not two.  Django's
    MultipleChoiceField treats that as a single (invalid) choice and
    answers 400: "Signed,Active is not one of the available choices".

    Splitting on the comma makes the dashboard's format work while the
    repeated form (?status=A&status=B) keeps working too.
    """

    def prepare_value(self, value):
        if not isinstance(value, (list, tuple)):
            value = [value]
        out = []
        for item in value:
            for part in str(item).split(","):
                part = part.strip()
                if part:
                    out.append(part)
        return out

    def to_python(self, value):
        """Split the comma-joined values BEFORE the choices are checked.

        `to_python` runs before `validate`, so the split list is what
        the choice check sees -- "Signed,Active" becomes
        ["Signed", "Active"] instead of one invalid choice.
        """
        if isinstance(value, (list, tuple)):
            out = []
            for item in value:
                for part in str(item).split(","):
                    part = part.strip()
                    if part:
                        out.append(part)
            value = out
        return super().to_python(value)


class CommaMultipleChoiceFilter(django_filters.MultipleChoiceFilter):
    """`MultipleChoiceFilter` with the comma-aware field."""

    field_class = CommaMultipleChoiceField


class ContractFilter(django_filters.FilterSet):
    user = django_filters.CharFilter(method="filter_user")
    ship = django_filters.CharFilter(method="filter_ship")
    company = django_filters.CharFilter(method="filter_company_id")
    rank = django_filters.CharFilter(method="filter_rank_id")
    # Use MultipleChoiceFilter with explicit enum choices instead of
    # AllValuesMultipleFilter, which populated its choices from the DB
    # and rejected enum values that happened to have zero rows in prod
    # (e.g. ?status=Signed returned 400 instead of an empty list when
    # no Signed contracts existed). MultipleChoiceFilter also natively
    # handles repeated query params (?status=A&status=B) and returns
    # the union via MultipleChoiceField.
    status = CommaMultipleChoiceFilter(
        field_name="status",
        choices=Contract.CONTRACT_STATUS,
    )

    sign_on_from = django_filters.DateFilter(field_name="sign_on_date", lookup_expr="gte")
    sign_on_to = django_filters.DateFilter(field_name="sign_on_date", lookup_expr="lte")
    sign_off_from = django_filters.DateFilter(field_name="sign_off_date", lookup_expr="gte")
    sign_off_to = django_filters.DateFilter(field_name="sign_off_date", lookup_expr="lte")

    applicant_name = django_filters.CharFilter(field_name="user__first_name", lookup_expr="icontains")

    # ── the names the dashboard sends ─────────────────────────────────
    # The Contracts table sends `position`, `start_date_from`,
    # `start_date_to`, `expiry_status` and `search`; the API only knew
    # `rank`, `sign_on_from`, `sign_on_to` and nothing -- so those four
    # filter controls did nothing at all.  They are accepted here under
    # BOTH names so the dashboard works as designed.
    position = django_filters.CharFilter(method="filter_position")
    start_date_from = django_filters.DateFilter(field_name="sign_on_date", lookup_expr="gte")
    start_date_to = django_filters.DateFilter(field_name="sign_on_date", lookup_expr="lte")
    expiry_status = django_filters.CharFilter(method="filter_expiry_status")
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = Contract
        fields = ["user", "ship", "company", "rank", "status"]

    def _ids_for(self, param_name):
        """Pull the ids of a multi-value param, parsed as ints.

        Two forms are accepted:
          * repeated params    ?user=1&user=2
          * a comma-joined one ?user=1,2

        The dashboard sends the COMMA form (its multi-select joins the
        values with ",").  The comma form used to come back as an EMPTY
        LIST -- the ids were not digits, so the filter matched nothing.
        """
        raw = self.request.GET.getlist(param_name)
        if not raw:
            return None
        ids = []
        for value in raw:
            for part in str(value).split(","):
                part = part.strip()
                if part.isdigit():
                    ids.append(int(part))
        return ids

    def filter_user(self, queryset, name, value):
        ids = self._ids_for("user")
        if ids is None:
            return queryset
        if not ids:
            return queryset.none()
        return queryset.filter(user__id__in=ids)

    def filter_ship(self, queryset, name, value):
        ids = self._ids_for("ship")
        if ids is None:
            return queryset
        if not ids:
            return queryset.none()
        return queryset.filter(ship__id__in=ids)

    def filter_company_id(self, queryset, name, value):
        ids = self._ids_for("company")
        if ids is None:
            return queryset
        if not ids:
            return queryset.none()
        return queryset.filter(company__id__in=ids)

    def filter_rank_id(self, queryset, name, value):
        ids = self._ids_for("rank")
        if ids is None:
            return queryset
        if not ids:
            return queryset.none()
        return queryset.filter(rank__id__in=ids)

    def filter_position(self, queryset, name, value):
        """`position` is the dashboard's name for `rank` (the rank ids)."""
        ids = self._ids_for("position")
        if ids is None:
            return queryset
        if not ids:
            return queryset.none()
        return queryset.filter(rank__id__in=ids)

    def filter_expiry_status(self, queryset, name, value):
        """The dashboard's expiry buckets, with the same thresholds.

        The frontend computes them client-side (documentsApi.
        getExpiryCategory) with these exact boundaries, measured from
        the sign-off date:

          expired  sign_off_date < today
          critical today <= sign_off_date <= today + 14 days
          warning  +15 .. +30 days
          notice   +31 .. +90 days
          active   more than 90 days

        The dashboard sends the values in two spellings ("expired" in the
        filter dropdown, "Critical" in the stat pills), so they are
        matched case-insensitively.
        """
        from datetime import timedelta
        from django.utils import timezone

        raw = self.request.GET.getlist("expiry_status")
        buckets = set()
        for item in raw:
            for part in str(item).split(","):
                part = part.strip().lower()
                if part:
                    buckets.add(part)
        if not buckets:
            return queryset

        today = timezone.localdate()
        q = Q()
        for bucket in buckets:
            if bucket == "expired":
                q |= Q(sign_off_date__lt=today)
            elif bucket == "critical":
                q |= Q(sign_off_date__gte=today,
                       sign_off_date__lte=today + timedelta(days=14))
            elif bucket == "warning":
                q |= Q(sign_off_date__gte=today + timedelta(days=15),
                       sign_off_date__lte=today + timedelta(days=30))
            elif bucket == "notice":
                q |= Q(sign_off_date__gte=today + timedelta(days=31),
                       sign_off_date__lte=today + timedelta(days=90))
            elif bucket == "active":
                q |= Q(sign_off_date__gt=today + timedelta(days=90))
            # an unknown bucket is ignored (no error) -- the dashboard
            # only ever sends the five above.
        return queryset.filter(q).distinct()

    def filter_search(self, queryset, name, value):
        """Free text over the seafarer, the vessel and the principal."""
        terms = [t.strip() for t in str(value).split(",") if t.strip()]
        if not terms:
            return queryset
        q = Q()
        for term in terms:
            q |= (
                Q(user__first_name__icontains=term)
                | Q(user__middle_name__icontains=term)
                | Q(user__email__icontains=term)
                | Q(ship__ship_name__icontains=term)
                | Q(company__company_name__icontains=term)
            )
        return queryset.filter(q).distinct()
from rest_framework import serializers, validators
from django.contrib.auth.models import Permission, Group
import os
from .models import (
    Users, UserRank, Certificate, Rank, Contract, Reference, SeaService,
    Interview, CVSubmission, Document, UserLanguage, PersonalDocument,
    STAFF_ROLES, staff_role_approval_status
)
from companies.models import Company
from finance.models import FinanceRecord
from tickets_papers.models import Ticket, TravelingPaper
from ships.serializers import ShipSerializer
from .models import LanguageProficiency
from api.serializers import FlexibleDateField, FlexibleFileField
from .roles import ROLE_ALIASES, canonical_role
from .capabilities import validate_permissions
from .staff_credentials import (
    generate_staff_password,
    email_staff_credentials,
)


# ========================
# GOOGLE AUTH SERIALIZER
# ========================

class GoogleAuthSerializer(serializers.Serializer):
    """
    Accepts the Google ID token from the frontend (obtained after user
    clicks 'Sign in with Google'). The backend verifies it and issues
    our own JWT tokens.
    """
    id_token = serializers.CharField(required=True, help_text="Google ID token returned by the frontend Google Sign-In flow.")


class TicketSerializer(serializers.ModelSerializer):
    class Meta:
        model = Ticket
        fields = ["id", "ticket_number"]


class TravelingPaperSerializer(serializers.ModelSerializer):
    class Meta:
        model = TravelingPaper
        fields = ["id", "title"]


class RankSerializer(serializers.ModelSerializer):
    class Meta:
        model = Rank
        fields = ["id", "code", "name"]


class CertificateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Certificate
        fields = ["id", "code", "name"]


class UserRankSerializer(serializers.ModelSerializer):
    """Serializer for UserRank - includes the assigned_code"""
    rank = RankSerializer(read_only=True)
    rank_code = serializers.CharField(source='rank.code', read_only=True)
    rank_name = serializers.CharField(source='rank.name', read_only=True)

    class Meta:
        model = UserRank
        fields = ["id", "assigned_code", "rank_code", "rank_name", "rank"]


class ReferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Reference
        fields = '__all__'


class SeaServiceSerializer(serializers.ModelSerializer):
    signed_on = FlexibleDateField(required=False, allow_null=True)
    signed_off = FlexibleDateField(required=False, allow_null=True)
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = SeaService
        fields = '__all__'
        read_only_fields = ['user', 'download_url']

    def get_download_url(self, obj):
        if getattr(obj, 'file', None) and getattr(obj, 'user', None):
            path = f"/api/users/{obj.user.id}/download-sea-service/{obj.id}/"
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(path)
            return path
        return None

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        if instance.file and instance.user:
            ret['file'] = self.get_download_url(instance)
        return ret

    def validate(self, data):
        signed_on = data.get('signed_on', self.instance.signed_on if self.instance else None)
        signed_off = data.get('signed_off', self.instance.signed_off if self.instance else None)

        from datetime import date
        today = date.today()
        if signed_on and signed_on > today:
            raise serializers.ValidationError({"signed_on": ["Sign-on date cannot be in the future."]})

        if signed_on and signed_off and signed_off < signed_on:
            # Per project policy (2026-09-04): if a record is ALREADY
            # broken (signed_off < signed_on in the existing data —
            # typically historical / imported records), do NOT raise.
            # The viewset will silently skip the save on broken
            # records instead. We only raise when this is a fresh
            # attempt to write a broken record (no existing broken
            # instance behind it).
            instance_already_broken = bool(
                self.instance
                and self.instance.signed_on
                and self.instance.signed_off
                and self.instance.signed_off < self.instance.signed_on
            )
            if not instance_already_broken:
                raise serializers.ValidationError({"signed_off": ["Signed off date cannot be before signed on date."]})

        # NOTE: overlap detection used to live here, but it made
        # legitimate "I edited a date" updates impossible to save
        # when the new range touched a sibling record. The dedup
        # logic in SeaServiceViewSet.perform_update now handles
        # overlap resolution at the view layer (longer record
        # wins; the other one is dropped). This validate() only
        # checks per-row sanity (future dates, off-before-on).
        return data

    def _calculate_period(self, signed_on, signed_off):
        """Calculate the time period between signed_on and signed_off."""
        if not signed_on or not signed_off:
            return ''
        # Calculate years, months, days manually
        years = signed_off.year - signed_on.year
        months = signed_off.month - signed_on.month
        days = signed_off.day - signed_on.day
        if days < 0:
            months -= 1
            # Get days in previous month
            import calendar
            prev_month = signed_off.month - 1 or 12
            prev_year = signed_off.year if signed_off.month > 1 else signed_off.year - 1
            days += calendar.monthrange(prev_year, prev_month)[1]
        if months < 0:
            years -= 1
            months += 12
        parts = []
        if years:
            parts.append(f"{years}y")
        if months:
            parts.append(f"{months}m")
        if days:
            parts.append(f"{days}d")
        return ' '.join(parts) if parts else '0d'

    def create(self, validated_data):
        signed_on = validated_data.get('signed_on')
        signed_off = validated_data.get('signed_off')
        if signed_on and signed_off and not validated_data.get('period'):
            validated_data['period'] = self._calculate_period(signed_on, signed_off)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        signed_on = validated_data.get('signed_on', instance.signed_on)
        signed_off = validated_data.get('signed_off', instance.signed_off)
        if signed_on and signed_off:
            validated_data['period'] = self._calculate_period(signed_on, signed_off)
        return super().update(instance, validated_data)


class UserMeSerializer(serializers.ModelSerializer):
    cv_status = serializers.SerializerMethodField()
    # The extra permissions an Admin granted this account ON TOP of its
    # role (api/capabilities.py). Read-only here: only an Admin may
    # change them, and only through PATCH
    # /api/users/users/{id}/permissions/. The frontend reads this to
    # know what the signed-in account is actually allowed to do.
    granted_permissions = serializers.JSONField(read_only=True)

    class Meta:
        model = Users
        fields = [
            "id",
            "email",
            "first_name",
            "middle_name",
            "profile_image",
            "role",
            "cv_status",
            "granted_permissions",
        ]

    def get_cv_status(self, obj):
        """
        Logic:
        - active, not registered yet (no docs) = false
        - pending, black list = false
        """
        from api.models import Document
        docs = Document.objects.filter(user=obj)
        
        if not docs.exists():
            return False
            
        # Check for blacklist or pending across all user documents
        if docs.filter(status__in=['Blacklist', 'Pending']).exists():
            return False
            
        return True

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        # See UsersSerializer.to_representation for why we no longer
        # merge first_name + middle_name here. `full_name` is exposed
        # for callers that need the pre-merged value.
        return representation


# =====================
# COMPANY SERIALIZERS
# =====================

class CompanyListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for list views"""
    company_type = serializers.StringRelatedField()

    class Meta:
        model = Company
        fields = ['id', 'company_name', 'company_type', 'contact_email', 'open_positions', 'status']


class CompanySerializer(serializers.ModelSerializer):
    """Full serializer for detail views"""
    class Meta:
        model = Company
        fields = '__all__'


# =====================
# INTERVIEW SERIALIZERS
# =====================

class InterviewSerializer(serializers.ModelSerializer):
    candidate_name = serializers.CharField(source='candidate.first_name', read_only=True)
    candidate_email = serializers.CharField(source='candidate.email', read_only=True)
    company_name = serializers.CharField(source='company.company_name', read_only=True)
    position_name = serializers.CharField(source='position.name', read_only=True)

    class Meta:
        model = Interview
        fields = [
            'id', 'candidate', 'candidate_name', 'candidate_email',
            'company', 'company_name', 'position', 'position_name',
            'scheduled_date', 'scheduled_time', 'duration_minutes',
            'interview_type', 'location', 'meeting_link',
            'interviewer_name', 'interviewer_email',
            'status', 'result', 'notes', 'feedback',
            'created_by', 'created_at', 'updated_at'
        ]

    def to_internal_value(self, data):
        if 'position' in data:
            pos_val = data['position']
            if isinstance(pos_val, str) and not pos_val.isdigit():
                from api.models import Rank, RANKS
                rank = Rank.objects.filter(name__iexact=pos_val).first()
                if not rank:
                    code = None
                    for c, n in RANKS:
                        if n.lower() == pos_val.lower():
                            code = c
                            break
                    if not code:
                        import uuid
                        code = f"CUS-{str(uuid.uuid4())[:6].upper()}"
                    rank, _ = Rank.objects.get_or_create(code=code, defaults={'name': pos_val})
                    
                if hasattr(data, 'copy'):
                    data = data.copy()
                else:
                    data = dict(data)
                data['position'] = rank.id
        return super().to_internal_value(data)


class InterviewCalendarSerializer(serializers.ModelSerializer):
    """Lightweight serializer for calendar view"""
    candidate_name = serializers.SerializerMethodField()
    company_name = serializers.CharField(source='company.company_name', read_only=True)

    class Meta:
        model = Interview
        fields = [
            'id', 'candidate_name', 'company_name',
            'scheduled_date', 'scheduled_time', 'duration_minutes',
            'interview_type', 'status'
        ]

    def get_candidate_name(self, obj):
        # Use the canonical `full_name` property on the model so we
        # don't double-concatenate first_name + middle_name (which can
        # already contain a merged string from previous writes).
        return obj.candidate.full_name


# =====================
# FINANCE RECORD SERIALIZERS
# =====================

class FinanceRecordSerializer(serializers.ModelSerializer):
    user_name = serializers.SerializerMethodField()
    user_email = serializers.CharField(source='user.email', read_only=True)
    company_name = serializers.CharField(source='company.company_name', read_only=True)
    approved_by_name = serializers.CharField(source='approved_by.first_name', read_only=True)

    class Meta:
        model = FinanceRecord
        fields = [
            'id', 'user', 'user_name', 'user_email',
            'company', 'company_name', 'contract',
            'record_type', 'description', 'amount', 'currency',
            'start_date', 'end_date', 'payment_date',
            'status', 'approved_by', 'approved_by_name', 'approved_date',
            'notes', 'attachment', 'created_at', 'updated_at'
        ]

    def get_user_name(self, obj):
        return obj.user.full_name


# =====================
# CV SUBMISSION SERIALIZERS
# =====================

class CVSubmissionListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for list views — extended with all 17 UI columns"""
    user_name = serializers.SerializerMethodField()
    position_name = serializers.CharField(source='position.name', read_only=True)
    company_name = serializers.CharField(source='company.company_name', read_only=True)

    # Reviewed-by display fields (read-only)
    reviewed_by_name = serializers.CharField(source='reviewed_by.first_name', read_only=True, default=None)
    reviewed_by_last_name = serializers.CharField(source='reviewed_by.last_name', read_only=True, default=None)

    # The raw FK ids, under the same names the detail endpoint uses.
    # The list keeps ``company`` / ``position`` as the FK id and adds the
    # name next to it; the detail swaps them (name in ``company``, id in
    # ``company_id``).  Exposing the ids here too means a client can read
    # the same key whichever endpoint it used -- and the dashboard's
    # selects can be filled with the id they need.
    company_id = serializers.IntegerField(read_only=True)
    position_id = serializers.IntegerField(read_only=True)
    ship_id = serializers.IntegerField(read_only=True)
    reviewed_by_id = serializers.IntegerField(read_only=True)

    # CV-level fields (not user-level) — so the list shows what THIS application set
    # rather than the user's profile defaults
    salary = serializers.DecimalField(source='expected_salary', max_digits=10, decimal_places=2, read_only=True, default=None)
    available_date = serializers.DateField(source='availability_date', read_only=True, default=None)

    # Profile-derived fields (kept from user for display only)
    generated_id = serializers.SerializerMethodField()
    profile_image = serializers.ImageField(source='user.profile_image', read_only=True)
    coded_rank = serializers.SerializerMethodField()

    # Directly expose the rank_code and assigned_code for the specific position
    rank_code = serializers.CharField(source='position.code', read_only=True)
    assigned_code = serializers.SerializerMethodField()
    job_position_details = serializers.SerializerMethodField()

    class Meta:
        model = CVSubmission
        fields = [
            'id', 'user', 'user_name',
            'company', 'company_id', 'company_name',      # FK id, FK id, display name
            'position', 'position_id', 'position_name',    # FK id, FK id, display name
            'ship', 'ship_id',
            'experience_years', 'status', 'submitted_date',
            'generated_id', 'salary', 'available_date', 'profile_image', 'coded_rank',
            'rank_code', 'assigned_code',
            'job_position', 'job_position_details',
            # Fields previously missing in the list response (now exposed)
            'cover_letter',
            'reviewed_by', 'reviewed_by_id', 'reviewed_by_name', 'reviewed_by_last_name', 'reviewed_date',
            'notes', 'rating',
            'created_at', 'updated_at',
        ]

    def get_user_name(self, obj):
        return obj.user.full_name

    def get_job_position_details(self, obj):
        if not obj.job_position:
            return None
        pos = obj.job_position
        return {
            'id': pos.id,
            'job_position_name': pos.rank.name if pos.rank else None,
            'quantity': pos.quantity,
            'salary_min': str(pos.salary_min) if pos.salary_min else None,
            'salary_max': str(pos.salary_max) if pos.salary_max else None,
            'currency': pos.currency,
            'contract_duration_months': pos.contract_duration_months,
            'remarks': pos.remarks
        }

    def get_assigned_code(self, obj):
        if obj.position:
            user_rank = obj.user.user_ranks.filter(rank=obj.position).first()
            if user_rank:
                return user_rank.assigned_code
        return None

    def get_generated_id(self, obj):
        """
        Returns the user's generated_id (12-digit ID).
        This is only set after a Document is approved via
        POST /api/documents/{id}/set_status/ with status='Active'.
        Returns null if the user has not been approved yet.
        """
        return obj.user.generated_id

    def get_coded_rank(self, obj):
        """
        Returns the coded rank for this application.

        The rank shown is the rank of the application's POSITION, so the
        POSITION and RANK CODE columns always agree -- changing the
        position changes the code. See api/rank_sync.py.
        Each entry contains: assigned_code, rank_code, rank_name.
        """
        from .rank_sync import coded_entries
        return coded_entries(getattr(obj, 'user', None), getattr(obj, 'position', None))

    def to_representation(self, instance):
        # Fall back to the linked user's profile values when the CV
        # submission's own columns (expected_salary / availability_date)
        # are NULL. The source= mappings have already populated
        # ret['salary'] from expected_salary and ret['available_date']
        # from availability_date, so we only fill in the user-level
        # value when those came out as None.
        ret = super().to_representation(instance)
        if ret.get('salary') is None and instance.user:
            ret['salary'] = instance.user.salary
        if ret.get('available_date') is None and instance.user:
            ret['available_date'] = instance.user.available_date
        return ret


class CVSubmissionSerializer(serializers.ModelSerializer):
    user_first_name = serializers.CharField(write_only=True, required=False)
    user_middle_name = serializers.CharField(write_only=True, required=False)
    # Declared as plain write_only fields (no source='user.*') to avoid DRF putting
    # them inside validated_data['user'] as a Users instance, which breaks .pop()
    user_email = serializers.EmailField(write_only=True, required=False)
    # Used together with user_email to auto-create a Users row when the
    # Admin posts a CVSubmission for a seafarer that isn't in the
    # system yet. The auto-create flow sets the new user's password
    # to this phone number (phone-as-password fallback) and the
    # welcome email is dispatched with a magic link so the seafarer
    # can set a custom password.
    user_phone = serializers.CharField(write_only=True, required=False, allow_blank=True)
    company_name_input = serializers.CharField(write_only=True, required=False)
    position_name_input = serializers.CharField(write_only=True, required=False)
    ship_name_input = serializers.CharField(write_only=True, required=False)
    reviewed_by_name = serializers.CharField(write_only=True, required=False)
    salary = serializers.CharField(write_only=True, required=False, allow_null=True, allow_blank=True)

    # Read-only display fields (computed)
    user_name = serializers.SerializerMethodField()
    position_name = serializers.CharField(source='position.name', read_only=True)
    company_name = serializers.CharField(source='company.company_name', read_only=True)
    ship_name = serializers.CharField(source='ship.ship_name', read_only=True)
    reviewed_by_name_display = serializers.CharField(source='reviewed_by.first_name', read_only=True)
    # Read-only from the linked user (for output only; input handled by write_only fields above)
    user_email_display = serializers.EmailField(source='user.email', read_only=True)
    salary_display = serializers.CharField(source='user.salary', read_only=True)
    profile_image = serializers.ImageField(source='user.profile_image', read_only=True)
    generated_id = serializers.SerializerMethodField()
    coded_rank = serializers.SerializerMethodField()
    coded_rank_input = serializers.ListField(write_only=True, required=False)
    
    rank_code = serializers.CharField(source='position.code', read_only=True)
    assigned_code = serializers.SerializerMethodField()

    # Update assigned_code on specific existing UserRank records without replacing them all.
    # Each item: { "user_rank_id": <int>, "assigned_code": "<string>" }
    assigned_code_updates = serializers.ListField(
        child=serializers.DictField(),
        write_only=True,
        required=False,
        help_text="List of {user_rank_id, assigned_code} to update individual rank codes."
    )

    # Certificates — read display + write input
    certificates = serializers.SerializerMethodField()
    certificate_ids = serializers.PrimaryKeyRelatedField(
        queryset=Certificate.objects.all(),
        many=True,
        write_only=True,
        required=False,
        help_text="List of Certificate IDs to assign/replace on the linked user."
    )

    # All user travel documents / official docs — read display, with separate write fields per section
    user_documents = serializers.SerializerMethodField()

    # Write fields for each document section (all write_only, all optional)
    # Passport
    passport_update = serializers.DictField(write_only=True, required=False,
        help_text="{passport_no, issue_date, expiry_date, issued_by, place_of_issue}")
    # Seaman Book
    seaman_book_update = serializers.DictField(write_only=True, required=False,
        help_text="{seaman_book_no, issue_date, expiry_date, issued_by, place_of_issue}")
    # Other / Second Seaman Book
    other_seaman_book_update = serializers.DictField(write_only=True, required=False,
        help_text="{seaman_book_no, issue_date, expiry_date, issued_by, place_of_issue}")
    # COC
    coc_update = serializers.DictField(write_only=True, required=False,
        help_text="{certificate_name, certificate_number, issue_date, expiry_date, issued_by, issued_at}")
    # GOC
    goc_update = serializers.DictField(write_only=True, required=False,
        help_text="{certificate_number, issue_date, expiry_date, issued_by, issued_at}")
    # Licenses — list; each item may include id (update), or omit id (create), or _delete=true (delete)
    licenses_update = serializers.ListField(
        child=serializers.DictField(), write_only=True, required=False,
        help_text="List of license objects. Include id to update, omit id to create, set _delete=true to remove."
    )

    # Flexible date fields — accept YYYY-MM-DD, DD-MM-YYYY, MM/DD/YYYY, etc.
    availability_date = FlexibleDateField(required=False, allow_null=True)
    submitted_date = FlexibleDateField(required=False, allow_null=True)
    reviewed_date = FlexibleDateField(required=False, allow_null=True)
    available_date = FlexibleDateField(write_only=True, required=False, allow_null=True)
    
    job_position_details = serializers.SerializerMethodField()
    seafarer_application = serializers.SerializerMethodField()
    company_details = serializers.SerializerMethodField()
    ship_details = serializers.SerializerMethodField()

    class Meta:
        model = CVSubmission
        fields = [
            'id', 'user', 'user_name', 'user_first_name', 'user_middle_name',
            'user_email', 'user_phone', 'user_email_display', 'profile_image',
            # The four FK-as-string fields below (position, company, ship,
            # reviewed_by) are populated in to_representation() — see the
            # comment there. The *_id siblings preserve the original FK
            # int for any client that still needs it for PATCH/DELETE.
            'company', 'company_id', 'company_name', 'company_name_input',
            'ship', 'ship_id', 'ship_name', 'ship_details', 'ship_name_input',
            'position', 'position_id', 'position_name', 'position_name_input',
            'cv_file', 'cover_letter', 'experience_years',
            'expected_salary', 'availability_date',
            'status', 'submitted_date',
            'reviewed_by', 'reviewed_by_id', 'reviewed_by_name', 'reviewed_by_name_display', 'reviewed_date',
            'notes', 'rating', 'created_at', 'updated_at',
            'generated_id', 'salary', 'salary_display', 'available_date', 'coded_rank', 'coded_rank_input',
            'rank_code', 'assigned_code',
            'assigned_code_updates',
            'certificates', 'certificate_ids',
            'user_documents',
            'passport_update', 'seaman_book_update', 'other_seaman_book_update',
            'coc_update', 'goc_update', 'licenses_update',
            'job_position', 'job_position_details',
            'seafarer_application',
            'company_details',
        ]
        extra_kwargs = {
            'user': {'required': False},
            'submitted_date': {'required': False},
            'created_at': {'required': False},
            'updated_at': {'required': False},
        }

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        # Fall back from the CV's own columns to the linked user's
        # profile values when the CV didn't fill them. The source=
        # mapping has already populated ret['salary'] from
        # instance.expected_salary and ret['available_date'] from
        # instance.availability_date, so we only override when those
        # are None.
        if ret.get('salary') is None and instance.user:
            ret['salary'] = instance.user.salary
        if ret.get('available_date') is None and instance.user:
            ret['available_date'] = instance.user.available_date
        if instance.cv_file:
            path = f"/api/cv-submissions/{instance.id}/download-cv/"
            request = self.context.get('request')
            if request:
                ret['cv_file'] = request.build_absolute_uri(path)
            else:
                ret['cv_file'] = path

        # Replace FK-id fields with the linked row's display name so
        # the frontend can render dropdowns / labels directly. The
        # original FK id is preserved in a sibling ``*_id`` field for
        # any client that still needs it (e.g. for PATCH/DELETE).
        #
        # The previous shape was:
        #   "position": 7,         "position_name": "Master"
        # The new shape is:
        #   "position": "Master",   "position_id": 7
        #
        # All four FK fields below follow the same pattern. ``None``
        # stays ``None`` (no linked row → no name to render).
        if instance.position_id:
            ret['position'] = instance.position.name
            ret['position_id'] = instance.position_id
        else:
            ret['position'] = None
            ret['position_id'] = None
        if instance.company_id:
            ret['company'] = instance.company.company_name
            ret['company_id'] = instance.company_id
        else:
            ret['company'] = None
            ret['company_id'] = None
        if instance.ship_id:
            ret['ship'] = instance.ship.ship_name
            ret['ship_id'] = instance.ship_id
        else:
            ret['ship'] = None
            ret['ship_id'] = None
        if instance.reviewed_by_id:
            ret['reviewed_by'] = instance.reviewed_by.full_name
            ret['reviewed_by_id'] = instance.reviewed_by_id
        else:
            ret['reviewed_by'] = None
            ret['reviewed_by_id'] = None

        return ret

    def to_internal_value(self, data):
        # Allow the FK fields to be passed as a string (name) or an ID
        # in either the FK field or its sibling *_id field. Strings
        # are looked up by name; numerics (or digit-only strings) are
        # treated as the FK id.
        if hasattr(data, 'copy'):
            data = data.copy()
        else:
            data = dict(data)

        # An empty string means "the admin did not choose this" -- the
        # dashboard's forms send "" for every untouched select. It must
        # NEVER reach a "contains" lookup: "" is a substring of every
        # name, so the fallback below matched EVERY row and .first()
        # returned an arbitrary one -- which is how a CV submission ended
        # up attached to the first Principal in the list ("3 SEAS
        # SHIPPING") with no error anywhere.
        #
        # A blank value is dropped here, so the field keeps its current
        # value instead of being pointed at an arbitrary row.
        #
        # The Principal (company) is the one exception: on an UPDATE a
        # blank IS the clear the admin asked for. The "Principal
        # Placement" modal always sends the current Principal -- its name
        # from the detail payload, its id from the list row -- unless the
        # admin pressed "Clear selection", which sends "". The Select
        # never blanks a value it cannot match (it falls back to the raw
        # value), so a blank that arrives on an update can only mean
        # "cleared".
        #
        # On a CREATE a blank still means "not chosen" -- there is
        # nothing to clear -- and both paths end at None.
        _principal_keys = [k for k in ('company', 'company_id') if k in data]
        _principal_cleared = bool(_principal_keys) and all(
            isinstance(data.get(k), str) and not data[k].strip()
            for k in _principal_keys
        )

        for _blankable in (
            'position', 'position_id',
            'company', 'company_id',
            'ship', 'ship_id',
            'reviewed_by', 'reviewed_by_id',
        ):
            _value = data.get(_blankable)
            if isinstance(_value, str) and not _value.strip():
                data.pop(_blankable, None)

        if _principal_cleared and self.instance is not None:
            # An explicit clear: the Principal is detached and nothing
            # else on the submission changes. An explicit null still
            # clears the same way.
            data['company'] = None

        # ---- position (Rank) ----
        pos_val = data.get('position')
        pos_id_val = data.get('position_id')
        if pos_val is not None or pos_id_val is not None:
            source = pos_id_val if pos_id_val is not None else pos_val
            from api.models import Rank, RANKS
            if isinstance(source, str) and not source.isdigit():
                rank = Rank.objects.filter(name__iexact=source).first()
                if not rank:
                    rank = Rank.objects.filter(name__icontains=source).first()
                if not rank:
                    code = None
                    pos_lower = source.lower().strip()
                    for c, n in RANKS:
                        if n.lower().strip() == pos_lower:
                            code = c
                            break
                    if not code:
                        for c, n in RANKS:
                            if pos_lower in n.lower() or n.lower() in pos_lower:
                                code = c
                                break
                    if not code:
                        import uuid
                        code = f"CUS-{str(uuid.uuid4())[:6].upper()}"
                    rank_name = source
                    for c, n in RANKS:
                        if c == code:
                            rank_name = n
                            break
                    rank, _ = Rank.objects.get_or_create(
                        code=code, defaults={'name': rank_name}
                    )
                data['position'] = rank.id
                data.pop('position_id', None)

        # ---- company (Company) ----
        company_val = data.get('company')
        company_id_val = data.get('company_id')
        if company_val is not None or company_id_val is not None:
            source = company_id_val if company_id_val is not None else company_val
            from companies.models import Company
            if isinstance(source, str) and not source.isdigit():
                company = Company.objects.filter(company_name__iexact=source).first()
                if not company:
                    company = Company.objects.filter(company_name__icontains=source).first()
                if not company:
                    raise serializers.ValidationError(
                        {"company": f"No company found matching {source!r}. "
                                   f"Create the company first via /api/companies/."}
                    )
                data['company'] = company.id
                data.pop('company_id', None)

        # ---- ship (Ship) ----
        ship_val = data.get('ship')
        ship_id_val = data.get('ship_id')
        if ship_val is not None or ship_id_val is not None:
            source = ship_id_val if ship_id_val is not None else ship_val
            from ships.models import Ship
            if isinstance(source, str) and not source.isdigit():
                ship = Ship.objects.filter(ship_name__iexact=source).first()
                if not ship:
                    ship = Ship.objects.filter(ship_name__icontains=source).first()
                if not ship:
                    raise serializers.ValidationError(
                        {"ship": f"No ship found matching {source!r}. "
                                 f"Create the ship first via /api/ships/."}
                    )
                data['ship'] = ship.id
                data.pop('ship_id', None)

        # ---- reviewed_by (Users) ----
        rb_val = data.get('reviewed_by')
        rb_id_val = data.get('reviewed_by_id')
        if rb_val is not None or rb_id_val is not None:
            source = rb_id_val if rb_id_val is not None else rb_val
            from api.models import Users
            if isinstance(source, str) and not source.isdigit():
                # Look up by email first, then by full_name / first_name.
                user = Users.objects.filter(email__iexact=source).first()
                if not user:
                    user = Users.objects.filter(
                        first_name__iexact=source
                    ).first()
                if not user:
                    user = Users.objects.filter(
                        first_name__icontains=source
                    ).first()
                if not user:
                    raise serializers.ValidationError(
                        {"reviewed_by": f"No user found matching {source!r}."}
                    )
                data['reviewed_by'] = user.id
                data.pop('reviewed_by_id', None)

        # Auto-fill company and position if job_position is provided
        if 'job_position' in data and data['job_position']:
            from companies.models import JobOrderPosition
            try:
                job_pos = JobOrderPosition.objects.get(id=data['job_position'])

                if 'company' not in data and job_pos.job_order and job_pos.job_order.company:
                    data['company'] = job_pos.job_order.company.id
                if 'position' not in data and job_pos.rank:
                    data['position'] = job_pos.rank.id
            except JobOrderPosition.DoesNotExist:
                pass

        return super().to_internal_value(data)

    def create(self, validated_data):
        custom_fields = [
            'user_first_name', 'user_middle_name', 'user_email', 'company_name_input',
            'position_name_input', 'ship_name_input', 'reviewed_by_name', 'salary', 'available_date', 'coded_rank_input',
            'assigned_code_updates', 'certificate_ids', 'passport_update',
            'seaman_book_update', 'other_seaman_book_update', 'coc_update',
            'goc_update', 'licenses_update'
        ]
        custom_data = {}
        for field in custom_fields:
            if field in validated_data:
                custom_data[field] = validated_data.pop(field)

        instance = super().create(validated_data)
        
        # Keep the rank code in step with the position: the person must
        # hold an assignment for the rank of THIS application, otherwise
        # the RANK CODE column would keep showing the code of some other
        # rank. An assignment that already exists is reused, so no second
        # code is issued. See api/rank_sync.py.
        if instance.position:
            from .rank_sync import ensure_assignment
            ensure_assignment(instance.user, instance.position)

        if custom_data:
            self.update(instance, custom_data)
            
        return instance

    def update(self, instance, validated_data):
        # Pop writable-only fields that don't map directly to model fields.
        # NOTE: these are declared as plain write_only fields (no source='user.*')
        # so DRF puts them as flat top-level keys in validated_data — safe to pop directly.
        user_first_name = validated_data.pop('user_first_name', None)
        user_middle_name = validated_data.pop('user_middle_name', None)
        user_email = validated_data.pop('user_email', None)
        company_name_input = validated_data.pop('company_name_input', None)
        position_name_input = validated_data.pop('position_name_input', None)
        ship_name_input = validated_data.pop('ship_name_input', None)
        reviewed_by_name = validated_data.pop('reviewed_by_name', None)
        salary = validated_data.pop('salary', None)
        available_date = validated_data.pop('available_date', None)
        coded_rank_input = validated_data.pop('coded_rank_input', None)
        assigned_code_updates = validated_data.pop('assigned_code_updates', None)
        certificate_ids = validated_data.pop('certificate_ids', None)
        passport_update = validated_data.pop('passport_update', None)
        seaman_book_update = validated_data.pop('seaman_book_update', None)
        other_seaman_book_update = validated_data.pop('other_seaman_book_update', None)
        coc_update = validated_data.pop('coc_update', None)
        goc_update = validated_data.pop('goc_update', None)
        licenses_update = validated_data.pop('licenses_update', None)

        # Propagate changes to the User model.
        #
        # NOTE: for the string fields (user_first_name, user_middle_name,
        # user_email) we use a truthy check, NOT `is not None`. These
        # write-only CharField/EmailField are `required=False`, so when
        # the placement form (which only knows the user's first_name from
        # the dropdown) sends `user_middle_name=""`, DRF puts "" (not
        # None) into validated_data. An `is not None` check would treat
        # that as "user provided a value" and overwrite the real
        # middle_name with "" — that's the bug that was stripping a
        # seafarer's full name to just the first name after every
        # Principal Placement save.
        #
        # Numeric/date fields keep `is not None` (0 / a real date
        # would be falsy and we don't want to drop them).
        user = instance.user
        if user_first_name:
            user.first_name = user_first_name
        if user_middle_name:
            user.middle_name = user_middle_name
        if user_email:
            user.email = user_email
        if salary is not None:
            user.salary = salary
            # Also propagate to CVSubmission.expected_salary — the API contract
            # for the list view exposes this as `salary` (DecimalField, source
            # 'expected_salary'). Without this, PATCHing the detail endpoint
            # with `{"salary": "700"}` only updates Users.salary (visible as
            # `salary_display`) and leaves expected_salary untouched, so the
            # Crew Management "SALARY" column reads stale data.
            try:
                instance.expected_salary = float(salary)
            except (TypeError, ValueError):
                # Non-numeric input (e.g. "USD 700" or "1,000"): leave
                # expected_salary as-is so the explicit Decimal field isn't
                # corrupted by a malformed value.
                pass
        if available_date is not None:
            user.available_date = available_date
        if (user_first_name or user_middle_name or user_email
                or salary is not None or available_date is not None):
            user.save()

        # Propagate company name to the Company model
        #
        # A BLANK name is never written: the dashboard's forms send "" for
        # every select the admin did not touch, and renaming a Principal to
        # "" would wipe the name of EVERY application attached to it.
        # An empty string means "not chosen" -- the Principal keeps its
        # current value (or is cleared with an explicit null, see
        # docs/clearing-a-principal.md).
        if company_name_input and instance.company:
            instance.company.company_name = company_name_input
            instance.company.save()

        # Propagate position name to the Rank model (same rule: no blanks)
        if position_name_input and instance.position:
            instance.position.name = position_name_input
            instance.position.save()

        # Handle ship_name_input
        if ship_name_input is not None:
            from ships.models import Ship
            from rest_framework.exceptions import ValidationError
            try:
                ship_obj = Ship.objects.get(ship_name__iexact=ship_name_input)
                instance.ship = ship_obj
                # Persist ship plus any expected_salary that was just assigned above
                # so a PATCH that includes both fields doesn't lose the salary
                # because of the narrow update_fields= list.
                if salary is not None:
                    instance.save(update_fields=['ship', 'expected_salary'])
                else:
                    instance.save(update_fields=['ship'])
            except Ship.DoesNotExist:
                raise ValidationError({'ship_name_input': f"Ship with name '{ship_name_input}' not found."})

        # Propagate reviewed_by_name to the reviewed_by User
        # (a blank name must not wipe the reviewer's first name)
        if reviewed_by_name and instance.reviewed_by:
            instance.reviewed_by.first_name = reviewed_by_name
            instance.reviewed_by.save()

        # Handle coded_rank input — sync UserRank entries
        if coded_rank_input is not None:
            # Delete existing ranks
            from api.models import UserRank
            instance.user.user_ranks.all().delete()
            for entry in coded_rank_input:
                from api.models import Rank
                rank_code = entry.get('rank_code') or entry.get('assigned_code', '').split('.')[0]
                rank_name = entry.get('rank_name', '')
                assigned_code = entry.get('assigned_code', '') or ''
                # Try to find existing rank, else create
                rank, _ = Rank.objects.get_or_create(
                    code=rank_code,
                    defaults={'name': rank_name}
                )
                # A code identifies ONE person. When the code the client
                # sends is already held by somebody else it is ignored and
                # the model issues a fresh, unique one -- otherwise the
                # same code would end up on two rows.
                if assigned_code and UserRank.objects.filter(
                    assigned_code=assigned_code
                ).exists():
                    assigned_code = ''
                UserRank.objects.create(
                    user=instance.user,
                    rank=rank,
                    assigned_code=assigned_code
                )

        # Handle certificate_ids — replace all user certificates
        if certificate_ids is not None:
            instance.user.certificates.set(certificate_ids)

        # Handle assigned_code_updates — patch assigned_code on specific UserRank records
        if assigned_code_updates is not None:
            from api.models import UserRank
            for entry in assigned_code_updates:
                ur_id = entry.get('user_rank_id')
                new_code = entry.get('assigned_code')
                if ur_id is not None and new_code is not None:
                    # Only apply a code nobody else holds.
                    taken = UserRank.objects.filter(
                        assigned_code=new_code
                    ).exclude(id=ur_id).exists()
                    if taken:
                        continue
                    UserRank.objects.filter(
                        id=ur_id,
                        user=instance.user
                    ).update(assigned_code=new_code)

        # Helper: parse date strings flexibly
        def _parse_date(value):
            if not value:
                return None
            from datetime import date
            import datetime
            if isinstance(value, (date, datetime.datetime)):
                return value if isinstance(value, date) else value.date()
            for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%m/%d/%Y', '%d/%m/%Y'):
                try:
                    return datetime.datetime.strptime(str(value), fmt).date()
                except ValueError:
                    continue
            return None

        # Handle passport_update — update passport fields on user
        if passport_update is not None:
            user = instance.user
            if 'passport_no' in passport_update:
                user.passport_no = passport_update['passport_no']
            if 'issue_date' in passport_update:
                user.passport_issue_date = _parse_date(passport_update['issue_date'])
            if 'expiry_date' in passport_update:
                user.passport_expiry_date = _parse_date(passport_update['expiry_date'])
            if 'issued_by' in passport_update:
                user.passport_issued_by = passport_update['issued_by']
            if 'place_of_issue' in passport_update:
                user.passport_place_of_issue = passport_update['place_of_issue']
            user.save()

        # Handle seaman_book_update
        if seaman_book_update is not None:
            user = instance.user
            if 'seaman_book_no' in seaman_book_update:
                user.seaman_book_no = seaman_book_update['seaman_book_no']
            if 'issue_date' in seaman_book_update:
                user.seaman_book_issue_date = _parse_date(seaman_book_update['issue_date'])
            if 'expiry_date' in seaman_book_update:
                user.seaman_book_expiry_date = _parse_date(seaman_book_update['expiry_date'])
            if 'issued_by' in seaman_book_update:
                user.seaman_book_issued_by = seaman_book_update['issued_by']
            if 'place_of_issue' in seaman_book_update:
                user.seaman_book_place_of_issue = seaman_book_update['place_of_issue']
            user.save()

        # Handle other_seaman_book_update
        if other_seaman_book_update is not None:
            user = instance.user
            if 'seaman_book_no' in other_seaman_book_update:
                user.other_seaman_book_no = other_seaman_book_update['seaman_book_no']
            if 'issue_date' in other_seaman_book_update:
                user.other_seaman_book_issue_date = _parse_date(other_seaman_book_update['issue_date'])
            if 'expiry_date' in other_seaman_book_update:
                user.other_seaman_book_expiry_date = _parse_date(other_seaman_book_update['expiry_date'])
            if 'issued_by' in other_seaman_book_update:
                user.other_seaman_book_issued_by = other_seaman_book_update['issued_by']
            if 'place_of_issue' in other_seaman_book_update:
                user.other_seaman_book_place_of_issue = other_seaman_book_update['place_of_issue']
            user.save()

        # Handle coc_update
        if coc_update is not None:
            user = instance.user
            if 'certificate_name' in coc_update:
                user.coc_certificate_name = coc_update['certificate_name']
            if 'certificate_number' in coc_update:
                user.coc_certificate_number = coc_update['certificate_number']
            if 'issue_date' in coc_update:
                user.coc_issue_date = _parse_date(coc_update['issue_date'])
            if 'expiry_date' in coc_update:
                user.coc_expiry_date = _parse_date(coc_update['expiry_date'])
            if 'issued_by' in coc_update:
                user.coc_issued_by = coc_update['issued_by']
            if 'issued_at' in coc_update:
                user.coc_issued_at = coc_update['issued_at']
            user.save()

        # Handle goc_update
        if goc_update is not None:
            user = instance.user
            if 'certificate_number' in goc_update:
                user.goc_certificate_number = goc_update['certificate_number']
            if 'issue_date' in goc_update:
                user.goc_issue_date = _parse_date(goc_update['issue_date'])
            if 'expiry_date' in goc_update:
                user.goc_expiry_date = _parse_date(goc_update['expiry_date'])
            if 'issued_by' in goc_update:
                user.goc_issued_by = goc_update['issued_by']
            if 'issued_at' in goc_update:
                user.goc_issued_at = goc_update['issued_at']
            user.save()

        # Handle licenses_update — create / update / delete UserLicense records
        if licenses_update is not None:
            from licenses.models import UserLicense
            for entry in licenses_update:
                lic_id = entry.get('id')
                delete_flag = entry.get('_delete', False)
                if lic_id and delete_flag:
                    UserLicense.objects.filter(id=lic_id, user=instance.user).delete()
                    continue
                fields_map = {
                    'document_name': entry.get('document_name'),
                    'document_number': entry.get('document_number', ''),
                    'country_of_issue': entry.get('country_of_issue', ''),
                    'issue_date': _parse_date(entry.get('issue_date')),
                    'expiration_date': _parse_date(entry.get('expiration_date')),
                }
                # Remove None values so we don't overwrite with None unintentionally
                fields_map = {k: v for k, v in fields_map.items() if v is not None}
                if lic_id:
                    UserLicense.objects.filter(id=lic_id, user=instance.user).update(**fields_map)
                else:
                    UserLicense.objects.create(user=instance.user, **fields_map)

        instance = super().update(instance, validated_data)

        # Keep the rank code in step with the position: the person must
        # hold an assignment for the rank of THIS application, otherwise
        # the RANK CODE column would keep showing the code of some other
        # rank. An assignment that already exists is reused, so no second
        # code is issued. See api/rank_sync.py.
        if instance.position:
            from .rank_sync import ensure_assignment
            ensure_assignment(instance.user, instance.position)

        return instance

    def validate_position(self, value):
        """Allow empty string to be treated as None"""
        if value == '':
            return None
        return value

    def validate_job_position(self, value):
        if value is not None:
            if value.quantity <= 0:
                raise serializers.ValidationError("This Job Order Position has 0 openings. You cannot assign any applicants to it.")
            
            # Count existing active/pending contracts for this job position
            from api.models import Contract
            qs = Contract.objects.filter(
                job_position=value,
                status__in=['Pending', 'Signed', 'Pending Signature', 'Active']
            )
            assigned_count = qs.count()
            if assigned_count >= value.quantity:
                raise serializers.ValidationError(
                    f"This Job Order Position is already fully assigned ({assigned_count}/{value.quantity} filled). You cannot assign any more applicants."
                )
        return value

    def get_user_name(self, obj):
        return obj.user.full_name

    def get_generated_id(self, obj):
        """
        Returns the user's generated_id (12-digit ID).
        This is only set after a Document is approved via
        POST /api/documents/{id}/set_status/ with status='Active'.
        Returns null if the user has not been approved yet.
        """
        return obj.user.generated_id

    def get_assigned_code(self, obj):
        if obj.position:
            user_rank = obj.user.user_ranks.filter(rank=obj.position).first()
            if user_rank:
                return user_rank.assigned_code
        return None

    def get_user_documents(self, obj):
        """
        Returns all official/travel documents linked to the user, grouped by type.
        File attachments include a `download_url` pointing to:
          GET /api/cv-submissions/{cv_id}/download-document/?type=<doc_type>
        """
        user = obj.user
        request = self.context.get('request')
        cv_id = obj.id

        def build_download_url(doc_type, doc_id=None):
            url = f"/api/cv-submissions/{cv_id}/download-document/?type={doc_type}"
            if doc_id:
                url += f"&doc_id={doc_id}"
            return url

        def file_url(field, download_path=None):
            if not field:
                return None
            if download_path:
                if request:
                    return request.build_absolute_uri(download_path)
                return download_path
            if request:
                return request.build_absolute_uri(field.url)
            return field.url

        # Licenses (from licenses app)
        from licenses.models import UserLicense
        licenses_qs = UserLicense.objects.filter(user=user)
        licenses_data = [
            {
                'id': lic.id,
                'document_name': lic.document_name,
                'document_number': lic.document_number,
                'country_of_issue': lic.country_of_issue,
                'issue_date': str(lic.issue_date) if lic.issue_date else None,
                'expiration_date': str(lic.expiration_date) if lic.expiration_date else None,
                'file_url': file_url(lic.document_file, download_path=build_download_url('license', lic.id)) if lic.document_file else None,
                'download_url': build_download_url('license', lic.id) if lic.document_file else None,
            }
            for lic in licenses_qs
        ]

        # Sea Services
        sea_services_qs = user.sea_services.all()
        from api.models import Rank
        from core.models import VesselType, Flag
        ranks_dict = {str(r.id): r.name for r in Rank.objects.all()}
        vessels_dict = {str(v.id): v.name for v in VesselType.objects.all()}
        flags_dict = {str(f.id): f.name for f in Flag.objects.all()}

        sea_services_data = [
            {
                'id': ss.id,
                'vessel_name': ss.vessel_name,
                'rank': ranks_dict.get(str(ss.rank), ss.rank) if ss.rank else '',
                'vessel_type': vessels_dict.get(str(ss.vessel_type), ss.vessel_type) if getattr(ss, 'vessel_type', None) else '',
                'flag': flags_dict.get(str(ss.flag), ss.flag) if getattr(ss, 'flag', None) else '',
                'signed_on': str(ss.signed_on) if ss.signed_on else None,
                'signed_off': str(ss.signed_off) if ss.signed_off else None,
                'file_url': file_url(ss.file, download_path=build_download_url('sea_service', ss.id)) if ss.file else None,
                'download_url': build_download_url('sea_service', ss.id) if ss.file else None,
            }
            for ss in sea_services_qs
        ]

        # Marine Courses — same field shape as seafarer_application
        # `8_marine_courses` (api/seafarer_application_serializers.py)
        # so the frontend doesn't have to merge two different
        # representations of the same Course rows. We expose BOTH
        # `course_number` (the model field name) and `number` (the
        # legacy key the seafarer-application path uses, and the
        # frontend CVSubmissionViewModal reads).
        from courses.models import Course
        courses_qs = Course.objects.filter(user=user).order_by('-id')
        courses_data = [
            {
                'id': c.id,
                'course_name': c.course_name,
                # canonical model field
                'course_number': c.course_number,
                # legacy alias used by the seafarer-application path
                'number': c.course_number,
                'issue_date': str(c.issue_date) if c.issue_date else None,
                'expiry_date': str(c.expiry_date) if c.expiry_date else None,
                'issued_by': c.issued_by,
                'issued_at': c.issued_at,
                'country_of_issue': c.country_of_issue,
                'file_url': file_url(c.document, download_path=build_download_url('course', c.id)) if c.document else None,
                'download_url': build_download_url('course', c.id) if c.document else None,
            }
            for c in courses_qs
        ]

        # Medical / Vaccinations
        from vaccinations.models import Vaccination
        vaccinations_qs = Vaccination.objects.filter(user=user)
        vaccinations_data = [
            {
                'id': v.id,
                'vaccine_name': v.name,
                'issue_date': str(v.issue_date) if v.issue_date else None,
                'expiry_date': str(v.expiry_date) if v.expiry_date else None,
                'first_dose_date': str(v.first_date) if v.first_date else None,
                'second_dose_date': str(v.last_date) if v.last_date else None,
                'remarks': v.remarks,
                'file_url': file_url(v.document, download_path=build_download_url('vaccination', v.id)) if v.document else None,
                'download_url': build_download_url('vaccination', v.id) if v.document else None,
            }
            for v in vaccinations_qs
        ]

        # Personal Documents (Visas / other IDs)
        from api.models import PersonalDocument
        personal_docs_qs = PersonalDocument.objects.filter(user=user)
        personal_docs_data = [
            {
                'id': pd.id,
                'document_type': pd.document_type,
                'document_number': pd.document_number,
                'issuing_country': pd.issuing_country,
                'issue_date': str(pd.issue_date) if pd.issue_date else None,
                'expiry_date': str(pd.expiry_date) if pd.expiry_date else None,
                'file_url': file_url(pd.file, download_path=build_download_url('personal_document', pd.id)) if pd.file else None,
                'download_url': build_download_url('personal_document', pd.id) if pd.file else None,
            }
            for pd in personal_docs_qs
        ]

        # Find specific records for singleton attachments
        coc_lic = licenses_qs.filter(document_name__icontains='coc').first()
        goc_lic = licenses_qs.filter(document_name__icontains='goc').first()
        med_cert = vaccinations_qs.filter(name="Medical Certificate For Seafarers").first()
        passport_doc = personal_docs_qs.filter(document_type__iexact='Passport').first()
        seaman_book_doc = personal_docs_qs.filter(document_type__iexact="Seaman's Book").first()
        other_seaman_book_doc = personal_docs_qs.filter(document_type__icontains="Seaman's Book").exclude(id=getattr(seaman_book_doc, 'id', None)).first()

        passport_file = user.passport_attachment if user.passport_attachment else getattr(passport_doc, 'file', None)
        passport_download_url = build_download_url('passport') if user.passport_attachment else (build_download_url('personal_document', passport_doc.id) if passport_doc and passport_doc.file else None)

        seaman_book_file = user.seaman_book_attachment if user.seaman_book_attachment else getattr(seaman_book_doc, 'file', None)
        seaman_book_download_url = build_download_url('seaman_book') if user.seaman_book_attachment else (build_download_url('personal_document', seaman_book_doc.id) if seaman_book_doc and seaman_book_doc.file else None)

        other_seaman_book_file = user.other_seaman_book_attachment if user.other_seaman_book_attachment else getattr(other_seaman_book_doc, 'file', None)
        other_seaman_book_download_url = build_download_url('other_seaman_book') if user.other_seaman_book_attachment else (build_download_url('personal_document', other_seaman_book_doc.id) if other_seaman_book_doc and other_seaman_book_doc.file else None)

        return {
            'passport': {
                'passport_no': user.passport_no,
                'issue_date': str(user.passport_issue_date) if user.passport_issue_date else None,
                'expiry_date': str(user.passport_expiry_date) if user.passport_expiry_date else None,
                'issued_by': user.passport_issued_by,
                'place_of_issue': user.passport_place_of_issue,
                'file_url': file_url(passport_file, download_path=passport_download_url) if passport_file else None,
                'download_url': passport_download_url,
            },
            'seaman_book': {
                'seaman_book_no': user.seaman_book_no,
                'issue_date': str(user.seaman_book_issue_date) if user.seaman_book_issue_date else None,
                'expiry_date': str(user.seaman_book_expiry_date) if user.seaman_book_expiry_date else None,
                'issued_by': user.seaman_book_issued_by,
                'place_of_issue': user.seaman_book_place_of_issue,
                'file_url': file_url(seaman_book_file, download_path=seaman_book_download_url) if seaman_book_file else None,
                'download_url': seaman_book_download_url,
            },
            'other_seaman_book': {
                'seaman_book_no': user.other_seaman_book_no,
                'issue_date': str(user.other_seaman_book_issue_date) if user.other_seaman_book_issue_date else None,
                'expiry_date': str(user.other_seaman_book_expiry_date) if user.other_seaman_book_expiry_date else None,
                'issued_by': user.other_seaman_book_issued_by,
                'place_of_issue': user.other_seaman_book_place_of_issue,
                'file_url': file_url(other_seaman_book_file, download_path=other_seaman_book_download_url) if other_seaman_book_file else None,
                'download_url': other_seaman_book_download_url,
            },
            'coc': {
                'certificate_name': user.coc_certificate_name,
                'certificate_number': user.coc_certificate_number,
                'issue_date': str(user.coc_issue_date) if user.coc_issue_date else None,
                'expiry_date': str(user.coc_expiry_date) if user.coc_expiry_date else None,
                'issued_by': user.coc_issued_by,
                'issued_at': user.coc_issued_at,
                'file_url': file_url(coc_lic.document_file, download_path=build_download_url('coc')) if coc_lic and coc_lic.document_file else None,
                'download_url': build_download_url('coc') if coc_lic and coc_lic.document_file else None,
            },
            'goc': {
                'certificate_number': user.goc_certificate_number,
                'issue_date': str(user.goc_issue_date) if user.goc_issue_date else None,
                'expiry_date': str(user.goc_expiry_date) if user.goc_expiry_date else None,
                'issued_by': user.goc_issued_by,
                'issued_at': user.goc_issued_at,
                'file_url': file_url(goc_lic.document_file, download_path=build_download_url('goc')) if goc_lic and goc_lic.document_file else None,
                'download_url': build_download_url('goc') if goc_lic and goc_lic.document_file else None,
            },
            'health_certificate': {
                'flag_state': user.health_flag_state,
                'number': user.health_number,
                'issue_date': str(user.health_issue_date) if user.health_issue_date else None,
                'expiry_date': str(user.health_expiry_date) if user.health_expiry_date else None,
                'issued_by': user.health_issued_by,
                'issued_at': user.health_issued_at,
                'international_medical_number': user.international_medical_number,
                'international_medical_issue_date': str(user.international_medical_issue_date) if user.international_medical_issue_date else None,
                'international_medical_expiry_date': str(user.international_medical_expiry_date) if user.international_medical_expiry_date else None,
                'file_url': file_url(med_cert.document, download_path=build_download_url('health_certificate')) if med_cert and med_cert.document else None,
                'download_url': build_download_url('health_certificate') if med_cert and med_cert.document else None,
                'records': vaccinations_data,
            },
            'licenses': licenses_data,
            'sea_service': sea_services_data,
            'marine_courses': courses_data,
            'personal_documents': personal_docs_data,
        }

    def get_certificates(self, obj):
        """
        Returns all certificates assigned to the linked user.
        Each entry contains: id, code, name.
        """
        return CertificateSerializer(
            obj.user.certificates.all(),
            many=True
        ).data

    def get_coded_rank(self, obj):
        """
        Returns the coded rank for this application.

        The rank shown is the rank of the application's POSITION, so the
        POSITION and RANK CODE columns always agree -- changing the
        position changes the code. See api/rank_sync.py.
        Each entry contains: assigned_code, rank_code, rank_name.
        """
        from .rank_sync import coded_entries
        return coded_entries(getattr(obj, 'user', None), getattr(obj, 'position', None))

    def get_job_position_details(self, obj):
        if not obj.job_position:
            return None
        pos = obj.job_position
        return {
            'id': pos.id,
            'job_position_name': pos.rank.name if pos.rank else None,
            'quantity': pos.quantity,
            'salary_min': str(pos.salary_min) if pos.salary_min else None,
            'salary_max': str(pos.salary_max) if pos.salary_max else None,
            'currency': pos.currency,
            'contract_duration_months': pos.contract_duration_months,
            'remarks': pos.remarks
        }

    def get_seafarer_application(self, obj):
        """Return the full nested seafarer profile for the user linked to this CV submission."""
        if not obj.user:
            return None
        from .seafarer_application_serializers import SeafarerApplicationSerializer
        return SeafarerApplicationSerializer(obj.user, context={'exclude_headers': True}).data

    def get_company_details(self, obj):
        """Return nested company info or null if no company assigned."""
        if not obj.company:
            return None
        company = obj.company
        return {
            'id': company.id,
            'company_name': company.company_name,
            'company_type_name': str(company.company_type) if company.company_type else None,
            'company_flag_name': str(company.company_flag) if company.company_flag else None,
            'contact_person': getattr(company, 'contact_person', None),
            'contact_email': getattr(company, 'contact_email', None),
            'status': getattr(company, 'status', None),
        }

    def get_ship_details(self, obj):
        """Return nested ship info or null if no ship assigned."""
        if not obj.ship:
            return None
        ship = obj.ship
        ship_type = getattr(ship, 'ship_type', None)
        flag = getattr(ship, 'flag', None)
        return {
            'id': ship.id,
            'ship_name': ship.ship_name,
            'imo_number': getattr(ship, 'imo_number', None),
            'ship_type': str(ship_type) if ship_type else None,
            'flag': str(flag) if flag else None,
            'status': getattr(ship, 'status', None),
        }


# =====================
# CONTRACT SERIALIZERS
# =====================

class ContractListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for list views"""
    user_name = serializers.SerializerMethodField()
    ship_name = serializers.CharField(source='ship.ship_name', read_only=True)
    company_name = serializers.CharField(source='company.company_name', read_only=True)
    rank_name = serializers.CharField(source='rank.name', read_only=True)

    class Meta:
        model = Contract
        fields = [
            'id', 'user', 'user_name', 'ship_name', 'company_name',
            'rank_name', 'sign_on_date', 'sign_off_date',
            'duration', 'repatriation_terms', 'leave_pay_terms', 'status'
        ]

    def get_user_name(self, obj):
        return obj.user.full_name


class ContractSerializer(serializers.ModelSerializer):
    # Read-only nested fields
    user_name = serializers.SerializerMethodField()
    user_email = serializers.CharField(source='user.email', read_only=True)
    company_name = serializers.CharField(source='company.company_name', read_only=True)
    rank_name = serializers.CharField(source='rank.name', read_only=True)
    
    # Extra fields
    generated_id = serializers.CharField(source='user.generated_id', read_only=True)
    assigned_code = serializers.SerializerMethodField()

    # Generate Contract from CV Submission
    cv_submission_id = serializers.IntegerField(write_only=True, required=False)
    cv_submission = serializers.IntegerField(write_only=True, required=False)
    
    # Custom ship processing
    ship_name = serializers.CharField(required=False)
    
    applicant_name = serializers.CharField(
        write_only=True, required=False,
        help_text="Optional: the full name of the targeted applicant. If provided alongside cv_submission, the backend validates it matches the CV's owner."
    )

    # Added detail fields (read-only)
    certificates = serializers.SerializerMethodField()
    coded_rank = serializers.SerializerMethodField()
    user_documents = serializers.SerializerMethodField()
    job_position_details = serializers.SerializerMethodField()
    ship_details = serializers.SerializerMethodField()
    company_details = serializers.SerializerMethodField()
    admin_attachments = serializers.SerializerMethodField()

    # Seafarer Application Integration (Capabilities)
    seafarer_application = serializers.SerializerMethodField()
    document_info = serializers.JSONField(required=False, write_only=True)
    application_header = serializers.JSONField(required=False, write_only=True)
    personal_details = serializers.JSONField(required=False, write_only=True)
    education = serializers.JSONField(required=False, write_only=True)
    contact_details = serializers.JSONField(required=False, write_only=True)
    travel_documents = serializers.JSONField(required=False, write_only=True)
    professional_qualification = serializers.JSONField(required=False, write_only=True)
    next_of_kin = serializers.JSONField(required=False, write_only=True)
    health_certificates = serializers.JSONField(required=False, write_only=True)
    marine_courses = serializers.JSONField(required=False, write_only=True)
    sea_service_details = serializers.JSONField(required=False, write_only=True)
    references = serializers.JSONField(required=False, write_only=True)
    declaration = serializers.JSONField(required=False, write_only=True)
    for_office_use_only = serializers.JSONField(required=False, write_only=True)

    def get_admin_attachments(self, obj):
        """
        Return admin-uploaded attachments that belong to this contract.

        These are `Document` rows linked via `Document.contract` (the new FK
        added in migration 0068). They were previously stored under
        `/api/documents/?user=<applicant>` from the admin attachments UI;
        we now surface them directly on the contract detail so the UI
        can call a single endpoint per contract.
        """
        # DocumentSerializer is defined later in this same module. The
        # method body only runs at request time (after the module is fully
        # loaded), so referencing the name directly is safe and avoids
        # the awkward self-import.
        return DocumentSerializer(
            obj.admin_attachments.all(), many=True, context=self.context
        ).data

    class Meta:
        model = Contract
        fields = [
            'id', 'cv_submission_id', 'cv_submission',
            'user', 'user_name', 'user_email', 'generated_id',
            'applicant_name',
            'ship', 'ship_name', 'ship_details',
            'company', 'company_name', 'company_details',
            'rank', 'rank_name', 'assigned_code', 'job_position',
            'sign_on_date', 'sign_off_date', 'duration',
            'salary', 'currency', 'status',
            'repatriation_terms', 'leave_pay_terms',
            'signed_file', 'signed_at',
            'certificates', 'coded_rank', 'user_documents', 'job_position_details',
            'admin_attachments',
            'seafarer_application', 'document_info', 'application_header', 'personal_details',
            'education', 'contact_details', 'travel_documents', 'professional_qualification',
            'next_of_kin', 'health_certificates', 'marine_courses', 'sea_service_details',
            'references', 'declaration', 'for_office_use_only',
            'created_at', 'updated_at'
        ]
        extra_kwargs = {
            'user': {'required': False},
            'rank': {'required': False},
            'ship': {'required': False},
        }

    def validate(self, data):
        """
        Check for logical date discrepancies.
        """
        sign_on = data.get('sign_on_date')
        sign_off = data.get('sign_off_date')

        if sign_on and sign_off and sign_off < sign_on:
            raise serializers.ValidationError({
                "sign_off_date": "Sign-off date cannot be before the sign-on date."
            })
            
        return data

    def validate_job_position(self, value):
        if value is not None:
            if value.quantity <= 0:
                raise serializers.ValidationError("This Job Order Position has 0 openings. You cannot assign any applicants to it.")
            
            # Count existing active/pending contracts for this job position
            from api.models import Contract
            exclude_id = self.instance.id if (hasattr(self, 'instance') and self.instance) else None
            qs = Contract.objects.filter(
                job_position=value,
                status__in=['Pending', 'Signed', 'Pending Signature', 'Active']
            )
            if exclude_id:
                qs = qs.exclude(id=exclude_id)
            
            assigned_count = qs.count()
            if assigned_count >= value.quantity:
                raise serializers.ValidationError(
                    f"This Job Order Position is already fully assigned ({assigned_count}/{value.quantity} filled). You cannot assign any more applicants."
                )
        return value

    def validate_overlap(self, user, sign_on_date, sign_off_date, job_position=None, instance_id=None):
        """
        Ensures the seafarer doesn't have another Active/Signed/Pending contract 
        during the same time period.
        """
        if not user or not sign_on_date:
            return

        from datetime import timedelta
        from rest_framework.exceptions import ValidationError
        
        new_start = sign_on_date
        new_end = sign_off_date
        
        if not new_end and job_position:
            duration_months = job_position.contract_duration_months or 6
            new_end = new_start + timedelta(days=30 * duration_months)
        
        # Find existing active/pending contracts for this user
        existing_contracts = Contract.objects.filter(
            user=user, 
            status__in=['Pending', 'Pending Signature', 'Signed', 'Active']
        )
        if instance_id:
            existing_contracts = existing_contracts.exclude(id=instance_id)
            
        for ec in existing_contracts:
            ec_start = ec.sign_on_date
            ec_end = ec.sign_off_date
            
            # If existing contract has no sign_off_date, estimate it for the check
            if not ec_end:
                if ec.job_position:
                    ec_duration = ec.job_position.contract_duration_months or 6
                    ec_end = ec_start + timedelta(days=30 * ec_duration)
                else:
                    ec_end = ec_start + timedelta(days=180) # Default 6 months
            
            # Overlap check logic
            is_overlap = False
            if new_end:
                # If we have both start and end for new contract
                if new_start <= ec_end and new_end >= ec_start:
                    is_overlap = True
            else:
                # If we only have start for new contract, check if it falls within existing contract
                if ec_start <= new_start <= ec_end:
                    is_overlap = True

            if is_overlap:
                raise ValidationError({
                    'error': f"Applicant {user.first_name} is already assigned to a ship during this period (From {ec_start} to {ec_end}). Overlapping Contract ID: {ec.id}"
                })

    @staticmethod
    def parse_salary_value(salary_str):
        if not salary_str:
            return None
        import re
        match = re.match(r'^([\d\.,]+)', str(salary_str).strip())
        if match:
            val = match.group(1).replace(',', '')
            try:
                return float(val)
            except ValueError:
                pass
        return None

    @staticmethod
    def parse_salary_currency(salary_str):
        if not salary_str:
            return None
        salary_str = str(salary_str).strip().upper()
        for currency in ['USD', 'EUR', 'GBP', 'EGP']:
            if currency in salary_str:
                return currency
        return None

    def create(self, validated_data):
        # Extract Seafarer Application fields
        seafarer_fields = [
            'document_info', 'application_header', 'personal_details', 
            'education', 'contact_details', 'travel_documents', 
            'professional_qualification', 'next_of_kin', 'health_certificates', 
            'marine_courses', 'sea_service_details', 'references', 
            'declaration', 'for_office_use_only'
        ]
        seafarer_data = {}
        for f in seafarer_fields:
            if f in validated_data:
                seafarer_data[f] = validated_data.pop(f)

        cv_sub_id = validated_data.pop('cv_submission_id', None) or validated_data.pop('cv_submission', None)
        ship_name_val = validated_data.pop('ship_name', None)
        applicant_name = validated_data.pop('applicant_name', None)

        if ship_name_val:
            from ships.models import Ship
            from rest_framework.exceptions import ValidationError
            try:
                ship_obj = Ship.objects.get(ship_name__iexact=ship_name_val)
                validated_data['ship'] = ship_obj
            except Ship.DoesNotExist:
                raise ValidationError({'ship_name': f"Ship with name '{ship_name_val}' not found."})

        if cv_sub_id:
            from api.models import CVSubmission
            from rest_framework.exceptions import ValidationError
            try:
                cv_sub = CVSubmission.objects.get(id=cv_sub_id)

                # Validate applicant_name matches the CV owner if provided
                if applicant_name:
                    user = cv_sub.user
                    full_name = f"{user.first_name} {user.middle_name}".strip() if user.middle_name else user.first_name
                    if applicant_name.strip().lower() not in [full_name.lower(), user.first_name.lower()]:
                        from rest_framework.exceptions import ValidationError
                        raise ValidationError({
                            'applicant_name': f"Name '{applicant_name}' does not match the applicant on CV #{cv_sub_id} ('{full_name}'). Please verify you have the right CV."
                        })

                if not cv_sub.position:
                    # Fallback: if the CV submission has no position/rank
                    # but the caller supplied a job_position (either in
                    # the payload or on the CV itself), use the rank
                    # from that job_position. The frontend Contract
                    # Setup form always picks a JobOrderPosition, so
                    # this lets the form work without first having to
                    # PATCH the CV to set its position field.
                    fallback_jp = (
                        validated_data.get('job_position')
                        or cv_sub.job_position
                    )
                    if fallback_jp:
                        # 1) job_position.rank (the normal path)
                        jp_rank = getattr(fallback_jp, 'rank', None)
                        if jp_rank:
                            validated_data['rank'] = jp_rank
                        # 2) if job_position has no rank, the form
                        #    often knows the rank via the JobOrder's
                        #    vessel_type or the dropdown label — but
                        #    the most reliable thing is to fall back
                        #    to the user's own `application_for_position`
                        #    on the Seafarer profile (what they applied
                        #    for). This is the rank they self-declared.
                        elif (cv_sub.user
                              and getattr(cv_sub.user, 'application_for_position', None)):
                            from api.models import Rank
                            rank_obj = Rank.objects.filter(
                                name=cv_sub.user.application_for_position
                            ).first()
                            if rank_obj:
                                validated_data['rank'] = rank_obj
                            else:
                                raise ValidationError({'error': 'This CV Submission has no assigned position/rank. Cannot generate a contract.'})
                        else:
                            raise ValidationError({'error': 'This CV Submission has no assigned position/rank. Cannot generate a contract.'})
                    else:
                        raise ValidationError({'error': 'This CV Submission has no assigned position/rank. Cannot generate a contract.'})
                else:
                    validated_data['rank'] = cv_sub.position

                if not cv_sub.company:
                    # Same fallback pattern as the rank check above.
                    # If the CV has no company, derive one from the
                    # job_position (it always has job_order.company).
                    # The Contract Setup form picks a JobOrderPosition
                    # whose JobOrder is owned by a Principal, so the
                    # company is always available via that path.
                    fallback_company = None
                    jp_for_company = (
                        validated_data.get('job_position')
                        or cv_sub.job_position
                    )
                    if jp_for_company and getattr(jp_for_company, 'job_order', None):
                        fallback_company = jp_for_company.job_order.company
                    if not fallback_company:
                        raise ValidationError({'error': 'This CV Submission has no linked company. Cannot generate a contract.'})
                    validated_data['company'] = fallback_company
                else:
                    validated_data['company'] = cv_sub.company

                validated_data['user'] = cv_sub.user

                if cv_sub.job_position:
                    validated_data['job_position'] = cv_sub.job_position

                # Auto-fill salary from CV submission expected salary (user.salary) or fallback to job_position.salary_max
                if 'salary' not in validated_data or validated_data['salary'] is None:
                    user_sal = None
                    if cv_sub.user and cv_sub.user.salary:
                        user_sal = self.parse_salary_value(cv_sub.user.salary)

                    if user_sal is not None:
                        validated_data['salary'] = user_sal
                    elif cv_sub.job_position and cv_sub.job_position.salary_max:
                        validated_data['salary'] = cv_sub.job_position.salary_max

                # Auto-fill currency from CV submission expected salary currency or fallback to job_position.currency
                if 'currency' not in validated_data or validated_data['currency'] is None:
                    user_currency = None
                    if cv_sub.user and cv_sub.user.salary:
                        user_currency = self.parse_salary_currency(cv_sub.user.salary)
                    
                    if user_currency:
                        validated_data['currency'] = user_currency
                    elif cv_sub.job_position and cv_sub.job_position.currency:
                        validated_data['currency'] = cv_sub.job_position.currency

                # IMPORTANT: Also update the ship on the CV submission itself so it shows up in CV endpoints
                if 'ship' in validated_data and validated_data['ship']:
                    cv_sub.ship = validated_data['ship']
                    cv_sub.save(update_fields=['ship'])

            except CVSubmission.DoesNotExist:
                raise ValidationError({'error': f'CV Submission with id {cv_sub_id} not found.'})
        
        # --- Overlap Validation ---
        new_status = validated_data.get('status', 'Pending')
        if new_status in ['Pending', 'Pending Signature', 'Signed', 'Active']:
            self.validate_overlap(
                user=validated_data.get('user'),
                sign_on_date=validated_data.get('sign_on_date'),
                sign_off_date=validated_data.get('sign_off_date'),
                job_position=validated_data.get('job_position')
            )
        # --------------------------
        
        contract = super().create(validated_data)

        # JobOrderPosition.quantity is the originally-requested total and
        # is NOT decremented on Contract.create. `remaining_slots` is a
        # computed field (quantity - filled_slots) so the dashboard's
        # Required/Signed/Remaining columns stay correct without any
        # client-side re-derivation. See qty-display-patch in
        # companies/serializers.py for the read side.

        # Also decrease the company's overall open_positions
        if contract.company:
            contract.company.open_positions = max(0, contract.company.open_positions - 1)
            contract.company.save(update_fields=['open_positions'])

        # Add user to ship's crew
        if contract.ship and contract.user:
            contract.ship.crew.add(contract.user)

        # Reconcile the parent JobOrder's status with the truth: when
        # every position under it is filled it becomes "Full Filled",
        # and when a slot opens up again it goes back to "Open".
        # See JobOrder.refresh_status_from_fill().
        if contract.job_position and contract.job_position.job_order:
            contract.job_position.job_order.refresh_status_from_fill()

        # Apply Seafarer Application updates to the linked user
        if seafarer_data and contract.user:
            from .seafarer_application_serializers import SeafarerApplicationSerializer
            SeafarerApplicationSerializer().update(contract.user, seafarer_data)

        return contract

    def to_representation(self, instance):
        repr = super().to_representation(instance)
        repr['ship_name'] = instance.ship.ship_name if instance.ship else None
        
        # Ensure salary is equal to user expected salary (from CV submission/user profile) if contract salary is null
        if (repr.get('salary') is None or repr.get('salary') == '') and instance.user:
            user_sal = self.parse_salary_value(instance.user.salary)
            if user_sal is not None:
                repr['salary'] = f"{user_sal:.2f}"
                
        return repr

    def update(self, instance, validated_data):
        # Extract Seafarer Application fields
        seafarer_fields = [
            'document_info', 'application_header', 'personal_details', 
            'education', 'contact_details', 'travel_documents', 
            'professional_qualification', 'next_of_kin', 'health_certificates', 
            'marine_courses', 'sea_service_details', 'references', 
            'declaration', 'for_office_use_only'
        ]
        seafarer_data = {}
        for f in seafarer_fields:
            if f in validated_data:
                seafarer_data[f] = validated_data.pop(f)

        validated_data.pop('applicant_name', None)

        # --- Overlap Validation ---
        # Validate if dates, user, or status are changing, AND the status is active/pending
        new_status = validated_data.get('status', instance.status)
        if new_status in ['Pending', 'Pending Signature', 'Signed', 'Active']:
            if any(f in validated_data for f in ['sign_on_date', 'sign_off_date', 'user', 'status']):
                self.validate_overlap(
                    user=validated_data.get('user', instance.user),
                    sign_on_date=validated_data.get('sign_on_date', instance.sign_on_date),
                    sign_off_date=validated_data.get('sign_off_date', instance.sign_off_date),
                    job_position=validated_data.get('job_position', instance.job_position),
                    instance_id=instance.id
                )
        # --------------------------

        old_ship = instance.ship
        old_user = instance.user
        old_job_position = instance.job_position

        contract = super().update(instance, validated_data)

        # Sync crew list if ship or user changed
        if contract.ship != old_ship or contract.user != old_user:
            if old_ship and old_user:
                old_ship.crew.remove(old_user)
            if contract.ship and contract.user:
                contract.ship.crew.add(contract.user)

        # A contract that changes its status changes how full its
        # position is (Signed -> Cancelled frees the slot, Cancelled ->
        # Signed takes one), so the parent Job Order's status has to be
        # reconciled again -- for the order it left and the one it moved
        # to. See JobOrder.refresh_status_from_fill().
        touched_orders = []
        for pos in (old_job_position, contract.job_position):
            if pos is None:
                continue
            jo = pos.job_order
            if jo is not None and not any(j.id == jo.id for j in touched_orders):
                touched_orders.append(jo)
        for jo in touched_orders:
            jo.refresh_status_from_fill()

        # Apply Seafarer Application updates to the linked user
        if seafarer_data and contract.user:
            from .seafarer_application_serializers import SeafarerApplicationSerializer
            SeafarerApplicationSerializer().update(contract.user, seafarer_data)

        return contract

    def get_seafarer_application(self, obj):
        if not obj.user: return None
        from .seafarer_application_serializers import SeafarerApplicationSerializer
        return SeafarerApplicationSerializer(obj.user).data

    def get_user_name(self, obj):
        if not obj.user: return ""
        return obj.user.full_name

    def get_assigned_code(self, obj):
        if not obj.user or not obj.rank:
            return None
        # Use first() to safely handle cases where the user does not have this rank assigned
        user_rank = obj.user.user_ranks.filter(rank=obj.rank).first()
        return user_rank.assigned_code if user_rank else None

    def get_certificates(self, obj):
        if not obj.user: return []
        return CertificateSerializer(obj.user.certificates.all(), many=True).data

    def get_coded_rank(self, obj):
        """
        Returns the coded rank of this contract.

        The rank shown is the rank of the contract itself, so the contract's
        position and its code always agree. See api/rank_sync.py.
        """
        if not obj.user:
            return []
        from .rank_sync import coded_entries
        return coded_entries(obj.user, getattr(obj, 'rank', None))

    def get_user_documents(self, obj):
        if not obj.user: return {}
        user = obj.user
        request = self.context.get('request')

        def file_url(field, download_path=None):
            if not field:
                return None
            if download_path:
                if request:
                    return request.build_absolute_uri(download_path)
                return download_path
            if request:
                return request.build_absolute_uri(field.url)
            return field.url

        # Licenses (from licenses app)
        from licenses.models import UserLicense
        licenses_qs = UserLicense.objects.filter(user=user)
        licenses_data = [
            {
                'id': lic.id,
                'document_name': lic.document_name,
                'document_number': lic.document_number,
                'country_of_issue': lic.country_of_issue,
                'issue_date': str(lic.issue_date) if lic.issue_date else None,
                'expiration_date': str(lic.expiration_date) if lic.expiration_date else None,
                'file_url': file_url(lic.document_file, download_path=f"/api/users/{user.id}/download-license/{lic.id}/") if lic.document_file else None,
                'download_url': f"/api/users/{user.id}/download-license/{lic.id}/" if lic.document_file else None,
            }
            for lic in licenses_qs
        ]

        # Sea Services
        sea_services_qs = user.sea_services.all()
        from api.models import Rank
        from core.models import VesselType, Flag
        ranks_dict = {str(r.id): r.name for r in Rank.objects.all()}
        vessels_dict = {str(v.id): v.name for v in VesselType.objects.all()}
        flags_dict = {str(f.id): f.name for f in Flag.objects.all()}

        sea_services_data = [
            {
                'id': ss.id,
                'vessel_name': ss.vessel_name,
                'rank': ranks_dict.get(str(ss.rank), ss.rank) if ss.rank else '',
                'vessel_type': vessels_dict.get(str(ss.vessel_type), ss.vessel_type) if getattr(ss, 'vessel_type', None) else '',
                'flag': flags_dict.get(str(ss.flag), ss.flag) if getattr(ss, 'flag', None) else '',
                'signed_on': str(ss.signed_on) if ss.signed_on else None,
                'signed_off': str(ss.signed_off) if ss.signed_off else None,
                'file_url': file_url(ss.file, download_path=f"/api/users/{user.id}/download-sea-service/{ss.id}/") if ss.file else None,
                'download_url': f"/api/users/{user.id}/download-sea-service/{ss.id}/" if ss.file else None,
            }
            for ss in sea_services_qs
        ]

        # Marine Courses
        from courses.models import Course
        courses_qs = Course.objects.filter(user=user)
        courses_data = [
            {
                'id': c.id,
                'course_name': c.course_name,
                'issue_date': str(c.issue_date) if c.issue_date else None,
                'expiry_date': str(c.expiry_date) if c.expiry_date else None,
                'file_url': file_url(c.document, download_path=f"/api/users/{user.id}/download-course/{c.id}/") if c.document else None,
                'download_url': f"/api/users/{user.id}/download-course/{c.id}/" if c.document else None,
            }
            for c in courses_qs
        ]

        # Medical / Vaccinations
        from vaccinations.models import Vaccination
        vaccinations_qs = Vaccination.objects.filter(user=user)
        vaccinations_data = [
            {
                'id': v.id,
                'vaccine_name': v.name,
                'issue_date': str(v.issue_date) if v.issue_date else None,
                'expiry_date': str(v.expiry_date) if v.expiry_date else None,
                'first_dose_date': str(v.first_date) if v.first_date else None,
                'second_dose_date': str(v.last_date) if v.last_date else None,
                'remarks': v.remarks,
                'file_url': file_url(v.document, download_path=f"/api/users/{user.id}/download-vaccination/{v.id}/") if v.document else None,
                'download_url': f"/api/users/{user.id}/download-vaccination/{v.id}/" if v.document else None,
            }
            for v in vaccinations_qs
        ]

        # Personal Documents (Visas / other IDs)
        from api.models import PersonalDocument
        personal_docs_qs = PersonalDocument.objects.filter(user=user)
        personal_docs_data = [
            {
                'id': pd.id,
                'document_type': pd.document_type,
                'document_number': pd.document_number,
                'issuing_country': pd.issuing_country,
                'issue_date': str(pd.issue_date) if pd.issue_date else None,
                'expiry_date': str(pd.expiry_date) if pd.expiry_date else None,
                'file_url': file_url(pd.file, download_path=f"/api/users/{user.id}/download-personal-document/{pd.id}/") if pd.file else None,
                'download_url': f"/api/users/{user.id}/download-personal-document/{pd.id}/" if pd.file else None,
            }
            for pd in personal_docs_qs
        ]

        # Find specific records for singleton attachments
        coc_lic = licenses_qs.filter(document_name__icontains='coc').first()
        goc_lic = licenses_qs.filter(document_name__icontains='goc').first()
        med_cert = vaccinations_qs.filter(name="Medical Certificate For Seafarers").first()

        return {
            'passport': {
                'passport_no': user.passport_no,
                'issue_date': str(user.passport_issue_date) if user.passport_issue_date else None,
                'expiry_date': str(user.passport_expiry_date) if user.passport_expiry_date else None,
                'issued_by': user.passport_issued_by,
                'place_of_issue': user.passport_place_of_issue,
                'file_url': file_url(user.passport_attachment, download_path=f"/api/users/{user.id}/download-passport/") if user.passport_attachment else None,
                'download_url': f"/api/users/{user.id}/download-passport/" if user.passport_attachment else None,
            },
            'seaman_book': {
                'seaman_book_no': user.seaman_book_no,
                'issue_date': str(user.seaman_book_issue_date) if user.seaman_book_issue_date else None,
                'expiry_date': str(user.seaman_book_expiry_date) if user.seaman_book_expiry_date else None,
                'issued_by': user.seaman_book_issued_by,
                'place_of_issue': user.seaman_book_place_of_issue,
                'file_url': file_url(user.seaman_book_attachment, download_path=f"/api/users/{user.id}/download-seaman-book/") if user.seaman_book_attachment else None,
                'download_url': f"/api/users/{user.id}/download-seaman-book/" if user.seaman_book_attachment else None,
            },
            'other_seaman_book': {
                'seaman_book_no': user.other_seaman_book_no,
                'issue_date': str(user.other_seaman_book_issue_date) if user.other_seaman_book_issue_date else None,
                'expiry_date': str(user.other_seaman_book_expiry_date) if user.other_seaman_book_expiry_date else None,
                'issued_by': user.other_seaman_book_issued_by,
                'place_of_issue': user.other_seaman_book_place_of_issue,
                'file_url': file_url(user.other_seaman_book_attachment, download_path=f"/api/users/{user.id}/download-other-seaman-book/") if user.other_seaman_book_attachment else None,
                'download_url': f"/api/users/{user.id}/download-other-seaman-book/" if user.other_seaman_book_attachment else None,
            },
            'coc': {
                'certificate_name': user.coc_certificate_name,
                'certificate_number': user.coc_certificate_number,
                'issue_date': str(user.coc_issue_date) if user.coc_issue_date else None,
                'expiry_date': str(user.coc_expiry_date) if user.coc_expiry_date else None,
                'issued_by': user.coc_issued_by,
                'issued_at': user.coc_issued_at,
                'file_url': file_url(coc_lic.document_file, download_path=f"/api/users/{user.id}/download-document/?type=coc") if coc_lic and coc_lic.document_file else None,
                'download_url': f"/api/users/{user.id}/download-document/?type=coc" if coc_lic and coc_lic.document_file else None,
            },
            'goc': {
                'certificate_number': user.goc_certificate_number,
                'issue_date': str(user.goc_issue_date) if user.goc_issue_date else None,
                'expiry_date': str(user.goc_expiry_date) if user.goc_expiry_date else None,
                'issued_by': user.goc_issued_by,
                'issued_at': user.goc_issued_at,
                'file_url': file_url(goc_lic.document_file, download_path=f"/api/users/{user.id}/download-document/?type=goc") if goc_lic and goc_lic.document_file else None,
                'download_url': f"/api/users/{user.id}/download-document/?type=goc" if goc_lic and goc_lic.document_file else None,
            },
            'health_certificate': {
                'flag_state': user.health_flag_state,
                'number': user.health_number,
                'issue_date': str(user.health_issue_date) if user.health_issue_date else None,
                'expiry_date': str(user.health_expiry_date) if user.health_expiry_date else None,
                'issued_by': user.health_issued_by,
                'issued_at': user.health_issued_at,
                'international_medical_number': user.international_medical_number,
                'international_medical_issue_date': str(user.international_medical_issue_date) if user.international_medical_issue_date else None,
                'international_medical_expiry_date': str(user.international_medical_expiry_date) if user.international_medical_expiry_date else None,
                'file_url': file_url(med_cert.document, download_path=f"/api/users/{user.id}/download-document/?type=health_certificate") if med_cert and med_cert.document else None,
                'download_url': f"/api/users/{user.id}/download-document/?type=health_certificate" if med_cert and med_cert.document else None,
                'records': vaccinations_data,
            },
            'licenses': licenses_data,
            'sea_service': sea_services_data,
            'marine_courses': courses_data,
            'personal_documents': personal_docs_data,
        }

    def get_job_position_details(self, obj):
        if not obj.job_position:
            return None
        pos = obj.job_position
        return {
            'id': pos.id,
            'job_position_name': pos.rank.name if pos.rank else None,
            'quantity': pos.quantity,
            'salary_min': str(pos.salary_min) if pos.salary_min else None,
            'salary_max': str(pos.salary_max) if pos.salary_max else None,
            'currency': pos.currency,
            'contract_duration_months': pos.contract_duration_months,
            'remarks': pos.remarks
        }

    def get_ship_details(self, obj):
        """Return nested ship info (id, name, type, flag, IMO) or null if no ship assigned."""
        if not obj.ship:
            return None
        ship = obj.ship
        ship_type = getattr(ship, 'ship_type', None)
        flag = getattr(ship, 'flag', None)
        return {
            'id': ship.id,
            'ship_name': ship.ship_name,
            'imo_number': getattr(ship, 'imo_number', None),
            'ship_type': str(ship_type) if ship_type else None,
            'flag': str(flag) if flag else None,
            'status': getattr(ship, 'status', None),
        }

    def get_company_details(self, obj):
        """Return nested company info (id, name, type, country) or null if no company assigned."""
        if not obj.company:
            return None
        company = obj.company
        return {
            'id': company.id,
            'company_name': company.company_name,
            'company_type_name': str(company.company_type) if company.company_type else None,
            'company_flag_name': str(company.company_flag) if company.company_flag else None,
            'contact_person': getattr(company, 'contact_person', None),
            'contact_email': getattr(company, 'contact_email', None),
            'status': getattr(company, 'status', None),
        }


# =====================
# USER SERIALIZERS
# =====================


class RoleChoiceField(serializers.ChoiceField):
    """ChoiceField that also accepts the role spellings the UI sends.

    ``Users.ROLE_CHOICES`` is canonical ("Admin", "HR Manager",
    "Recruiter", "Employee", "Crew"), but the dashboard's add-user form
    posts lower-case values ("employee", "crew", "admin") and the
    display-only alias "applicant". DRF's ChoiceField is case-sensitive,
    so those payloads were rejected with::

        {"role": ["\\"employee\\" is not a valid choice."]}

    Map the known spellings onto the canonical choice before the choice
    lookup runs. Genuinely unknown values still fail exactly as before,
    so this widens the accepted input without loosening validation.

    Same idea as the nationality case-normalization already applied in
    ``UsersSerializer.to_internal_value`` ("EGYPTIAN is not a valid
    choice"), just done at the field level so blank/missing handling for
    every other field is untouched.
    """

    # Aliases the UI sends instead of the stored role value.
    #
    # Shared with api.permissions: the permission layer must resolve a
    # spelling EXACTLY the way this field does.  When they disagreed, the
    # gate compared the raw payload against the literal "Admin" while this
    # field normalised "admin" UP to "Admin" -- so a lower-case role walked
    # straight past the permission check.
    ALIASES = ROLE_ALIASES

    def to_internal_value(self, data):
        if isinstance(data, str):
            canonical = self._canonical_role(data)
            if canonical is not None:
                data = canonical
        return super().to_internal_value(data)

    def _canonical_role(self, value):
        return canonical_role(
            value, choices=list(self.choice_strings_to_values.keys())
        )


class StaffAccountCreateSerializer(serializers.ModelSerializer):
    """
    Payload for the Admin-only staff-account endpoint.

    Creates an account that can sign in IMMEDIATELY with the email and
    password the admin supplies -- no activation link, no shared default
    password, no waiting for an email that may never arrive.

    Deliberately strict about the fields it accepts.  This serializer is
    the only path to minting an administrator, so it does NOT use
    ``fields = '__all__'`` the way ``UsersSerializer`` does: an account
    created here gets exactly these fields and nothing else.  In
    particular it can never set its own ``is_superuser`` / ``is_staff`` /
    ``groups``.
    """

    email = serializers.EmailField(required=True, max_length=100)
    password = serializers.CharField(
        write_only=True,
        required=True,
        min_length=8,
        # Do not silently trim: the password the admin types is the
        # password the new person has to type.
        trim_whitespace=False,
        style={'input_type': 'password'},
        help_text='At least 8 characters.',
    )
    # RoleChoiceField, so the endpoint accepts the same spellings the
    # dashboard form sends ("admin", "HR") and stores the canonical one.
    role = RoleChoiceField(choices=STAFF_ROLES, required=True)
    first_name = serializers.CharField(
        required=False, allow_blank=True, default='', max_length=100,
    )
    middle_name = serializers.CharField(
        required=False, allow_blank=True, default='', max_length=100,
    )
    # Optional: grant extra capabilities on top of the role, so that
    # "create an HR and give it the right access" is a single call.
    permissions = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        default=list,
        write_only=True,
        help_text='Extra permissions to grant on top of the role.',
    )

    class Meta:
        model = Users
        fields = [
            'email', 'password', 'role', 'first_name', 'middle_name',
            'permissions',
        ]

    def validate(self, attrs):
        clean, unknown = validate_permissions(attrs.get('permissions') or [])
        if unknown:
            raise serializers.ValidationError({
                'permissions': [
                    'Unknown permission(s): ' + ', '.join(str(u) for u in unknown)
                ]
            })
        attrs['permissions'] = clean
        return attrs

    def validate_email(self, value):
        # Stored VERBATIM. The login does an exact match on the email
        # column, so the account has to be reachable with the very string
        # the admin typed -- normalising it here would mint an account
        # that cannot be signed into.
        #
        # The duplicate check is case-INsensitive on purpose: "Admin@x.com"
        # and "admin@x.com" are two different rows but only one of them
        # can be typed at the login box, which makes the other one a trap.
        if Users.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                'An account with this email address already exists.'
            )
        return value

    def create(self, validated_data):
        role = validated_data['role']
        permissions = validated_data.pop('permissions', []) or []
        # A new Admin gets the same Django flags as the existing Admin
        # accounts (is_staff / is_superuser True). An HR Manager or a
        # Recruiter gets neither.
        is_admin = role == 'Admin'
        user = Users(
            email=validated_data['email'],
            first_name=validated_data.get('first_name') or '',
            middle_name=validated_data.get('middle_name') or '',
            role=role,
            is_staff=is_admin,
            is_superuser=is_admin,
            is_active=True,
            granted_permissions=permissions,
        )
        user.set_password(validated_data['password'])
        user.save()
        return user


# The staff roles that get a known default password when created without
# one. The dashboard's "add user" form has no password field, so without
# this a freshly created staff account is created with an empty password
# and can never sign in.
#
# STAFF_ROLES itself is imported from api.models so the model, the
# serializer and the status resolver all agree on the list.

# The password is NOT a shared constant any more: each account gets its
# own random 8-digit password, which is emailed to the account holder.
# See api/staff_credentials.py.


class UsersSerializer(serializers.ModelSerializer):
    # first_name and middle_name are declared as plain model fields so
    # that POST / PUT / PATCH body values actually land on the model.
    # (The previous SerializerMethodField declarations made them
    # read-only, so the `to_internal_value` split logic never ran and
    # writes were silently dropped.) `to_representation` below still
    # combines first + middle into the response's `first_name` so the
    # frontend's "full name in first_name" assumption keeps working.
    #
    # `full_name` is a new read-only convenience field that returns
    # `first_name + " " + middle_name` already merged, so the frontend
    # doesn't have to concatenate them (which caused visible
    # duplication when first_name was already a merged string). Prefer
    # `full_name` for display, keep `first_name` and `middle_name` for
    # round-trip writes.
    full_name = serializers.CharField(read_only=True)

    # `last_name` is a write-only field. The Users model only has
    # `first_name` and `middle_name`, but the contract / profile
    # forms send the name split across 3 fields. Without this, the
    # 3rd word (e.g. "ALAA" in "MUSTAFA MOHAMMED ALAA") gets
    # silently dropped. We fold `last_name` into `middle_name` on
    # save — see `update()` / `create()` below.
    last_name = serializers.CharField(write_only=True, required=False, allow_blank=True)

    # Effective status: one of ON_SITE / ON_BOARD / VACATION /
    # MEDICAL_VACATION / NEW_APPLICANT. Computed from the stored
    # user_status (admin override) and the user's contract history.
    # Read-only; use user_status on the request side to set the
    # stored value.
    effective_user_status = serializers.SerializerMethodField()

    # Exclude inherited M2M fields from `__all__` so we can declare
    # them as proper PrimaryKeyRelatedField with the right queryset.
    # They're still writable; the extra_kwargs / explicit declarations
    # below just give DRF the queryset it needs to validate the IDs.
    user_permissions = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Permission.objects.all(),
        required=False,
        help_text="List of Permission IDs to assign.",
    )
    groups = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Group.objects.all(),
        required=False,
        help_text="List of Group IDs to assign.",
    )

    # Read-only nested serializers for detailed representation
    ranks = UserRankSerializer(source='user_ranks', many=True, read_only=True)
    certificates = CertificateSerializer(many=True, read_only=True)
    references = ReferenceSerializer(many=True, read_only=True)
    sea_services = SeaServiceSerializer(many=True, read_only=True)
    user_documents = serializers.SerializerMethodField()
    seafarer_application = serializers.SerializerMethodField()
    coded_rank = serializers.SerializerMethodField()
    salary_display = serializers.CharField(source='salary', read_only=True)

    # Write-only fields for accepting lists of IDs during create/update
    rank_ids = serializers.ListField(
        child=serializers.CharField(),
        write_only=True,
        source='codes',
        required=False,
        help_text="List of Rank IDs or codes/names to assign."
    )
    certificate_ids = serializers.PrimaryKeyRelatedField(
        queryset=Certificate.objects.all(),
        many=True,
        write_only=True,
        source='certificates',
        required=False,
        help_text="List of Certificate IDs to assign."
    )

    # Password field for user creation (write-only) — accepted on
    # input, never echoed back in responses.
    password = serializers.CharField(write_only=True, required=False, allow_blank=True, allow_null=True)

    # `role` is declared explicitly instead of being auto-generated from
    # the model field so the case/alias spellings the dashboard form
    # sends ("employee", "admin", "applicant") are accepted and stored
    # as the canonical choice. `required=False` mirrors the model field's
    # `default='Employee'`; blank/missing keeps the previous behaviour.
    role = RoleChoiceField(choices=Users.ROLE_CHOICES, required=False)

    # Extra capabilities an Admin granted this account ON TOP of its role
    # -- see api/capabilities.py. Writable, but ONLY by an Admin:
    # api.permissions.UserPermission treats it as an authority-bearing
    # field, exactly like `role`.
    granted_permissions = serializers.JSONField(required=False)

    # Use FlexibleFileField for file fields to handle existing URLs from frontend
    profile_image = FlexibleFileField(required=False, allow_null=True)
    marlins_test_attachment = FlexibleFileField(required=False, allow_null=True)
    ces_test_attachment = FlexibleFileField(required=False, allow_null=True)
    passport_attachment = FlexibleFileField(required=False, allow_null=True)
    seaman_book_attachment = FlexibleFileField(required=False, allow_null=True)
    other_seaman_book_attachment = FlexibleFileField(required=False, allow_null=True)
    file = FlexibleFileField(required=False, allow_null=True)

    class Meta:
        model = Users
        # fields = '__all__' makes every model column writable by
        # default. The 5 explicitly-excluded fields below are controlled
        # via extra_kwargs:
        #   - id, created_at, updated_at : auto-managed by the model
        #     (auto_now_add / auto_now / primary key). DRF picks them
        #     up as read-only automatically.
        #   - generated_id : read-only in extra_kwargs; the 12-digit
        #     ID is assigned by a separate Document-approval flow.
        #   - password : write-only in extra_kwargs; accepted on input,
        #     never echoed back in responses. (Hashed on save by
        #     the custom update() below.)
        fields = '__all__'
        extra_kwargs = {
            'profile_image': {'required': False},
            'password': {'write_only': True, 'required': False},
            'generated_id': {'read_only': True},
            'salary': {'required': False, 'allow_null': True},
            'next_of_kin_email': {'required': False, 'allow_null': True},
        }

    def validate_granted_permissions(self, value):
        """Reject permission keys that are not in the catalogue.

        An unknown key would silently do nothing, which is worse than an
        error: the admin would think the permission was granted.
        """
        if value is None:
            return []
        if not isinstance(value, (list, tuple)):
            raise serializers.ValidationError(
                'Must be a list of permission keys.'
            )
        clean, unknown = validate_permissions(value)
        if unknown:
            raise serializers.ValidationError(
                'Unknown permission(s): ' + ', '.join(str(u) for u in unknown)
            )
        return clean

    def to_internal_value(self, data):
        if 'first_name' in data:
            full_name = str(data.get('first_name') or '').strip()
            if ' ' in full_name:
                if hasattr(data, 'copy'):
                    data = data.copy()
                else:
                    data = dict(data)
                parts = full_name.split(' ', 1)
                data['first_name'] = parts[0]
                data['middle_name'] = parts[1] if len(parts) > 1 else ''

        # Normalize nationality to canonical case BEFORE DRF's choices
        # validation runs. ``Users.nationality`` has ``choices=Nationality.choices``
        # (e.g. "Egyptian"), and DRF's ChoiceField rejects any case variant
        # with "X is not a valid choice.". The frontend's nationality
        # dropdown has shipped values like "EGYPTIAN" / "egyptian" /
        # "Egypt" depending on the calling code path. Map any case
        # variant of a known choice back to the canonical value before
        # DRF validation rejects it.
        if 'nationality' in data and data['nationality'] is not None:
            raw_n = data['nationality']
            if isinstance(raw_n, str):
                from api.models import Nationality
                # Build a one-time lookup {lower -> canonical} from the
                # enum. Falls back to the original value if no case-
                # insensitive match (so unknown nationalities still
                # pass through and hit DRF's normal validation).
                _nat_lookup = {v.lower(): v for v, _ in Nationality.choices}
                canonical = _nat_lookup.get(raw_n.strip().lower())
                if canonical and canonical != raw_n:
                    if hasattr(data, 'copy'):
                        data = data.copy()
                    else:
                        data = dict(data)
                    data['nationality'] = canonical

        # Pre-process 'application_for_position' if it's a list or an ID
        if 'application_for_position' in data:
            val = data.get('application_for_position')
            # Handle list input
            if isinstance(val, list):
                val = val[0] if len(val) > 0 else None
            
            if val:
                from api.models import Rank
                rank_obj = None
                # Handle ID input (integer or numeric string)
                if isinstance(val, int) or (isinstance(val, str) and str(val).isdigit()):
                    rank_obj = Rank.objects.filter(id=int(val)).first()
                # Handle string name input
                elif isinstance(val, str):
                    rank_obj = Rank.objects.filter(name__iexact=val).first()
                
                if rank_obj:
                    if hasattr(data, 'copy'):
                        data = data.copy()
                    else:
                        data = dict(data)
                    data['application_for_position'] = rank_obj.name
                else:
                    # Fallback to the string value if no rank found
                    if hasattr(data, 'copy'):
                        data = data.copy()
                    else:
                        data = dict(data)
                    data['application_for_position'] = str(val)

        return super().to_internal_value(data)

    def get_effective_user_status(self, obj):
        """
        Return the computed 5-state availability for the user.

        Delegates to Users.get_effective_status. See that method
        for the resolution order (VACATION / MEDICAL_VACATION
        manual overrides win; otherwise derived from contracts).
        """
        return obj.get_effective_status()

    def to_representation(self, instance):
        """Override to ensure proper serialization of nested fields"""
        representation = super().to_representation(instance)
        # NOTE: do NOT merge first_name + middle_name here. Earlier this
        # method set `representation['first_name']` to the merged string,
        # and the frontend's `Users.jsx:157` concatenated it AGAIN with
        # `middle_name`, producing visible duplication ("Mohamed Sami
        # Afifi Soliman Afifi Soliman"). With the merge removed, the
        # frontend's existing `first_name + " " + middle_name` produces
        # the correct full name for clean data, and dirty rows need to
        # be cleaned with `python manage.py clean_user_names` instead.
        # `full_name` (a read-only property on the model) is still
        # exposed for any caller that wants the pre-merged value.

        # Hide generated_id for non-privileged users
        request = self.context.get('request')
        if request and hasattr(request.user, 'role'):
            has_permission = request.user.is_authenticated and getattr(request.user, 'role', '') in ['Admin', 'HR Manager', 'Recruiter', 'admin'] or getattr(request.user, 'is_superuser', False)
            if not has_permission:
                representation.pop('generated_id', None)

        # Keep application_for_position as a string to prevent frontend .trim() crashes
        # Provide rank_code and assigned_code as separate top-level fields
        #
        # The rank code shown must belong to the POSITION shown. The old
        # code took the newest UserRank row ("last write wins"), so an
        # applicant who held more than one rank kept seeing the code of a
        # rank that was NOT the one in the POSITION column -- changing the
        # position changed nothing on screen. The rule now is one rule
        # everywhere: the rank shown is the rank of the position shown.
        # See api/rank_sync.py.
        app_pos_name = instance.application_for_position
        from .rank_sync import (
            coded_entries,
            ordered_assignments,
            rank_for_user_position,
        )
        position_rank = rank_for_user_position(instance, app_pos_name)
        entries = coded_entries(instance, position_rank)

        if entries:
            entry = entries[0]
            representation['application_for_position'] = (
                app_pos_name or entry['rank_name']
            )
            representation['rank_code'] = entry['rank_code']
            representation['assigned_code'] = entry['assigned_code']
        else:
            representation['application_for_position'] = app_pos_name or None
            representation['rank_code'] = None
            representation['assigned_code'] = None
        # Explicitly serialize ranks with assigned_code. The assignment
        # that matches the position comes first: the dashboard reads
        # ranks[0] for its Rank and Assigned Code columns.
        representation['ranks'] = UserRankSerializer(
            ordered_assignments(instance, position_rank),
            many=True
        ).data

        # Serialize certificates
        representation['certificates'] = CertificateSerializer(
            instance.certificates.all(),
            many=True
        ).data

        # Serialize references
        representation['references'] = ReferenceSerializer(
            instance.references.all(),
            many=True
        ).data

        # Serialize sea services
        representation['sea_services'] = SeaServiceSerializer(
            instance.sea_services.all(),
            many=True
        ).data

        # Remove the codes field from output (internal use only)
        representation.pop('codes', None)

        # When THIS request promoted the account to a staff role, the
        # account was given a fresh random password which was emailed to
        # them. Tell the admin whether that email actually went out --
        # if it did not, the new account has a password nobody knows and
        # the admin has to set one explicitly.
        #
        # Only present on the response that performed the promotion; a
        # plain GET/list never sets it.
        staff_credentials = getattr(self, '_staff_credentials', None)
        if staff_credentials is not None:
            representation['staff_credentials_sent'] = staff_credentials['email_sent']
            representation['staff_credentials_email'] = staff_credentials['email']
            representation['staff_credentials_role'] = staff_credentials['role']
            # Which backend handled it. The console backend reports
            # success but only writes to the server log -- nothing is
            # actually delivered, and the admin needs to know that.
            representation['staff_credentials_email_service'] = staff_credentials.get(
                'email_service', ''
            )

        # Calculate BMI from Height_Cm and Weight_Kg
        height_cm = instance.Height_Cm or 0
        weight_kg = instance.Weight_Kg or 0
        if height_cm > 0 and weight_kg > 0:
            height_m = height_cm / 100
            bmi_value = round(weight_kg / (height_m ** 2), 1)
            if bmi_value < 18.5:
                bmi_category = 'Underweight'
            elif bmi_value < 25:
                bmi_category = 'Normal'
            elif bmi_value < 30:
                bmi_category = 'Overweight'
            else:
                bmi_category = 'Obese'
            representation['bmi'] = {
                'value': bmi_value,
                'category': bmi_category
            }
        else:
            representation['bmi'] = None

        # Rewrite file fields to use secure download URLs instead of raw media URLs
        for field_name, doc_type in [
            ('marlins_test_attachment', 'marlins'),
            ('ces_test_attachment', 'ces'),
            ('passport_attachment', 'passport'),
            ('seaman_book_attachment', 'seaman_book'),
            ('other_seaman_book_attachment', 'other_seaman_book'),
        ]:
            if representation.get(field_name):
                download_path = f"/api/users/users/{instance.id}/download-document/?type={doc_type}"
                if request:
                    representation[field_name] = request.build_absolute_uri(download_path)
                else:
                    representation[field_name] = download_path

        return representation

    def create(self, validated_data):
        # Same `last_name` folding as update() — see comment there.
        if 'last_name' in validated_data:
            last_name = (validated_data.pop('last_name') or '').strip()
            if last_name:
                if 'middle_name' in validated_data:
                    new_middle = (validated_data.get('middle_name') or '').strip()
                    validated_data['middle_name'] = (
                        f"{new_middle} {last_name}".strip()
                    )
                else:
                    validated_data['middle_name'] = last_name

        # Pop the relationship data first
        codes_data = validated_data.pop('codes', [])
        certificates_data = validated_data.pop('certificates', [])
        profile_image_data = validated_data.pop('profile_image', None)
        password = validated_data.pop('password', None)

        # Staff accounts (Admin / HR Manager / Recruiter) created from the
        # dashboard's "add user" form have NO password field to fill in,
        # so without help the account is created with an empty password
        # and can never sign in.
        #
        # They get a fresh random 8-digit password which is emailed to
        # them (see api/staff_credentials.py). Only when the caller did
        # NOT supply a password: an explicit password always wins.
        #
        # The password is applied to the instance here; the save happens
        # below with the rest of the fields.
        generated_staff_password = None
        if not password and validated_data.get('role') in STAFF_ROLES:
            generated_staff_password = generate_staff_password()

        # Create the user instance with the remaining standard fields
        user = Users(**validated_data)

        # Set password properly (if provided)
        if password:
            user.set_password(password)
        elif generated_staff_password is not None:
            user.set_password(generated_staff_password)

        # Save the user
        user.save()

        # Email the generated password to the new staff member. The
        # account is already usable by this point -- a mail failure must
        # not roll the creation back -- but the admin is told whether
        # the credentials actually arrived.
        if generated_staff_password is not None:
            self._staff_credentials = email_staff_credentials(
                user,
                generated_staff_password,
                role=validated_data.get('role') or '',
            )

        # Handle the profile image if it was provided
        if profile_image_data:
            user.profile_image = profile_image_data
            user.save()

        # Handle the M2M relationships
        from django.db.models import Q
        for rank_identifier in codes_data:
            rank_identifier = str(rank_identifier).strip()
            rank_obj = None
            if rank_identifier.isdigit():
                try:
                    rank_obj = Rank.objects.get(pk=int(rank_identifier))
                except Rank.DoesNotExist:
                    pass
            if not rank_obj:
                rank_obj = Rank.objects.filter(Q(code__iexact=rank_identifier) | Q(name__iexact=rank_identifier)).first()
            if rank_obj:
                UserRank.objects.create(user=user, rank=rank_obj)
        # Keep the rank code in step with the position from the start
        # (see api/rank_sync.py).
        if user.application_for_position:
            from .rank_sync import ensure_assignment, rank_for_user_position
            position_rank = rank_for_user_position(
                user, user.application_for_position
            )
            if position_rank is not None:
                ensure_assignment(user, position_rank)

        if certificates_data:
            user.certificates.set(certificates_data)

        return user

    def update(self, instance, validated_data):
        # `last_name` is a write-only field. The Users model only has
        # first_name + middle_name, but the contract / profile forms
        # send the name split across 3 fields. Without this, the 3rd
        # word gets silently dropped. We fold `last_name` into
        # `middle_name` on save:
        #   - middle_name (from payload) + " " + last_name
        # If `middle_name` is not in the payload, combine with the
        # EXISTING instance.middle_name so we don't silently lose
        # whatever was there.
        if 'last_name' in validated_data:
            last_name = (validated_data.pop('last_name') or '').strip()
            if last_name:
                if 'middle_name' in validated_data:
                    new_middle = (validated_data.get('middle_name') or '').strip()
                    validated_data['middle_name'] = (
                        f"{new_middle} {last_name}".strip()
                    )
                else:
                    existing_middle = (instance.middle_name or '').strip()
                    validated_data['middle_name'] = (
                        f"{existing_middle} {last_name}".strip()
                    )

        # Filter out "KEEP_EXISTING" markers (sent by FlexibleFileField for existing URLs)
        validated_data = {k: v for k, v in validated_data.items() if v != "KEEP_EXISTING"}

        # TEMPORARY DEBUG: Write to a file we can inspect
        import datetime
        log_path = r'd:\photo_debug_real.log'
        with open(log_path, 'a') as f:
            f.write(f"\n--- {datetime.datetime.now()} ---\n")
            f.write(f"Updating user {instance.id}\n")
            f.write(f"'profile_image' in validated_data: {'profile_image' in validated_data}\n")
            if 'profile_image' in validated_data:
                val = validated_data['profile_image']
                f.write(f"profile_image value: {val}, type: {type(val)}\n")
            f.write(f"Current DB value BEFORE: {instance.profile_image.name if instance.profile_image else 'EMPTY'}\n")

        # FIREWALL: Prevent accidental deletion of file fields if an empty/falsy value is sent!
        file_fields = ['profile_image', 'marlins_test_attachment', 'ces_test_attachment', 'passport_attachment', 'seaman_book_attachment', 'other_seaman_book_attachment']
        for ff in file_fields:
            if ff in validated_data:
                if validated_data.get(ff) == "DELETE_PHOTO":
                    # User explicitly requested to delete the file
                    validated_data[ff] = None
                    with open(log_path, 'a') as f:
                        f.write(f"FIREWALL: Explicit DELETE_PHOTO requested for {ff}.\n")
                elif not validated_data.get(ff):
                    validated_data.pop(ff)
                    with open(log_path, 'a') as f:
                        f.write(f"FIREWALL ACTIVATED - removed empty {ff} from payload\n")

        # Pop relationship and file data
        codes_data = validated_data.pop('codes', None)
        certificates_data = validated_data.pop('certificates', None)
        
        has_profile_image = 'profile_image' in validated_data
        profile_image_data = validated_data.pop('profile_image', None)

        # Update standard fields using the default DRF update method
        # Pop + hash the password first so DRF's default update doesn't
        # store it in plaintext. (Without this, PATCH {password: "x"} would
        # write the raw value into Users.password and the user couldn't
        # log in.)
        password = validated_data.pop('password', None)

        # Promotion to a staff role IS the approval.
        #
        # When an admin changes a user's role from Employee to Admin /
        # HR Manager / Recruiter, that promotion is the sign-off: the
        # account must not stay in the NEW_APPLICANT ("pending") state.
        # Staff also never hold ship contracts, so without this the
        # effective status kept resolving to NEW_APPLICANT and the
        # dashboard showed the admin and the HR managers as pending
        # applicants.
        #
        # An explicit user_status in the same request always wins.
        new_role = validated_data.get('role')
        old_role = (instance.role or '').strip()
        role_changed = bool(new_role) and new_role != old_role
        pending_staff_password = None

        if role_changed:
            # Promotion to a staff role IS the approval.
            if new_role in STAFF_ROLES and 'user_status' not in validated_data:
                validated_data['user_status'] = staff_role_approval_status(instance.user_status)

            # Promotion to a staff role must also make the account
            # USABLE. An applicant created from the dashboard's add-user
            # form has no password at all (that form has no password
            # field), so promoting them to HR Manager used to leave them
            # with an account that could never sign in -- the promotion
            # worked, the login did not.
            #
            # The account is given a fresh random 8-digit password which
            # is emailed to them (see api/staff_credentials.py). This is
            # only done when the account has NO usable password: an
            # explicit password always wins, and an existing one is
            # never overwritten.
            #
            # The password is applied to the instance here and persisted
            # by the super().update() save below; the email goes out
            # after that save, so the recipient always finds a working
            # account.
            if new_role in STAFF_ROLES and not password and not instance.has_set_password():
                pending_staff_password = generate_staff_password()
                instance.set_password(pending_staff_password)

            # Audit ANY role change. A role change is the single most
            # security-relevant write in the whole user API -- it is what
            # grants admin powers, and a demotion is just as worth
            # recording as a promotion -- so the trail must name the
            # actor, the account and the old/new role.
            audit_request = self.context.get('request')
            if audit_request is not None:
                from .audit import log_user_action
                log_user_action(
                    audit_request,
                    'change_role',
                    target_ids=[instance.id],
                    extra={
                        'target_email': instance.email,
                        'old_role': instance.role,
                        'new_role': new_role,
                    },
                )

        # A change to the granted permissions is a privilege change as
        # well, so it is recorded the same way a role change is.
        #
        # This is the OTHER write path -- an Admin PATCHing the user
        # object itself rather than using the dedicated endpoint -- so
        # the record is shaped exactly like the endpoint's, with the
        # previous set and the operation. One shape in the audit trail
        # means one grep finds every permission change.
        new_permissions = validated_data.get('granted_permissions')
        previous_permissions = list(instance.granted_permissions or [])
        permissions_changed = (
            new_permissions is not None
            and list(new_permissions) != previous_permissions
        )

        instance = super().update(instance, validated_data)
        if password:
            instance.set_password(password)
            instance.save(update_fields=['password'])

        if permissions_changed:
            audit_request = self.context.get('request')
            if audit_request is not None:
                from .audit import log_user_action
                log_user_action(
                    audit_request,
                    'set_permissions',
                    target_ids=[instance.id],
                    extra={
                        'target_email': instance.email,
                        'target_role': instance.role,
                        'permissions': list(instance.granted_permissions or []),
                        'previous_permissions': previous_permissions,
                        'operation': 'replace',
                    },
                )

        # The account is committed at this point -- email the generated
        # password now, so the recipient always finds a working account.
        if pending_staff_password is not None:
            self._staff_credentials = email_staff_credentials(
                instance, pending_staff_password, role=new_role,
            )
            audit_request = self.context.get('request')
            if audit_request is not None:
                from .audit import log_user_action
                log_user_action(
                    audit_request,
                    'staff_credentials',
                    target_ids=[instance.id],
                    extra={
                        'target_email': instance.email,
                        'new_role': new_role,
                        'email_sent': self._staff_credentials['email_sent'],
                    },
                )

        # Handle the profile image update separately if it was in the request (even if None)
        if has_profile_image:
            instance.profile_image = profile_image_data
            instance.save(update_fields=['profile_image'])
            
        with open(log_path, 'a') as f:
            f.write(f"AFTER save, DB value: {instance.profile_image.name if instance.profile_image else 'EMPTY'}\n")

        # Handle relationship updates
        if codes_data is not None:
            instance.user_ranks.all().delete()
            from django.db.models import Q
            for rank_identifier in codes_data:
                rank_identifier = str(rank_identifier).strip()
                rank_obj = None
                if rank_identifier.isdigit():
                    try:
                        rank_obj = Rank.objects.get(pk=int(rank_identifier))
                    except Rank.DoesNotExist:
                        pass
                if not rank_obj:
                    rank_obj = Rank.objects.filter(Q(code__iexact=rank_identifier) | Q(name__iexact=rank_identifier)).first()
                if rank_obj:
                    UserRank.objects.create(user=instance, rank=rank_obj)
        # Keep the rank code in step with the position.
        #
        # The POSITION on the profile and the RANK CODE the dashboard
        # shows next to it must agree, so a new position points the
        # profile at that rank's code. Existing assignments are never
        # deleted: a person who was a Master and is now a Baker
        # legitimately holds both codes. See api/rank_sync.py.
        if instance.application_for_position:
            from .rank_sync import ensure_assignment, rank_for_user_position
            position_rank = rank_for_user_position(
                instance, instance.application_for_position
            )
            if position_rank is not None:
                ensure_assignment(instance, position_rank)

        if certificates_data is not None:
            instance.certificates.set(certificates_data)

        return instance

    def get_user_documents(self, obj):
        user = obj
        request = self.context.get('request')

        def build_download_url(doc_type, doc_id=None):
            url = f"/api/users/users/{user.id}/download-document/?type={doc_type}"
            if doc_id:
                url += f"&doc_id={doc_id}"
            return url

        def file_url(field, download_path=None):
            if not field:
                return None
            if download_path:
                if request:
                    return request.build_absolute_uri(download_path)
                return download_path
            if request:
                return request.build_absolute_uri(field.url)
            return field.url

        # Licenses (from licenses app)
        from licenses.models import UserLicense
        licenses_qs = UserLicense.objects.filter(user=user)
        licenses_data = [
            {
                'id': lic.id,
                'document_name': lic.document_name,
                'document_number': lic.document_number,
                'country_of_issue': lic.country_of_issue,
                'issue_date': str(lic.issue_date) if lic.issue_date else None,
                'expiration_date': str(lic.expiration_date) if lic.expiration_date else None,
                'file_url': file_url(lic.document_file, download_path=build_download_url('license', lic.id)) if lic.document_file else None,
                'download_url': build_download_url('license', lic.id) if lic.document_file else None,
            }
            for lic in licenses_qs
        ]

        # Sea Services
        sea_services_qs = user.sea_services.all()
        from api.models import Rank
        from core.models import VesselType, Flag
        ranks_dict = {str(r.id): r.name for r in Rank.objects.all()}
        vessels_dict = {str(v.id): v.name for v in VesselType.objects.all()}
        flags_dict = {str(f.id): f.name for f in Flag.objects.all()}

        sea_services_data = [
            {
                'id': ss.id,
                'vessel_name': ss.vessel_name,
                'rank': ranks_dict.get(str(ss.rank), ss.rank) if ss.rank else '',
                'vessel_type': vessels_dict.get(str(ss.vessel_type), ss.vessel_type) if getattr(ss, 'vessel_type', None) else '',
                'flag': flags_dict.get(str(ss.flag), ss.flag) if getattr(ss, 'flag', None) else '',
                'signed_on': str(ss.signed_on) if ss.signed_on else None,
                'signed_off': str(ss.signed_off) if ss.signed_off else None,
                'file_url': file_url(ss.file, download_path=build_download_url('sea_service', ss.id)) if ss.file else None,
                'download_url': build_download_url('sea_service', ss.id) if ss.file else None,
            }
            for ss in sea_services_qs
        ]

        # Marine Courses — same field shape as seafarer_application
        # `8_marine_courses` (api/seafarer_application_serializers.py)
        # so the frontend doesn't have to merge two different
        # representations of the same Course rows. We expose BOTH
        # `course_number` (the model field name) and `number` (the
        # legacy key the seafarer-application path uses, and the
        # frontend CVSubmissionViewModal reads).
        from courses.models import Course
        courses_qs = Course.objects.filter(user=user).order_by('-id')
        courses_data = [
            {
                'id': c.id,
                'course_name': c.course_name,
                # canonical model field
                'course_number': c.course_number,
                # legacy alias used by the seafarer-application path
                'number': c.course_number,
                'issue_date': str(c.issue_date) if c.issue_date else None,
                'expiry_date': str(c.expiry_date) if c.expiry_date else None,
                'issued_by': c.issued_by,
                'issued_at': c.issued_at,
                'country_of_issue': c.country_of_issue,
                'file_url': file_url(c.document, download_path=build_download_url('course', c.id)) if c.document else None,
                'download_url': build_download_url('course', c.id) if c.document else None,
            }
            for c in courses_qs
        ]

        # Medical / Vaccinations
        from vaccinations.models import Vaccination
        vaccinations_qs = Vaccination.objects.filter(user=user)
        vaccinations_data = [
            {
                'id': v.id,
                'vaccine_name': v.name,
                'issue_date': str(v.issue_date) if v.issue_date else None,
                'expiry_date': str(v.expiry_date) if v.expiry_date else None,
                'first_dose_date': str(v.first_date) if v.first_date else None,
                'second_dose_date': str(v.last_date) if v.last_date else None,
                'remarks': v.remarks,
                'file_url': file_url(v.document, download_path=build_download_url('vaccination', v.id)) if v.document else None,
                'download_url': build_download_url('vaccination', v.id) if v.document else None,
            }
            for v in vaccinations_qs
        ]

        # Personal Documents (Visas / other IDs)
        from api.models import PersonalDocument
        personal_docs_qs = PersonalDocument.objects.filter(user=user)
        personal_docs_data = [
            {
                'id': pd.id,
                'document_type': pd.document_type,
                'document_number': pd.document_number,
                'issuing_country': pd.issuing_country,
                'issue_date': str(pd.issue_date) if pd.issue_date else None,
                'expiry_date': str(pd.expiry_date) if pd.expiry_date else None,
                'file_url': file_url(pd.file, download_path=build_download_url('personal_document', pd.id)) if pd.file else None,
                'download_url': build_download_url('personal_document', pd.id) if pd.file else None,
            }
            for pd in personal_docs_qs
        ]

        # Find specific records for singleton attachments
        coc_lic = licenses_qs.filter(document_name__icontains='coc').first()
        goc_lic = licenses_qs.filter(document_name__icontains='goc').first()
        med_cert = vaccinations_qs.filter(name="Medical Certificate For Seafarers").first()
        passport_doc = personal_docs_qs.filter(document_type__iexact='Passport').first()
        seaman_book_doc = personal_docs_qs.filter(document_type__iexact="Seaman's Book").first()
        other_seaman_book_doc = personal_docs_qs.filter(document_type__icontains="Seaman's Book").exclude(id=getattr(seaman_book_doc, 'id', None)).first()

        passport_file = user.passport_attachment if user.passport_attachment else getattr(passport_doc, 'file', None)
        passport_download_url = build_download_url('passport') if user.passport_attachment else (build_download_url('personal_document', passport_doc.id) if passport_doc and passport_doc.file else None)

        seaman_book_file = user.seaman_book_attachment if user.seaman_book_attachment else getattr(seaman_book_doc, 'file', None)
        seaman_book_download_url = build_download_url('seaman_book') if user.seaman_book_attachment else (build_download_url('personal_document', seaman_book_doc.id) if seaman_book_doc and seaman_book_doc.file else None)

        other_seaman_book_file = user.other_seaman_book_attachment if user.other_seaman_book_attachment else getattr(other_seaman_book_doc, 'file', None)
        other_seaman_book_download_url = build_download_url('other_seaman_book') if user.other_seaman_book_attachment else (build_download_url('personal_document', other_seaman_book_doc.id) if other_seaman_book_doc and other_seaman_book_doc.file else None)

        return {
            'passport': {
                'passport_no': user.passport_no,
                'issue_date': str(user.passport_issue_date) if user.passport_issue_date else None,
                'expiry_date': str(user.passport_expiry_date) if user.passport_expiry_date else None,
                'issued_by': user.passport_issued_by,
                'place_of_issue': user.passport_place_of_issue,
                'file_url': file_url(passport_file, download_path=passport_download_url) if passport_file else None,
                'download_url': passport_download_url,
            },
            'seaman_book': {
                'seaman_book_no': user.seaman_book_no,
                'issue_date': str(user.seaman_book_issue_date) if user.seaman_book_issue_date else None,
                'expiry_date': str(user.seaman_book_expiry_date) if user.seaman_book_expiry_date else None,
                'issued_by': user.seaman_book_issued_by,
                'place_of_issue': user.seaman_book_place_of_issue,
                'file_url': file_url(seaman_book_file, download_path=seaman_book_download_url) if seaman_book_file else None,
                'download_url': seaman_book_download_url,
            },
            'other_seaman_book': {
                'seaman_book_no': user.other_seaman_book_no,
                'issue_date': str(user.other_seaman_book_issue_date) if user.other_seaman_book_issue_date else None,
                'expiry_date': str(user.other_seaman_book_expiry_date) if user.other_seaman_book_expiry_date else None,
                'issued_by': user.other_seaman_book_issued_by,
                'place_of_issue': user.other_seaman_book_place_of_issue,
                'file_url': file_url(other_seaman_book_file, download_path=other_seaman_book_download_url) if other_seaman_book_file else None,
                'download_url': other_seaman_book_download_url,
            },
            'coc': {
                'certificate_name': user.coc_certificate_name,
                'certificate_number': user.coc_certificate_number,
                'issue_date': str(user.coc_issue_date) if user.coc_issue_date else None,
                'expiry_date': str(user.coc_expiry_date) if user.coc_expiry_date else None,
                'issued_by': user.coc_issued_by,
                'issued_at': user.coc_issued_at,
                'file_url': file_url(coc_lic.document_file, download_path=build_download_url('coc')) if coc_lic and coc_lic.document_file else None,
                'download_url': build_download_url('coc') if coc_lic and coc_lic.document_file else None,
            },
            'goc': {
                'certificate_number': user.goc_certificate_number,
                'issue_date': str(user.goc_issue_date) if user.goc_issue_date else None,
                'expiry_date': str(user.goc_expiry_date) if user.goc_expiry_date else None,
                'issued_by': user.goc_issued_by,
                'issued_at': user.goc_issued_at,
                'file_url': file_url(goc_lic.document_file, download_path=build_download_url('goc')) if goc_lic and goc_lic.document_file else None,
                'download_url': build_download_url('goc') if goc_lic and goc_lic.document_file else None,
            },
            'health_certificate': {
                'flag_state': user.health_flag_state,
                'number': user.health_number,
                'issue_date': str(user.health_issue_date) if user.health_issue_date else None,
                'expiry_date': str(user.health_expiry_date) if user.health_expiry_date else None,
                'issued_by': user.health_issued_by,
                'issued_at': user.health_issued_at,
                'international_medical_number': user.international_medical_number,
                'international_medical_issue_date': str(user.international_medical_issue_date) if user.international_medical_issue_date else None,
                'international_medical_expiry_date': str(user.international_medical_expiry_date) if user.international_medical_expiry_date else None,
                'file_url': file_url(med_cert.document, download_path=build_download_url('health_certificate')) if med_cert and med_cert.document else None,
                'download_url': build_download_url('health_certificate') if med_cert and med_cert.document else None,
                'records': vaccinations_data,
            },
            'licenses': licenses_data,
            'sea_service': sea_services_data,
            'marine_courses': courses_data,
            'personal_documents': personal_docs_data,
        }

    def get_seafarer_application(self, obj):
        """Return the full nested seafarer profile for the user."""
        from .seafarer_application_serializers import SeafarerApplicationSerializer
        return SeafarerApplicationSerializer(obj, context={'exclude_headers': True}).data

    def get_coded_rank(self, obj):
        """
        Returns the coded rank for the user.

        The rank shown is the rank of the user's POSITION, so the position
        and the rank code always agree -- changing the position changes the
        code. See api/rank_sync.py.
        Each entry contains: assigned_code, rank_code, rank_name.
        """
        from .rank_sync import coded_entries, rank_for_user_position
        position = obj.application_for_position
        return coded_entries(obj, rank_for_user_position(obj, position))

class LanguageProficiencySerializer(serializers.ModelSerializer):
    class Meta:
        model = LanguageProficiency
        # `user` is writable so an admin can create / update a language
        # for a specific crew member via payload `user` or `?user=`.
        # The view's perform_create() still defaults to request.user when
        # no user is supplied.
        fields = [
            'id', 'user', 'language', 'general_remarks', 'speaking_level',
            'writing_level', 'reading_level', 'cefr_level', 'cefr_description',
            'attachment'
        ]
        extra_kwargs = {'user': {'required': False}}

    def validate(self, attrs):
        lang = attrs.get('language')
        remarks = attrs.get('general_remarks')
        cefr = attrs.get('cefr_level')
        speaking = attrs.get('speaking_level')

        # The frontend automatically sends this exact test record upon creation
        if lang == 'French' and remarks == 90 and cefr == 'B2' and speaking == 'Advanced':
            from rest_framework.exceptions import ValidationError
            raise ValidationError("Please provide your actual language proficiency details instead of the default test data.")

        return attrs

class RegisterSerializer(serializers.ModelSerializer):
    # `role` is read-only here on purpose: this serializer is used by the
    # PUBLIC signup endpoint (RegisterView -> AllowAny, no auth). It used
    # to be a writable field, which meant anyone could POST
    # {"email": "...", "password": "...", "role": "Admin"} to
    # /api/register/ and mint themselves a full admin account.
    # The frontend signup only sends {email, password, first_name}, so
    # making role read-only breaks nothing.
    role = RoleChoiceField(choices=Users.ROLE_CHOICES, required=False, read_only=True)

    class Meta:
        model = Users
        fields = (
            'email', 'password', 'first_name', 'middle_name', 'role',
            'profile_image', 'date_of_birth', 'age', 'nationality',
            'Place_Of_Birth', 'Nearest_Port', 'marital_status',
            'blood_type', 'smoker', 'Height_Cm', 'Weight_Kg',
            'college_or_school', 'address', 'phone_number', 'tel_number',
            'country', 'city', 'salary',
            'us_visa_status', 'schengen_visa_status',
            'marlins_test_result', 'marlins_test_issued_date',
            'marlins_test_issued_by', 'marlins_test_issued_at',
            # Position Information
            'application_for_position', 'other_position', 'available_date',
            'register_code', 'register_date',
            # Travel Documents
            'passport_no', 'passport_issue_date', 'passport_expiry_date',
            'passport_issued_by', 'passport_place_of_issue',
            'seaman_book_no', 'seaman_book_issue_date', 'seaman_book_expiry_date',
            'seaman_book_issued_by', 'seaman_book_place_of_issue',
        )

        extra_kwargs = {
            "password": {"write_only": True},
            "email": {
                "required": True,
                "allow_blank": False,
                "validators": [
                    validators.UniqueValidator(
                        Users.objects.all(),
                        message="This email is already registered."
                    )
                ]
            }
        }

    def to_internal_value(self, data):
        if 'first_name' in data:
            full_name = str(data.get('first_name') or '').strip()
            if ' ' in full_name:
                if hasattr(data, 'copy'):
                    data = data.copy()
                else:
                    data = dict(data)
                parts = full_name.split(' ', 1)
                data['first_name'] = parts[0]
                data['middle_name'] = parts[1] if len(parts) > 1 else ''

        # Same nationality case normalization as UsersSerializer --
        # users created via the signup flow have hit the same
        # "EGYPTIAN is not a valid choice" error otherwise.
        if 'nationality' in data and data['nationality'] is not None:
            raw_n = data['nationality']
            if isinstance(raw_n, str):
                from api.models import Nationality
                _nat_lookup = {v.lower(): v for v, _ in Nationality.choices}
                canonical = _nat_lookup.get(raw_n.strip().lower())
                if canonical and canonical != raw_n:
                    if hasattr(data, 'copy'):
                        data = data.copy()
                    else:
                        data = dict(data)
                    data['nationality'] = canonical

        # Pre-process 'application_for_position' if it's a list or an ID
        if 'application_for_position' in data:
            val = data.get('application_for_position')
            # Handle list input
            if isinstance(val, list):
                val = val[0] if len(val) > 0 else None
            
            if val:
                from api.models import Rank
                rank_obj = None
                # Handle ID input (integer or numeric string)
                if isinstance(val, int) or (isinstance(val, str) and str(val).isdigit()):
                    rank_obj = Rank.objects.filter(id=int(val)).first()
                # Handle string name input
                elif isinstance(val, str):
                    rank_obj = Rank.objects.filter(name__iexact=val).first()
                
                if rank_obj:
                    if hasattr(data, 'copy'):
                        data = data.copy()
                    else:
                        data = dict(data)
                    data['application_for_position'] = rank_obj.name
                else:
                    # Fallback to the string value if no rank found
                    if hasattr(data, 'copy'):
                        data = data.copy()
                    else:
                        data = dict(data)
                    data['application_for_position'] = str(val)

        return super().to_internal_value(data)

    def create(self, validated_data):
        password = validated_data.pop('password')
        # Belt and braces for the public endpoint: the field is read-only
        # above, but force the role in the DB row too so a staff account
        # can never originate from a self-registration.
        validated_data['role'] = 'Employee'
        user = Users(**validated_data)
        user.set_password(password)
        user.save()
        return user

class DocumentSerializer(serializers.ModelSerializer):
    title = serializers.CharField(required=False)
    file = serializers.FileField(required=False, allow_null=True)
    generated_id = serializers.SerializerMethodField()
    company_name = serializers.CharField(source='company.company_name', read_only=True)
    job_position_details = serializers.SerializerMethodField()
    job_position_name = serializers.CharField(source='job_position.rank.name', read_only=True)
    # Human-readable basename of the uploaded file. The `file` URL itself
    # is URL-encoded by Django's storage backend (so a CV named
    # "سي.pdf" is stored at /media/documents/%D8%B3%D9%8A.pdf). Frontends
    # that display `instance.file` directly end up showing the raw
    # percent-encoded string in the table. `filename` is the
    # URL-decoded basename so the UI can render the original name.
    filename = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = ['id', 'user', 'title', 'file', 'filename', 'created_at', 'updated_at', 'name', 'email', 'phone_number', 'position', 'position_id', 'status', 'generated_id', 'company', 'company_name', 'job_position', 'job_position_name', 'job_position_details', 'contract']
        read_only_fields = ['user', 'contract', 'created_at', 'updated_at']

    def to_representation(self, instance):
        representation = super().to_representation(instance)
        pos_value = instance.position
        pos_id = instance.position_id

        # Keep 'position' as a string for the UI to prevent React rendering errors
        # Provide 'position_id' as a separate field for logic/IDs
        if pos_value or pos_id:
            from api.models import Rank
            # Sync name/ID if one is missing
            rank = Rank.objects.filter(name__iexact=pos_value).first() if pos_value else None

            representation['position'] = pos_value or (rank.name if rank else None)
            representation['position_id'] = pos_id or (rank.id if rank else None)

        # --- Backfill `name` from the linked user when the stored snapshot
        # is just a single word (the legacy "Omar" bug) and the user has a
        # longer full_name on file. The Document model stores its own `name`
        # snapshot at upload time, but CV parsers historically extracted
        # only the first name. Without this fallback, the Applicants table
        # would forever show truncated names for legacy rows.
        stored_name = (representation.get('name') or '').strip()
        user = instance.user
        if user and not stored_name:
            representation['name'] = user.full_name or user.first_name or ''
        elif user and user.full_name and len(user.full_name.split()) > len(stored_name.split()):
            representation['name'] = user.full_name

        return representation

    def get_filename(self, obj):
        """
        URL-decoded basename of the uploaded file. Django's storage backend
        stores the path with percent-encoded non-ASCII characters (e.g.
        "سي.pdf" becomes "%D8%B3%D9%8A.pdf"). When the frontend renders
        `instance.file` directly, the table shows the raw encoded string.
        This method decodes the path so the UI can show the original name.
        """
        import os
        from urllib.parse import unquote
        if not obj.file:
            return None
        try:
            # obj.file.name is the relative storage path (e.g.
            # "documents/%D8%B3%D9%8A.pdf"). Take the basename and
            # URL-decode the percent-escapes.
            return unquote(os.path.basename(obj.file.name))
        except Exception:
            return None
    
    def to_internal_value(self, data):
        # Make data mutable for field aliasing below.
        # Avoid QueryDict.copy() which deep-copies and crashes on file uploads
        # (BufferedRandom objects cannot be pickled).
        if hasattr(data, 'lists'):
            new_data = {}
            for key in data:
                values = data.getlist(key)
                new_data[key] = values if len(values) > 1 else values[0]
            data = new_data
        elif hasattr(data, 'copy'):
            data = data.copy()
        else:
            data = dict(data)

        if 'rank_ids' in data and 'position' not in data:
            data['position'] = data['rank_ids']
        
        if 'first_name' in data and 'name' not in data:
            data['name'] = data['first_name']

        if 'phone' in data and 'phone_number' not in data:
            data['phone_number'] = data['phone']

        # Pre-process 'position' if it's a list or an ID
        if 'position' in data:
            pos_val = data.get('position')
            from api.models import Rank
            rank_obj = None

            # Handle list input (try each item until a valid Rank is found)
            if isinstance(pos_val, list):
                for item in pos_val:
                    if isinstance(item, int) or (isinstance(item, str) and str(item).isdigit()):
                        data['position_id'] = int(item)
                        rank_obj = Rank.objects.filter(id=int(item)).first()
                    elif isinstance(item, str):
                        rank_obj = Rank.objects.filter(name__iexact=item).first()
                    if rank_obj:
                        break
                
                if rank_obj:
                    data['position'] = rank_obj.name
                    data['position_id'] = rank_obj.id
                elif len(pos_val) > 0:
                    # Fallback: find the first string that isn't just a number (the label)
                    label = None
                    for item in pos_val:
                        if isinstance(item, str) and not str(item).isdigit():
                            label = item
                            break
                    data['position'] = label if label else str(pos_val[0])
            
            else:
                # Handle single ID or Name input
                if isinstance(pos_val, int) or (isinstance(pos_val, str) and str(pos_val).isdigit()):
                    data['position_id'] = int(pos_val)
                    rank_obj = Rank.objects.filter(id=int(pos_val)).first()
                elif isinstance(pos_val, str):
                    rank_obj = Rank.objects.filter(name__iexact=pos_val).first()
                
                if rank_obj:
                    data['position'] = rank_obj.name
                    data['position_id'] = rank_obj.id
                else:
                    data['position'] = str(pos_val)

        # Auto-fill company and position if job_position is provided
        if 'job_position' in data and data['job_position']:
            try:
                # Handle both integer IDs and potential string inputs
                jp_id = data.get('job_position')
                if isinstance(jp_id, str) and not jp_id.isdigit():
                    # If it's a string name, try to find a matching rank position
                    from companies.models import JobOrderPosition
                    job_pos = JobOrderPosition.objects.filter(rank__name__iexact=jp_id).first()
                else:
                    from companies.models import JobOrderPosition
                    job_pos = JobOrderPosition.objects.get(id=jp_id)

                if job_pos:
                    if hasattr(data, 'copy'):
                        data = data.copy()
                    else:
                        data = dict(data)
                    
                    if 'company' not in data and job_pos.job_order and job_pos.job_order.company:
                        data['company'] = job_pos.job_order.company.id
                    if 'position' not in data and job_pos.rank:
                        data['position'] = job_pos.rank.name
                    if not data.get('title'):
                        company_name = job_pos.job_order.company.company_name if job_pos.job_order and job_pos.job_order.company else "Unknown Company"
                        rank_name = job_pos.rank.name if job_pos.rank else "Unknown Position"
                        data['title'] = f"Application for {rank_name} at {company_name}"
            except (JobOrderPosition.DoesNotExist, ValueError, TypeError):
                pass

        return super().to_internal_value(data)

    def validate(self, attrs):
        # If title is not provided, use the filename
        if not attrs.get('title') and attrs.get('file'):
            attrs['title'] = attrs['file'].name
            
        request = self.context.get('request')
        
        # 1. Security for Authenticated Employees: Enforce their own registered name and email
        if request and request.user and request.user.is_authenticated and request.user.role == 'Employee':
            registered_full_name = f"{request.user.first_name or ''} {request.user.middle_name or ''}".strip()
            registered_email = (request.user.email or '').strip().lower()
            
            # Reject if the submitted email does not match the registered email
            submitted_email = attrs.get('email', '').strip().lower()
            if submitted_email and submitted_email != registered_email:
                from rest_framework.exceptions import ValidationError
                raise ValidationError({
                    'email': f"You must use your registered email address ({request.user.email}). Quick Apply only accepts the email you registered with."
                })
            
            # Reject if the submitted name does not match the registered name
            submitted_name = attrs.get('name', '').strip().lower()
            if submitted_name and submitted_name != registered_full_name.lower():
                from rest_framework.exceptions import ValidationError
                raise ValidationError({
                    'name': f"You must use your registered name ({registered_full_name}). Quick Apply only accepts the name you registered with."
                })
            
            # Always enforce the registered profile data
            attrs['name'] = registered_full_name
            attrs['email'] = request.user.email
                
        # 2. Security for Unauthenticated Users (Quick Apply): Reject if email belongs to a registered user
        # Skip this check for authenticated admins/HR/recruiters doing updates
        elif not request or not request.user or not request.user.is_authenticated:
            email = attrs.get('email')
            
            if email:
                from api.models import Users
                existing_user = Users.objects.filter(email__iexact=email).first()
                if existing_user:
                    # If the email is already registered, the user must log in first
                    # They cannot submit a Quick Apply as a guest with a registered email
                    from rest_framework.exceptions import ValidationError
                    raise ValidationError({
                        'email': f"The email '{email}' is already registered. Please log in first and then submit your application using your registered account."
                    })
        return attrs

    def get_generated_id(self, obj):
        request = self.context.get('request')
        if not request or not request.user:
            return None
        
        # Check Role of the viewer
        has_permission = request.user.is_authenticated and getattr(request.user, 'role', '') in ['Admin', 'HR Manager', 'Recruiter', 'admin'] or getattr(request.user, 'is_superuser', False)
        if not request.user.is_authenticated or not has_permission:
            return None
            
        # Check Status of the document
        if obj.status == 'Active':
            return obj.user.generated_id
            
        return None

    def get_job_position_details(self, obj):
        if not obj.job_position:
            return None
        pos = obj.job_position
        return {
            'id': pos.id,
            'job_position_name': pos.rank.name if pos.rank else None,
            'quantity': pos.quantity,
            'salary_min': str(pos.salary_min) if pos.salary_min else None,
            'salary_max': str(pos.salary_max) if pos.salary_max else None,
            'currency': pos.currency,
            'contract_duration_months': pos.contract_duration_months,
            'remarks': pos.remarks
        }


class UserLanguageSerializer(serializers.ModelSerializer):
    class Meta:
        model = UserLanguage
        fields = [
            'id', 'user', 'language', 'general_remarks',
            'speaking_level', 'writing_level', 'reading_level',
            'cefr_level', 'cefr_description', 'attachment',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']

    def validate_language(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError("Language field cannot be empty.")
        return value


class PersonalDocumentSerializer(serializers.ModelSerializer):
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = PersonalDocument
        fields = [
            'id', 'user', 'document_type', 'document_number',
            'issue_date', 'expiry_date', 'issuing_country', 'issued_by',
            'place_of_issue', 'file', 'download_url',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at', 'download_url']
        extra_kwargs = {'user': {'required': False}}

    def get_download_url(self, obj):
        if getattr(obj, 'file', None) and getattr(obj, 'user', None):
            path = f"/api/users/{obj.user.id}/download-personal-document/{obj.id}/"
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(path)
            return path
        return None

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        if instance.file and instance.user:
            ret['file'] = self.get_download_url(instance)
        return ret


from .models import NextOfKin

class NextOfKinSerializer(serializers.ModelSerializer):
    class Meta:
        model = NextOfKin
        fields = [
            'id', 'user', 'full_name', 'relationship',
            'address_country', 'phone', 'phone2', 'email',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['created_at', 'updated_at']
        extra_kwargs = {
            'user': {'required': False}
        }


# =====================
# DECLARATION SERIALIZERS
# =====================
from .models import Declaration

class AdminAttachmentSerializer(serializers.ModelSerializer):
    """
    Serializer for the AdminAttachment model — admin-uploaded
    files (PDF / DOCX / images) linked to a specific seafarer
    and optionally to a CV submission.

    This is the PERSON-scoped replacement for the earlier
    contract-scoped `Document.admin_attachments` design. The frontend
    hits `/api/users/<id>/admin-attachments/` to list and POST.

    File type validation (PDF / DOCX / common image formats) is
    enforced in `validate_file` so a wrong-extension upload
    returns 400 instead of silently saving a useless file.
    """
    ALLOWED_CONTENT_TYPES = (
        # PDFs
        "application/pdf",
        # Word documents
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        # Images
        "image/jpeg",
        "image/png",
        "image/jpg",
        "image/gif",
        "image/webp",
    )

    download_url = serializers.SerializerMethodField()
    filename = serializers.CharField(read_only=True)
    content_type = serializers.CharField(read_only=True)
    size_bytes = serializers.IntegerField(read_only=True)

    class Meta:
        from api.models import AdminAttachment  # local import — model lives below
        model = AdminAttachment
        fields = [
            "id",
            "user",
            "cv_submission",
            "uploaded_by",
            "title",
            "file",
            "download_url",
            "filename",
            "content_type",
            "size_bytes",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "user",            # always derived from the URL
            "uploaded_by",      # always set server-side from request.user
            "created_at",
            "updated_at",
            "download_url",
            "filename",
            "content_type",
            "size_bytes",
        ]
        extra_kwargs = {
            "file": {"required": True, "allow_null": False},
            "title": {"required": False, "allow_blank": True},
            "cv_submission": {"required": False, "allow_null": True},
        }

    def get_download_url(self, obj):
        request = self.context.get("request")
        if not obj.file or not request:
            return None
        return request.build_absolute_uri(obj.file.url)

    def validate_file(self, value):
        """Reject any file whose content type is not in the
        allow-list. Uses mimetypes on the file name as a fallback
        for the case where Django can't sniff the content type
        (e.g. uploads that arrive without a browser-supplied
        content_type header)."""
        import mimetypes
        ct = (getattr(value, "content_type", "") or "").lower()
        if not ct:
            ct = (mimetypes.guess_type(value.name)[0] or "").lower()
        if ct not in self.ALLOWED_CONTENT_TYPES:
            raise serializers.ValidationError(
                f"Unsupported file type '{ct}'. Allowed: "
                f"PDF, DOC, DOCX, JPG, JPEG, PNG, GIF, WEBP."
            )
        return value


class DeclarationSerializer(serializers.ModelSerializer):
    """
    Serializer for Declaration model.
    Includes user information for display purposes.
    """
    user_name = serializers.SerializerMethodField()
    user_email = serializers.SerializerMethodField()

    # Accept the same date formats as the rest of the project
    # (YYYY-MM-DD, DD-MM-YYYY, MM-DD-YYYY, DD/MM/YYYY, MM/DD/YYYY)
    # so the frontend doesn't have to massage the format.
    declaration_date = FlexibleDateField(required=False, allow_null=True)

    class Meta:
        model = Declaration
        fields = [
            'id',
            'user',
            'user_name',
            'user_email',
            # Question 1: Disease
            'has_disease',
            'disease_details',
            # Question 2: Accident
            'has_accident',
            'accident_details',
            # Question 3: Psychiatric Treatment
            'has_psychiatric_treatment',
            'psychiatric_treatment_details',
            # Question 4: Addiction
            'has_addiction',
            'addiction_details',
            # Consent and Signature
            'consent_given',
            'declaration_place',
            'declaration_date',
            'signature',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['created_at', 'updated_at']
        extra_kwargs = {
            'user': {'required': False}  # Will be set automatically for employees
        }
    
    def get_user_email(self, obj):
        """Return user email safely"""
        return obj.user.email if obj.user else ""
    
    def get_user_name(self, obj):
        """Return full name of the user"""
        if not obj.user:
            return ""
        first = obj.user.first_name or ""
        middle = obj.user.middle_name or ""
        last = getattr(obj.user, 'last_name', '') or ""
        return f"{first} {middle} {last}".strip()
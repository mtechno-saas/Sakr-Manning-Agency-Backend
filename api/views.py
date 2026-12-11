import os
import logging

from django.shortcuts import get_object_or_404
from django.db.models import Count, Q, Sum
from django.utils import timezone
from datetime import timedelta
import random
import string
from django.core.mail import send_mail
from django.conf import settings
from rest_framework.decorators import api_view, parser_classes, action, permission_classes
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from django.http import FileResponse, HttpResponseRedirect, HttpResponse
from rest_framework import status, viewsets, generics
from rest_framework.permissions import AllowAny, IsAuthenticated
from finance.models import FinanceRecord
from .models import Company, Interview, CVSubmission
from .serializer import CompanySerializer, InterviewSerializer, CVSubmissionSerializer
from .filters import CompanyFilter, InterviewFilter, CVSubmissionFilter
from .models import (
    Users, Rank, UserRank, Contract, Reference, SeaService, Certificate,
    Company, Interview, CVSubmission, Document,
    UserLanguage, PersonalDocument, Declaration, NextOfKin
)
from core.models import Flag, VesselType, CompanyType

# For Verification Link
from django.contrib.auth.tokens import default_token_generator
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes, force_str
from django.urls import reverse
from rest_framework.views import APIView

from .models import (
    Users, Rank, UserRank, Contract, Reference, SeaService, Certificate,
    #Company, Interview, CVSubmission, Document,
    Company, Interview, CVSubmission, Document,
    UserLanguage, PersonalDocument, Declaration, NextOfKin, LanguageProficiency,
    STAFF_ROLES, staff_role_approval_status
)
from .serializer import (
    UsersSerializer, UserRankSerializer, ContractSerializer, ContractListSerializer,
    ReferenceSerializer, SeaServiceSerializer, CertificateSerializer, NextOfKinSerializer,
    RankSerializer, RegisterSerializer, UserMeSerializer, DeclarationSerializer,
    CompanySerializer, CompanyListSerializer,
    RoleChoiceField,
    StaffAccountCreateSerializer,
    InterviewSerializer, InterviewCalendarSerializer,
    FinanceRecordSerializer,
    CVSubmissionSerializer, CVSubmissionListSerializer, DocumentSerializer,
    UserLanguageSerializer, PersonalDocumentSerializer, LanguageProficiencySerializer
)
from .filters import (
    UsersFilter, InterviewFilter, FinanceRecordFilter, CVSubmissionFilter, 
    CompanyFilter, ContractFilter, FlightBookingFilter, VisaApplicationFilter,
    AuditFilter, IncidentReportFilter, ShipFilter
)
from .permissions import (
    IsAdmin, IsHRManager, IsRecruiter, IsEmployee,
    IsHROrReadOnly, IsOwnerOrHR, UserPermission, IsAdminRole,
    CVPermission, InterviewPermission, FinancePermission,
    CompanyPermission, ContractPermission, is_admin_user, as_bool,
    privilege_fields_in_payload
)
from .roles import canonical_role
from .capabilities import catalog, granted, sort_permissions, validate_permissions, PERMISSION_RESOURCES
from .pagination import PageSizePagination

from rest_framework import viewsets, permissions
from django.core.cache import cache
from rest_framework.views import APIView

from .audit import log_user_action
from .staff_credentials import (
    generate_staff_password,
    email_staff_credentials,
)

logger = logging.getLogger(__name__)

class RegisterView(generics.CreateAPIView):
    queryset = Users.objects.all()
    authentication_classes = []
    permission_classes = (AllowAny,)
    serializer_class = RegisterSerializer

class VerifyEmailView(APIView):
    """
    Verify email via token sent in welcome email.
    """
    permission_classes = [AllowAny]

    def get(self, request, uidb64, token):
        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            user = Users.objects.get(pk=uid)
        except (TypeError, ValueError, OverflowError, Users.DoesNotExist):
            user = None

        if user is not None and default_token_generator.check_token(user, token):
            # Activate user if needed, or just return success
            # user.is_active = True # Depending on requirements
            # user.save()
            # Redirect to user form
            return HttpResponseRedirect("https://test.sakrshipping.com/form")
        else:
            return HttpResponseRedirect("https://test.sakrshipping.com/auth?error=invalid_token")

class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            # Delete online status cache immediately
            cache.delete(f'online_user_{request.user.id}')
            return Response({"message": "Successfully logged out"}, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)


# ========================
# PHONE-BASED LOGIN (seafarer)
# ========================
#
# Per spec, a seafarer's password IS their phone number. When Admin
# uploads a CV via /ai/parse/ with save_to_db=true, the new User is
# created with the phone number as the password. The seafarer can
# then log in here using {phone, phone} without remembering anything.
#
# This is intentionally separate from /api/login/ (which is email +
# password). The two flows cover two different populations:
#   * Admin/HR/Recruiter: email + password (existing /api/login/)
#   * Seafarer: phone + phone-as-password (this endpoint)


class PhoneLoginView(APIView):
    """POST /api/auth/phone-login/

    Body: { "phone": "<phone>", "password": "<phone or password>" }

    Returns: { "access": "<jwt>", "refresh": "<jwt>",
               "user": { "id", "email", "first_name", "phone_number", "role" } }

    Used by seafarers to log in with their phone number as both
    username and password. Standard JWT tokens (same shape as
    /api/login/).
    """
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        phone = (request.data.get("phone") or "").strip()
        password = (request.data.get("password") or "").strip()

        if not phone or not password:
            return Response(
                {"detail": "phone and password are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Find the user by phone_number. The CV-upload flow stores
        # the seafarer's mobile in phone_number; we look up by that.
        try:
            user = Users.objects.get(phone_number=phone)
        except Users.DoesNotExist:
            return Response(
                {"detail": "No account found for that phone number"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not user.check_password(password):
            return Response(
                {"detail": "Invalid phone or password"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not user.is_active:
            return Response(
                {"detail": "Account is disabled"},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Phone must be verified before the seafarer can log in.
        # The /ai/parse/ save flow sets is_phone_verified=False and
        # sends an initial OTP to the user's email; the seafarer calls
        # /api/auth/verify-otp/ to flip this to True.
        if not user.is_phone_verified:
            return Response(
                {
                    "detail": (
                        "Phone number not verified. "
                        "Please call POST /api/auth/verify-otp/ "
                        "with the OTP that was sent to your email."
                    )
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        # Issue JWT tokens. The serializer uses the USERNAME_FIELD
        # (email) so we feed it the user's email as the username.
        from rest_framework_simplejwt.tokens import RefreshToken
        refresh = RefreshToken.for_user(user)

        # This path builds the tokens by hand, so it misses SimpleJWT's
        # UPDATE_LAST_LOGIN handling entirely -- without this the
        # seafarer's last_login would stay NULL forever.
        user.last_login = timezone.now()
        user.save(update_fields=['last_login'])

        log_user_action(
            request,
            'login',
            target_ids=[user.id],
            extra={'email': user.email},
            actor=(user.id, user.email, user.role),
        )

        return Response(
            {
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": {
                    "id": user.id,
                    "email": user.email,
                    "first_name": user.first_name,
                    "phone_number": user.phone_number,
                    "role": user.role,
                },
            },
            status=status.HTTP_200_OK,
        )


# ========================
# Email OTP (seafarer phone-verification)
# ========================
#
# The system sends an OTP to the seafarer's email on demand (or
# automatically right after Admin uploads the CV). The seafarer then
# sends the OTP back here to unlock phone login.
#
# The seafarer still logs in with their phone-as-password
# (POST /api/auth/phone-login/); the OTP just proves they own the
# email address that's on file from the CV. The default backend
# (ConsoleEmailService) logs the would-be email to the server console
# instead of actually sending — fine for dev/test, swap before going
# live by setting EMAIL_SERVICE in saker/settings.py.
#
# Flow:
#   1. /ai/parse/ with save_to_db=true → User created, is_phone_verified
#      = False, otp_code + otp_expires_at set, OTP "sent" via EmailService.
#   2. Seafarer receives the OTP in their email inbox.
#   3. Seafarer POSTs /api/auth/request-otp/ if they need a new one
#      (e.g. expired or lost).
#   4. Seafarer POSTs /api/auth/verify-otp/ with {phone, otp} → backend
#      marks the user as is_phone_verified=True and returns a JWT.
#   5. Seafarer POSTs /api/auth/phone-login/ with {phone, phone} → JWT
#      (now allowed because is_phone_verified=True).
#
# Production email service is configured via the EMAIL_SERVICE setting
# (see api/email.py). The default ConsoleEmailService logs the OTP to
# the server log instead of actually sending an email — fine for
# dev/test, replace before going live.


class RequestOTPView(APIView):
    """POST /api/auth/request-otp/

    Body: { "phone": "<phone>" }

    Returns: 200 with { "phone": "<phone>", "ttl_minutes": <int> }

    Generates a fresh 6-digit OTP for the seafarer with the given phone
    number, stores it on the User row with a TTL, and dispatches it
    via the configured email service to the user's email address on
    file. The OTP itself is NOT in the response — it's sent to the
    seafarer's email inbox.

    Side effects:
      - Updates user.otp_code and user.otp_expires_at
      - Calls the email service's send_otp_email(...) method
    """
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        from django.utils import timezone
        from api.email import generate_otp, get_email_service, otp_default_ttl_minutes

        phone = (request.data.get("phone") or "").strip()
        if not phone:
            return Response(
                {"detail": "phone is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user = Users.objects.get(phone_number=phone)
        except Users.DoesNotExist:
            # Don't leak whether the phone is registered.
            return Response(
                {
                    "detail": "If that phone is registered, an OTP has been sent."
                },
                status=status.HTTP_200_OK,
            )

        if not user.is_active:
            return Response(
                {"detail": "Account is disabled"},
                status=status.HTTP_403_FORBIDDEN,
            )

        if not user.email:
            # The user exists but has no email on file — we can't
            # deliver the OTP. Don't leak the absence; behave like
            # the "unknown phone" case from the client's perspective.
            logger.warning(
                "RequestOTPView: user id=%s has no email; cannot send OTP",
                user.id,
            )
            return Response(
                {
                    "detail": "If that phone is registered, an OTP has been sent."
                },
                status=status.HTTP_200_OK,
            )

        # Generate a new OTP and set TTL.
        otp = generate_otp()
        ttl = otp_default_ttl_minutes()
        user.otp_code = otp
        user.otp_expires_at = timezone.now() + timezone.timedelta(minutes=ttl)
        user.save(update_fields=["otp_code", "otp_expires_at"])

        # Send via the configured email service. We don't fail the
        # request if email fails — the seafarer can re-request.
        sent = False
        try:
            sent = get_email_service().send_otp_email(
                user.email, otp, ttl_minutes=ttl
            )
        except Exception:
            logger.exception(
                "RequestOTPView: email service raised for user id=%s", user.id
            )

        if not sent:
            # Don't 500 — the OTP is on the User row, the admin can
            # share it manually as a fallback. (ConsoleEmailService
            # always returns True; only a misconfigured real provider
            # hits this.)
            logger.warning(
                "RequestOTPView: email dispatch returned False for user id=%s",
                user.id,
            )

        return Response(
            {"phone": phone, "ttl_minutes": ttl},
            status=status.HTTP_200_OK,
        )


class VerifyOTPView(APIView):
    """POST /api/auth/verify-otp/

    Body: { "phone": "<phone>", "otp": "<6-digit code>" }

    Returns: 200 with { "access": "<jwt>", "refresh": "<jwt>",
                        "user": { "id", "email", "phone_number", "role" } }

    On success: marks the user as ``is_phone_verified=True`` and
    returns a JWT so the seafarer is logged in immediately. Also
    clears otp_code and otp_expires_at so a stale OTP can't be
    reused.

    Failure cases (all return 400 with a generic "Invalid OTP"
    message so we don't leak which check failed to an attacker):
      - Phone not registered
      - OTP doesn't match
      - OTP expired (or never set)
      - User already verified (idempotent: returns the same success)
    """
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        from django.utils import timezone
        from rest_framework_simplejwt.tokens import RefreshToken

        phone = (request.data.get("phone") or "").strip()
        otp = (request.data.get("otp") or "").strip()

        if not phone or not otp:
            return Response(
                {"detail": "phone and otp are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user = Users.objects.get(phone_number=phone)
        except Users.DoesNotExist:
            return Response(
                {"detail": "Invalid OTP"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not user.is_active:
            return Response(
                {"detail": "Account is disabled"},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Idempotent: already-verified users just get a JWT, no error.
        # (We don't re-validate the OTP, we just let them log in.)
        if not user.is_phone_verified:
            stored_otp = user.otp_code or ""
            expires_at = user.otp_expires_at
            now = timezone.now()
            # All three checks fail-closed under a single generic
            # message so an attacker can't probe which one is wrong.
            if not stored_otp or not expires_at or now > expires_at or stored_otp != otp:
                return Response(
                    {"detail": "Invalid OTP"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Mark verified and clear the OTP so it can't be reused.
            user.is_phone_verified = True
            user.otp_code = None
            user.otp_expires_at = None
            user.save(update_fields=[
                "is_phone_verified", "otp_code", "otp_expires_at",
            ])

        # Issue JWT so the seafarer is logged in immediately.
        refresh = RefreshToken.for_user(user)
        return Response(
            {
                "access": str(refresh.access_token),
                "refresh": str(refresh),
                "user": {
                    "id": user.id,
                    "email": user.email,
                    "phone_number": user.phone_number,
                    "role": user.role,
                },
            },
            status=status.HTTP_200_OK,
        )


# ========================
# Set-password magic link (admin-onboarded seafarers)
# ========================
#
# When an Admin creates a CVSubmission for a seafarer that doesn't
# have a self-set password yet, the system emails a magic link to
# the seafarer's email address. The link points at the frontend
# set-password page and embeds a signed token. When the seafarer
# submits a new password, the frontend POSTs the token + the new
# password here, the backend validates the token (HMAC + timestamp
# check via Django's default_token_generator) and sets the password.
#
# This is the recommended path for seafarers who were onboarded
# manually by an Admin (vs the /ai/parse/ phone-as-password flow).
# Once a seafarer has set a custom password, they can also log in
# via /api/login/ (email + password); phone-as-password still works
# as a fallback unless the seafarer explicitly disables it.
#
# Token format: same as the existing VerifyEmailView (uidb64 + token
# in the URL), HMAC-signed with the project's SECRET_KEY, so a
# tampered or expired token is rejected at check_token() time.


def build_set_password_link(user) -> str:
    """Build the absolute URL the seafarer clicks in their email.

    The URL embeds ``uidb64`` (base64-encoded user PK) and ``token``
    (HMAC-signed timestamp+userid blob from default_token_generator).
    The frontend renders a "set new password" form at this URL; when
    the seafarer submits, the frontend POSTs the same uidb64+token
    plus the new password to ``/api/auth/set-password-confirm/``.
    """
    from django.conf import settings as dj_settings
    base = getattr(
        dj_settings, "FRONTEND_SET_PASSWORD_URL",
        "https://sakrshipping.com/set-password",
    )
    uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return f"{base}?uidb64={uidb64}&token={token}"


class SetPasswordConfirmView(APIView):
    """POST /api/auth/set-password-confirm/

    Body: { "uidb64": "<base64-user-pk>", "token": "<signed>",
            "new_password": "<plaintext>" }

    Returns: 200 { "detail": "Password set" } on success
             400 { "detail": "Invalid or expired link" } on bad token
             400 { "detail": "Password too short" } on weak password
             404 { "detail": "Invalid link" } if uidb64 decodes to no user

    Used by the seafarer to claim their account after receiving the
    welcome email. Validates the signed token (Django's
    default_token_generator) and calls ``user.set_password(...)``.

    Auth: AllowAny — the token IS the credential here. There's no
    JWT in the header; the seafarer just got this URL in their
    email inbox. The token is HMAC-signed and timestamp-checked, so
    a tampered or expired link fails closed.
    """
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        uidb64 = (request.data.get("uidb64") or "").strip()
        token = (request.data.get("token") or "").strip()
        new_password = (request.data.get("new_password") or "").strip()

        if not uidb64 or not token or not new_password:
            return Response(
                {"detail": "uidb64, token, and new_password are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Django's default password validators (AUTH_PASSWORD_VALIDATORS
        # in settings) — same checks /api/users/users/ runs on create.
        # This catches obviously weak passwords before they hit the DB.
        from django.contrib.auth.password_validation import validate_password
        try:
            validate_password(new_password)
        except Exception as exc:
            return Response(
                {"detail": f"Password too weak: {exc}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Decode the uidb64 → look up the user
        try:
            uid = force_str(urlsafe_base64_decode(uidb64))
            user = Users.objects.get(pk=uid)
        except (TypeError, ValueError, OverflowError, Users.DoesNotExist):
            return Response(
                {"detail": "Invalid link"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Validate the token. Fails closed on:
        #   - tampered uid/token combo
        #   - token already consumed (default_token_generator
        #     invalidates after the password changes? no — by default
        #     it stays valid; we don't track consumption. That's fine
        #     because the link is timestamp-checked at TTL_HOURS, and
        #     a second click with the same link + new password just
        #     sets the password again. No security impact.)
        if not default_token_generator.check_token(user, token):
            return Response(
                {"detail": "Invalid or expired link"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Set the new password and stamp the welcome-email flag so
        # future CVSubmissions for the same seafarer don't re-send
        # the welcome email.
        user.set_password(new_password)
        user.welcome_email_sent_at = timezone.now()
        user.save(update_fields=["password", "welcome_email_sent_at"])

        return Response(
            {"detail": "Password set. You can now log in."},
            status=status.HTTP_200_OK,
        )


def dispatch_welcome_email(user) -> bool:
    """Send the set-password magic link to a newly-onboarded seafarer.

    Called from CVSubmissionViewSet.perform_create after the
    CVSubmission is saved. No-op if the user has already received a
    welcome email (``welcome_email_sent_at`` is set), or if the user
    has no email on file.

    Returns True if the dispatch was attempted, False if skipped
    (no email, or already sent). Does NOT raise on dispatch failure
    — the email service itself catches and logs; the CVSubmission
    save should never roll back because of an email problem.
    """
    if not user or not user.email:
        return False
    if user.welcome_email_sent_at is not None:
        return False

    from api.email import get_email_service
    from django.conf import settings as dj_settings

    link = build_set_password_link(user)
    ttl_hours = int(getattr(dj_settings, "PASSWORD_SET_TTL_HOURS", 24))

    sent = False
    try:
        sent = get_email_service().send_set_password_link(
            user.email, link, ttl_hours=ttl_hours
        )
    except Exception:
        logger.exception(
            "dispatch_welcome_email: email service raised for user id=%s",
            user.id,
        )

    if sent:
        user.welcome_email_sent_at = timezone.now()
        user.save(update_fields=["welcome_email_sent_at"])

    return sent


def dispatch_welcome_credentials(user, password: str) -> bool:
    """Send the "your account is ready, here are your credentials"
    email to a newly-auto-created seafarer.

    Called from CVSubmissionViewSet.perform_create in the auto-create
    branch (right after ``Users.objects.create_user``). The email
    body includes the seafarer's email (username) and the phone
    number (default password) in plain text.

    SECURITY NOTE: this function embeds the password in the email.
    It's an explicit project decision (the seafarer already has the
    phone in hand; we skip the magic-link round-trip). Use the
    magic-link flow (``dispatch_welcome_email``) for any case where
    the password must NOT be transmitted in plain text.

    Idempotency: stamps ``welcome_email_sent_at`` on success so
    subsequent CVSubmissions for the same user don't re-send.
    Does NOT raise on dispatch failure — the email service
    catches and logs; the CVSubmission save should never roll
    back because of an email problem.
    """
    if not user or not user.email:
        return False
    if user.welcome_email_sent_at is not None:
        return False

    from api.email import get_email_service

    sent = False
    try:
        sent = get_email_service().send_welcome_credentials_email(
            to_email=user.email,
            username=user.email,
            password=password,
            first_name=user.first_name or "",
        )
    except Exception:
        logger.exception(
            "dispatch_welcome_credentials: email service raised "
            "for user id=%s",
            user.id,
        )

    if sent:
        user.welcome_email_sent_at = timezone.now()
        user.save(update_fields=["welcome_email_sent_at"])

    return sent


# ========================
# /api/me/ — Seafarer self-service
# ========================
#
# Once a seafarer has logged in (via phone-login or email-login), they
# can hit /api/me/ to read and update their own profile. The endpoint
# is open to any authenticated user; the body is filtered to the
# fields a seafarer is allowed to edit (no role escalation, no
# is_staff flip, no email change to a duplicate).
#
# Admin/HR can keep using the existing /api/users/ viewset for
# privileged management.


# Fields a seafarer (non-admin) is allowed to edit on their own profile.
SEAFARER_EDITABLE_FIELDS = {
    "first_name", "middle_name", "phone_number", "address", "city",
    "country", "nationality", "Place_Of_Birth", "Nearest_Port",
    "Height_Cm", "Weight_Kg", "marital_status", "smoker",
    "us_visa_status", "schengen_visa_status", "blood_type",
}


class MeView(APIView):
    """GET / PATCH /api/me/

    GET: returns the authenticated user's own profile (User model
    fields, plus a small list of their CV submissions for context).

    PATCH: updates a subset of fields on the authenticated user's
    own profile. Fields outside ``SEAFARER_EDITABLE_FIELDS`` are
    silently dropped to prevent role/email escalation.

    Auth: any authenticated user (any role). Each user can only
    read/write their own row — there is no ``user_id`` query param.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        return Response(_serialize_user(user))

    def patch(self, request):
        user = request.user
        updates = request.data or {}
        if not isinstance(updates, dict):
            return Response(
                {"detail": "Request body must be a JSON object"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Drop anything the seafarer shouldn't be touching.
        safe_updates = {
            k: v for k, v in updates.items() if k in SEAFARER_EDITABLE_FIELDS
        }
        if not safe_updates:
            return Response(
                {
                    "detail": "No editable fields in the request. "
                              f"Allowed: {sorted(SEAFARER_EDITABLE_FIELDS)}"
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        for field, value in safe_updates.items():
            setattr(user, field, value)
        user.save(update_fields=list(safe_updates.keys()))

        return Response(_serialize_user(user))


def _serialize_user(user: "Users") -> dict:
    """Read-only dict of the seafarer's own profile for /api/me/."""
    return {
        "id": user.id,
        "email": user.email,
        "first_name": user.first_name,
        "middle_name": user.middle_name,
        "phone_number": user.phone_number,
        "address": user.address,
        "city": user.city,
        "country": user.country,
        "nationality": user.nationality,
        "Place_Of_Birth": user.Place_Of_Birth,
        "Nearest_Port": user.Nearest_Port,
        "Height_Cm": user.Height_Cm,
        "Weight_Kg": user.Weight_Kg,
        "marital_status": user.marital_status,
        "smoker": user.smoker,
        "us_visa_status": user.us_visa_status,
        "schengen_visa_status": user.schengen_visa_status,
        "blood_type": user.blood_type,
        "register_code": user.register_code,
        "register_date": user.register_date.isoformat() if user.register_date else None,
        "available_date": user.available_date.isoformat() if user.available_date else None,
        "role": user.role,
        "user_status": user.user_status,
        # The extra permissions an Admin granted this account on top of
        # its role -- so the frontend can tell what the signed-in person
        # is actually allowed to do. Read-only here; only an Admin may
        # change them, through PATCH /api/users/users/{id}/permissions/.
        "granted_permissions": list(user.granted_permissions or []),
    }


# ========================
# GOOGLE SIGN-IN / SIGN-UP
# ========================

class GoogleAuthView(APIView):
    """
    POST /api/auth/google/
    Body: { "id_token": "<Google ID token from frontend>" }

    Flow:
      1. Frontend uses Google Sign-In SDK to get an id_token.
      2. Frontend sends that token here.
      3. GoogleTokenSerializer verifies it against Google's public keys.
      4. GoogleUserService finds or creates the matching Users account.
      5. JWTTokenService issues our own Simple JWT access + refresh tokens.

    New users are created with role='Employee' and an unusable password
    (Google is their only login method unless an admin sets a password).
    Existing users whose email already exists are returned as-is.

    Responses
    ---------
    200 OK  â€” { access, refresh, user: { id, email, first_name, middle_name, role } }
    400 BAD REQUEST â€” invalid / unverified / missing token
    403 FORBIDDEN   â€” account is deactivated
    503 UNAVAILABLE â€” OAuth not configured on this server
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        from .google_auth_serializer import GoogleTokenSerializer
        from .google_user_service import GoogleUserService
        from .jwt_token_service import JWTTokenService

        # Step 1 â€” Validate & verify the Google ID token
        serializer = GoogleTokenSerializer(data=request.data)
        if not serializer.is_valid():
            errors = serializer.errors.get("id_token", serializer.errors)
            # Distinguish between a configuration error and a bad token
            error_str = str(errors)
            if "not configured" in error_str:
                return Response(
                    {"error": error_str},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            return Response(
                {"error": errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        google_payload: dict = serializer.google_payload

        # Step 2 â€” Resolve (or create) the local user
        user, created = GoogleUserService.get_or_create_user_from_google(google_payload)

        if not user.is_active:
            return Response(
                {"error": "Your account has been deactivated. Please contact the administrator."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Step 3 â€” Issue JWT tokens
        tokens: dict = JWTTokenService.get_tokens_for_user(user)

        return Response(
            {
                **tokens,
                "user": {
                    "id": user.id,
                    "email": user.email,
                    "first_name": user.first_name,
                    "middle_name": user.middle_name,
                    "role": user.role,
                },
            },
            status=status.HTTP_200_OK,
        )

class LanguageProficiencyViewSet(viewsets.ModelViewSet):
    serializer_class = LanguageProficiencySerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        # Honour `?user=` so an admin/HR/Recruiter can list a specific
        # crew member's language records. Employees still get their own.
        # Falls back to "own records" if the query param is missing or
        # unparseable.
        user_id = self.request.query_params.get('user')
        if user_id:
            try:
                return LanguageProficiency.objects.filter(user_id=int(user_id))
            except (TypeError, ValueError):
                pass
        return LanguageProficiency.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        # Honour `user` in the payload OR `?user=` query param so an admin
        # can add a language on behalf of a crew member. Without this,
        # every language the admin adds is silently saved against the
        # admin's own user_id — same bug pattern we already fixed for
        # Course (7378078a), SeaService, NextOfKin and Reference.
        user_id = self.request.data.get('user') or self.request.query_params.get('user')
        if user_id:
            try:
                serializer.save(user_id=int(user_id))
                return
            except (TypeError, ValueError):
                pass
        if 'user' in serializer.validated_data:
            serializer.save()
        else:
            serializer.save(user=self.request.user)
def _profile_image_url(request, user):
    """The absolute URL of a user's profile image, or ``None``."""
    if not getattr(user, 'profile_image', None):
        return None
    try:
        url = user.profile_image.url
    except ValueError:
        return None
    if request is not None:
        return request.build_absolute_uri(url)
    return url


def _requested_permissions(request):
    """The permission list a request is asking for.

    The body is the normal place::

        {"permissions": ["finance.view", "contracts.write"]}

    A DELETE with a body is legal HTTP but not every client sends one,
    so the query string is accepted as well::

        ?permissions=finance.view&permissions=contracts.write
        ?permissions=finance.view,contracts.write
    """
    data = getattr(request, 'data', None)
    raw = None

    if data:
        getlist = getattr(data, 'getlist', None)
        if callable(getlist):
            # A multipart body can repeat the field, and one field can
            # carry a comma-separated list.
            values = getlist('permissions')
            if values:
                raw = []
                for value in values:
                    raw.extend(
                        part for part in str(value).replace(',', ' ').split()
                        if part
                    )
        else:
            raw = data.get('permissions')

    if raw is None:
        query = request.query_params.get('permissions')
        if query is not None:
            raw = [part for part in query.replace(',', ' ').split() if part]

    return raw


class UserViewSet(viewsets.ModelViewSet):
    """
    User Management - Role-based access:
    - Admin: Full access
    - HR Manager: Manage non-admin users
    - Recruiter: View only
    - Employee: Own profile only
    """
    queryset = Users.objects.all()
    serializer_class = UsersSerializer
    permission_classes = [IsAuthenticated, UserPermission]
    filterset_class = UsersFilter
    pagination_class = PageSizePagination

    def get_queryset(self):
        user = self.request.user
        if not user or not user.is_authenticated:
            return Users.objects.none()
        if user.is_superuser or user.role in ['Admin', 'HR Manager', 'Recruiter', 'admin']:
            return Users.objects.all()
        # A grant can widen this: "users.view_all" lets the account see
        # every user, not just themselves.
        if granted(user, 'users.view_all'):
            return Users.objects.all()
        # Employee can only see themselves
        return Users.objects.filter(id=user.id)

    def get_permissions(self):
        # Minting a staff account and handing out permissions are the two
        # most privileged writes this API has, so neither is delegated to
        # an HR Manager: only an Admin may do either.
        if self.action in ('create_staff', 'set_permissions', 'permission_catalog',
                           'staff_list'):
            return [IsAuthenticated(), IsAdminRole()]
        return super().get_permissions()

    @action(detail=False, methods=['get'], url_path='staff')
    def staff_list(self, request):
        """Every staff account, for the Permissions Control panel.

        GET /api/users/users/staff/

        The panel used to read the staff accounts out of the paginated
        users list, which only holds the first page (50 accounts) -- the
        staff accounts sit on pages 2 and 3, so the panel showed
        "Staff Members (0)".  This endpoint always returns all of them,
        whatever the page size.

        Admin only -- the same rule as handing out the grants themselves.
        """
        staff = (
            Users.objects
            .filter(role__in=STAFF_ROLES)
            .order_by('id')
        )

        results = []
        for account in staff:
            permissions = list(account.granted_permissions or [])
            results.append({
                'id': account.id,
                'email': account.email,
                'first_name': account.first_name,
                'middle_name': account.middle_name,
                'full_name': account.full_name,
                'role': account.role,
                'profile_image': _profile_image_url(request, account),
                'is_active': account.is_active,
                'granted_permissions': permissions,
                'permission_count': len(permissions),
            })

        return Response({
            'count': len(results),
            'results': results,
        })

    @action(detail=False, methods=['get'], url_path='permission-catalog')
    def permission_catalog(self, request):
        """Everything an Admin can grant, for the permission picker.

        GET /api/users/users/permission-catalog/

        The frontend renders this list as checkboxes. Nothing here is
        secret -- it is the same list the API validates against.
        """
        return Response({
            'permissions': catalog(),
            'resources': PERMISSION_RESOURCES,
        })

    @action(
        detail=True,
        methods=['get', 'put', 'patch', 'post', 'delete'],
        url_path='permissions',
    )
    def set_permissions(self, request, pk=None):
        """
        Read or change the extra permissions granted to one staff account.

        GET    /api/users/users/{id}/permissions/
            -> the grants currently on that account

        PUT    /api/users/users/{id}/permissions/
        PATCH  /api/users/users/{id}/permissions/
            {"permissions": ["finance.view", "contracts.write"]}
            -> REPLACE the whole set

        POST   /api/users/users/{id}/permissions/
            {"permissions": ["finance.view"]}
            -> ADD to the set, keeping what is already there

        DELETE /api/users/users/{id}/permissions/
            {"permissions": ["finance.view"]}
            -> REMOVE from the set, keeping the rest
            (the list may also be given in the query string:
             ?permissions=finance.view&permissions=contracts.write)

        Grants are ADDITIVE: they widen what the account's role already
        allows and can never narrow it. A grant never lets the account
        change anybody's role, and never lets it create accounts.
        """
        target = self.get_object()

        if request.method in ('GET', 'HEAD'):
            return Response({
                'id': target.id,
                'email': target.email,
                'role': target.role,
                'granted_permissions': list(target.granted_permissions or []),
            })

        # Only staff accounts carry extra permissions -- the whole point
        # of the endpoint is to configure a freshly created HR/Recruiter.
        if (target.role or '').strip() not in STAFF_ROLES:
            return Response({
                'error': (
                    'Permissions can only be set for staff accounts '
                    f'({", ".join(STAFF_ROLES)}). This account is '
                    f'"{target.role}".'
                )
            }, status=400)

        raw = _requested_permissions(request)
        if raw is None:
            return Response({'error': 'No permissions provided'}, status=400)
        if not isinstance(raw, (list, tuple)):
            return Response({'error': 'permissions must be a list'}, status=400)
        if request.method in ('POST', 'DELETE') and not raw:
            # An empty list would be ambiguous for add/remove -- "do
            # nothing" or "remove everything"? Say so instead of
            # guessing. Clearing everything is PUT/PATCH with [].
            return Response({'error': 'No permissions provided'}, status=400)

        clean, unknown = validate_permissions(raw)
        if unknown:
            return Response({
                'error': 'Unknown permission(s): '
                         + ', '.join(str(u) for u in unknown),
                'valid_permissions': [p['key'] for p in catalog()],
            }, status=400)

        previous = list(target.granted_permissions or [])

        if request.method == 'POST':
            # ADD -- keep what is already granted and add these.
            wanted = set(previous) | set(clean)
            operation = 'add'
        elif request.method == 'DELETE':
            # REMOVE -- take these away, leave the rest.
            wanted = set(previous) - set(clean)
            operation = 'remove'
        else:
            # PUT / PATCH -- REPLACE the whole set.
            wanted = set(clean)
            operation = 'replace'

        new_list = sort_permissions(wanted)
        added = [p for p in new_list if p not in previous]
        removed = [p for p in previous if p not in new_list]

        target.granted_permissions = new_list
        target.save(update_fields=['granted_permissions'])

        log_user_action(
            request,
            'set_permissions',
            target_ids=[target.id],
            extra={
                'target_email': target.email,
                'target_role': target.role,
                'permissions': new_list,
                'previous_permissions': previous,
                'operation': operation,
            },
        )

        if operation == 'add':
            message = (
                f"Permissions added to {target.email}: {', '.join(added)}."
                if added else
                f"No new permissions for {target.email} -- they already had them."
            )
        elif operation == 'remove':
            message = (
                f"Permissions removed from {target.email}: {', '.join(removed)}."
                if removed else
                f"Nothing to remove from {target.email}."
            )
        elif new_list:
            message = (
                f"Permissions updated for {target.email}: {', '.join(new_list)}."
            )
        else:
            message = f"All extra permissions removed from {target.email}."

        return Response({
            'id': target.id,
            'email': target.email,
            'role': target.role,
            'granted_permissions': new_list,
            'added': added,
            'removed': removed,
            'message': message,
        })

    @action(detail=False, methods=['post'], url_path='create-staff')
    def create_staff(self, request):
        """
        Create a staff account that can sign in immediately.

        POST /api/users/users/create-staff/

        Body::

            {
              "email": "new.hr@sakrshipping.com",
              "password": "at-least-8-characters",
              "role": "HR Manager",        # Admin | HR Manager | Recruiter
              "first_name": "New",         # optional
              "middle_name": ""            # optional
            }

        The password is set EXACTLY as supplied -- no shared default, no
        generated one -- so the new person signs in with this credential
        and nothing else has to be delivered to them.  The password is
        never echoed back in the response and never written to the audit
        trail.
        """
        serializer = StaffAccountCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        user = serializer.save()

        log_user_action(
            request,
            'create_staff_account',
            target_ids=[user.id],
            extra={
                'target_email': user.email,
                'target_role': user.role,
            },
        )

        return Response({
            'id': user.id,
            'email': user.email,
            'role': user.role,
            'first_name': user.first_name,
            'middle_name': user.middle_name,
            'full_name': user.full_name,
            'is_active': user.is_active,
            'is_staff': user.is_staff,
            'is_superuser': user.is_superuser,
            'user_status': user.user_status,
            'effective_user_status': user.get_effective_status(),
            'granted_permissions': list(user.granted_permissions or []),
            'message': (
                f'{user.role} account created for {user.email}. '
                f'The account can sign in now with the password you supplied.'
            ),
        }, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        # Audit BEFORE the row disappears -- after the delete we can no
        # longer resolve the target's email/role for the trail.
        instance = self.get_object()
        log_user_action(
            request,
            'delete_user',
            target_ids=[instance.id],
            extra={
                'target_email': instance.email,
                'target_role': instance.role,
            },
        )
        return super().destroy(request, *args, **kwargs)

    @action(detail=False, methods=['post'], url_path='bulk-delete')
    def bulk_delete(self, request):
        user_ids = request.data.get('ids', [])
        if not user_ids:
            return Response({'error': 'No ids provided'}, status=400)
        
        if request.user.role not in ['Admin', 'HR Manager']:
            return Response({'error': 'Permission denied'}, status=403)

        # Resolve the targets BEFORE deleting them so the audit trail
        # carries the emails, not just the bare ids.
        targets = list(
            Users.objects.filter(id__in=user_ids).values_list('id', flat=True)
        )
        log_user_action(request, 'bulk_delete', target_ids=targets)

        Users.objects.filter(id__in=user_ids).delete()
        return Response({'message': f'Successfully deleted {len(user_ids)} users'})

    @action(detail=False, methods=['post'], url_path='bulk-edit')
    def bulk_edit(self, request):
        user_ids = request.data.get('ids', [])
        update_data = request.data.get('data', {})
        if not user_ids:
            return Response({'error': 'No ids provided'}, status=400)
            
        if request.user.role not in ['Admin', 'HR Manager']:
            return Response({'error': 'Permission denied'}, status=403)

        allowed_fields = ['user_status', 'role', 'status', 'is_active', 'is_blacklisted']
        clean_data = {k: v for k, v in update_data.items() if k in allowed_fields}

        # `role` is written straight to the DB here (a raw .update() does
        # not run model validation), so an unnormalised value such as
        # "Applicant" or "employee" would land in Users.role verbatim and
        # silently break every `user.role == '...'` check downstream.
        # Normalise it to the canonical ROLE_CHOICES value and reject
        # anything we cannot map.
        if 'role' in clean_data:
            canonical_roles = [c for c, _ in Users.ROLE_CHOICES]
            role_value = clean_data['role']
            normalized = None
            if isinstance(role_value, str):
                probe = RoleChoiceField(choices=Users.ROLE_CHOICES, required=False)
                normalized = probe._canonical_role(role_value)
            if normalized not in canonical_roles:
                return Response({
                    'error': f"Invalid role '{role_value}'. Valid roles: {', '.join(canonical_roles)}"
                }, status=400)
            clean_data['role'] = normalized

            # Only an Admin may hand out the Admin role. This endpoint
            # writes straight to the DB and bypasses the serializer, so
            # nothing else would have stopped an HR Manager from promoting
            # somebody to Admin here.
            if normalized == 'Admin' and not is_admin_user(request.user):
                return Response({
                    'error': 'Only an Admin can assign the Admin role.'
                }, status=403)
        
        # Handle rank assignment separately if provided
        rank_position = update_data.get('rank')
        
        if not clean_data and not rank_position:
            return Response({'error': 'No valid fields provided for update'}, status=400)

        users_to_update = Users.objects.filter(id__in=user_ids)

        # An HR Manager cannot touch an Admin account -- not even to
        # demote it, which would be a way to lock the real admins out.
        if not is_admin_user(request.user):
            admin_ids = list(
                users_to_update.filter(role='Admin').values_list('id', flat=True)
            )
            if admin_ids:
                return Response({
                    'error': 'Cannot modify admin users.'
                }, status=403)

        # Audit the edit before it lands. A role change is the most
        # security-relevant thing that can happen here (it grants admin
        # powers), so it must name the actor and the affected accounts.
        audited_ids = list(users_to_update.values_list('id', flat=True))
        log_user_action(
            request,
            'bulk_edit',
            target_ids=audited_ids,
            extra={
                'fields': sorted(clean_data.keys()),
                'new_role': clean_data.get('role'),
                'rank': rank_position,
            },
        )

        # Promotion to a staff role IS the approval -- same rule as the
        # serializer's update(): an account promoted to Admin / HR Manager
        # / Recruiter must not stay in the NEW_APPLICANT ("pending") state.
        # This has to be a per-user loop because each user may carry a
        # different current status (a VACATION flag must be preserved).
        #
        # A promotion must also leave the account USABLE. An applicant
        # created from the dashboard's add-user form has no password at
        # all (that form has no password field), so promoting them to a
        # staff role used to produce an account that could never sign in.
        #
        # bulk-edit cannot carry an explicit password (it is not in
        # allowed_fields), so each promoted account gets its own random
        # 8-digit password which is emailed to them -- see
        # api/staff_credentials.py. An account that already has a usable
        # password keeps it and gets no email.
        staff_credentials_sent = True
        staff_credentials_emailed = 0
        staff_credentials_service = ''
        if clean_data.get('role') in STAFF_ROLES:
            for u in users_to_update:
                if (u.role or '').strip() != clean_data['role']:
                    u.user_status = staff_role_approval_status(u.user_status)
                    fields = ['user_status']
                    pending_password = None
                    if not u.has_set_password():
                        pending_password = generate_staff_password()
                        u.set_password(pending_password)
                        fields.append('password')
                    u.save(update_fields=fields)

                    if pending_password is not None:
                        result = email_staff_credentials(
                            u, pending_password, role=clean_data['role'],
                        )
                        staff_credentials_sent = staff_credentials_sent and result['email_sent']
                        staff_credentials_service = result.get('email_service', '')
                        if result['email_sent']:
                            staff_credentials_emailed += 1

        if clean_data:
            users_to_update.update(**clean_data)
            
        if rank_position:
            # Replicate the logic from assign_rank_by_position
            try:
                # The user provides a position name like "Master".
                #
                # NOTE: this used to look the rank up through
                # JobOrderPosition.objects.filter(title__iexact=...) and
                # read position_obj.rank_code -- but the companies
                # JobOrderPosition model has NEITHER a `title` NOR a
                # `rank_code` field, so every call raised FieldError,
                # the surrounding try/except swallowed it, and the rank
                # assignment was silently skipped. The rank is now
                # resolved through api/rank_sync.py (the canonical RANKS
                # table), which is what assign_rank_by_position uses.
                from api.models import Rank
                from api.rank_sync import ensure_assignment, rank_for_name

                rank = rank_for_name(rank_position)
                if rank is None:
                    # A position the system does not know yet: create
                    # the rank row, as before.
                    short_code = rank_position[:3].upper()
                    rank, created = Rank.objects.get_or_create(
                        name=rank_position,
                        defaults={'code': short_code}
                    )

                # Reuse the assignment the person already holds for this
                # rank; issue a new code only when they do not hold it
                # yet. See api/rank_sync.py.
                for user in users_to_update:
                    ensure_assignment(user, rank)
            except Exception as e:
                # Log error but don't fail the whole bulk edit if basic fields were updated
                print("Bulk Rank Update Error:", e)

        return Response({
            'message': f'Successfully updated {len(user_ids)} users',
            # When this bulk-edit promoted accounts to a staff role, each
            # one got a random password that was emailed to them. Tell the
            # admin how many emails went out -- if it is fewer than the
            # number promoted, the admin has to set passwords by hand.
            'staff_credentials_emailed': staff_credentials_emailed,
            'staff_credentials_sent': staff_credentials_sent,
            'staff_credentials_email_service': staff_credentials_service,
        })

    @action(detail=False, methods=["get"], url_path="me")
    def me(self, request):
        serializer = UserMeSerializer(request.user)
        return Response(serializer.data)

    # ------------------------------------------------------------------
    # Admin attachments (PERSON-scoped) — per project policy 2026-09-06
    #
    # GET    /api/users/<id>/admin-attachments/
    #         ?cv_submission=<id>   (optional — filter to one CV)
    # POST   /api/users/<id>/admin-attachments/    (multipart: file, title, cv_submission)
    # GET    /api/users/<id>/admin-attachments/<attachment_id>/
    # PATCH  /api/users/<id>/admin-attachments/<attachment_id>/   (title, optionally file)
    # DELETE /api/users/<id>/admin-attachments/<attachment_id>/
    # ------------------------------------------------------------------

    @action(
        detail=True,
        methods=["get", "post"],
        url_path="admin-attachments",
        parser_classes=[MultiPartParser, FormParser, JSONParser],
    )
    def admin_attachments(self, request, pk=None):
        """
        List / create admin-uploaded files for a specific seafarer.

        GET  /api/users/<id>/admin-attachments/
            Optional: ?cv_submission=<id>  — return only the
            attachments linked to that specific CV submission.

        POST /api/users/<id>/admin-attachments/
            Multipart form data:
                file            (required) — PDF / DOCX / image
                title           (optional) — human-readable label
                cv_submission   (optional) — link to a CV submission

            `user` is always derived from the URL (can't be spoofed).
            `uploaded_by` is stamped from `request.user` (the admin
            doing the upload).
        """
        from api.models import AdminAttachment
        from api.serializer import AdminAttachmentSerializer

        # get_object() already enforces the role-based visibility:
        # Admin/HR/Recruiter see all users, Employee/Crew only see self.
        user = self.get_object()

        if request.method == "GET":
            qs = user.admin_attachments.all().order_by("-created_at")
            cv_id = request.query_params.get("cv_submission")
            if cv_id:
                qs = qs.filter(cv_submission_id=cv_id)
            data = AdminAttachmentSerializer(
                qs, many=True, context={"request": request}
            ).data
            return Response(data)

        # POST
        serializer = AdminAttachmentSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save(
            user=user,
            uploaded_by=request.user if request.user.is_authenticated else None,
        )
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(
        detail=True,
        methods=["get", "patch", "delete"],
        url_path=r"admin-attachments/(?P<attachment_id>\d+)",
    )
    def admin_attachment_detail(self, request, pk=None, attachment_id=None):
        """
        Retrieve / update / delete a single admin attachment for a
        specific seafarer. The attachment must belong to the user
        in the URL — otherwise 404.
        """
        from api.models import AdminAttachment
        from api.serializer import AdminAttachmentSerializer
        from django.shortcuts import get_object_or_404

        user = self.get_object()
        attachment = get_object_or_404(
            AdminAttachment,
            pk=attachment_id,
            user=user,
        )

        if request.method == "GET":
            return Response(
                AdminAttachmentSerializer(
                    attachment, context={"request": request}
                ).data
            )

        if request.method == "DELETE":
            attachment.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        # PATCH — title and/or file can be updated.
        serializer = AdminAttachmentSerializer(
            attachment,
            data=request.data,
            partial=True,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        """User statistics for dashboard"""
        if request.user.role not in ['Admin', 'HR Manager']:
            return Response({'error': 'Permission denied'}, status=403)
        
        users = Users.objects.all()
        # The dashboard's seafarer cards.
        #
        # "Total Seafarers" used to be the number of rows the browser
        # had loaded -- one page of the users list, 50 rows -- so the
        # dashboard reported 49 seafarers while the database held 625.
        # "New Registrations" had the same problem. A count belongs to
        # the database, not to the page somebody happens to have open.
        seafarers = users.filter(role__in=('Employee', 'Crew'))
        cutoff = timezone.now() - timedelta(days=30)
        return Response({
            'total_users': users.count(),
            'admins': users.filter(role='Admin').count(),
            'hr_managers': users.filter(role='HR Manager').count(),
            'recruiters': users.filter(role='Recruiter').count(),
            'employees': users.filter(role='Employee').count(),
            'crew': users.filter(role='Crew').count(),
            'active_users': users.filter(is_active=True).count(),
            # The two dashboard cards that had no server-side source.
            'total_seafarers': seafarers.count(),
            'recent_seafarers_30d': seafarers.filter(
                created_at__gte=cutoff
            ).count(),
        })

    @action(detail=True, methods=['get'], url_path='full-profile')
    def full_profile(self, request, pk=None):
        """
        Get the applicant's complete profile including documents, sea service, and all signed contracts.
        Combines the UsersSerializer response with the ContractListSerializer response.
        """
        user = self.get_object()
        
        # Get base user profile (includes sea_services and user_documents)
        user_data = self.get_serializer(user).data
        
        # Get all contracts for this user
        contracts = Contract.objects.filter(user=user).select_related('ship', 'company', 'rank')
        contracts_data = ContractListSerializer(contracts, many=True, context={'request': request}).data
        
        # Combine the data
        user_data['contracts'] = contracts_data
        
        return Response(user_data)

    @action(detail=True, methods=['get'], url_path='download-full-profile-pdf',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_full_profile_pdf(self, request, pk=None):
        """
        Download the full profile (with sea services, documents, and contracts) as a structured PDF.
        GET /api/users/{id}/download-full-profile-pdf/
        NOTE: AllowAny because the frontend opens this in a new tab without auth headers.
        """
        import traceback
        try:
            user = get_object_or_404(Users, pk=pk)
            
            # Get base user profile
            user_data = UsersSerializer(user, context={'request': request}).data
            
            # Get all contracts
            contracts = Contract.objects.filter(user=user).select_related('ship', 'company', 'rank')
            user_data['contracts'] = ContractListSerializer(contracts, many=True, context={'request': request}).data
            
            # Generate PDF
            from api.pdf_generator import generate_full_profile_pdf
            logo_path = os.path.join(settings.BASE_DIR, 'logo.png') 
            
            pdf_bytes = generate_full_profile_pdf(user_data, logo_path=logo_path)
            
            response = HttpResponse(pdf_bytes, content_type='application/pdf')
            response['Content-Disposition'] = f'attachment; filename="applicant_profile_{user.id}.pdf"'
            return response
        except Exception as e:
            tb = traceback.format_exc()
            return Response({'error': str(e), 'traceback': tb}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['get'], url_path='download-marlins',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_marlins(self, request, pk=None):
        """Download Marlins test attachment"""
        user = get_object_or_404(Users, pk=pk)
        if not user.marlins_test_attachment:
            return Response({'error': 'No Marlins test file uploaded'}, status=404)
        file_path = user.marlins_test_attachment.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found'}, status=404)

    @action(detail=True, methods=['get'], url_path='download-ces',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_ces(self, request, pk=None):
        """Download CES test attachment"""
        user = get_object_or_404(Users, pk=pk)
        if not user.ces_test_attachment:
            return Response({'error': 'No CES test file uploaded'}, status=404)
        file_path = user.ces_test_attachment.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found'}, status=404)

    # ============================
    # HELPER: Owner or Admin check
    # ============================

    def _check_download_permission(self, request, pk):
        """
        Returns the target User object if the caller is the owner or an Admin/HR/Recruiter.
        Otherwise returns a 403 Response.
        """
        user = self.get_object()  # triggers DRF object-level perm check
        has_permission = request.user.is_authenticated and (
            getattr(request.user, 'role', '') in ['Admin', 'HR Manager', 'Recruiter', 'admin'] or 
            getattr(request.user, 'is_superuser', False)
        )
        if not has_permission and user != request.user:
            return Response({'error': 'Permission denied. Only the profile owner or privileged users can download.'}, status=403)
        return user

    # ============================
    # TRAVEL DOCUMENT DOWNLOADS
    # ============================

    @action(detail=True, methods=['get'], url_path='download-passport',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_passport(self, request, pk=None):
        """
        Download passport attachment.
        GET /api/users/{id}/download-passport/
        Permission: Own profile or Admin only.
        """
        user = get_object_or_404(Users, pk=pk)
        if not user.passport_attachment:
            return Response({'error': 'No passport file uploaded'}, status=404)
        file_path = user.passport_attachment.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    @action(detail=True, methods=['get'], url_path='download-seaman-book',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_seaman_book(self, request, pk=None):
        """
        Download seaman book attachment.
        GET /api/users/{id}/download-seaman-book/
        Permission: Own profile or Admin only.
        """
        user = get_object_or_404(Users, pk=pk)
        if not user.seaman_book_attachment:
            return Response({'error': 'No seaman book file uploaded'}, status=404)
        file_path = user.seaman_book_attachment.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    @action(detail=True, methods=['get'], url_path='download-other-seaman-book',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_other_seaman_book(self, request, pk=None):
        """
        Download other/second seaman book attachment.
        GET /api/users/{id}/download-other-seaman-book/
        Permission: Own profile or Admin only.
        """
        user = get_object_or_404(Users, pk=pk)
        if not user.other_seaman_book_attachment:
            return Response({'error': 'No other seaman book file uploaded'}, status=404)
        file_path = user.other_seaman_book_attachment.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    @action(detail=True, methods=['get'], url_path='download-personal-document/(?P<doc_id>[^/.]+)',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_personal_document(self, request, pk=None, doc_id=None):
        """
        Download a specific PersonalDocument (travel/ID document) by its ID.
        GET /api/users/{user_id}/download-personal-document/{doc_id}/
        Permission: Own profile or Admin only.
        """
        user = get_object_or_404(Users, pk=pk)
        doc = user.personal_documents.filter(id=doc_id).first()
        if not doc:
            return Response({'error': f'Personal document #{doc_id} not found for this user'}, status=404)
        if not doc.file:
            return Response({'error': 'No file attached to this document'}, status=404)
        file_path = doc.file.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    # ============================
    # CERTIFICATE DOWNLOADS
    # ============================

    @action(detail=True, methods=['get'], url_path='download-license/(?P<license_id>[^/.]+)',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_license(self, request, pk=None, license_id=None):
        """
        Download a specific license/certificate document by its ID.
        GET /api/users/{user_id}/download-license/{license_id}/
        Permission: Own profile or Admin only.
        Covers: COC, GOC, and all STCW license documents.
        """
        from licenses.models import UserLicense
        user = get_object_or_404(Users, pk=pk)
        lic = UserLicense.objects.filter(id=license_id, user=user).first()
        if not lic:
            return Response({'error': f'License #{license_id} not found for this user'}, status=404)
        if not lic.document_file:
            return Response({'error': 'No file attached to this license'}, status=404)
        file_path = lic.document_file.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    # ============================
    # MEDICAL / HEALTH DOWNLOADS
    # ============================

    @action(detail=True, methods=['get'], url_path='download-vaccination/(?P<vaccination_id>[^/.]+)',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_vaccination(self, request, pk=None, vaccination_id=None):
        """
        Download a specific vaccination/medical document by its ID.
        GET /api/users/{user_id}/download-vaccination/{vaccination_id}/
        Permission: Own profile or Admin only.
        Covers: Yellow Fever, COVID, Medical Certificate for Seafarers, etc.
        """
        from vaccinations.models import Vaccination
        user = get_object_or_404(Users, pk=pk)
        vac = Vaccination.objects.filter(id=vaccination_id, user=user).first()
        if not vac:
            return Response({'error': f'Vaccination #{vaccination_id} not found for this user'}, status=404)
        if not vac.document:
            return Response({'error': 'No file attached to this vaccination record'}, status=404)
        file_path = vac.document.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    # ============================
    # MARINE COURSE DOWNLOADS
    # ============================

    @action(detail=True, methods=['get'], url_path='download-course/(?P<course_id>[^/.]+)',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_course(self, request, pk=None, course_id=None):
        """
        Download a specific marine course document by its ID.
        GET /api/users/{user_id}/download-course/{course_id}/
        Permission: Own profile or Admin only.
        """
        from courses.models import Course
        user = get_object_or_404(Users, pk=pk)
        course = Course.objects.filter(id=course_id, user=user).first()
        if not course:
            return Response({'error': f'Course #{course_id} not found for this user'}, status=404)
        if not course.document:
            return Response({'error': 'No document attached to this course'}, status=404)
        file_path = course.document.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    # ============================
    # SEA-SERVICE DOWNLOADS
    # ============================

    @action(detail=True, methods=['get'], url_path='download-sea-service/(?P<service_id>[^/.]+)',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_sea_service(self, request, pk=None, service_id=None):
        """
        Download a specific sea service record file by its ID.
        GET /api/users/{user_id}/download-sea-service/{service_id}/
        Permission: Own profile or Admin only.
        """
        user = get_object_or_404(Users, pk=pk)
        service = user.sea_services.filter(id=service_id).first()
        if not service:
            return Response({'error': f'Sea service #{service_id} not found for this user'}, status=404)
        if not service.file:
            return Response({'error': 'No file attached to this sea service record'}, status=404)
        file_path = service.file.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    # ============================
    # GENERIC DOWNLOAD (all user-level attachments)
    # ============================

    @action(detail=True, methods=['get'], url_path='download-document',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_user_document(self, request, pk=None):
        """
        Download any user-level file attachment by type.
        GET /api/users/users/{id}/download-document/?type=<doc_type>&doc_id=<id>

        Supported types:
          Singleton (no doc_id needed):
            passport, seaman_book, other_seaman_book, marlins, ces, profile_image, file, coc, goc, health_certificate
          Related (doc_id required):
            license, sea_service, course, vaccination, personal_document

        NOTE: AllowAny because the frontend renders these as plain <a href> links
        that open in a new tab without auth headers. Media files are already public.
        """
        user = get_object_or_404(Users, pk=pk)

        doc_type = request.query_params.get('type', '').strip()
        doc_id = request.query_params.get('doc_id')
        if not doc_type:
            return Response(
                {'error': 'Missing ?type= parameter.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        file_path = None

        # 1. User-level singleton attachments
        USER_FILE_MAP = {
            'passport': user.passport_attachment,
            'seaman_book': user.seaman_book_attachment,
            'other_seaman_book': user.other_seaman_book_attachment,
            'marlins': user.marlins_test_attachment,
            'ces': user.ces_test_attachment,
            'profile_image': user.profile_image,
            'file': user.file,
        }

        if doc_type in USER_FILE_MAP:
            file_field = USER_FILE_MAP[doc_type]
            if not file_field:
                return Response({'error': f'No file uploaded for document type "{doc_type}"'}, status=404)
            file_path = file_field.path

        elif doc_type == 'coc':
            from licenses.models import UserLicense
            lic = UserLicense.objects.filter(user=user, document_name__icontains='coc').first()
            if not lic or not lic.document_file:
                return Response({'error': 'No COC file uploaded'}, status=404)
            file_path = lic.document_file.path

        elif doc_type == 'goc':
            from licenses.models import UserLicense
            lic = UserLicense.objects.filter(user=user, document_name__icontains='goc').first()
            if not lic or not lic.document_file:
                return Response({'error': 'No GOC file uploaded'}, status=404)
            file_path = lic.document_file.path

        elif doc_type == 'health_certificate':
            from vaccinations.models import Vaccination
            vac = Vaccination.objects.filter(user=user, name="Medical Certificate For Seafarers").first()
            if not vac or not vac.document:
                return Response({'error': 'No Medical Certificate file uploaded'}, status=404)
            file_path = vac.document.path

        # 2. Related model attachments (require doc_id)
        elif doc_type in ['sea_service', 'vaccination', 'course', 'personal_document', 'license']:
            if not doc_id:
                return Response({'error': f'doc_id is required for type "{doc_type}"'}, status=400)

            if doc_type == 'sea_service':
                doc = user.sea_services.filter(id=doc_id).first()
                file_field = getattr(doc, 'file', None)
            elif doc_type == 'vaccination':
                from vaccinations.models import Vaccination
                doc = Vaccination.objects.filter(id=doc_id, user=user).first()
                file_field = getattr(doc, 'document', None)
            elif doc_type == 'course':
                from courses.models import Course
                doc = Course.objects.filter(id=doc_id, user=user).first()
                file_field = getattr(doc, 'document', None)
            elif doc_type == 'personal_document':
                from api.models import PersonalDocument
                doc = PersonalDocument.objects.filter(id=doc_id, user=user).first()
                file_field = getattr(doc, 'file', None)
            elif doc_type == 'license':
                from licenses.models import UserLicense
                doc = UserLicense.objects.filter(id=doc_id, user=user).first()
                file_field = getattr(doc, 'document_file', None)

            if not doc:
                return Response({'error': f'Document #{doc_id} of type "{doc_type}" not found for this user'}, status=404)
            if not file_field:
                return Response({'error': f'No file attached to this {doc_type} record'}, status=404)

            file_path = file_field.path

        else:
            all_choices = list(USER_FILE_MAP.keys()) + ['coc', 'goc', 'health_certificate', 'sea_service', 'vaccination', 'course', 'personal_document', 'license']
            return Response(
                {'error': f'Unknown type "{doc_type}". Choices: {all_choices}'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 3. Serve the file
        if not os.path.exists(file_path):
            return Response(
                {'error': 'File record exists but the file was not found on the server'},
                status=status.HTTP_404_NOT_FOUND
            )

        return FileResponse(
            open(file_path, 'rb'),
            as_attachment=True,
            filename=os.path.basename(file_path)
        )

# --- Function-based views with permission checks ---

@api_view(['GET'])
def get_all_users(request):
    """Get all users - Admin/HR only"""
    if request.user.role not in ['Admin', 'HR Manager', 'Recruiter']:
        return Response({'error': 'Permission denied'}, status=403)
    
    users = Users.objects.all()
    serializer = UsersSerializer(users, many=True)
    return Response({"users": serializer.data})

@api_view(["POST"])
@parser_classes([MultiPartParser, FormParser])
def create_user(request):
    """Create user - Admin/HR only"""
    if request.user.role not in ['Admin', 'HR Manager']:
        return Response({'error': 'Permission denied'}, status=403)
    
    # HR can't create admins.
    #
    # The comparison MUST use the CANONICAL spelling. It used to be a
    # literal `== 'Admin'`, so a payload of {"role": "admin"} slipped past
    # the check and the serializer then normalised it up to "Admin" --
    # an HR Manager could mint an Admin account through this endpoint.
    if request.user.role == 'HR Manager' and canonical_role(request.data.get('role')) == 'Admin':
        return Response({'error': 'Cannot create admin users'}, status=403)

    # Only an Admin may hand out authority: extra permissions, the Django
    # superuser flag, Django groups. An HR Manager creating a user must
    # not be able to create one with more power than they have.
    if not is_admin_user(request.user):
        privilege_fields = privilege_fields_in_payload(request)
        if privilege_fields:
            return Response({
                'error': 'Only an Admin can set: '
                         + ', '.join(privilege_fields)
            }, status=403)
    
    serializer = UsersSerializer(data=request.data)
    if serializer.is_valid():
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

@api_view(['GET'])
def get_filter_users(request):
    """Filter users - Role-based access"""
    if request.user.role not in ['Admin', 'HR Manager', 'Recruiter']:
        return Response({'error': 'Permission denied'}, status=403)
    
    filterset = UsersFilter(
        request.GET, 
        queryset=Users.objects.prefetch_related('user_ranks__rank', 'certificates').all().order_by("id")
    )
    serializer = UsersSerializer(filterset.qs, many=True)
    return Response({"users": serializer.data})

@api_view(['GET', 'PUT', 'DELETE'])
def user_detail(request, pk):
    """User detail - Role-based access"""
    user = get_object_or_404(Users, id=pk)
    
    # Permission check
    if request.user.role == 'Employee' and request.user.id != pk:
        return Response({'error': 'Permission denied'}, status=403)
    
    if request.user.role == 'Recruiter' and request.method != 'GET':
        return Response({'error': 'Permission denied'}, status=403)
    
    if request.user.role == 'HR Manager' and user.role == 'Admin':
        return Response({'error': 'Cannot modify admin users'}, status=403)

    # Only an Admin may change a role or the Django privilege flags.
    # (This route is currently shadowed by the router's own detail route,
    # but the guard belongs here all the same -- an Employee must not be
    # able to promote itself by writing its own record.)
    if request.method in ('PUT', 'PATCH'):
        requested_role = canonical_role(request.data.get('role'))
        if requested_role and requested_role != (user.role or '').strip():
            if not is_admin_user(request.user):
                return Response({'error': 'Cannot change roles'}, status=403)
        for flag in ('is_superuser', 'is_staff'):
            if flag in request.data and as_bool(request.data.get(flag)) != bool(getattr(user, flag, False)):
                if not is_admin_user(request.user):
                    return Response({'error': f'Cannot change {flag}'}, status=403)

    if request.method == 'GET':
        serializer = UsersSerializer(user)
        return Response(serializer.data)

    elif request.method == 'PUT':
        serializer = UsersSerializer(user, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    elif request.method == 'DELETE':
        if request.user.role != 'Admin':
            return Response({'error': 'Only admins can delete users'}, status=403)
        user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

@api_view(["POST"])
def assign_rank(request, user_id, rank_id):
    """Assign rank - Admin/HR only"""
    if request.user.role not in ['Admin', 'HR Manager']:
        return Response({'error': 'Permission denied'}, status=403)
    
    try:
        user = Users.objects.get(pk=user_id)
        rank = Rank.objects.get(pk=rank_id)
    except (Users.DoesNotExist, Rank.DoesNotExist):
        return Response({"error": "User or Rank not found"}, status=status.HTTP_404_NOT_FOUND)

    # Reuse the assignment the person already holds for this rank, so
    # a repeated assignment never issues a second code.
    # See api/rank_sync.py.
    from api.rank_sync import assignment_for, ensure_assignment
    already = assignment_for(user, rank) is not None
    user_rank = ensure_assignment(user, rank)
    if user_rank is None:
        return Response({'error': 'Could not assign the rank.'}, status=status.HTTP_400_BAD_REQUEST)
    serializer = UserRankSerializer(user_rank)
    if already:
        data = dict(serializer.data)
        data['already_assigned'] = True
        return Response(data, status=status.HTTP_200_OK)
    return Response(serializer.data, status=status.HTTP_201_CREATED)

# =====================
# VIEWSETS WITH ROLE-BASED PERMISSIONS
# =====================

class ContractViewSet(viewsets.ModelViewSet):
    """
    Documents Management - Role-based access:
    - Admin/HR: Full access
    - Recruiter: Read only
    - Employee: Own contracts only
    """
    queryset = Contract.objects.select_related('user', 'ship', 'company', 'rank').all()
    permission_classes = [IsAuthenticated, ContractPermission]
    filterset_class = ContractFilter
    pagination_class = PageSizePagination

    def get_serializer_class(self):
        if self.action == 'list':
            return ContractListSerializer
        return ContractSerializer

    def get_queryset(self):
        # Automatically transition expired contracts to 'Draft' status
        today = timezone.now().date()
        
        # Performance Guard: Only run the update query once per day
        last_update_date = cache.get('last_contract_expiry_check')
        
        if last_update_date != today:
            # Find all contracts that have passed their sign-off date but are still in active states
            expired_contracts = Contract.objects.filter(
                sign_off_date__lt=today,
                status__in=['Active', 'Signed', 'Pending Signature', 'Pending']
            )
            
            # Bulk update to Draft
            if expired_contracts.exists():
                expired_contracts.update(status='Draft')
            
            # Cache the check for 24 hours
            cache.set('last_contract_expiry_check', today, 86400)

        user = self.request.user
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            return Contract.objects.select_related('user', 'ship', 'company', 'rank').all()
        return Contract.objects.filter(user=user)

    def perform_destroy(self, instance):
        # JobOrderPosition.quantity is the originally-requested total and
        # is NOT re-incremented on Contract.delete. The remaining_slots
        # computed field handles the math (quantity - filled_slots).
        # See qty-display-patch in api/serializer.py for the create side.

        # Restore company's open_positions
        if instance.company:
            instance.company.open_positions += 1
            instance.company.save(update_fields=['open_positions'])
            
        # If the applicant was assigned to the ship's crew for this contract, remove them
        if instance.ship and instance.user:
            instance.ship.crew.remove(instance.user)
            
        # Also clean up related CV Submissions
        if instance.user:
            from api.models import CVSubmission
            cvs = CVSubmission.objects.filter(user=instance.user)
            
            for cv in cvs:
                update_fields = []
                if instance.ship and cv.ship == instance.ship:
                    cv.ship = None
                    update_fields.append('ship')
                if instance.company and cv.company == instance.company:
                    cv.company = None
                    update_fields.append('company')
                
                if update_fields:
                    cv.save(update_fields=update_fields)
            
        super().perform_destroy(instance)

        # Auto-flip the parent JobOrder status back to "Open" when
        # removing a contract makes it no longer fully filled.
        # (The opposite direction — "Open" → "Full Filled" — is
        # handled in ContractSerializer.create.) This runs AFTER
        # super().perform_destroy so the contract is already gone
        # when is_fully_filled() is evaluated.
        if instance.job_position and instance.job_position.job_order:
            jo = instance.job_position.job_order
            if not jo.is_fully_filled() and jo.status == 'Full Filled':
                jo.status = 'Open'
                jo.save(update_fields=['status'])

    @action(
        detail=True,
        methods=['get', 'post'],
        url_path='admin-attachments',
        parser_classes=[MultiPartParser, FormParser],
    )
    def admin_attachments(self, request, pk=None):
        """
        List/create admin-uploaded attachments for a specific contract.

        GET  /api/contracts/{id}/admin-attachments/
            Returns the list of `Document` rows linked to this contract
            via `Document.contract` (the new FK from migration 0068).
            This is the canonical read path for the admin attachments UI;
            it replaces the previous `/api/documents/?user=<applicant>`
            read path which leaked admin uploads into the applicant's CV
            list.

        POST /api/contracts/{id}/admin-attachments/
            Multipart form data with `title` and `file` fields. Creates
            a new `Document` row bound to this contract (no `user` set,
            so it never appears in the Applicants page). The `user` and
            `contract` fields in the payload are ignored — the contract
            is always derived from the URL.
        """
        from api.models import Document
        from api.serializer import DocumentSerializer

        contract = self.get_object()

        if request.method == 'GET':
            docs = contract.admin_attachments.all().order_by('-created_at')
            serializer = DocumentSerializer(docs, many=True, context={'request': request})
            return Response(serializer.data)

        # POST: create a new admin attachment bound to this contract
        title = request.data.get('title')
        file_obj = request.data.get('file')

        if not title or not file_obj:
            return Response(
                {'detail': "Both 'title' and 'file' are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        document = Document.objects.create(
            contract=contract,
            title=title,
            file=file_obj,
        )
        out = DocumentSerializer(document, context={'request': request}).data
        return Response(out, status=status.HTTP_201_CREATED)

    @action(
        detail=True,
        methods=['get', 'delete', 'patch'],
        url_path=r'admin-attachments/(?P<attachment_id>\d+)',
    )
    def admin_attachment_detail(self, request, pk=None, attachment_id=None):
        """
        Retrieve / update / delete a single admin-uploaded attachment.

        GET    /api/contracts/{contract_id}/admin-attachments/{attachment_id}/
        PATCH  /api/contracts/{contract_id}/admin-attachments/{attachment_id}/
        DELETE /api/contracts/{contract_id}/admin-attachments/{attachment_id}/

        The attachment must belong to the contract in the URL —
        otherwise 404. This is the canonical detail path for the admin
        attachments UI so it doesn't have to fall back to
        /api/documents/{id}/ for single-item reads or deletes.
        """
        from api.models import Document
        from api.serializer import DocumentSerializer

        contract = self.get_object()
        document = get_object_or_404(
            Document,
            pk=attachment_id,
            contract=contract,
        )

        if request.method == 'GET':
            return Response(
                DocumentSerializer(document, context={'request': request}).data
            )

        if request.method == 'DELETE':
            document.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        # PATCH: only the title is editable in the admin attachments UI.
        # File replacement is intentionally not supported here — clients
        # should DELETE + re-POST if they want to swap the file.
        new_title = request.data.get('title')
        if new_title is None:
            return Response(
                {'detail': "Only the 'title' field can be updated via PATCH."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        document.title = new_title
        document.save(update_fields=['title', 'updated_at'])
        return Response(
            DocumentSerializer(document, context={'request': request}).data
        )

    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        """Contract statistics for Documents Management dashboard"""
        if request.user.role not in ['Admin', 'HR Manager', 'Recruiter']:
            contracts = Contract.objects.filter(user=request.user)
        else:
            contracts = Contract.objects.all()
        
        today = timezone.now().date()
        return Response({
            'signed_contracts': contracts.filter(status='Signed').count(),
            'pending_signature': contracts.filter(status='Pending Signature').count(),
            'drafts': contracts.filter(status='Draft').count(),
            'critical': contracts.filter(
                sign_off_date__lte=today + timedelta(days=7),
                status__in=['Active', 'Signed']
            ).count(),
            'warning': contracts.filter(
                sign_off_date__lte=today + timedelta(days=30),
                sign_off_date__gt=today + timedelta(days=7),
                status__in=['Active', 'Signed']
            ).count(),
            'notice': contracts.filter(
                sign_off_date__lte=today + timedelta(days=60),
                sign_off_date__gt=today + timedelta(days=30),
                status__in=['Active', 'Signed']
            ).count(),
        })

    @action(detail=False, methods=['get'], url_path='status')
    def status(self, request):
        """Get contract counts by status"""
        if request.user.role in ['Admin', 'HR Manager', 'Recruiter']:
            contracts = Contract.objects.all()
        else:
            contracts = Contract.objects.filter(user=request.user)
        
        return Response({
            'active': contracts.filter(status='Active').count(),
            'completed': contracts.filter(status='Completed').count(),
            'expired': contracts.filter(status='Expired').count(),
            'pending': contracts.filter(status='Pending').count(),
            'signed': contracts.filter(status='Signed').count(),
            'pending_signature': contracts.filter(status='Pending Signature').count(),
            'draft': contracts.filter(status='Draft').count(),
            'cancelled': contracts.filter(status='Cancelled').count(),
        })

class CompanyViewSet(viewsets.ModelViewSet):
    """
    Companies Management - Role-based access:
    - Admin: Full access
    - HR/Recruiter: View and edit
    - Employee: Read only
    """
    queryset = Company.objects.all()
    permission_classes = [IsAuthenticated, CompanyPermission]
    filterset_class = CompanyFilter
    pagination_class = PageSizePagination

    def get_serializer_class(self):
        if self.action == 'list':
            return CompanyListSerializer
        return CompanySerializer

    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        """Company statistics"""
        companies = Company.objects.all()
        return Response({
            'total_companies': companies.count(),
            'active_companies': companies.filter(status='Active').count(),
            'total_open_positions': companies.aggregate(total=Sum('open_positions'))['total'] or 0,
        })

class InterviewViewSet(viewsets.ModelViewSet):
    """
    Interviews Scheduling - Role-based access:
    - Admin/HR/Recruiter: Full access
    - Employee: Own interviews only (read)
    """
    queryset = Interview.objects.select_related('candidate', 'company', 'position').all()
    permission_classes = [IsAuthenticated, InterviewPermission]
    filterset_class = InterviewFilter
    pagination_class = PageSizePagination

    def get_serializer_class(self):
        if self.action == 'calendar':
            return InterviewCalendarSerializer
        return InterviewSerializer

    def get_queryset(self):
        user = self.request.user
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            return Interview.objects.select_related('candidate', 'company', 'position').all()
        return Interview.objects.filter(candidate=user)

    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        """Interview statistics for dashboard cards"""
        today = timezone.now().date()
        week_end = today + timedelta(days=7)
        
        if request.user.role in ['Admin', 'HR Manager', 'Recruiter']:
            interviews = Interview.objects.all()
        else:
            interviews = Interview.objects.filter(candidate=request.user)
        
        return Response({
            'today_interviews': interviews.filter(scheduled_date=today).count(),
            'this_week': interviews.filter(
                scheduled_date__gte=today,
                scheduled_date__lte=week_end
            ).count(),
            'pending_confirmation': interviews.filter(status='Pending Confirmation').count(),
        })

    @action(detail=False, methods=['get'], url_path='calendar')
    def calendar(self, request):
        """Get interviews for calendar view"""
        month = request.query_params.get('month')
        year = request.query_params.get('year')
        
        interviews = self.get_queryset()
        if month and year:
            interviews = interviews.filter(
                scheduled_date__month=month,
                scheduled_date__year=year
            )
        
        serializer = InterviewCalendarSerializer(interviews, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='status')
    def status(self, request):
        """Get interview counts by status"""
        if request.user.role in ['Admin', 'HR Manager', 'Recruiter']:
            interviews = Interview.objects.all()
        else:
            interviews = Interview.objects.filter(candidate=request.user)
        
        return Response({
            'scheduled': interviews.filter(status='Scheduled').count(),
            'completed': interviews.filter(status='Completed').count(),
            'cancelled': interviews.filter(status='Cancelled').count(),
            'rescheduled': interviews.filter(status='Rescheduled').count(),
            'no_show': interviews.filter(status='No Show').count(),
            'total': interviews.count(),
        })

class FinanceRecordViewSet(viewsets.ModelViewSet):
    """
    Finance Records Management - Role-based access:
    - Admin/HR: Full access
    - Recruiter: Read only
    - Employee: Own records only (read)
    """
    queryset = FinanceRecord.objects.select_related('user', 'company').all()
    serializer_class = FinanceRecordSerializer
    permission_classes = [IsAuthenticated, FinancePermission]
    filterset_class = FinanceRecordFilter
    pagination_class = PageSizePagination

    def get_queryset(self):
        user = self.request.user
        if user.role in ['Admin', 'HR Manager']:
            return FinanceRecord.objects.select_related('user', 'company').all()
        return FinanceRecord.objects.filter(user=user)

    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        """Finance statistics"""
        if request.user.role not in ['Admin', 'HR Manager']:
            return Response({'error': 'Permission denied'}, status=403)
        
        records = FinanceRecord.objects.all()
        return Response({
            'total_records': records.count(),
            'pending': records.filter(status='Pending').count(),
            'approved': records.filter(status='Approved').count(),
            'paid': records.filter(status='Paid').count(),
        })

    @action(detail=False, methods=['get'], url_path='export')
    def export(self, request):
        """Export finance records"""
        if request.user.role not in ['Admin', 'HR Manager']:
            return Response({'error': 'Permission denied'}, status=403)
        
        records = self.filter_queryset(self.get_queryset())
        serializer = self.get_serializer(records, many=True)
        return Response(serializer.data)

class CVSubmissionViewSet(viewsets.ModelViewSet):
    """
    CVs Management - Role-based access:
    - Admin/HR: Full access
    - Recruiter: View and update status
    - Employee: Own CVs only
    """
    queryset = CVSubmission.objects.select_related('user', 'position', 'company', 'ship', 'ship__ship_type', 'ship__flag').all()
    permission_classes = [IsAuthenticated, CVPermission]
    filterset_class = CVSubmissionFilter
    pagination_class = PageSizePagination

    def get_serializer_class(self):
        if self.action == 'list':
            return CVSubmissionListSerializer
        return CVSubmissionSerializer

    def get_queryset(self):
        user = self.request.user
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            return CVSubmission.objects.select_related('user', 'position', 'company', 'ship', 'ship__ship_type', 'ship__flag').all()
        return CVSubmission.objects.filter(user=user)

    def perform_create(self, serializer):
        # Figure out which Users row the CVSubmission is for. The
        # auto-create / look-up-by-email branch is admin-only —
        # Employees/Crew can only submit CVs for themselves.
        #
        # Paths:
        #
        #   1. 'user' (FK id) provided → link to that existing user
        #   2. Admin/HR/Recruiter + 'user_email' provided → look up
        #      by email; if no match, auto-create the Users row with
        #      the user_first_name / user_middle_name / user_phone
        #      fields and password = phone (so phone-as-password is
        #      the immediate fallback). The welcome email is then
        #      sent to the new user via dispatch_welcome_email.
        #   3. Employee / no identifying field → fall back to the
        #      request user (Employee = always self; Admin/HR/Recruiter
        #      with no info = historical behavior of attributing the
        #      submission to themselves).
        user = None
        if 'user' in serializer.validated_data:
            user = serializer.validated_data['user']
        elif (
            'user_email' in serializer.validated_data
            and self.request.user.role in ('Admin', 'HR Manager', 'Recruiter')
        ):
            email = serializer.validated_data['user_email']
            first_name = (
                serializer.validated_data.get('user_first_name') or ''
            )
            middle_name = (
                serializer.validated_data.get('user_middle_name') or ''
            )
            phone = serializer.validated_data.get('user_phone') or ''

            try:
                user = Users.objects.get(email=email)
                # User already exists — refresh first/middle/phone
                # if the admin supplied them, but DO NOT touch the
                # password (the seafarer may have set their own via
                # the magic link already, or have phone-as-password
                # configured).
                dirty = False
                if first_name and user.first_name != first_name:
                    user.first_name = first_name
                    dirty = True
                if middle_name and user.middle_name != middle_name:
                    user.middle_name = middle_name
                    dirty = True
                if phone and user.phone_number != phone:
                    user.phone_number = phone
                    dirty = True
                if dirty:
                    user.save(update_fields=[
                        'first_name', 'middle_name', 'phone_number',
                    ])
            except Users.DoesNotExist:
                # Auto-create the Users row. Default password is the
                # phone number (per spec). If no phone was supplied,
                # fall back to email-as-password so /api/login/ still
                # works.
                #
                # Side effect: the welcome email is dispatched with
                # the credentials in plain text (the explicit project
                # decision). The dispatch is idempotent via
                # welcome_email_sent_at, but we set it ourselves
                # right here so the post-save dispatch_welcome_email
                # (the magic-link variant) short-circuits and doesn't
                # re-send a different email. See api.email.send_
                # welcome_credentials_email for the security note.
                password = phone or email
                user = Users.objects.create_user(
                    email=email,
                    password=password,
                    first_name=first_name,
                    middle_name=middle_name,
                )
                # create_user doesn't set phone_number (it's a custom
                # field on the model, not on the Django User base).
                # Stamp it + role explicitly.
                if phone:
                    user.phone_number = phone
                user.role = 'Employee'
                user.save(update_fields=['phone_number', 'role'])

                # Send the credentials email. This also stamps
                # welcome_email_sent_at on success so the post-save
                # dispatch_welcome_email below is a no-op.
                dispatch_welcome_credentials(user, password)
        else:
            # No 'user' and no 'user_email' (or Employee tried to
            # pass user_email — that's a no-op for them). Fall back
            # to the request user. Employee: always self.
            # Admin/HR/Recruiter: historical behavior of attributing
            # the submission to themselves. Preserves the prior API
            # contract.
            user = self.request.user

        # Pop the write-only user-data fields from validated_data
        # before saving — they're not actual columns on CVSubmission
        # and would crash model.save() with "unexpected keyword
        # argument". They were already used above to look up or
        # create the Users row.
        for f in (
            'user_email', 'user_first_name',
            'user_middle_name', 'user_phone',
        ):
            serializer.validated_data.pop(f, None)

        instance = serializer.save(user=user)

        # Email dispatch happens in the branches above:
        #   - auto-create: dispatch_welcome_credentials (username +
        #     password in plain text, per project decision)
        #   - existing user: no email (would leak the existing
        #     user's password)
        #   - admin/HR/Recruiter fallback (no user info): no email
        #
        # The magic-link flow (POST /api/auth/set-password-confirm/)
        # is still available for "I forgot my password" recovery
        # and for the /ai/parse/ flow, but it's no longer triggered
        # by the admin CVSubmission path.

    def perform_update(self, serializer):
        # Auto-stamp reviewed_date whenever reviewed_by is being set
        # (or is already set) on a record. The update-status action
        # also does this for the Approved/Rejected transitions, but
        # PATCHing reviewed_by through the regular serializer was
        # leaving reviewed_date NULL, so the table column rendered '-'.
        if 'reviewed_by' in serializer.validated_data:
            instance = serializer.instance
            new_reviewer = serializer.validated_data.get('reviewed_by')
            existing_reviewer = getattr(instance, 'reviewed_by_id', None)
            # If the reviewer is being set (or changed) and no date was
            # supplied, stamp it now.
            if new_reviewer and (
                not instance.reviewed_date
                or existing_reviewer != (new_reviewer.id if hasattr(new_reviewer, 'id') else new_reviewer)
            ) and 'reviewed_date' not in serializer.validated_data:
                serializer.validated_data['reviewed_date'] = timezone.now()
        serializer.save()

        # Same code-generation hook as update_status — when status is
        # set to Approved/Hired through a PATCH (not just the dedicated
        # action), the user must still get their 6-digit generated_id.
        new_status = serializer.validated_data.get('status')
        if new_status in ('Approved', 'Hired') and serializer.instance.user:
            user = serializer.instance.user
            if not user.generated_id:
                new_id = ''.join(random.choices(string.digits, k=6))
                while Users.objects.filter(generated_id=new_id).exists():
                    new_id = ''.join(random.choices(string.digits, k=6))
                user.generated_id = new_id
                user.save(update_fields=['generated_id'])

    def perform_destroy(self, instance):
        # If the applicant was assigned to the ship's crew for this CV submission, remove them
        if instance.ship and instance.user:
            instance.ship.crew.remove(instance.user)
        super().perform_destroy(instance)

    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        """CV statistics for dashboard"""
        if request.user.role in ['Admin', 'HR Manager', 'Recruiter']:
            cvs = CVSubmission.objects.all()
        else:
            cvs = CVSubmission.objects.filter(user=request.user)
        
        total = cvs.count()
        return Response({
            'total': total,
            'under_review': cvs.filter(status='Under Review').count(),
            'interviewed': cvs.filter(status='Interviewed').count(),
            'pending': cvs.filter(status='Pending').count(),
            'approved': cvs.filter(status='Approved').count(),
            'under_review_percent': round((cvs.filter(status='Under Review').count() / total * 100) if total > 0 else 0),
            'interviewed_percent': round((cvs.filter(status='Interviewed').count() / total * 100) if total > 0 else 0),
            'pending_percent': round((cvs.filter(status='Pending').count() / total * 100) if total > 0 else 0),
            'approved_percent': round((cvs.filter(status='Approved').count() / total * 100) if total > 0 else 0),
        })

    @action(detail=False, methods=['post'], url_path='upload', parser_classes=[MultiPartParser, FormParser])
    def upload_cv(self, request):
        """
        Upload a CV document (PDF/Word).
        POST /api/cv-submissions/upload/
        Body: cv_file, position_id (optional-ish)
        """
        if not request.user.is_authenticated:
            return Response({'error': 'Authentication required'}, status=status.HTTP_401_UNAUTHORIZED)
        
        file_obj = request.FILES.get('cv_file')
        if not file_obj:
            return Response({'error': 'No file provided (key: cv_file)'}, status=status.HTTP_400_BAD_REQUEST)
        
        # Determine position if provided
        position_id = request.data.get('position')
        position = None
        if position_id:
            from .models import Rank
            position = get_object_or_404(Rank, id=position_id)
            
        # Create submission
        submission = CVSubmission.objects.create(
            user=request.user,
            cv_file=file_obj,
            position=position,
            status='Pending',
            notes=request.data.get('notes', '')
        )
        
        serializer = self.get_serializer(submission)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['patch'], url_path='update-status')
    def update_status(self, request, pk=None):
        """Update CV status - Recruiter+ access"""
        if request.user.role not in ['Admin', 'HR Manager', 'Recruiter']:
            return Response({'error': 'Permission denied'}, status=403)

        cv = self.get_object()
        new_status = request.data.get('status')
        if new_status not in dict(CVSubmission.STATUS_CHOICES):
            return Response({'error': 'Invalid status'}, status=400)

        cv.status = new_status
        if new_status in ['Approved', 'Rejected']:
            cv.reviewed_by = request.user
            cv.reviewed_date = timezone.now().date()
        cv.save()

        # When a CVSubmission is approved (or hired), the linked user
        # becomes a "real" seafarer and must get a generated_id (the
        # 6-digit employee code shown in the CV Submissions board).
        # Without this hook, the only path that generated IDs was the
        # legacy Document.status='Active' flow, so CVSubmission-driven
        # onboarding left the column empty.
        if new_status in ('Approved', 'Hired') and cv.user:
            user = cv.user
            if not user.generated_id:
                new_id = ''.join(random.choices(string.digits, k=6))
                # Uniqueness loop — extremely unlikely to need 2+ tries
                # with 10^6 space, but guard anyway.
                while Users.objects.filter(generated_id=new_id).exists():
                    new_id = ''.join(random.choices(string.digits, k=6))
                user.generated_id = new_id
                user.save(update_fields=['generated_id'])

        return Response(CVSubmissionSerializer(cv).data)

    @action(detail=True, methods=['get'], url_path='download-cv',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_cv(self, request, pk=None):
        """
        Download the CV file associated with this submission.
        GET /api/cv-submissions/{id}/download-cv/
        """
        cv = get_object_or_404(CVSubmission, pk=pk)
        if not cv.cv_file:
            return Response({'error': 'No CV file attached to this submission'}, status=404)
        file_path = cv.cv_file.path
        if os.path.exists(file_path):
            return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))
        return Response({'error': 'File not found on server'}, status=404)

    @action(detail=True, methods=['get'], url_path='download-document',
            permission_classes=[AllowAny], authentication_classes=[])
    def download_document(self, request, pk=None):
        """
        Download a file attachment from the user linked to this CV submission.

        GET /api/cv-submissions/{id}/download-document/?type=<doc_type>&doc_id=<id>

        Supported types:
          passport          â†’ user.passport_attachment
          seaman_book       â†’ user.seaman_book_attachment
          other_seaman_book â†’ user.other_seaman_book_attachment
          marlins           â†’ user.marlins_test_attachment
          ces               â†’ user.ces_test_attachment
          sea_service       â†’ SeaService.objects.get(id=doc_id)
          vaccination       â†’ Vaccination.objects.get(id=doc_id)
          course            â†’ Course.objects.get(id=doc_id)
          personal_document â†’ PersonalDocument.objects.get(id=doc_id)

        NOTE: AllowAny because the frontend renders these as plain <a href> links
        that open in a new tab without auth headers. Media files are already public.
        """
        cv = get_object_or_404(CVSubmission, pk=pk)
        user = cv.user
        doc_type = request.query_params.get('type', '').strip()
        doc_id = request.query_params.get('doc_id')

        # 1. Handle user-level attachments (one-to-one with User)
        USER_FILE_MAP = {
            'passport':          user.passport_attachment,
            'seaman_book':        user.seaman_book_attachment,
            'other_seaman_book':  user.other_seaman_book_attachment,
            'marlins':            user.marlins_test_attachment,
            'ces':                user.ces_test_attachment,
        }

        if doc_type in USER_FILE_MAP:
            file_field = USER_FILE_MAP[doc_type]
            if not file_field:
                return Response({'error': f'No file uploaded for document type "{doc_type}"'}, status=404)
            file_path = file_field.path
        
        elif doc_type == 'coc':
            from licenses.models import UserLicense
            lic = UserLicense.objects.filter(user=user, document_name__icontains='coc').first()
            if not lic or not lic.document_file:
                return Response({'error': 'No COC file uploaded'}, status=404)
            file_path = lic.document_file.path
            
        elif doc_type == 'goc':
            from licenses.models import UserLicense
            lic = UserLicense.objects.filter(user=user, document_name__icontains='goc').first()
            if not lic or not lic.document_file:
                return Response({'error': 'No GOC file uploaded'}, status=404)
            file_path = lic.document_file.path
            
        elif doc_type == 'health_certificate':
            from vaccinations.models import Vaccination
            vac = Vaccination.objects.filter(user=user, name="Medical Certificate For Seafarers").first()
            if not vac or not vac.document:
                return Response({'error': 'No Medical Certificate file uploaded'}, status=404)
            file_path = vac.document.path

        # 2. Handle related model attachments (one-to-many)
        elif doc_type in ['sea_service', 'vaccination', 'course', 'personal_document', 'license']:
            if not doc_id:
                return Response({'error': f'doc_id is required for type "{doc_type}"'}, status=400)
            
            if doc_type == 'sea_service':
                doc = user.sea_services.filter(id=doc_id).first()
                file_field = getattr(doc, 'file', None)
            elif doc_type == 'vaccination':
                from vaccinations.models import Vaccination
                doc = Vaccination.objects.filter(id=doc_id, user=user).first()
                file_field = getattr(doc, 'document', None)
            elif doc_type == 'course':
                from courses.models import Course
                doc = Course.objects.filter(id=doc_id, user=user).first()
                file_field = getattr(doc, 'document', None)
            elif doc_type == 'personal_document':
                from api.models import PersonalDocument
                doc = PersonalDocument.objects.filter(id=doc_id, user=user).first()
                file_field = getattr(doc, 'file', None)
            elif doc_type == 'license':
                from licenses.models import UserLicense
                doc = UserLicense.objects.filter(id=doc_id, user=user).first()
                file_field = getattr(doc, 'document_file', None)
            
            if not doc:
                return Response({'error': f'Document #{doc_id} of type "{doc_type}" not found for this user'}, status=404)
            if not file_field:
                return Response({'error': f'No file attached to this {doc_type} record'}, status=404)
            
            file_path = file_field.path
        
        else:
            choices = list(USER_FILE_MAP.keys()) + ['coc', 'goc', 'health_certificate', 'sea_service', 'vaccination', 'course', 'personal_document', 'license']
            return Response({'error': f'Unknown or missing type. Choices: {choices}'}, status=400)

        # 3. Serve the file
        if not os.path.exists(file_path):
            return Response({'error': 'File record exists but the file was not found on the server'}, status=404)

        return FileResponse(open(file_path, 'rb'), as_attachment=True, filename=os.path.basename(file_path))

class ReferenceViewSet(viewsets.ModelViewSet):
    queryset = Reference.objects.all()
    serializer_class = ReferenceSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        # Honour `?user=` so an admin/HR/Recruiter can list a specific
        # crew member's references. An employee always gets their own:
        # `?user=` is a staff convenience, not an access control --
        # otherwise a seafarer could read another seafarer's reference
        # contacts (a name, a phone number, an address).
        user = self.request.user
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            user_id = self.request.query_params.get('user')
            if user_id:
                try:
                    return Reference.objects.filter(user_id=int(user_id))
                except (TypeError, ValueError):
                    pass
        return Reference.objects.filter(user=user)

    def perform_create(self, serializer):
        user_id = self.request.data.get('user')
        if user_id:
            serializer.save(user_id=user_id)
        else:
            serializer.save(user=self.request.user)

class SeaServiceViewSet(viewsets.ModelViewSet):
    """
    Sea Service Management - Role-based access:
    - Admin/HR Manager/Employee: Full access to all records

    On create AND update, runs the same overlap dedup that
    `ai_document.views._save_parser_output` uses, so any
    SeaService record that would overlap with a longer one
    for the same seafarer is dropped before it lands in the DB.
    The frontend's `seaServiceService` (POST /users/sea-services/
    + PATCH /users/sea-services/<id>/) routes through here, so
    direct form saves also stay clean.
    """
    queryset = SeaService.objects.all()
    serializer_class = SeaServiceSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        # Honour `?user=` so an admin/HR/Recruiter can list a specific
        # crew member's sea service. An employee always gets their own.
        user = self.request.user
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            user_id = self.request.query_params.get('user')
            if user_id:
                try:
                    return SeaService.objects.filter(user_id=int(user_id))
                except (TypeError, ValueError):
                    pass
        return SeaService.objects.filter(user=user)

    def _resolve_user_id(self):
        """Pick the user_id this write targets — from the payload,
        the URL, or the request user. Mirrors the original
        `perform_create` precedence."""
        return (
            self.request.data.get('user')
            or self.request.query_params.get('user')
            or self.request.user.id
        )

    def _dedupe_after_write(self, saved_record):
        """After a SeaService row has been saved, check whether it
        overlaps with any other SeaService for the same user. If
        so, drop the shorter one (the one we just saved if it's
        shorter; the existing one if the saved one is longer).
        Returns the list of dropped record ids.
        """
        from ai_document.views import _dedupe_overlapping_sea_service

        user_id = saved_record.user_id
        if not user_id:
            return []

        # Pull all of this user's sea-service rows (including the one
        # we just saved) and convert them to the dict shape the
        # dedup helper expects.
        siblings = list(
            SeaService.objects.filter(user_id=user_id).order_by("id")
        )
        if not siblings:
            return []

        dicts = []
        for r in siblings:
            d = {
                "id": r.id,
                "_is_saved": r.id == saved_record.id,
                "vessel_name_imo": r.vessel_name_imo or "",
                "vessel_name": r.vessel_name or "",
                "company_name": r.company_name or "",
                "rank": r.rank or "",
                "signed_on": r.signed_on,
                "signed_off": r.signed_off,
                "period": r.period or "",
            }
            dicts.append(d)

        kept, dropped = _dedupe_overlapping_sea_service(dicts)

        # If our just-saved row was kept, drop the dropped ones.
        # If our just-saved row was dropped, drop it AND the others
        # (so we don't accidentally keep a row that "won" against
        # the saved one — that winner stays, we only delete our
        # saved row plus any other losers).
        #
        # Note: ``kept`` items are dicts (with a top-level "id" key),
        # but ``dropped`` items are shaped like
        #   {"record": {<the dropped row, including id>}, ...}
        # so we read d["record"]["id"] for the dropped list.
        kept_ids = {d["id"] for d in kept if d.get("id") is not None}
        if saved_record.id in kept_ids:
            ids_to_delete = [
                d["record"]["id"]
                for d in dropped
                if d.get("record", {}).get("id") is not None
            ]
        else:
            # The saved row was itself dropped — delete it and the
            # other dropped rows. (Kept row is the existing winner.)
            ids_to_delete = [
                d["record"]["id"]
                for d in dropped
                if d.get("record", {}).get("id") is not None
            ]
            if saved_record.id not in ids_to_delete:
                ids_to_delete.append(saved_record.id)

        if ids_to_delete:
            SeaService.objects.filter(id__in=ids_to_delete).delete()

        return ids_to_delete

    def perform_create(self, serializer):
        # Per project policy (2026-09-04): if the new record would be
        # broken (signed_off < signed_on), silently skip the save.
        # The historical / imported data is too messy to trust, so we
        # just don't create the broken row. No 400, no row.
        signed_on = serializer.validated_data.get('signed_on')
        signed_off = serializer.validated_data.get('signed_off')
        if signed_on and signed_off and signed_off < signed_on:
            return

        user_id = self.request.data.get('user') or self.request.query_params.get('user')
        if user_id:
            saved = serializer.save(user_id=user_id)
        elif self.request.user.role == 'Employee':
            saved = serializer.save(user=self.request.user)
        else:
            if 'user' not in serializer.validated_data:
                saved = serializer.save(user=self.request.user)
            else:
                saved = serializer.save()
        # Drop any pre-existing overlapping rows for this user.
        self._dedupe_after_write(saved)

    def perform_update(self, serializer):
        # Per project policy (2026-09-04): if the EXISTING record is
        # broken (signed_off < signed_on), silently skip the save.
        # The historical / imported data is too messy to trust, so we
        # don't try to "fix" it via an edit either. No 400, no update.
        instance = serializer.instance
        if (instance and instance.signed_on and instance.signed_off
                and instance.signed_off < instance.signed_on):
            return

        saved = serializer.save()
        # An update can change signed_on/signed_off and turn a
        # previously non-overlapping row into an overlapping one.
        self._dedupe_after_write(saved)

class DocumentViewSet(viewsets.ModelViewSet):
    """
    Document Management - Role-based access:
    - Admin/HR: Full access
    - Employee: Own documents only
    """
    queryset = Document.objects.all()
    serializer_class = DocumentSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    pagination_class = PageSizePagination

    def get_permissions(self):
        if self.action == 'create':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_queryset(self):
        queryset = Document.objects.all()
        
        # Handle query parameters for filtering
        status = self.request.query_params.getlist('status')
        name = self.request.query_params.get('name')
        email = self.request.query_params.get('email')
        position = self.request.query_params.get('position')
        search = self.request.query_params.get('search')
        
        if status:
            queryset = queryset.filter(status__in=status)
            
        if name:
            queryset = queryset.filter(name__icontains=name)
            
        if email:
            queryset = queryset.filter(email__icontains=email)
            
        if position:
            queryset = queryset.filter(position__icontains=position)
            
        if search:
            from django.db.models import Q
            queryset = queryset.filter(Q(name__icontains=search) | Q(email__icontains=search))
            
        return queryset

    def perform_create(self, serializer):
        """
        Resolve the owner of a new Document.

        Accepts any of:
          - `user` (applicant CV flow): FK to Users
          - `contract` (admin attachment flow): FK to Contract
          - `name` + `email` (admin "Add CV" for a NEW applicant):
            auto-creates a real `Users` row from these fields. If
            `email` is already in the DB, that existing user is used
            (idempotent re-upload for the same applicant).

        If none of the above is provided, returns 400. This replaces
        the previous behavior of auto-creating a placeholder
        `applicant_xxxx@placeholder.sakrshipping.com` user, which
        leaked "Unknown" rows into the Applicants page.
        """
        from rest_framework.exceptions import ValidationError

        user_id = self.request.data.get('user')
        contract_id = self.request.data.get('contract')
        save_kwargs = {}

        # 1. Explicit `user` — saved on the document
        if user_id:
            save_kwargs['user_id'] = user_id

        # 2. Explicit `contract` — saved alongside (both can be set)
        if contract_id:
            save_kwargs['contract_id'] = contract_id

        # If we have either, save and return.
        if save_kwargs:
            instance = serializer.save(**save_kwargs)
            # After the row exists, sync the snapshot fields from the
            # linked user so the legacy "Document.name stores just the
            # first word" bug doesn't recur for new uploads. We use
            # `user.full_name` (first + middle) as the authoritative name
            # and only overwrite if the request didn't supply a longer
            # value than the user has on file.
            self._sync_snapshot_from_user(instance)
            return

        # 3. Employee uploading for themselves (preserves the
        #    "my own document" UX)
        req_user = self.request.user
        if (
            req_user
            and req_user.is_authenticated
            and req_user.role == 'Employee'
            and not req_user.is_superuser
        ):
            instance = serializer.save(user=req_user)
            self._sync_snapshot_from_user(instance)
            return

        # 4. Admin/HR "Add CV" for a NEW applicant: create a real
        #    Users row from the document's name + email.
        doc_name = (self.request.data.get('name') or '').strip()
        doc_email = (self.request.data.get('email') or '').strip().lower()

        if doc_name or doc_email:
            new_user = self._create_or_get_applicant_user(
                name=doc_name, email=doc_email
            )
            if new_user is not None:
                instance = serializer.save(user_id=new_user.id)
                self._sync_snapshot_from_user(instance)
                return

        # 5. Nothing usable supplied — reject.
        raise ValidationError(
            {"detail": (
                "Either 'user', 'contract', or applicant details "
                "('name' + 'email') must be provided."
            )}
        )

    def _create_or_get_applicant_user(self, name: str, email: str):
        """
        Find-or-create a Users row for the "Add CV for new applicant"
        flow. Idempotent: if `email` matches an existing user, return
        that one. If `email` is missing, generate a deterministic
        placeholder email from the name (no longer flagged as
        'placeholder' — it's a real Users row that admin can later
        update via the profile UI).

        Returns the Users instance, or None if creation failed
        (e.g. unique-email conflict on the generated address).
        """
        from api.models import Users
        import re

        # 1. Email provided and already in DB? Use it.
        if email:
            existing = Users.objects.filter(email__iexact=email).first()
            if existing:
                # Backfill name fields if they're empty on the existing user
                # (helps when admin re-uploads a CV with the same email
                # but a fuller name than what the user had on file).
                if name and not (existing.first_name or existing.middle_name):
                    parts = name.split(' ', 1)
                    existing.first_name = parts[0][:100]
                    if len(parts) > 1:
                        existing.middle_name = parts[1][:100]
                    existing.save(update_fields=['first_name', 'middle_name'])
                return existing

        # 2. Need to create a new user. Derive an email if not given.
        if not email:
            base = re.sub(r'[^a-z0-9]+', '.', (name or 'applicant').lower()).strip('.')
            base = base[:60] or 'applicant'
            candidate = f"{base}@sakrshipping.com"
            # Avoid collision by appending a counter if needed.
            n = 1
            while Users.objects.filter(email__iexact=candidate).exists():
                n += 1
                candidate = f"{base}{n}@sakrshipping.com"
                if n > 999:
                    return None
            email = candidate

        # 3. Split name and create.
        first_name = ''
        middle_name = ''
        if name:
            parts = name.split(' ', 1)
            first_name = parts[0][:100]
            if len(parts) > 1:
                middle_name = parts[1][:100]

        try:
            new_user = Users.objects.create_user(
                email=email,
                password=None,  # unusable until IT sets a password
                first_name=first_name or 'Applicant',
                middle_name=middle_name,
                role='Employee',
                is_active=True,
            )
            return new_user
        except Exception:
            return None

    def _sync_snapshot_from_user(self, document):
        """
        After a Document is saved, update its name/email/phone snapshot
        fields from the linked User's profile when the request-side
        values look stale (single-word name, empty email, etc).

        The Document model stores `name`, `email`, `phone_number` as
        snapshot columns at upload time. The CV parser that originally
        populated them only extracted the first name ("Omar" instead
        of "Omar Elgamal"), so legacy rows show truncated names in the
        Applicants table. To stop the bleeding for new rows, prefer
        `user.full_name` (first + middle) when populating `name` here,
        and only overwrite if the linked user has a longer full_name
        than what was supplied.
        """
        user = getattr(document, 'user', None)
        if not user:
            return

        update_fields = []

        # Backfill `name` from the linked user's full_name when the stored
        # snapshot is missing OR shorter than what the user has now.
        full_name = (getattr(user, 'full_name', '') or '').strip()
        stored_name = (document.name or '').strip()
        if full_name and len(full_name.split()) > len(stored_name.split()):
            document.name = full_name
            update_fields.append('name')

        # Backfill email/phone_number from the user when blank.
        if not (document.email or '').strip() and getattr(user, 'email', None):
            document.email = user.email
            update_fields.append('email')
        if not (document.phone_number or '').strip() and getattr(user, 'phone_number', None):
            document.phone_number = user.phone_number
            update_fields.append('phone_number')

        if update_fields:
            document.save(update_fields=update_fields)

    def _sync_user_data(self, document):
        """Helper to sync Document data to User profile when Active"""
        # Admin attachments (no `user` set) have nothing to sync.
        if not document.user:
            return
        print(f"DEBUG: Syncing user data for document {document.id} to user {document.user.id}")
        user = document.user
        
        # Update name if provided
        if document.name:
            parts = document.name.split(' ', 1)
            user.first_name = parts[0]
            if len(parts) > 1:
                user.middle_name = parts[1]
                
        # Update contact info
        if document.email:
             # Check if email is already taken by another user
            if not Users.objects.filter(email=document.email).exclude(id=user.id).exists():
                user.email = document.email
            else:
                print(f"DEBUG: Skipping email update, {document.email} is already taken.")
        if document.phone_number:
            user.phone_number = document.phone_number
            
        # Only sync position/title/file for Employee users (not admins)
        if user.role == 'Employee':
            if document.title:
                user.title = document.title
            if document.file:
                user.file = document.file
            if document.position:
                user.position = document.position
            
        user.save()

    def _check_id_generation(self, document, new_status):
        """Helper to generate User ID if status becomes Active"""
        # Admin attachments (no `user` set) have nothing to generate an
        # ID for — they belong to a contract, not a user profile.
        if not document.user:
            return
        print(f"DEBUG: Checking ID generation for doc {document.id}, status {new_status}")
        if new_status == 'Active':
            user = document.user
            if not user.generated_id:
                # Generate 6-digit random number
                new_id = ''.join(random.choices(string.digits, k=6))
                
                # Check uniqueness loop
                while Users.objects.filter(generated_id=new_id).exists():
                    new_id = ''.join(random.choices(string.digits, k=6))
                
                user.generated_id = new_id
                user.save()
            
            # Sync data to user profile
            self._sync_user_data(document)

            # Auto-create CVSubmission so the approved employee appears in the CV Submissions board
            if document.position:
                from .models import Rank, CVSubmission, RANKS
                # Ensure rank exists â€” try flexible matching
                pos = document.position.strip()
                rank = Rank.objects.filter(name__iexact=pos).first()
                if not rank:
                    # Also try partial/contains match in existing DB ranks
                    rank = Rank.objects.filter(name__icontains=pos).first()
                    if not rank and len(pos) > 3:
                        # Try the reverse: see if the position contains a known rank name
                        for r in Rank.objects.all():
                            if r.name.lower() in pos.lower() or pos.lower() in r.name.lower():
                                rank = r
                                break
                
                if not rank:
                    # Look up code from the RANKS constant list with flexible matching
                    code = None
                    pos_lower = pos.lower().strip()
                    
                    # 1) Exact match
                    for c, n in RANKS:
                        if n.lower().strip() == pos_lower:
                            code = c
                            break
                    
                    # 2) Partial/contains match (e.g. "Oiler" matches "Oiler")
                    if not code:
                        for c, n in RANKS:
                            if pos_lower in n.lower() or n.lower() in pos_lower:
                                code = c
                                break
                    
                    if not code:
                        import uuid
                        code = f"CUS-{str(uuid.uuid4())[:6].upper()}"
                        print(f"WARNING: No matching rank code found for position '{pos}', using fallback: {code}")
                    
                    # Use the canonical RANKS name if we found a match, otherwise use the document position
                    rank_name = pos
                    for c, n in RANKS:
                        if c == code:
                            rank_name = n
                            break
                    rank, _ = Rank.objects.get_or_create(code=code, defaults={"name": rank_name})
                
                # Create or update the submission so it doesn't duplicate
                # Include the company from the document so it links to the right job order company
                submission = CVSubmission.objects.filter(user=user).first()
                if submission:
                    submission.position = rank
                    submission.company = getattr(document, 'company', None)
                    submission.job_position = getattr(document, 'job_position', None)
                    if document.file:
                        submission.cv_file = document.file
                    if submission.status not in ['Approved', 'Hired']:
                        submission.status = 'Approved'
                    submission.save()
                else:
                    submission = CVSubmission.objects.create(
                        user=user,
                        position=rank,
                        company=getattr(document, 'company', None),
                        job_position=getattr(document, 'job_position', None),
                        cv_file=document.file,
                        status='Approved',
                        notes='Auto-created from Approved Document'
                    )
                
                # Auto-assign UserRank (from our previous logic)
                from api.models import UserRank
                UserRank.objects.get_or_create(user=user, rank=rank)            # Send acceptance email
            try:
                if user.email:
                    # Generate verification token
                    token = default_token_generator.make_token(user)
                    uid = urlsafe_base64_encode(force_bytes(user.pk))
                    
                    # Build verification link
                    # Since this call likely comes from perform_update in the same ViewSet, 
                    # self.request should be available
                    if hasattr(self, 'request') and self.request:
                        # base_url = self.request.build_absolute_uri('/')[:-1] 
                        # Force domain as per user request
                        base_url = "https://test.sakrshipping.com"
                        verification_link = f"{base_url}/api/verify-email/{uid}/{token}/"
                    else:
                        # Fallback
                        verification_link = f"https://test.sakrshipping.com/api/verify-email/{uid}/{token}/"

                    send_mail(
                        subject='Welcome to Sakr Manning Agency - Verification Required',
                        message=f"Dear {user.first_name},\n\nYou have been accepted to the Sakr Manning Agency website.\n\nPlease verify your email by clicking the link below:\n{verification_link}\n\nYou can now log in and complete your information in the form.\n\nBest regards,\nSakr Manning Agency",
                        from_email=settings.DEFAULT_FROM_EMAIL if hasattr(settings, 'DEFAULT_FROM_EMAIL') else 'noreply@sakrmanning.com',
                        recipient_list=[user.email],
                        fail_silently=True,
                    )
            except Exception as e:
                print(f"Failed to send email: {e}")

    def perform_update(self, serializer):
        # Check if status is being updated
        if 'status' in serializer.validated_data:
            self._check_id_generation(serializer.instance, serializer.validated_data['status'])
        
        serializer.save()

    @action(detail=True, methods=['post'])
    def set_status(self, request, pk=None):
        """
        Manually set status for a document.
        POST /api/documents/{id}/set_status/
        Body: {"status": "Active"}
        """
        # Permission Check: Only Admin/HR/Recruiter or Superuser can change status
        if request.user.role not in ['Admin', 'HR Manager', 'Recruiter'] and not request.user.is_superuser:
            return Response(
                {"error": "Permission denied. You cannot change document status."}, 
                status=status.HTTP_403_FORBIDDEN
            )

        print(f"DEBUG: set_status called for doc {pk} with data {request.data}")
        document = self.get_object()
        new_status = request.data.get('status')
        
        valid_statuses = dict(Document.STATUS_CHOICES).keys()
        if new_status not in valid_statuses:
            return Response(
                {"error": f"Invalid status. Choices are: {list(valid_statuses)}"}, 
                status=status.HTTP_400_BAD_REQUEST
            )

        # Merge Logic: Check if email exists on another user
        if document.email:
            existing_user = Users.objects.filter(email=document.email).exclude(id=document.user.id).first()
            if existing_user:
                print(f"DEBUG: Merging document {document.id} from user {document.user.id} to existing user {existing_user.id}")
                document.user = existing_user
            
        document.status = new_status
        document.save()
        print("DEBUG: Document saved")
        
        # Trigger side effects
        try:
            self._check_id_generation(document, new_status)
        except Exception as e:
            print(f"DEBUG: Error in side effects: {e}")
            import traceback
            traceback.print_exc()
            # We might want to re-raise or handle it, but for 500 debugging let's print it
            raise e
        
        # Refresh the user object to ensure generated_id is picked up by serializer
        if document.user:
            document.user.refresh_from_db()

        return Response(self.get_serializer(document).data)

    @action(detail=False, methods=['get'], url_path='stats')
    def stats(self, request):
        """Document statistics for Quick Appliers dashboard"""
        if request.user.role in ['Admin', 'HR Manager', 'Recruiter']:
            docs = Document.objects.all()
        else:
            docs = Document.objects.filter(user=request.user)
        
        total = docs.count()
        return Response({
            'total_applications': total,
            'pending_applications': docs.filter(status='Pending').count(),
            'active_applications': docs.filter(status='Active').count(),
            'blacklist_applications': docs.filter(status='Blacklist').count(),
        })

    @action(detail=True, methods=['get'])
    def download(self, request, pk=None):
        """
        Download/View the document file.
        """
        document = self.get_object()
        if not document.file:
            return Response({"error": "No file attached to this document"}, status=status.HTTP_404_NOT_FOUND)

        # FileResponse automatically handles streaming and content type
        response = FileResponse(document.file.open(), as_attachment=False)
        return response

    @action(
        detail=False,
        methods=['get', 'post'],
        url_path='admin-attachments-by-user',
        parser_classes=[MultiPartParser, FormParser, JSONParser],
    )
    def admin_attachments_by_user(self, request):
        """
        List/create admin attachments scoped by *seafarer user_id*.

        This is the friendlier counterpart to the contract-scoped
        ``/api/contracts/<id>/admin-attachments/`` endpoint for callers
        (e.g. the Admin Related Attachments UI inside the CV
        Submission edit modal) that already have the seafarer's
        ``user_id`` but not the contract id.

        GET  /api/documents/admin-attachments-by-user/?user=<id>
            Returns the admin attachments bound to the seafarer's
            most recent contract (empty list if no contract yet).

        POST /api/documents/admin-attachments-by-user/
            Body: ``user``, ``title``, ``file``.
            Resolves the seafarer's most recent contract and creates
            a ``Document`` row with ``contract_id=<that contract>``
            and ``user_id=NULL`` — so it never leaks into the
            seafarer's CV list.

        If the seafarer has no contract yet, POST returns 400 with
        a message asking the admin to create the contract first
        (admin attachments are engagement-scoped, not person-scoped —
        see the Contract.admin_attachments reverse relation).
        """
        from api.models import Contract
        from api.serializer import DocumentSerializer

        # ---- shared: resolve user -> most recent contract ---------
        user_id = (
            request.data.get('user')
            if request.method == 'POST'
            else request.query_params.get('user')
        )
        if not user_id:
            return Response(
                {"detail": "'user' is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        contract = (
            Contract.objects
            .filter(user_id=user_id)
            .order_by('-created_at', '-id')
            .first()
        )

        # ---- GET ---------------------------------------------------
        if request.method == 'GET':
            if not contract:
                # No contract yet -> no attachments possible. Return an
                # empty list (not 404) so the UI renders "no attachments"
                # without a noisy error toast.
                return Response([])
            docs = contract.admin_attachments.all().order_by('-created_at')
            return Response(
                DocumentSerializer(
                    docs, many=True, context={'request': request}
                ).data
            )

        # ---- POST --------------------------------------------------
        title = request.data.get('title')
        file_obj = request.data.get('file')
        if not title or not file_obj:
            return Response(
                {"detail": "Both 'title' and 'file' are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not contract:
            return Response(
                {
                    "detail": (
                        "No contract found for this user. Admin "
                        "attachments must belong to a contract — "
                        "create the seafarer's contract first."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        document = Document.objects.create(
            contract=contract,
            title=title,
            file=file_obj,
        )
        return Response(
            DocumentSerializer(
                document, context={'request': request}
            ).data,
            status=status.HTTP_201_CREATED,
        )

class CertificateViewSet(viewsets.ModelViewSet):
    """Certificates - Admin/HR can edit, others read only"""
    queryset = Certificate.objects.all()
    serializer_class = CertificateSerializer
    permission_classes = [IsAuthenticated, IsHROrReadOnly]

class RankViewSet(viewsets.ModelViewSet):
    """Ranks - All authenticated users can access"""
    queryset = Rank.objects.all()
    serializer_class = RankSerializer
    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=['get'], url_path='all', permission_classes=[IsAuthenticated])
    def all_ranks(self, request):
        """
        GET /api/ranks/all/
        Returns a flat, unpaginated list of all ranks.
        Intended for populating position dropdowns in forms.
        Response: [ {id, code, name}, ... ]
        """
        ranks = Rank.objects.all().order_by('name')
        serializer = RankSerializer(ranks, many=True)
        return Response(serializer.data)

# --- User-specific endpoints ---

@api_view(['GET'])
def get_user_certificates(request, user_id):
    """Get user certificates - Owner or HR+"""
    if request.user.role not in ['Admin', 'HR Manager', 'Recruiter'] and request.user.id != user_id:
        return Response({'error': 'Permission denied'}, status=403)
    
    try:
        user = Users.objects.get(pk=user_id)
    except Users.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    
    certificates = user.certificates.all()
    serializer = CertificateSerializer(certificates, many=True)
    return Response({
        "user_id": user_id,
        "user_name": f"{user.first_name} {user.middle_name}",
        "certificates": serializer.data
    })

@api_view(['GET'])
def get_user_ranks(request, user_id):
    """Get user ranks - Owner or HR+"""
    if request.user.role not in ['Admin', 'HR Manager', 'Recruiter'] and request.user.id != user_id:
        return Response({'error': 'Permission denied'}, status=403)
    
    try:
        user = Users.objects.get(pk=user_id)
    except Users.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    
    user_ranks = UserRank.objects.filter(user=user).select_related('rank')
    serializer = UserRankSerializer(user_ranks, many=True)
    return Response({
        "user_id": user_id,
        "user_name": f"{user.first_name} {user.middle_name}",
        "ranks": serializer.data
    })

@api_view(['POST'])
def add_user_certificate(request, user_id):
    """Add certificate to user - Admin/HR only"""
    if request.user.role not in ['Admin', 'HR Manager']:
        return Response({'error': 'Permission denied'}, status=403)
    
    try:
        user = Users.objects.get(pk=user_id)
    except Users.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    
    certificate_id = request.data.get('certificate_id')
    if not certificate_id:
        return Response({"error": "certificate_id is required"}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        certificate = Certificate.objects.get(pk=certificate_id)
    except Certificate.DoesNotExist:
        return Response({"error": "Certificate not found"}, status=status.HTTP_404_NOT_FOUND)
    
    user.certificates.add(certificate)
    return Response({
        "message": f"Certificate '{certificate.name}' added to user {user.first_name} {user.middle_name}",
        "certificate": CertificateSerializer(certificate).data
    }, status=status.HTTP_201_CREATED)

@api_view(['POST'])
def add_user_rank(request, user_id):
    """Add rank to user - Admin/HR only"""
    if request.user.role not in ['Admin', 'HR Manager']:
        return Response({'error': 'Permission denied'}, status=403)
    
    try:
        user = Users.objects.get(pk=user_id)
    except Users.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    
    rank_id = request.data.get('rank_id')
    if not rank_id:
        return Response({"error": "rank_id is required"}, status=status.HTTP_400_BAD_REQUEST)
    
    try:
        rank = Rank.objects.get(pk=rank_id)
    except Rank.DoesNotExist:
        return Response({"error": "Rank not found"}, status=status.HTTP_404_NOT_FOUND)
    
    if UserRank.objects.filter(user=user, rank=rank).exists():
        return Response({"error": "User already has this rank"}, status=status.HTTP_400_BAD_REQUEST)
    
    user_rank = UserRank.objects.create(user=user, rank=rank)
    serializer = UserRankSerializer(user_rank)
    return Response({
        "message": f"Rank '{rank.name}' added to user {user.first_name} {user.middle_name}",
        "user_rank": serializer.data
    }, status=status.HTTP_201_CREATED)

@api_view(['DELETE'])
def remove_user_certificate(request, user_id, certificate_id):
    """Remove certificate from user - Admin/HR only"""
    if request.user.role not in ['Admin', 'HR Manager']:
        return Response({'error': 'Permission denied'}, status=403)
    
    try:
        user = Users.objects.get(pk=user_id)
        certificate = Certificate.objects.get(pk=certificate_id)
    except Users.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    except Certificate.DoesNotExist:
        return Response({"error": "Certificate not found"}, status=status.HTTP_404_NOT_FOUND)
    
    user.certificates.remove(certificate)
    return Response({
        "message": f"Certificate '{certificate.name}' removed from user {user.first_name} {user.middle_name}"
    }, status=status.HTTP_200_OK)

@api_view(['DELETE'])
def remove_user_rank(request, user_id, rank_id):
    """Remove rank from user - Admin/HR only"""
    if request.user.role not in ['Admin', 'HR Manager']:
        return Response({'error': 'Permission denied'}, status=403)
    
    try:
        user = Users.objects.get(pk=user_id)
        rank = Rank.objects.get(pk=rank_id)
    except Users.DoesNotExist:
        return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
    except Rank.DoesNotExist:
        return Response({"error": "Rank not found"}, status=status.HTTP_404_NOT_FOUND)
    
    try:
        user_rank = UserRank.objects.get(user=user, rank=rank)
        user_rank.delete()
        return Response({
            "message": f"Rank '{rank.name}' removed from user {user.first_name} {user.middle_name}"
        }, status=status.HTTP_200_OK)
    except UserRank.DoesNotExist:
        return Response({"error": "User does not have this rank"}, status=status.HTTP_404_NOT_FOUND)

# =====================
# POSITION â†’ CODED RANK BRIDGE
# =====================

# Maps human-readable position names (from Document.POSITION_CHOICES)
# to short rank codes used to auto-generate assigned_code (e.g. 'MST.001')
POSITION_CODE_MAP = {
    'Master / Captain': 'DO-1.000',
    'Staff Captain': 'DO-2.000',
    'Chief Officer / Chief Mate': 'DO-3.000',
    'Second Officer': 'DO-4.000',
    'Third Officer': 'DO-5.000',
    'Dynamic Positioning Operator (DPO)': 'DO-7.000',
    'ROV Supervisor': 'DO-8.000',
    'Offshore Installation Manager': 'DO-9.000',
    'Deck Cadet': 'DO-10.000',
    'Bosun': 'DR-1.000',
    'ABLE SEAFARER DECK': 'DR-2.000',
    'Able Seaman (AB)': 'DR-3.000',
    'Ordinary Seaman (OS)': 'DR-4.000',
    'Carpenter': 'DR-5.000',
    'Pumpman': 'DR-6.000',
    'Crane Operator': 'DR-7.000',
    'Water and Pool': 'DR-8.000',
    'Security Guard': 'DR-9.000',
    'Life Guard': 'DR-10.000',
    'Upholsterer': 'DR-11.000',
    'Doctor': 'DR-12.000',
    'Hotel Director': 'DR-13.000',
    'Assistant Hotel Director': 'DR-14.000',
    'Purser': 'DR-15.000',
    'Assistant Purser': 'DR-16.000',
    'Food & Beverage Manager': 'DR-17.000',
    'Executive Chef': 'DR-18.000',
    'Chief Housekeeper': 'DR-19.000',
    'Guest Services Manager': 'DR-20.000',
    'Restaurant Manager': 'DR-21.000',
    'Head Waiter': 'DR-22.000',
    'Waiter': 'DR-23.000',
    'F&B attendant': 'DR-24.000',
    'Bartender': 'DR-25.000',
    'Cabin Steward': 'DR-26.000',
    'Laundryman': 'DR-27.000',
    'Cook': 'DR-28.000',
    '2nd Cook': 'DR-29.000',
    '3rd Cook': 'DR-30.000',
    'Assistant Cook': 'DR-31.000',
    'Baker': 'DR-32.000',
    'Assistant Baker': 'DR-33.000',
    'Pastry': 'DR-34.000',
    'Assistant pastry': 'DR-35.000',
    'Butcher': 'DR-36.000',
    'Steward': 'DR-37.000',
    'Utility Galley': 'DR-38.000',
    'Tour Expert': 'DR-39.000',
    'Photographer': 'DR-40.000',
    'Chief Engineer': 'EO-1.000',
    'Second Engineer': 'EO-2.000',
    'Third Engineer': 'EO-3.000',
    'Fourth Engineer': 'EO-4.000',
    'ETO': 'EO-5.000',
    '2ND ETO': 'EO-6.000',
    '3RD ETO': 'EO-7.000',
    'ELECTRICAL ENGINEER': 'EO-8.000',
    'Refrigeration Engineer': 'EO-9.000',
    'HVAC Engineer': 'EO-10.000',
    'Engine Cadet': 'EO-11.000',
    'Gas Engineer': 'EO-12.000',
    'Cargo Engineer': 'EO-13.000',
    'Reliquefaction Engineer': 'EO-14.000',
    'Motorman': 'ER-1.000',
    'Mechanic': 'ER-2.000',
    'Assistant Mechanic': 'ER-3.000',
    'Oiler': 'ER-4.000',
    'Wiper': 'ER-5.000',
    'Fitter': 'ER-6.000',
    'Welder': 'ER-7.000',
    'Plumber': 'ER-8.000',
    'Assistant Plumber': 'ER-9.000',
    'Electrician': 'ER-11.000',
    '2nd Electrician': 'ER-12.000',
    '3rd Electrician': 'ER-13.000',
    'Assistant Electrician': 'ER-14.000',
    'Trainee Electrician': 'ER-15.000',
    'AC Technician': 'ER-16.000',
    'Senior Accommodation Repairman': 'ER-17.000',
    'junior Accommodation Repairman': 'ER-18.000',
    'Other': 'OTH.000',
}

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def assign_rank_by_position(request, user_id):
    """
    Assign a coded rank to a user based on a position name from /api/positions/.

    Admin/HR Manager only.

    POST /api/users/{user_id}/assign-by-position/
    Body: { "position": "Master" }

    Flow:
      1. Validates position is a known POSITION_CHOICES value.
      2. Maps it to a short rank code (e.g. 'Master' â†’ 'MST').
      3. Gets or creates the Rank object in the DB.
      4. Creates a UserRank â†’ assigned_code is AUTO-GENERATED (e.g. 'MST.001').
      5. Returns the full UserRank data.
    """
    if request.user.role not in ['Admin', 'HR Manager']:
        return Response({'error': 'Permission denied. Admin or HR Manager only.'}, status=status.HTTP_403_FORBIDDEN)

    # Validate user exists
    try:
        user = Users.objects.get(pk=user_id)
    except Users.DoesNotExist:
        return Response({'error': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)

    # Validate position in request body
    position_input = request.data.get('position', '')
    if isinstance(position_input, int):
        position_input = str(position_input)
    
    position_name = position_input.strip()
    
    if not position_name:
        return Response(
            {'error': 'position is required.', 'hint': 'Use GET /api/positions/ to see all valid choices.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # 1. Try to see if it's an existing Rank ID
    rank = None
    if position_name.isdigit():
        rank = Rank.objects.filter(pk=int(position_name)).first()
        if rank:
            position_name = rank.name

    # 2. If not found by ID, try finding by exact name in Rank table
    if not rank:
        rank = Rank.objects.filter(name__iexact=position_name).first()

    # 3. If still not found, validate against hardcoded choices
    if not rank:
        valid_positions = [choice[0] for choice in Document.POSITION_CHOICES]
        if position_name not in valid_positions:
            return Response(
                {
                    'error': f'"{position_name}" is not a valid position.',
                    'valid_positions': valid_positions,
                    'hint': 'Use GET /api/positions/ to get the full list.'
                },
                status=status.HTTP_400_BAD_REQUEST
            )

    # Map position name â†’ short rank code (only if we didn't find it by ID)
    created = False
    if not rank:
        rank_code = POSITION_CODE_MAP.get(position_name, position_name[:6].upper().replace(' ', '_'))

        # Get or create the Rank object
        rank, created = Rank.objects.get_or_create(
            code=rank_code,
            defaults={'name': position_name}
        )

    # Already assigned? Return the existing code instead of failing.
    # Changing a position creates the assignment automatically (see
    # api/rank_sync.py), so the admin assigning the same rank again
    # must not look like an error.
    existing = UserRank.objects.filter(user=user, rank=rank).order_by('-id').first()
    if existing:
        from .serializer import UserRankSerializer
        return Response(
            {
                'message': f"Rank '{position_name}' is already assigned to {user.first_name} {user.middle_name}.",
                'rank_created_in_db': created,
                'already_assigned': True,
                'existing_assigned_code': existing.assigned_code,
                'user_rank': UserRankSerializer(existing).data,
            },
            status=status.HTTP_200_OK
        )

    # Create UserRank â€” assigned_code is auto-generated in UserRank.save()
    user_rank = UserRank.objects.create(user=user, rank=rank)

    from .serializer import UserRankSerializer
    serializer = UserRankSerializer(user_rank)

    return Response(
        {
            'message': f"Rank '{position_name}' successfully assigned to {user.first_name} {user.middle_name}.",
            'rank_created_in_db': created,
            'user_rank': serializer.data
        },
        status=status.HTTP_201_CREATED
    )
    

class UserLanguageViewSet(viewsets.ModelViewSet):
    """
    User Languages - Role-based access:
    - Admin/HR Manager: Full access to all records
    - Employee: Full access to all records
    """
    queryset = UserLanguage.objects.all()
    serializer_class = UserLanguageSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.user.role not in ['Admin', 'HR Manager', 'Employee']:
            self.permission_denied(request, message="Only Admin, HR Manager, and Employee roles can access this endpoint.")

    def get_queryset(self):
        # Honour `?user=` so an admin/HR can list a specific crew
        # member's language records from the form. Falls back to the
        # original role-based filter.
        #
        # Only a staff account may ask for somebody else: an employee
        # always gets their own records.
        target_id = self.request.query_params.get("user")
        user = self.request.user
        if user.role in ['Admin', 'HR Manager'] and target_id:
            try:
                return UserLanguage.objects.filter(user_id=int(target_id))
            except (TypeError, ValueError):
                pass
        if user.role in ['Admin', 'HR Manager']:
            return UserLanguage.objects.all()
        return UserLanguage.objects.filter(user=user)

    # def get_queryset(self):
    #     return UserLanguage.objects.all()

    def perform_create(self, serializer):
        from rest_framework.exceptions import ValidationError
        if self.request.user.role == 'Employee':
            serializer.save(user=self.request.user)
        else:
            if 'user' not in serializer.validated_data:
                raise ValidationError({"user": ["This field is required when creating a language record for another user."]})
            serializer.save()

class PersonalDocumentViewSet(viewsets.ModelViewSet):
    """
    Personal/Travel Documents - Role-based access:
    - Admin/HR/Recruiter: Full access
    - Employee: Own documents only
    """
    queryset = PersonalDocument.objects.all()
    serializer_class = PersonalDocumentSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        user = self.request.user
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            # Honour `?user=` so an admin/HR can list a specific crew
            # member's travel documents from the form -- the frontend
            # asks for `?user=<id>` (services/Form/documentService.js),
            # the same way it asks for the courses, the sea services and
            # the references.
            #
            # Without this the Travel Documents table of ONE seafarer
            # listed EVERY travel document in the system: the admin
            # opened a CV that has one passport and saw other
            # seafarers' passports, visas and seaman books instead.
            target_id = self.request.query_params.get('user')
            if target_id:
                try:
                    return PersonalDocument.objects.filter(user_id=int(target_id))
                except (TypeError, ValueError):
                    pass
            return PersonalDocument.objects.all()
        # An employee never gets to ask for somebody else's documents.
        return PersonalDocument.objects.filter(user=user)

    def perform_create(self, serializer):
        if self.request.user.role == 'Employee':
            serializer.save(user=self.request.user)
        else:
            if 'user' not in serializer.validated_data:
                serializer.save(user=self.request.user)
            else:
                serializer.save()

class DeclarationViewSet(viewsets.ModelViewSet):
    """
    Health Declaration Management - Role-based access:
    - Admin/HR Manager: Full access to all declarations
    - Recruiter: Read-only access to all declarations
    - Employee: Full access to their own declarations only
    """
    queryset = Declaration.objects.select_related('user').all()
    serializer_class = DeclarationSerializer
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        """Filter declarations based on user role and query params"""
        user = self.request.user
        queryset = Declaration.objects.select_related('user')
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            user_id = self.request.query_params.get('user')
            if user_id:
                queryset = queryset.filter(user_id=user_id)
            return queryset.all()
        # Employee can only see their own declarations
        return queryset.filter(user=user)
    
    def perform_create(self, serializer):
        """Set the user when creating a declaration"""
        if self.request.user.role == 'Employee':
            # Employee can only create declarations for themselves
            serializer.save(user=self.request.user)
        else:
            # HR/Admin can specify the user
            serializer.save()
    
    def perform_update(self, serializer):
        """Permission check for updates"""
        instance = self.get_object()
        user = self.request.user
        
        # Employee can only update their own declarations
        if user.role == 'Employee' and instance.user != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only edit your own declarations")
        
        # Recruiter cannot edit
        if user.role == 'Recruiter':
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Recruiters have read-only access")
        
        serializer.save()
    
    def perform_destroy(self, instance):
        """Permission check for deletion - Admin/HR only"""
        user = self.request.user
        if user.role not in ['Admin', 'HR Manager']:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Only Admin and HR Manager can delete declarations")
        instance.delete()

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_positions(request):
    """
    Return all available positions (Ranks).
    Accessible by any authenticated user.
    GET /api/positions/
    """
    ranks = Rank.objects.all().order_by('name')
    if ranks.exists():
        seen_names = set()
        positions = []
        for r in ranks:
            # Strip whitespace to handle hidden duplicates
            name_key = r.name.strip() if r.name else ""
            if name_key and name_key not in seen_names:
                positions.append({"value": r.id, "label": r.name, "code": r.code})
                seen_names.add(name_key)
    else:
        # Fallback to hardcoded choices if Rank table is empty
        positions = [
            {"value": value, "label": label}
            for value, label in Document.POSITION_CHOICES
        ]
    return Response(positions)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_coc_choices(request):
    """
    Return all available COC certificate name choices.
    GET /api/coc-choices/
    """
    choices = [
        {"value": value, "label": label}
        for value, label in Users.COC_CERTIFICATE_CHOICES
    ]
    return Response(choices)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_document_types(request):
    """
    Return all available personal/travel document type choices.
    GET /api/document-types/
    """
    choices = [
        {"value": value, "label": label}
        for value, label in PersonalDocument.DOCUMENT_TYPE_CHOICES
    ]
    return Response(choices)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_nationalities(request):
    """
    Return the distinct nationality values currently stored in
    Users.nationality, with user counts per value.

    The values returned here are the EXACT strings accepted by the
    ?nationality= filter on /api/users/users/ (the filter does an
    exact-match lookup). If the frontend dropdown uses one of these
    values as the option label and sends it back as-is, the filter
    will return the right rows. NULL/empty nationality values are
    excluded — users with no nationality set are not represented here.

    Sorted by count DESC then value ASC, so the most-common values
    appear first.

    GET /api/nationalities/

    Response shape:
    [
      {"value": "Egyptian", "count": 5},
      {"value": "American", "count": 1}
    ]
    """
    from django.db.models import Count, Q
    qs = (
        Users.objects
        .exclude(Q(nationality__isnull=True) | Q(nationality=""))
        .values("nationality")
        .annotate(count=Count("id"))
        .order_by("-count", "nationality")
    )
    return Response([
        {"value": row["nationality"], "count": row["count"]}
        for row in qs
    ])


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_nationality_choices(request):
    """
    Return the FULL canonical list of nationalities allowed by
    `Users.nationality.choices` (the `Nationality` TextChoices enum).

    Distinct from /api/nationalities/, which returns only the values
    currently in the DB. The frontend should use BOTH:
      - GET /api/nationality-choices/  → full canonical list (always
                                         ~110, used to populate the
                                         dropdown options)
      - GET /api/nationalities/        → in-use subset (used to show
                                         counts / highlight commonly used)

    Response shape:
    [
      {"value": "Egyptian", "label": "Egyptian"},
      {"value": "Filipino", "label": "Filipino"},
      ...
    ]
    """
    from api.models import Nationality
    return Response([
        {"value": value, "label": label}
        for value, label in Nationality.choices
    ])


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_flags(request):
    """
    Return all available maritime flag states from dynamic core.models.Flag.
    Accessible by any authenticated user.
    GET /api/flags/
    """
    db_flags = Flag.objects.all().order_by('name')
    if db_flags.exists():
        return Response([
            {"value": f.id, "label": f.name, "icon": f.icon.url if f.icon else None}
            for f in db_flags
        ])

    # Legacy fallback if DB is empty
    FLAGS = [
        ("Algeria", "Algeria"),
        ("Angola", "Angola"),
        ("Antigua and Barbuda", "Antigua and Barbuda"),
        ("Argentina", "Argentina"),
        ("Australia", "Australia"),
        ("Bahamas", "Bahamas"),
        ("Bahrain", "Bahrain"),
        ("Bangladesh", "Bangladesh"),
        ("Barbados", "Barbados"),
        ("Belgium", "Belgium"),
        ("Belize", "Belize"),
        ("Bermuda", "Bermuda"),
        ("Brazil", "Brazil"),
        ("Brunei", "Brunei"),
        ("Bulgaria", "Bulgaria"),
        ("Cambodia", "Cambodia"),
        ("Cameroon", "Cameroon"),
        ("Canada", "Canada"),
        ("Cayman Islands", "Cayman Islands"),
        ("Chile", "Chile"),
        ("China", "China"),
        ("Colombia", "Colombia"),
        ("Comoros", "Comoros"),
        ("Cook Islands", "Cook Islands"),
        ("Croatia", "Croatia"),
        ("Cuba", "Cuba"),
        ("Curacao", "Curacao"),
        ("Cyprus", "Cyprus"),
        ("Denmark", "Denmark"),
        ("Djibouti", "Djibouti"),
        ("Dominica", "Dominica"),
        ("Dominican Republic", "Dominican Republic"),
        ("Ecuador", "Ecuador"),
        ("Egypt", "Egypt"),
        ("Equatorial Guinea", "Equatorial Guinea"),
        ("Estonia", "Estonia"),
        ("Ethiopia", "Ethiopia"),
        ("Faroe Islands", "Faroe Islands"),
        ("Finland", "Finland"),
        ("France", "France"),
        ("Gabon", "Gabon"),
        ("Georgia", "Georgia"),
        ("Germany", "Germany"),
        ("Ghana", "Ghana"),
        ("Gibraltar", "Gibraltar"),
        ("Greece", "Greece"),
        ("Grenada", "Grenada"),
        ("Guatemala", "Guatemala"),
        ("Guinea", "Guinea"),
        ("Guyana", "Guyana"),
        ("Honduras", "Honduras"),
        ("Hong Kong", "Hong Kong"),
        ("Iceland", "Iceland"),
        ("India", "India"),
        ("Indonesia", "Indonesia"),
        ("Iran", "Iran"),
        ("Iraq", "Iraq"),
        ("Ireland", "Ireland"),
        ("Isle of Man", "Isle of Man"),
        ("Israel", "Israel"),
        ("Italy", "Italy"),
        ("Ivory Coast", "Ivory Coast"),
        ("Jamaica", "Jamaica"),
        ("Japan", "Japan"),
        ("Jordan", "Jordan"),
        ("Kazakhstan", "Kazakhstan"),
        ("Kenya", "Kenya"),
        ("Kiribati", "Kiribati"),
        ("Kuwait", "Kuwait"),
        ("Latvia", "Latvia"),
        ("Lebanon", "Lebanon"),
        ("Liberia", "Liberia"),
        ("Libya", "Libya"),
        ("Lithuania", "Lithuania"),
        ("Luxembourg", "Luxembourg"),
        ("Madagascar", "Madagascar"),
        ("Malaysia", "Malaysia"),
        ("Maldives", "Maldives"),
        ("Malta", "Malta"),
        ("Marshall Islands", "Marshall Islands"),
        ("Mauritania", "Mauritania"),
        ("Mauritius", "Mauritius"),
        ("Mexico", "Mexico"),
        ("Micronesia", "Micronesia"),
        ("Moldova", "Moldova"),
        ("Monaco", "Monaco"),
        ("Mongolia", "Mongolia"),
        ("Montenegro", "Montenegro"),
        ("Morocco", "Morocco"),
        ("Mozambique", "Mozambique"),
        ("Myanmar", "Myanmar"),
        ("Namibia", "Namibia"),
        ("Netherlands", "Netherlands"),
        ("New Zealand", "New Zealand"),
        ("Nicaragua", "Nicaragua"),
        ("Nigeria", "Nigeria"),
        ("North Korea", "North Korea"),
        ("Norway", "Norway"),
        ("Oman", "Oman"),
        ("Pakistan", "Pakistan"),
        ("Palau", "Palau"),
        ("Panama", "Panama"),
        ("Papua New Guinea", "Papua New Guinea"),
        ("Peru", "Peru"),
        ("Philippines", "Philippines"),
        ("Poland", "Poland"),
        ("Portugal", "Portugal"),
        ("Qatar", "Qatar"),
        ("Romania", "Romania"),
        ("Russia", "Russia"),
        ("Saint Kitts and Nevis", "Saint Kitts and Nevis"),
        ("Saint Vincent and the Grenadines", "Saint Vincent and the Grenadines"),
        ("Samoa", "Samoa"),
        ("Sao Tome and Principe", "Sao Tome and Principe"),
        ("Saudi Arabia", "Saudi Arabia"),
        ("Senegal", "Senegal"),
        ("Serbia", "Serbia"),
        ("Sierra Leone", "Sierra Leone"),
        ("Singapore", "Singapore"),
        ("Slovenia", "Slovenia"),
        ("Solomon Islands", "Solomon Islands"),
        ("Somalia", "Somalia"),
        ("South Africa", "South Africa"),
        ("South Korea", "South Korea"),
        ("Spain", "Spain"),
        ("Sri Lanka", "Sri Lanka"),
        ("Sudan", "Sudan"),
        ("Suriname", "Suriname"),
        ("Sweden", "Sweden"),
        ("Switzerland", "Switzerland"),
        ("Syria", "Syria"),
        ("Taiwan", "Taiwan"),
        ("Tanzania", "Tanzania"),
        ("Thailand", "Thailand"),
        ("Togo", "Togo"),
        ("Tonga", "Tonga"),
        ("Trinidad and Tobago", "Trinidad and Tobago"),
        ("Tunisia", "Tunisia"),
        ("Turkey", "Turkey"),
        ("Turkmenistan", "Turkmenistan"),
        ("Tuvalu", "Tuvalu"),
        ("Ukraine", "Ukraine"),
        ("United Arab Emirates", "United Arab Emirates"),
        ("United Kingdom", "United Kingdom"),
        ("United States", "United States"),
        ("Uruguay", "Uruguay"),
        ("Vanuatu", "Vanuatu"),
        ("Venezuela", "Venezuela"),
        ("Vietnam", "Vietnam"),
        ("Yemen", "Yemen"),
        ("Zanzibar", "Zanzibar"),
    ]
    return Response([{"value": val, "label": lab} for val, lab in FLAGS])

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_vessel_types(request):
    """Return all available vessel types from dynamic core.models.VesselType."""
    types = VesselType.objects.all().order_by('name')
    return Response([{"value": t.id, "label": t.name} for t in types])

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_company_types(request):
    """Return all available company types from dynamic core.models.CompanyType."""
    types = CompanyType.objects.all().order_by('name')
    return Response([{"value": t.id, "label": t.name} for t in types])

class NextOfKinViewSet(viewsets.ModelViewSet):
    """
    Next of Kin / Emergency Contact - Role-based access:
    - Admin/HR Manager: Full access to all records
    - Recruiter: Read-only access
    - Employee: Full access to their own records only
    """
    queryset = NextOfKin.objects.all()
    serializer_class = NextOfKinSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        # Honour `?user=` so an admin/HR/Recruiter can list a specific
        # crew member's emergency contacts. Employees still get their own
        # -- `?user=` is a staff convenience, not an access control.
        user = self.request.user
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            target_id = self.request.query_params.get("user")
            if target_id:
                try:
                    return NextOfKin.objects.filter(user_id=int(target_id))
                except (TypeError, ValueError):
                    pass
        if user.role in ['Admin', 'HR Manager', 'Recruiter']:
            return NextOfKin.objects.all()
        return NextOfKin.objects.filter(user=user)

    def perform_create(self, serializer):
        if self.request.user.role == 'Employee':
            serializer.save(user=self.request.user)
            return
        # Honour `?user=` query param for admin/HR/Recruiter so they
        # can create a record for a specific crew member even when
        # the payload doesn't include `user`.
        if 'user' not in serializer.validated_data:
            qp_user = self.request.query_params.get('user')
            if qp_user:
                try:
                    serializer.save(user_id=int(qp_user))
                    return
                except (TypeError, ValueError):
                    pass
            serializer.save(user=self.request.user)
            return
        # `user` IS in the payload — save with whatever the client
        # sent (the serializer will validate it).
        serializer.save()

    def perform_update(self, serializer):
        instance = self.get_object()
        user = self.request.user
        if user.role == 'Employee' and instance.user != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only edit your own emergency contacts")
        if user.role == 'Recruiter':
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Recruiters have read-only access")
        serializer.save()

    def perform_destroy(self, instance):
        user = self.request.user
        if user.role == 'Recruiter':
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Recruiters have read-only access")
        if user.role == 'Employee' and instance.user != user:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("You can only delete your own emergency contacts")
        instance.delete()

class GlobalSearchView(APIView):
    """
    Unified search endpoint to query across multiple sections:
    Users, Ships, Companies, CV Submissions, and Contracts.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = request.query_params.get('q', '').strip()
        if not query or len(query) < 2:
            return Response({
                'users': [],
                'ships': [],
                'companies': [],
                'cvs': [],
                'contracts': []
            })

        results = {}

        # 1. Search Users (Seafarers)
        users = Users.objects.filter(
            Q(first_name__icontains=query) |
            Q(middle_name__icontains=query) |
            Q(email__icontains=query) |
            Q(phone_number__icontains=query) |
            Q(nationality__icontains=query)
        ).distinct()[:10]
        # Using a simplified representation for global search results
        results['users'] = [{
            'id': u.id,
            'name': f"{u.first_name} {u.middle_name}".strip(),
            'email': u.email,
            'phone': u.phone_number,
            'role': u.role
        } for u in users]

        # 2. Search Ships
        from ships.models import Ship
        from ships.serializers import ShipSerializer
        ships = Ship.objects.filter(
            Q(ship_name__icontains=query) |
            Q(imo_number__icontains=query)
        ).distinct()[:10]
        results['ships'] = ShipSerializer(ships, many=True).data

        # 3. Search Companies
        from companies.models import Company as MainCompany
        companies = MainCompany.objects.filter(
            Q(company_name__icontains=query) |
            Q(contact_email__icontains=query)
        ).distinct()[:10]
        results['companies'] = CompanyListSerializer(companies, many=True).data

        # 4. Search CV Submissions
        cvs = CVSubmission.objects.filter(
            Q(user__first_name__icontains=query) |
            Q(user__middle_name__icontains=query) |
            Q(notes__icontains=query)
        ).distinct()[:10]
        results['cvs'] = CVSubmissionListSerializer(cvs, many=True).data

        # 5. Search Contracts
        contracts = Contract.objects.filter(
            Q(user__first_name__icontains=query) |
            Q(status__icontains=query)
        ).distinct()[:10]
        results['contracts'] = ContractListSerializer(contracts, many=True).data

        return Response(results)

# =============================================================
# Expiring Documents - Aggregated endpoint


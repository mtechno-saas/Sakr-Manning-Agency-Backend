from django.shortcuts import get_object_or_404
from rest_framework.viewsets import ModelViewSet
from rest_framework.permissions import IsAuthenticated, SAFE_METHODS
from rest_framework.parsers import MultiPartParser, FormParser
from .models import Vaccination
from .serializers import VaccinationSerializer
from .permissions import IsOwner

class VaccinationViewSet(ModelViewSet):
    serializer_class = VaccinationSerializer
    permission_classes = [IsAuthenticated, IsOwner]
    parser_classes = [MultiPartParser, FormParser]

    def get_queryset(self):
        user = self.request.user
        # Honour `?user=` first so the admin-creates-for-crew workflow
        # can list a specific crew member's vaccination records.
        #
        # Only a staff account may ask for somebody else: `IsOwner` is an
        # OBJECT permission (it guards PATCH/DELETE of one record), it
        # does not filter the LIST -- so without the role check here an
        # employee could list another seafarer's vaccination records by
        # asking for them. The security boundary is the user's role, not
        # the URL parameter.
        if user.is_authenticated and getattr(user, "role", None) in (
            "Admin", "HR Manager", "Recruiter"
        ):
            user_id = self.request.query_params.get('user')
            if user_id:
                try:
                    return Vaccination.objects.filter(user_id=int(user_id))
                except (TypeError, ValueError):
                    pass
        # No `?user=` supplied: Admin / HR Manager see all, everyone
        # else sees only their own. Paired with `IsOwner`'s role
        # override so Admin/HR can also PATCH/DELETE any record.
        if user.is_authenticated and getattr(user, "role", None) in (
            "Admin", "HR Manager"
        ):
            return Vaccination.objects.all()
        return Vaccination.objects.filter(user=user)

    def get_object(self):
        """A READ follows the list filter, a WRITE is refused by IsOwner.

        The list is filtered to the employee's own records, so a GET of
        somebody else's vaccination is a 404 ("not yours").  A PATCH /
        PUT / DELETE of somebody else's record must stay the 403 that
        `IsOwner` gives -- not a 404 "not found" -- so the object has to
        be FOUND for the permission class to reject it.  The staff
        behaviour is unchanged.
        """
        user = self.request.user
        is_staff = getattr(user, "role", None) in (
            "Admin", "HR Manager", "Recruiter",
        )
        if is_staff or self.request.method in SAFE_METHODS:
            return super().get_object()
        queryset = self.filter_queryset(Vaccination.objects.all())
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        filter_kwargs = {self.lookup_field: self.kwargs[lookup_url_kwarg]}
        obj = get_object_or_404(queryset, **filter_kwargs)
        # May raise a permission denied (403) -- that is the point.
        self.check_object_permissions(self.request, obj)
        return obj

    def perform_create(self, serializer):
        # Honour `user` in the payload OR `?user=` query param so an admin
        # can add a vaccination on behalf of a crew member. Without this,
        # every vaccination the admin adds is silently saved against the
        # admin's own user_id — same bug pattern we already fixed for
        # Course (7378078a), SeaService, NextOfKin and Reference.
        user_id = self.request.data.get('user') or self.request.query_params.get('user')
        if user_id:
            try:
                serializer.save(user_id=int(user_id))
                return
            except (TypeError, ValueError):
                pass
        serializer.save(user=self.request.user)

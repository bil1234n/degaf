from django.db import transaction
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.core.locations import apply_location
from apps.core.permissions import IsAgencyOwner
from apps.core.serializers_location import SetLocationSerializer
from apps.memberships.models import active_plan_for
from apps.notifications.services import notify
from apps.payments.payouts import PayoutSerializer, payout_data, save_payout
from apps.workers.models import WorkerProfile
from apps.workers.serializers import WorkerListSerializer

from .models import Agency, AgencyInvitation
from .serializers import (
    AgencyInvitationSerializer,
    AgencyListSerializer,
    AgencySerializer,
    InviteSerializer,
)


class AgencyViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Public directory of agencies and companies, plus owner management actions."""

    permission_classes = (permissions.IsAuthenticatedOrReadOnly,)
    filterset_fields = ("agency_type", "city", "verification_status")
    search_fields = ("name", "description", "city")
    ordering_fields = ("average_rating", "completed_jobs", "created_at", "name")

    def get_queryset(self):
        return (
            Agency.objects.filter(is_active=True)
            .select_related("owner")
            .annotate(worker_count=Count("workers", filter=Q(workers__is_active=True)))
        )

    def get_serializer_class(self):
        return AgencyListSerializer if self.action == "list" else AgencySerializer

    @action(detail=True, methods=["get"])
    def workers(self, request, pk=None):
        agency = self.get_object()
        qs = WorkerProfile.objects.public().filter(agency=agency)
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(WorkerListSerializer(page, many=True, context={"request": request}).data)

    # ----- owner endpoints ----------------------------------------------
    def _my_agency(self, request):
        agency = getattr(request.user, "owned_agency", None)
        if not agency:
            raise PermissionDenied(gettext("You do not own an agency."))
        return agency

    @action(detail=False, methods=["get", "patch"], permission_classes=[IsAgencyOwner])
    def mine(self, request):
        agency = self._my_agency(request)
        if request.method == "PATCH":
            serializer = AgencySerializer(agency, data=request.data, partial=True, context={"request": request})
            serializer.is_valid(raise_exception=True)
            serializer.save()
        agency = self.get_queryset().get(pk=agency.pk)
        return Response(AgencySerializer(agency, context={"request": request}).data)

    @extend_schema(request=SetLocationSerializer, responses={200: AgencySerializer})
    @action(detail=False, methods=["post"], url_path="mine/location", permission_classes=[IsAgencyOwner])
    def set_location(self, request):
        """Set the agency's map position: {source: gps|map|area, latitude?, longitude?}."""
        data = SetLocationSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        agency = self._my_agency(request)
        apply_location(agency, data.validated_data["source"], data.validated_data.get("latitude"),
                       data.validated_data.get("longitude"))
        agency.save()  # moves team members who use the agency location
        agency = self.get_queryset().get(pk=agency.pk)
        return Response(AgencySerializer(agency, context={"request": request}).data)

    @extend_schema(request=PayoutSerializer, responses={200: dict})
    @action(detail=False, methods=["get", "put"], url_path="mine/payout", permission_classes=[IsAgencyOwner])
    def payout(self, request):
        """Bank account that receives online payments for team jobs (Chapa split payments)."""
        agency = self._my_agency(request)
        if request.method == "PUT":
            serializer = PayoutSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            save_payout(agency, serializer.validated_data, business_name=agency.name)
        return Response(payout_data(agency))

    @action(detail=False, methods=["get"], url_path="mine/dashboard", permission_classes=[IsAgencyOwner])
    def dashboard(self, request):
        from apps.bookings.models import Booking

        agency = self._my_agency(request)
        bookings = Booking.objects.filter(agency=agency)
        completed = bookings.filter(status=Booking.Status.COMPLETED)
        return Response(
            {
                "workers": agency.workers.filter(is_active=True).count(),
                "pending_invitations": agency.invitations.filter(status=AgencyInvitation.Status.PENDING).count(),
                "bookings_total": bookings.count(),
                "bookings_active": bookings.filter(
                    status__in=[Booking.Status.ACCEPTED, Booking.Status.IN_PROGRESS]
                ).count(),
                "bookings_completed": completed.count(),
                "revenue": completed.aggregate(v=Sum("final_price"))["v"] or 0,
                "average_rating": agency.average_rating,
                "total_reviews": agency.total_reviews,
            }
        )

    @extend_schema(request=InviteSerializer, responses={201: AgencyInvitationSerializer})
    @action(detail=False, methods=["post"], url_path="mine/invite", permission_classes=[IsAgencyOwner])
    def invite(self, request):
        agency = self._my_agency(request)
        serializer = InviteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        worker = get_object_or_404(WorkerProfile, pk=serializer.validated_data["worker"], is_active=True)
        if worker.agency_id == agency.id:
            raise ValidationError(gettext("This worker is already part of your agency."))
        plan = active_plan_for(request.user)
        if plan and plan.max_workers and agency.workers.count() >= plan.max_workers:
            raise ValidationError(gettext("Your plan allows up to %(n)s workers. Upgrade to add more.") % {"n": plan.max_workers})
        if AgencyInvitation.objects.filter(agency=agency, worker=worker, status=AgencyInvitation.Status.PENDING).exists():
            raise ValidationError(gettext("An invitation is already pending for this worker."))
        invitation = AgencyInvitation.objects.create(
            agency=agency, worker=worker, direction=AgencyInvitation.Direction.INVITE,
            message=serializer.validated_data.get("message", ""),
        )
        notify(worker.user, "Agency invitation", "%(agency)s invited you to join their team.",
               kind="agency", data={"invitation_id": invitation.id}, params={"agency": agency.name})
        return Response(AgencyInvitationSerializer(invitation).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"], url_path=r"mine/remove-worker/(?P<worker_id>\d+)",
            permission_classes=[IsAgencyOwner])
    def remove_worker(self, request, worker_id=None):
        agency = self._my_agency(request)
        worker = get_object_or_404(WorkerProfile, pk=worker_id, agency=agency)
        worker.agency = None
        worker.employment_type = WorkerProfile.EmploymentType.INDEPENDENT
        worker.save(update_fields=["agency", "employment_type", "updated_at"])
        notify(worker.user, "Agency update", "You are no longer listed under %(agency)s.", kind="agency",
               params={"agency": agency.name})
        return Response(status=status.HTTP_204_NO_CONTENT)


class AgencyInvitationViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """Invitations visible to the current user (as agency owner or as worker)."""

    serializer_class = AgencyInvitationSerializer
    permission_classes = (permissions.IsAuthenticated,)
    filterset_fields = ("status", "direction")

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return AgencyInvitation.objects.none()
        user = self.request.user
        qs = AgencyInvitation.objects.select_related("agency", "worker__user")
        if user.is_agency:
            return qs.filter(agency__owner=user)
        if user.is_worker:
            return qs.filter(worker__user=user)
        return qs.none()

    @extend_schema(request=None, responses={201: AgencyInvitationSerializer})
    @action(detail=False, methods=["post"], url_path=r"request/(?P<agency_id>\d+)")
    def request_join(self, request, agency_id=None):
        if not request.user.is_worker:
            raise PermissionDenied(gettext("Only workers can request to join an agency."))
        agency = get_object_or_404(Agency, pk=agency_id, is_active=True)
        worker = request.user.worker_profile
        if AgencyInvitation.objects.filter(agency=agency, worker=worker, status=AgencyInvitation.Status.PENDING).exists():
            raise ValidationError(gettext("You already have a pending request with this agency."))
        invitation = AgencyInvitation.objects.create(
            agency=agency, worker=worker, direction=AgencyInvitation.Direction.REQUEST,
            message=request.data.get("message", "")[:255],
        )
        notify(agency.owner, "New join request", "%(name)s wants to join %(agency)s.",
               kind="agency", data={"invitation_id": invitation.id},
               params={"name": request.user.full_name, "agency": agency.name})
        return Response(AgencyInvitationSerializer(invitation).data, status=status.HTTP_201_CREATED)

    def _respond(self, request, pk, accept):
        invitation = get_object_or_404(self.get_queryset(), pk=pk, status=AgencyInvitation.Status.PENDING)
        user = request.user
        # The party that did NOT create the invitation must respond.
        if invitation.direction == AgencyInvitation.Direction.INVITE and invitation.worker.user != user:
            raise PermissionDenied(gettext("Only the invited worker can respond."))
        if invitation.direction == AgencyInvitation.Direction.REQUEST and invitation.agency.owner != user:
            raise PermissionDenied(gettext("Only the agency owner can respond."))

        with transaction.atomic():
            invitation.status = AgencyInvitation.Status.ACCEPTED if accept else AgencyInvitation.Status.DECLINED
            invitation.responded_at = timezone.now()
            invitation.save(update_fields=["status", "responded_at", "updated_at"])
            if accept:
                worker = invitation.worker
                worker.agency = invitation.agency
                worker.employment_type = (
                    WorkerProfile.EmploymentType.COMPANY
                    if invitation.agency.agency_type == Agency.Type.COMPANY
                    else WorkerProfile.EmploymentType.AGENCY
                )
                worker.save(update_fields=["agency", "employment_type", "updated_at"])
                AgencyInvitation.objects.filter(worker=worker, status=AgencyInvitation.Status.PENDING).exclude(
                    pk=invitation.pk
                ).update(status=AgencyInvitation.Status.CANCELLED)

        other = invitation.agency.owner if user == invitation.worker.user else invitation.worker.user
        if accept:
            notify(other, "Invitation accepted", "%(name)s accepted the agency invitation.", kind="agency",
                   params={"name": user.full_name})
        else:
            notify(other, "Invitation declined", "%(name)s declined the agency invitation.", kind="agency",
                   params={"name": user.full_name})
        return Response(AgencyInvitationSerializer(invitation).data)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        return self._respond(request, pk, accept=True)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def decline(self, request, pk=None):
        return self._respond(request, pk, accept=False)

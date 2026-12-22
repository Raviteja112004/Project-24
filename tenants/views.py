from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Tenant, TenantMembership
from .permissions import (
    TENANT_ADMIN_ROLES,
    can_manage_membership,
    get_tenant_membership,
    require_tenant_role,
)
from .serializers import TenantCreateSerializer, TenantMemberCreateSerializer


def _membership_data(membership):
    return {
        "id": membership.pk,
        "user_id": membership.user_id,
        "username": membership.user.get_username(),
        "role": membership.role,
        "created_at": membership.created_at,
    }


class TenantListCreateView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        memberships = (
            TenantMembership.objects.filter(user=request.user)
            .select_related("tenant")
            .order_by("tenant__name")
        )
        return Response(
            [
                {
                    "id": membership.tenant_id,
                    "name": membership.tenant.name,
                    "slug": membership.tenant.slug,
                    "role": membership.role,
                }
                for membership in memberships
            ]
        )

    def post(self, request):
        serializer = TenantCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                tenant = serializer.save()
                membership = TenantMembership.objects.create(
                    user=request.user,
                    tenant=tenant,
                    role=TenantMembership.Role.OWNER,
                )
        except IntegrityError as error:
            raise ValidationError(
                {"slug": "A tenant with this slug already exists."}
            ) from error

        return Response(
            {
                "id": tenant.pk,
                "name": tenant.name,
                "slug": tenant.slug,
                "role": membership.role,
            },
            status=status.HTTP_201_CREATED,
        )


class TenantMembersView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_slug):
        get_tenant_membership(request, tenant_slug)
        memberships = (
            TenantMembership.objects.filter(tenant__slug=tenant_slug)
            .select_related("user")
            .order_by("user__username")
        )
        return Response([_membership_data(member) for member in memberships])

    def post(self, request, tenant_slug):
        actor = get_tenant_membership(request, tenant_slug)

        serializer = TenantMemberCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data["username"]
        role = serializer.validated_data["role"]

        try:
            with transaction.atomic():
                Tenant.objects.select_for_update().get(pk=actor.tenant_id)
                actor = TenantMembership.objects.select_for_update().get(pk=actor.pk)
                require_tenant_role(actor, TENANT_ADMIN_ROLES)
                if not can_manage_membership(actor, new_role=role):
                    raise PermissionDenied(
                        "Only a tenant owner can assign owner or admin roles."
                    )
                if TenantMembership.objects.filter(
                    tenant=actor.tenant,
                    user=user,
                ).exists():
                    raise ValidationError(
                        {"username": "This user is already a tenant member."}
                    )
                membership = TenantMembership.objects.create(
                    tenant=actor.tenant,
                    user=user,
                    role=role,
                )
        except IntegrityError as error:
            raise ValidationError(
                {"username": "This user is already a tenant member."}
            ) from error
        return Response(
            _membership_data(membership),
            status=status.HTTP_201_CREATED,
        )


class TenantMemberDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, tenant_slug, membership_id):
        actor = get_tenant_membership(request, tenant_slug)
        role = request.data.get("role")
        if role not in TenantMembership.Role.values:
            raise ValidationError({"role": "A valid tenant role is required."})
        with transaction.atomic():
            Tenant.objects.select_for_update().get(pk=actor.tenant_id)
            actor = TenantMembership.objects.select_for_update().get(pk=actor.pk)
            target = get_object_or_404(
                TenantMembership.objects.select_for_update().select_related("user"),
                tenant=actor.tenant,
                pk=membership_id,
            )
            if not can_manage_membership(
                actor,
                target_role=target.role,
                new_role=role,
            ):
                raise PermissionDenied(
                    "Your tenant role does not allow changing this membership."
                )
            if (
                target.role == TenantMembership.Role.OWNER
                and role != TenantMembership.Role.OWNER
                and not TenantMembership.objects.filter(
                    tenant=actor.tenant,
                    role=TenantMembership.Role.OWNER,
                ).exclude(pk=target.pk).exists()
            ):
                raise ValidationError(
                    {"role": "A tenant must retain at least one owner."}
                )

            target.role = role
            target.save(update_fields=["role"])
        return Response(_membership_data(target))

    def delete(self, request, tenant_slug, membership_id):
        actor = get_tenant_membership(request, tenant_slug)
        with transaction.atomic():
            Tenant.objects.select_for_update().get(pk=actor.tenant_id)
            actor = TenantMembership.objects.select_for_update().get(pk=actor.pk)
            target = get_object_or_404(
                TenantMembership.objects.select_for_update().select_related("user"),
                tenant=actor.tenant,
                pk=membership_id,
            )
            if not can_manage_membership(actor, target_role=target.role):
                raise PermissionDenied(
                    "Your tenant role does not allow removing this membership."
                )
            if (
                target.role == TenantMembership.Role.OWNER
                and not TenantMembership.objects.filter(
                    tenant=actor.tenant,
                    role=TenantMembership.Role.OWNER,
                ).exclude(pk=target.pk).exists()
            ):
                raise ValidationError(
                    {"membership": "A tenant must retain at least one owner."}
                )

            target.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

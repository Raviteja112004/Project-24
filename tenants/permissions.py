from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import TenantMembership


TENANT_HEADER = "X-Tenant-Slug"
TENANT_ADMIN_ROLES = {
    TenantMembership.Role.OWNER,
    TenantMembership.Role.ADMIN,
}
TENANT_WRITE_ROLES = TENANT_ADMIN_ROLES | {
    TenantMembership.Role.DEVELOPER,
    TenantMembership.Role.MEMBER,
}
ADMIN_ONLY_ROLES = {
    TenantMembership.Role.OWNER,
    TenantMembership.Role.ADMIN,
}


def get_tenant_membership(request, tenant_slug=None):
    tenant_slug = tenant_slug or request.headers.get(TENANT_HEADER)
    if not tenant_slug:
        raise ValidationError(
            {TENANT_HEADER: "This header is required to select a tenant."}
        )

    try:
        return TenantMembership.objects.select_related("tenant").get(
            user=request.user,
            tenant__slug=tenant_slug,
        )
    except TenantMembership.DoesNotExist as error:
        raise PermissionDenied("You do not have access to this tenant.") from error


def require_tenant_role(membership, allowed_roles):
    if membership.role not in allowed_roles:
        raise PermissionDenied("Your tenant role does not allow this action.")


def can_manage_membership(actor, target_role=None, new_role=None):
    if actor.role == TenantMembership.Role.OWNER:
        return True
    if actor.role != TenantMembership.Role.ADMIN:
        return False
    return (
        target_role not in ADMIN_ONLY_ROLES
        and new_role not in ADMIN_ONLY_ROLES
    )

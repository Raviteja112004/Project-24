from django.urls import path

from .views import TenantListCreateView, TenantMemberDetailView, TenantMembersView

urlpatterns = [
    path("", TenantListCreateView.as_view(), name="tenant-list-create"),
    path(
        "<slug:tenant_slug>/members/",
        TenantMembersView.as_view(),
        name="tenant-members",
    ),
    path(
        "<slug:tenant_slug>/members/<int:membership_id>/",
        TenantMemberDetailView.as_view(),
        name="tenant-member-detail",
    ),
]

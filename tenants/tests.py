from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, APITestCase

from .models import Tenant, TenantMembership


class TenantAPITestCase(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner", password="test-pass")
        self.tenant = Tenant.objects.create(name="Acme", slug="acme")
        self.owner_membership = TenantMembership.objects.create(
            user=self.owner,
            tenant=self.tenant,
            role=TenantMembership.Role.OWNER,
        )
        self.client.force_authenticate(self.owner)

    def test_create_tenant_assigns_creator_as_owner(self):
        response = self.client.post(
            reverse("tenant-list-create"),
            {"name": "New Tenant", "slug": "new-tenant"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["role"], TenantMembership.Role.OWNER)
        self.assertTrue(
            TenantMembership.objects.filter(
                user=self.owner,
                tenant__slug="new-tenant",
                role=TenantMembership.Role.OWNER,
            ).exists()
        )

    def test_owner_can_add_a_developer(self):
        developer = User.objects.create_user(
            username="developer",
            password="test-pass",
        )

        response = self.client.post(
            reverse("tenant-members", args=[self.tenant.slug]),
            {"username": developer.username},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["role"], TenantMembership.Role.DEVELOPER)

    def test_admin_cannot_assign_admin_role(self):
        admin = User.objects.create_user(username="admin", password="test-pass")
        target = User.objects.create_user(username="target", password="test-pass")
        TenantMembership.objects.create(
            user=admin,
            tenant=self.tenant,
            role=TenantMembership.Role.ADMIN,
        )
        self.client.force_authenticate(admin)

        response = self.client.post(
            reverse("tenant-members", args=[self.tenant.slug]),
            {"username": target.username, "role": TenantMembership.Role.ADMIN},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_last_owner_cannot_be_removed(self):
        response = self.client.delete(
            reverse(
                "tenant-member-detail",
                args=[self.tenant.slug, self.owner_membership.pk],
            )
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertTrue(
            TenantMembership.objects.filter(pk=self.owner_membership.pk).exists()
        )

    def test_token_endpoint_issues_token_for_password_login(self):
        self.client.force_authenticate(user=None)
        response = self.client.post(
            reverse("api-token-auth"),
            {"username": "owner", "password": "test-pass"},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(Token.objects.filter(key=response.data["token"]).exists())

        token_client = APIClient()
        token_client.credentials(HTTP_AUTHORIZATION=f"Token {response.data['token']}")
        tenant_response = token_client.get(reverse("tenant-list-create"))
        self.assertEqual(tenant_response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(tenant_response.data), 1)

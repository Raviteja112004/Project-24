from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from models_registry.models import Model
from tenants.models import Tenant, TenantMembership


class ModelAPITestCase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="developer", password="test-pass")
        self.tenant = Tenant.objects.create(name="Acme", slug="acme")
        TenantMembership.objects.create(
            user=self.user,
            tenant=self.tenant,
            role=TenantMembership.Role.DEVELOPER,
        )
        self.model = Model.objects.create(
            tenant=self.tenant,
            name="Test Model",
            description="Example model",
        )
        self.client.force_authenticate(self.user)
        self.tenant_header = {"HTTP_X_TENANT_SLUG": self.tenant.slug}

    def test_list_models(self):
        url = reverse("model-list")
        response = self.client.get(url, **self.tenant_header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)

    def test_retrieve_model(self):
        url = reverse("model-detail", args=[self.model.pk])
        response = self.client.get(url, **self.tenant_header)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["name"], "Test Model")

    def test_create_model(self):
        url = reverse("model-list")
        payload = {
            "name": "New Model",
            "description": "Created via API",
        }
        response = self.client.post(
            url,
            payload,
            format="json",
            **self.tenant_header,
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Model.objects.count(), 2)

    def test_model_from_another_tenant_is_not_retrievable(self):
        other_tenant = Tenant.objects.create(name="Other", slug="other")
        other_model = Model.objects.create(tenant=other_tenant, name="Private Model")

        response = self.client.get(
            reverse("model-detail", args=[other_model.pk]),
            **self.tenant_header,
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_viewer_cannot_create_model(self):
        self.user.tenant_memberships.update(role=TenantMembership.Role.VIEWER)

        response = self.client.post(
            reverse("model-list"),
            {"name": "Not Allowed"},
            format="json",
            **self.tenant_header,
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_tenant_header_is_required(self):
        response = self.client.get(reverse("model-list"))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_model_version_is_unique_within_a_model(self):
        url = reverse("model-version-list")
        payload = {"model": self.model.pk, "version": "1.0"}

        first_response = self.client.post(
            url,
            payload,
            format="json",
            **self.tenant_header,
        )
        duplicate_response = self.client.post(
            url,
            payload,
            format="json",
            **self.tenant_header,
        )

        self.assertEqual(first_response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(duplicate_response.status_code, status.HTTP_400_BAD_REQUEST)

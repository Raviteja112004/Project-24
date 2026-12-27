import io
import tarfile
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from models_registry.models import Model, ModelVersion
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

    @override_settings(MINIO_ACCESS_KEY="test-access", MINIO_SECRET_KEY="test-secret")
    @patch("models_registry.views.storages")
    def test_archive_upload_uses_tenant_model_version_prefix(self, storages_mock):
        version = ModelVersion.objects.create(model=self.model, version="v1")
        storage = Mock()
        storage.bucket_name = "inferhub-artifact"
        stored_objects = {}

        def save_object(name, content):
            stored_objects[name] = content.read()
            return name

        storage.save.side_effect = save_object
        storages_mock.__getitem__.return_value = storage

        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
            root_directory = tarfile.TarInfo("./")
            root_directory.type = tarfile.DIRTYPE
            archive.addfile(root_directory)
            model_file = b"model artifact"
            member = tarfile.TarInfo("./model.joblib")
            member.size = len(model_file)
            archive.addfile(member, io.BytesIO(model_file))
        archive_buffer.seek(0)

        response = self.client.post(
            reverse("model-version-upload-artifact", args=[version.pk]),
            {
                "file": SimpleUploadedFile(
                    "classifier.tar.gz",
                    archive_buffer.read(),
                    content_type="application/gzip",
                )
            },
            format="multipart",
            **self.tenant_header,
        )

        expected_prefix = (
            f"tenants/{self.tenant.slug}-{self.tenant.pk}/"
            f"models/test-model-{self.model.pk}/"
            f"versions/v1-{version.pk}/artifacts/"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(
            response.data["storage_uri"].startswith(
                f"s3://inferhub-artifact/{expected_prefix}"
            )
        )
        self.assertTrue(
            storage.save.call_args.args[0].startswith(expected_prefix)
        )
        self.assertTrue(
            storage.save.call_args.args[0].endswith("/model.joblib")
        )
        self.assertEqual(
            stored_objects[storage.save.call_args.args[0]],
            b"model artifact",
        )

    @override_settings(MINIO_ACCESS_KEY="test-access", MINIO_SECRET_KEY="test-secret")
    @patch("models_registry.views.storages")
    def test_archive_upload_rejects_path_traversal(self, storages_mock):
        version = ModelVersion.objects.create(model=self.model, version="v1")
        storage = Mock()
        storage.bucket_name = "inferhub-artifact"
        storages_mock.__getitem__.return_value = storage

        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
            model_file = b"outside tenant prefix"
            member = tarfile.TarInfo("../escape.joblib")
            member.size = len(model_file)
            archive.addfile(member, io.BytesIO(model_file))
        archive_buffer.seek(0)

        response = self.client.post(
            reverse("model-version-upload-artifact", args=[version.pk]),
            {
                "file": SimpleUploadedFile(
                    "unsafe.tar.gz",
                    archive_buffer.read(),
                    content_type="application/gzip",
                )
            },
            format="multipart",
            **self.tenant_header,
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        storage.save.assert_not_called()

    @override_settings(MINIO_ACCESS_KEY="test-access", MINIO_SECRET_KEY="test-secret")
    @patch("models_registry.views.storages")
    def test_onnx_upload_uses_kserve_model_filename(self, storages_mock):
        version = ModelVersion.objects.create(model=self.model, version="v1")
        storage = Mock()
        storage.bucket_name = "inferhub-artifact"
        storage.save.side_effect = lambda name, content: name
        storages_mock.__getitem__.return_value = storage

        response = self.client.post(
            reverse("model-version-upload-artifact", args=[version.pk]),
            {
                "file": SimpleUploadedFile(
                    "classifier.onnx",
                    b"onnx model bytes",
                    content_type="application/octet-stream",
                )
            },
            format="multipart",
            **self.tenant_header,
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(storage.save.call_args.args[0].endswith("/model.onnx"))

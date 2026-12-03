import hashlib
import logging
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import storages
from django.db import DatabaseError, transaction
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status, viewsets
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from tenants.models import TenantMembership

from .models import Model, ModelArtifact, ModelVersion
from .serializers import ModelArtifactSerializer, ModelArtifactUploadSerializer, ModelSerializer, ModelVersionSerializer

logger = logging.getLogger(__name__)


def _hash_uploaded_file(uploaded_file, max_upload_size):
    digest = hashlib.sha256()
    file_size = 0
    for chunk in uploaded_file.chunks():
        file_size += len(chunk)
        if file_size > max_upload_size:
            raise ValidationError("File exceeds the configured upload size limit.")
        digest.update(chunk)
    uploaded_file.seek(0)
    return file_size, digest.hexdigest()


def _delete_storage_file(storage, storage_name):
    if not storage_name:
        return
    try:
        storage.delete(storage_name)
    except Exception:
        logger.exception("Failed to clean up model artifact storage object %s", storage_name)


class ModelViewSet(viewsets.ModelViewSet):
    queryset = Model.objects.all().order_by("-created_at")
    serializer_class = ModelSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if not user.is_authenticated:
            return Model.objects.none()

        tenant_ids = TenantMembership.objects.filter(user=user).values_list(
            "tenant_id", flat=True
        )

        if not tenant_ids:
            return Model.objects.none()

        return Model.objects.filter(tenant_id__in=tenant_ids).order_by("-created_at")

    def get_object(self):
        obj = super().get_object()
        tenant_ids = TenantMembership.objects.filter(user=self.request.user).values_list(
            "tenant_id", flat=True
        )

        if obj.tenant_id not in tenant_ids:
            raise PermissionDenied("You do not have access to this model.")

        return obj

    def perform_create(self, serializer):
        user = self.request.user
        if not user.is_authenticated:
            raise PermissionDenied("Authentication is required to create a model.")

        memberships = TenantMembership.objects.filter(user=user)
        tenant_ids = list(memberships.values_list("tenant_id", flat=True))

        if not tenant_ids:
            raise PermissionDenied("You are not a member of any tenant.")

        if len(tenant_ids) > 1:
            raise PermissionDenied(
                "You belong to multiple tenants. Please select an explicit tenant "
                "through a validated tenant selection flow before creating a model."
            )

        serializer.save(tenant_id=tenant_ids[0])


class ModelArtifactUploadView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, model_version_id):
        authorized_versions = ModelVersion.objects.filter(
            model__tenant__memberships__user=request.user
        )
        model_version = get_object_or_404(
            authorized_versions.select_related("model", "model__tenant"),
            pk=model_version_id,
        )

        uploaded_file = request.FILES.get("file")
        if uploaded_file is None:
            raise ValidationError("A file upload is required.")

        serializer = ModelArtifactUploadSerializer(data={"file": uploaded_file})
        serializer.is_valid(raise_exception=True)

        uploaded_file = serializer.validated_data["file"]
        max_upload_size = getattr(
            settings,
            "MODEL_ARTIFACT_MAX_UPLOAD_SIZE",
            50 * 1024 * 1024,
        )
        file_size, checksum = _hash_uploaded_file(uploaded_file, max_upload_size)
        storage = storages[getattr(settings, "MODEL_ARTIFACT_STORAGE_ALIAS", "default")]
        storage_name = (
            f"{model_version.model.tenant_id}/{model_version.pk}/{uuid4().hex}.onnx"
        )
        saved_name = None
        old_storage_name = None
        created = False

        try:
            with transaction.atomic():
                ModelVersion.objects.select_for_update().get(pk=model_version.pk)
                artifact = (
                    ModelArtifact.objects.select_for_update()
                    .filter(model_version=model_version)
                    .first()
                )

                if artifact and artifact.sha256 == checksum:
                    return Response(
                        ModelArtifactSerializer(artifact).data,
                        status=status.HTTP_200_OK,
                    )

                saved_name = storage.save(storage_name, uploaded_file)
                original_filename = uploaded_file.name.replace("\\", "/").rsplit("/", 1)[-1]

                if artifact is None:
                    artifact = ModelArtifact.objects.create(
                        model_version=model_version,
                        storage_uri=saved_name,
                        original_filename=original_filename,
                        file_size=file_size,
                        sha256=checksum,
                    )
                    created = True
                else:
                    old_storage_name = artifact.storage_uri
                    artifact.storage_uri = saved_name
                    artifact.original_filename = original_filename
                    artifact.file_size = file_size
                    artifact.sha256 = checksum
                    artifact.save(
                        update_fields=[
                            "storage_uri",
                            "original_filename",
                            "file_size",
                            "sha256",
                        ]
                    )
        except DatabaseError as error:
            _delete_storage_file(storage, saved_name or storage_name)
            logger.exception("Database error while saving model artifact")
            raise APIException("The artifact could not be saved.") from error
        except Exception as error:
            _delete_storage_file(storage, saved_name or storage_name)
            logger.exception("Storage or application error while uploading model artifact")
            raise APIException("The artifact upload failed.") from error

        if old_storage_name and old_storage_name != saved_name:
            _delete_storage_file(storage, old_storage_name)

        response_data = ModelArtifactSerializer(artifact).data
        response_status = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(response_data, status=response_status)


class ModelArtifactViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ModelArtifactSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user

        if not user.is_authenticated:
            return ModelArtifact.objects.none()

        return (
            ModelArtifact.objects
            .filter(
                model_version__model__tenant__memberships__user=user
            )
            .select_related(
                "model_version",
                "model_version__model",
                "model_version__model__tenant",
            )
            .order_by("-created_at")
            .distinct()
        )


class ModelVersionViewSet(viewsets.ModelViewSet):
    serializer_class = ModelVersionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user

        if not user.is_authenticated:
            return ModelVersion.objects.none()

        return (
            ModelVersion.objects
            .filter(model__tenant__memberships__user=user)
            .select_related("model", "model__tenant")
            .order_by("model_id", "version")
            .distinct()
        )

import hashlib
import logging
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import storages
from django.db import DatabaseError, transaction
from django.shortcuts import get_object_or_404
from django.utils.text import slugify
from rest_framework import permissions, status, viewsets
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from tenants.permissions import (
    TENANT_WRITE_ROLES,
    get_tenant_membership,
    require_tenant_role,
)

from .artifact_storage import delete_artifact_prefix, store_artifact
from .models import Model, ModelArtifact, ModelVersion
from .serializers import (
    ModelArtifactSerializer,
    ModelArtifactUploadSerializer,
    ModelSerializer,
    ModelVersionSerializer,
)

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


def _delete_storage_objects(storage, storage_names):
    for storage_name in storage_names:
        if not storage_name:
            continue
        try:
            storage.delete(storage_name)
        except Exception:
            logger.exception(
                "Failed to clean up model artifact storage object %s",
                storage_name,
            )


def _delete_storage_prefix(storage, storage_uri):
    if not storage_uri:
        return
    try:
        delete_artifact_prefix(storage, storage_uri)
    except Exception:
        logger.exception("Failed to clean up model artifact prefix %s", storage_uri)


def _artifact_storage_key(model_version):
    model = model_version.model
    tenant = model.tenant
    model_name = slugify(model.name) or f"model-{model.pk}"
    version = slugify(model_version.version) or f"version-{model_version.pk}"
    return (
        f"tenants/{tenant.slug}-{tenant.pk}/"
        f"models/{model_name}-{model.pk}/"
        f"versions/{version}-{model_version.pk}/"
        f"artifacts/{uuid4().hex}"
    )


class ModelViewSet(viewsets.ModelViewSet):
    queryset = Model.objects.all().order_by("-created_at")
    serializer_class = ModelSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        membership = get_tenant_membership(self.request)
        return Model.objects.filter(tenant=membership.tenant).order_by("-created_at")

    def perform_create(self, serializer):
        membership = get_tenant_membership(self.request)
        require_tenant_role(membership, TENANT_WRITE_ROLES)
        serializer.save(tenant=membership.tenant)

    def perform_update(self, serializer):
        require_tenant_role(
            get_tenant_membership(self.request),
            TENANT_WRITE_ROLES,
        )
        serializer.save()

    def perform_destroy(self, instance):
        require_tenant_role(
            get_tenant_membership(self.request),
            TENANT_WRITE_ROLES,
        )
        instance.delete()


class ModelArtifactUploadView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, model_version_id):
        membership = get_tenant_membership(request)
        require_tenant_role(membership, TENANT_WRITE_ROLES)
        model_version = get_object_or_404(
            ModelVersion.objects.filter(model__tenant=membership.tenant).select_related(
                "model",
                "model__tenant",
            ),
            pk=model_version_id,
        )

        uploaded_file = request.FILES.get("file")
        if uploaded_file is None:
            raise ValidationError("A file upload is required.")

        serializer = ModelArtifactUploadSerializer(data={"file": uploaded_file})
        serializer.is_valid(raise_exception=True)

        uploaded_file = serializer.validated_data["file"]
        if not settings.MINIO_ACCESS_KEY or not settings.MINIO_SECRET_KEY:
            raise APIException(
                "Configure MINIO_ACCESS_KEY and MINIO_SECRET_KEY before uploading."
            )
        max_upload_size = getattr(
            settings,
            "MODEL_ARTIFACT_MAX_UPLOAD_SIZE",
            50 * 1024 * 1024,
        )
        file_size, checksum = _hash_uploaded_file(uploaded_file, max_upload_size)
        storage = storages[getattr(settings, "MODEL_ARTIFACT_STORAGE_ALIAS", "default")]
        original_filename = uploaded_file.name.replace("\\", "/").rsplit("/", 1)[-1]
        storage_prefix = _artifact_storage_key(model_version)
        uploaded_names = []
        artifact_uri = None
        old_storage_uri = None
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

                artifact_uri, uploaded_names = store_artifact(
                    storage,
                    uploaded_file,
                    storage_prefix,
                    original_filename,
                )

                if artifact is None:
                    artifact = ModelArtifact.objects.create(
                        model_version=model_version,
                        storage_uri=artifact_uri,
                        original_filename=original_filename,
                        file_size=file_size,
                        sha256=checksum,
                    )
                    created = True
                else:
                    old_storage_uri = artifact.storage_uri
                    artifact.storage_uri = artifact_uri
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
            _delete_storage_objects(storage, uploaded_names)
            logger.exception("Database error while saving model artifact")
            raise APIException("The artifact could not be saved.") from error
        except ValidationError:
            raise
        except Exception as error:
            _delete_storage_objects(storage, uploaded_names)
            logger.exception("Storage or application error while uploading model artifact")
            raise APIException("The artifact upload failed.") from error

        if old_storage_uri and old_storage_uri != artifact_uri:
            _delete_storage_prefix(storage, old_storage_uri)

        response_data = ModelArtifactSerializer(artifact).data
        response_status = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(response_data, status=response_status)


class ModelArtifactViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ModelArtifactSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        membership = get_tenant_membership(self.request)

        return (
            ModelArtifact.objects
            .filter(
                model_version__model__tenant=membership.tenant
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
        membership = get_tenant_membership(self.request)
        return (
            ModelVersion.objects
            .filter(model__tenant=membership.tenant)
            .select_related("model", "model__tenant")
            .order_by("model_id", "version")
        )

    def perform_create(self, serializer):
        membership = get_tenant_membership(self.request)
        require_tenant_role(membership, TENANT_WRITE_ROLES)
        if serializer.validated_data["model"].tenant_id != membership.tenant_id:
            raise ValidationError({"model": "The model is outside the selected tenant."})
        serializer.save()

    def perform_update(self, serializer):
        membership = get_tenant_membership(self.request)
        require_tenant_role(membership, TENANT_WRITE_ROLES)
        if serializer.validated_data.get(
            "model",
            serializer.instance.model,
        ).tenant_id != membership.tenant_id:
            raise ValidationError({"model": "The model is outside the selected tenant."})
        serializer.save()

    def perform_destroy(self, instance):
        require_tenant_role(
            get_tenant_membership(self.request),
            TENANT_WRITE_ROLES,
        )
        instance.delete()
